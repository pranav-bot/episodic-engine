"""Context search over one contains subtree."""

from __future__ import annotations

import re
import string
import time
import warnings
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Protocol

from episodic.model.adjacency import MemoryGraph
from episodic.model.identity import edge_id
from episodic.model.types import EDGE_TYPES, HotNode, Provenance

ALGORITHMIC_WALK = "algorithmic_walk"
SYSTEM_ONE_HOP_CHOICE = "system_one_hop_choice"
COOPERATIVE_WALK = "cooperative_walk"
DEPTH_CAP = 5
NODE_CAP = 2000
BEAM_WIDTH = 3
CALL_BUDGET = 8
COOPERATIVE_CALL_BUDGET = 3
MAX_SYSTEM_ONE_CHOICES = 64
COOPERATIVE_MAX_CHOICES = 16
RANKED_DOCUMENT_CAP = 20


class ContextSearchError(ValueError):
    """The search failed and produced no package."""


@dataclass(frozen=True)
class BoundaryEdge:
    type: str
    inside_id: str
    outside_id: str


@dataclass(frozen=True)
class InteriorEdge:
    type: str
    source_id: str
    target_id: str
    destination_depth: int


@dataclass(frozen=True)
class IncidentChoice:
    edge_id: str
    edge_type: str
    direction: str
    other_id: str
    inside: bool


@dataclass(frozen=True)
class HopDecision:
    probabilities: Mapping[str, float]
    stop_score: float
    abstained: bool = False
    route: str | None = None
    model: str | None = None
    latency_ms: float | None = None
    request_chars: int | None = None
    criteria_chars: int | None = None


class SystemOneAdapter(Protocol):
    def choose(self, node_id: str, question: str, choices: tuple[IncidentChoice, ...]) -> HopDecision:
        """One non-generative call. Probabilities are keyed by edge id."""


class GraphBindableAdapter(Protocol):
    def bind_graph(self, graph: MemoryGraph) -> None:
        """Attach the compiled corpus graph used for adapter-side formatting."""


def bind_adapter_graph(adapter: SystemOneAdapter | None, graph: MemoryGraph) -> None:
    """Bind the compiled corpus graph to adapters that support graph binding."""
    bind = getattr(adapter, "bind_graph", None)
    if callable(bind):
        bind(graph)


class QuestionInterpreter(Protocol):
    def interpret(self, question: str, root_id: str) -> str:
        """One non-generative call to interpret the question before traversal."""


@dataclass(frozen=True)
class RankedDocument:
    id: str
    type: str
    label: str
    provenance: Provenance
    score: int
    rank: int


@dataclass(frozen=True)
class ContextPackage:
    nodes: tuple[HotNode, ...]
    interior_edges: tuple[InteriorEdge, ...]
    boundary_edges: tuple[BoundaryEdge, ...]
    question: str
    strategy: str
    model_call_count: int
    latency_class: str
    ranked_documents: tuple[RankedDocument, ...] = ()


def context_search(
    graph: MemoryGraph | None,
    root_id: str,
    question: str,
    *,
    strategy: str | None = None,
    adapter: SystemOneAdapter | None = None,
    edge_types: Iterable[str] | None = None,
    interpreter: QuestionInterpreter | None = None,
    clock: Callable[[], float] | None = None,
) -> ContextPackage:
    if graph is None:
        raise ContextSearchError("context graph is missing")
    question = _require_non_empty_text(question, "question is empty")
    if strategy not in (
        None,
        ALGORITHMIC_WALK,
        SYSTEM_ONE_HOP_CHOICE,
        COOPERATIVE_WALK,
    ):
        raise ContextSearchError("strategy is unknown")
    if strategy == SYSTEM_ONE_HOP_CHOICE and adapter is None:
        raise ContextSearchError("system one hop choice needs a model")
    if strategy == COOPERATIVE_WALK and adapter is None:
        raise ContextSearchError("cooperative walk needs a model")
    allowed_edge_types = _allowed_edge_types(edge_types)
    now = clock or time.perf_counter
    started = now()
    search_question = question
    interpret_calls = 0
    if interpreter is not None:
        search_question = _interpret_question(interpreter, question, root_id)
        interpret_calls = 1
    if root_id not in graph.nodes:
        raise ContextSearchError("subtree root is unknown")
    members = _subtree(graph, root_id)
    ranking_terms = prepare_question_terms(question)
    search_terms = (
        ranking_terms
        if search_question == question
        else prepare_question_terms(search_question)
    )
    if strategy == SYSTEM_ONE_HOP_CHOICE or (strategy is None and adapter is not None):
        nodes, interior, boundary, calls = _system_one_walk(
            graph,
            root_id,
            search_question,
            adapter,
            members,
            allowed_edge_types,
            search_terms,
        )
        strategy_name = SYSTEM_ONE_HOP_CHOICE
    elif strategy == COOPERATIVE_WALK:
        nodes, interior, boundary, hit_node_cap = _algorithmic_walk(
            graph, root_id, members, allowed_edge_types
        )
        calls = 0
        if hit_node_cap:
            priority, calls, guidance_error = _system_one_guidance(
                graph,
                root_id,
                search_question,
                adapter,
                members,
                allowed_edge_types,
                search_terms,
            )
            if guidance_error is not None:
                warnings.warn(
                    f"cooperative walk guidance skipped: {guidance_error}",
                    RuntimeWarning,
                    stacklevel=2,
                )
                priority = None
            if priority and any(priority.values()):
                nodes, interior, boundary, _ = _algorithmic_walk(
                    graph, root_id, members, allowed_edge_types, priority=priority
                )
        strategy_name = COOPERATIVE_WALK
    else:
        nodes, interior, boundary, _ = _algorithmic_walk(
            graph, root_id, members, allowed_edge_types
        )
        calls = 0
        strategy_name = ALGORITHMIC_WALK
    ranked_documents = _rank_documents(graph, members, question, ranking_terms)
    return ContextPackage(
        nodes=nodes,
        interior_edges=interior,
        boundary_edges=boundary,
        question=question,
        strategy=strategy_name,
        model_call_count=calls + interpret_calls,
        latency_class=_latency_class(now() - started),
        ranked_documents=ranked_documents,
    )


def _require_non_empty_text(value: object, message: str) -> str:
    if not isinstance(value, str) or value.strip() == "":
        raise ContextSearchError(message)
    return value


def _interpret_question(interpreter: QuestionInterpreter, question: str, root_id: str) -> str:
    try:
        interpreted = interpreter.interpret(question, root_id)
    except ContextSearchError:
        raise
    except Exception as exc:
        raise ContextSearchError("question interpretation failed") from exc
    return _require_non_empty_text(interpreted, "interpreted question is empty")


def _allowed_edge_types(edge_types: Iterable[str] | None) -> frozenset[str]:
    if edge_types is None:
        return EDGE_TYPES
    if isinstance(edge_types, (str, bytes)):
        raise ContextSearchError("edge_types must be an iterable of edge type names")
    try:
        allowed = frozenset(edge_types)
    except TypeError as exc:
        raise ContextSearchError("edge_types must be an iterable of edge type names") from exc
    if not allowed:
        raise ContextSearchError("edge_types must not be empty")
    if not allowed.issubset(EDGE_TYPES):
        raise ContextSearchError("edge_types contains unknown edge type")
    return allowed


def _latency_class(elapsed: float) -> str:
    if elapsed > 10:
        warnings.warn("search exceeded 10 seconds", RuntimeWarning, stacklevel=3)
    if elapsed >= 1:
        return "missed_target"
    return "on_target"


def _subtree(graph: MemoryGraph, root_id: str) -> set[str]:
    members = {root_id}
    stack = [root_id]
    while stack:
        current = stack.pop()
        for child_id in graph.iter_neighbors(
            current, edge_type="contains", direction="out"
        ):
            if child_id in members:
                raise ContextSearchError("contains edges revisit a node")
            members.add(child_id)
            stack.append(child_id)
    return members


@dataclass(frozen=True)
class QuestionTerms:
    """Prepared question terms and compiled word-boundary patterns."""

    terms: tuple[str, ...]
    patterns: tuple[re.Pattern[str], ...]

    def score_text(self, text: str) -> int:
        return sum(1 for pattern in self.patterns if pattern.search(text))

    def score_texts(self, texts: Iterable[str]) -> int:
        materialized = texts if isinstance(texts, tuple) else tuple(texts)
        return sum(
            1
            for pattern in self.patterns
            if any(pattern.search(text) for text in materialized)
        )


def prepare_question_terms(question: str) -> QuestionTerms:
    """Prepare question terms and compiled patterns once for reuse."""
    stripped = (term.strip(string.punctuation) for term in question.casefold().split())
    terms = tuple(term for term in dict.fromkeys(stripped) if len(term) >= 2)
    patterns = tuple(
        re.compile(rf"(?<!\w){re.escape(term)}(?!\w)") for term in terms
    )
    return QuestionTerms(terms, patterns)


def _document_chunks(graph: MemoryGraph, document_id: str) -> list[HotNode]:
    return [
        graph.nodes[nid]
        for nid in graph.iter_neighbors(
            document_id, edge_type="contains", direction="out"
        )
        if graph.nodes[nid].type == "chunk"
    ]


def _label_and_locator(node: HotNode) -> tuple[str, ...]:
    texts = [node.label]
    if node.provenance_ref.locator is not None:
        texts.append(node.provenance_ref.locator)
    return tuple(texts)


def _document_texts(graph: MemoryGraph, document: HotNode) -> tuple[str, ...]:
    texts = list(_label_and_locator(document))
    for chunk in _document_chunks(graph, document.id):
        texts.extend(_label_and_locator(chunk))
    return tuple(texts)


def _document_score(
    graph: MemoryGraph, document: HotNode, terms: QuestionTerms
) -> int:
    texts = tuple(text.casefold() for text in _document_texts(graph, document))
    return terms.score_texts(texts)


def _rank_documents(
    graph: MemoryGraph,
    members: set[str],
    question: str,
    terms: QuestionTerms | None = None,
) -> tuple[RankedDocument, ...]:
    prepared = terms if terms is not None else prepare_question_terms(question)
    if not prepared.patterns:
        return ()
    scored: list[tuple[int, str, HotNode]] = []
    for member_id in members:
        node = graph.nodes[member_id]
        if node.type != "document":
            continue
        score = _document_score(graph, node, prepared)
        if score > 0:
            scored.append((score, member_id, node))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return tuple(
        RankedDocument(node.id, node.type, node.label, node.provenance_ref, score, rank)
        for rank, (score, _member_id, node) in enumerate(scored[:RANKED_DOCUMENT_CAP], start=1)
    )


def _incident_entries(
    graph: MemoryGraph,
    node_id: str,
    members: set[str],
    edge_types: frozenset[str],
) -> list[tuple[str, str, str, str, bool]]:
    found = []
    for kind in sorted(edge_types):
        for direction in ("out", "in"):
            for other_id, stored_edge_id in graph.iter_neighbor_edges(
                node_id, edge_type=kind, direction=direction
            ):
                found.append(
                    (kind, other_id, direction, stored_edge_id, other_id in members)
                )
    found.sort(key=lambda item: (item[0], 0 if item[2] == "out" else 1, item[1]))
    return found


def _incident(
    graph: MemoryGraph,
    node_id: str,
    members: set[str],
    edge_types: frozenset[str],
) -> list[tuple[str, str, str, bool]]:
    return [
        (kind, other_id, direction, inside)
        for kind, other_id, direction, _stored_edge_id, inside in _incident_entries(
            graph, node_id, members, edge_types
        )
    ]


def _choose_hop(
    adapter: SystemOneAdapter,
    node_id: str,
    question: str,
    choices: tuple[IncidentChoice, ...],
) -> HopDecision:
    try:
        return adapter.choose(node_id, question, choices)
    except ContextSearchError:
        raise
    except Exception as exc:
        raise ContextSearchError("model call failed") from exc


def _choice_text(graph: MemoryGraph, choice: IncidentChoice) -> str:
    node = graph.nodes.get(choice.other_id)
    if node is None:
        return choice.other_id.casefold()
    parts = [node.type, node.label, node.provenance_ref.source_path]
    if node.provenance_ref.locator:
        parts.append(node.provenance_ref.locator)
    return " ".join(parts).casefold()


def _bounded_choices(
    graph: MemoryGraph,
    choices: Iterable[IncidentChoice],
    terms: QuestionTerms,
    limit: int,
) -> tuple[IncidentChoice, ...]:
    ranked = []
    for index, choice in enumerate(choices):
        text = _choice_text(graph, choice)
        score = terms.score_text(text)
        ranked.append((-score, index, choice))
    ranked.sort(key=lambda item: (item[0], item[1]))
    return tuple(choice for _score, _index, choice in ranked[:limit])


def _ordered_incident(
    graph: MemoryGraph,
    node_id: str,
    members: set[str],
    edge_types: frozenset[str],
    preferred: tuple[str, ...],
) -> list[tuple[str, str, str, bool]]:
    found = _incident(graph, node_id, members, edge_types)
    if not preferred:
        return found
    rank = {other_id: index for index, other_id in enumerate(preferred)}
    return sorted(
        found,
        key=lambda item: (rank.get(item[1], len(rank)), item[0], item[2], item[1]),
    )


def _system_one_guidance(
    graph: MemoryGraph,
    root_id: str,
    question: str,
    adapter: SystemOneAdapter,
    members: set[str],
    edge_types: frozenset[str],
    terms: QuestionTerms,
) -> tuple[dict[str, tuple[str, ...]], int, ContextSearchError | None]:
    """Ask System One only at ambiguous nodes to prioritize branches under the walk caps."""
    priority: dict[str, tuple[str, ...]] = {}
    queue = deque([root_id])
    visited = {root_id}
    calls = 0
    while queue and calls < COOPERATIVE_CALL_BUDGET:
        current = queue.popleft()
        choices = _choices(graph, current, members, edge_types)
        unvisited = [choice for choice in choices if choice.inside and choice.other_id not in visited]
        if not unvisited:
            priority[current] = ()
            continue
        if len(unvisited) > COOPERATIVE_MAX_CHOICES:
            priority[current] = ()
            continue
        if len(unvisited) == 1:
            chosen = unvisited
        else:
            offered = _bounded_choices(
                graph, unvisited, terms, COOPERATIVE_MAX_CHOICES
            )
            try:
                decision = _choose_hop(adapter, current, question, offered)
            except ContextSearchError as exc:
                return priority, calls, exc
            calls += 1
            if decision.abstained or decision.route == "review":
                priority[current] = ()
                break
            chosen = _taken(decision, unvisited)[:BEAM_WIDTH]
        priority[current] = tuple(choice.other_id for choice in chosen)
        for choice in chosen:
            if choice.other_id not in visited:
                visited.add(choice.other_id)
                queue.append(choice.other_id)
    return priority, calls, None


def _algorithmic_walk(
    graph: MemoryGraph,
    root_id: str,
    members: set[str],
    edge_types: frozenset[str],
    *,
    priority: Mapping[str, tuple[str, ...]] | None = None,
):
    nodes = [graph.nodes[root_id]]
    depth_of = {root_id: 0}
    interior: list[InteriorEdge] = []
    boundary: list[BoundaryEdge] = []
    seen: set[tuple[str, str, str]] = set()
    queue = deque([root_id])
    hit_node_cap = False
    while queue:
        current = queue.popleft()
        depth = depth_of[current]
        preferred = priority.get(current, ()) if priority else ()
        for kind, other_id, direction, inside in _ordered_incident(
            graph, current, members, edge_types, preferred
        ):
            source_id, target_id = (current, other_id) if direction == "out" else (other_id, current)
            if not inside:
                boundary.append(BoundaryEdge(kind, current, other_id))
                continue
            if other_id not in depth_of:
                if depth + 1 > DEPTH_CAP:
                    continue
                if len(nodes) >= NODE_CAP:
                    hit_node_cap = True
                    continue
                depth_of[other_id] = depth + 1
                nodes.append(graph.nodes[other_id])
                queue.append(other_id)
            key = (kind, source_id, target_id)
            if key in seen:
                continue
            seen.add(key)
            interior.append(InteriorEdge(kind, source_id, target_id, depth_of[target_id]))
    nodes.sort(key=lambda item: (depth_of[item.id], item.id))
    interior.sort(key=lambda edge: (edge.destination_depth, edge.source_id, edge.type, edge.target_id))
    boundary.sort(key=lambda edge: (edge.inside_id, edge.type, edge.outside_id))
    return tuple(nodes), tuple(interior), tuple(boundary), hit_node_cap


def _choices(
    graph: MemoryGraph,
    node_id: str,
    members: set[str],
    edge_types: frozenset[str],
) -> tuple[IncidentChoice, ...]:
    return tuple(
        IncidentChoice(stored_edge_id, kind, direction, other_id, inside)
        for kind, other_id, direction, stored_edge_id, inside in _incident_entries(
            graph, node_id, members, edge_types
        )
    )


def _taken(decision: HopDecision, choices: tuple[IncidentChoice, ...]) -> list[IncidentChoice]:
    viable = [
        choice
        for choice in choices
        if choice.inside and decision.probabilities.get(choice.edge_id, 0.0) > decision.stop_score
    ]
    viable.sort(key=lambda choice: (-decision.probabilities[choice.edge_id], choice.edge_id))
    return viable


def _system_one_walk(
    graph: MemoryGraph,
    root_id: str,
    question: str,
    adapter: SystemOneAdapter,
    members: set[str],
    edge_types: frozenset[str],
    terms: QuestionTerms,
):
    nodes = [graph.nodes[root_id]]
    depth_of = {root_id: 0}
    interior: list[InteriorEdge] = []
    boundary: list[BoundaryEdge] = []
    seen: set[tuple[str, str, str]] = set()
    expanded: set[str] = set()
    branches = [(root_id, 0, 0.0)]
    calls = 0
    while calls < CALL_BUDGET:
        expandable = [branch for branch in branches if branch[1] < DEPTH_CAP and branch[0] not in expanded]
        if not expandable:
            break
        candidates: list[tuple[float, str, IncidentChoice, str, int]] = []
        for node_id, depth, score in expandable:
            if node_id in expanded or calls >= CALL_BUDGET:
                continue
            expanded.add(node_id)
            choices = _choices(graph, node_id, members, edge_types)
            for choice in choices:
                if not choice.inside:
                    boundary.append(BoundaryEdge(choice.edge_type, node_id, choice.other_id))
            unvisited = [
                choice
                for choice in choices
                if choice.inside and choice.other_id not in depth_of
            ]
            offered = _bounded_choices(
                graph, unvisited, terms, MAX_SYSTEM_ONE_CHOICES
            )
            if not offered:
                continue
            decision = _choose_hop(adapter, node_id, question, offered)
            calls += 1
            for choice in _taken(decision, offered):
                probability = decision.probabilities.get(choice.edge_id, 0.0)
                candidates.append((score + probability, choice.edge_id, choice, node_id, depth))
        if not candidates:
            break
        candidates.sort(key=lambda item: (-item[0], item[1]))
        next_branches = []
        for new_score, _edge_key, choice, current, depth in candidates[:BEAM_WIDTH]:
            other_id = choice.other_id
            if other_id not in depth_of:
                if len(nodes) >= NODE_CAP:
                    continue
                depth_of[other_id] = depth + 1
                nodes.append(graph.nodes[other_id])
            if choice.direction == "out":
                source_id, target_id = current, other_id
            else:
                source_id, target_id = other_id, current
            key = (choice.edge_type, source_id, target_id)
            if key not in seen and target_id in depth_of:
                seen.add(key)
                interior.append(InteriorEdge(choice.edge_type, source_id, target_id, depth_of[target_id]))
            next_branches.append((other_id, depth_of[other_id], new_score))
        branches = next_branches
    nodes.sort(key=lambda item: (depth_of[item.id], item.id))
    interior.sort(key=lambda edge: (edge.destination_depth, edge.source_id, edge.type, edge.target_id))
    boundary.sort(key=lambda edge: (edge.inside_id, edge.type, edge.outside_id))
    return tuple(nodes), tuple(interior), tuple(boundary), calls
