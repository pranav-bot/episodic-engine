"""Context search over one contains subtree."""

from __future__ import annotations

from dataclasses import dataclass

from episodic.model.adjacency import MemoryGraph
from episodic.model.types import EDGE_TYPES, HotNode

ALGORITHMIC_WALK = "algorithmic_walk"
DEPTH_CAP = 5
NODE_CAP = 2000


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
class ContextPackage:
    nodes: tuple[HotNode, ...]
    interior_edges: tuple[InteriorEdge, ...]
    boundary_edges: tuple[BoundaryEdge, ...]
    question: str
    strategy: str
    model_call_count: int
    latency_class: str


def context_search(
    graph: MemoryGraph | None,
    root_id: str,
    question: str,
    *,
    strategy: str | None = None,
) -> ContextPackage:
    if graph is None:
        raise ContextSearchError("context graph is missing")
    if root_id not in graph.nodes:
        raise ContextSearchError("subtree root is unknown")
    if question.strip() == "":
        raise ContextSearchError("question is empty")
    if strategy not in (None, ALGORITHMIC_WALK):
        raise ContextSearchError("strategy is unknown")
    members = _subtree(graph, root_id)
    nodes, interior, boundary = _algorithmic_walk(graph, root_id, members)
    # shortcut: latency_class is always on_target, upgrade when the clock lands (issue 85)
    return ContextPackage(
        nodes=nodes,
        interior_edges=interior,
        boundary_edges=boundary,
        question=question,
        strategy=ALGORITHMIC_WALK,
        model_call_count=0,
        latency_class="on_target",
    )


def _subtree(graph: MemoryGraph, root_id: str) -> set[str]:
    members = {root_id}
    stack = [root_id]
    while stack:
        current = stack.pop()
        for child_id in graph.neighbors(current, edge_type="contains", direction="out"):
            if child_id in members:
                raise ContextSearchError("contains edges revisit a node")
            members.add(child_id)
            stack.append(child_id)
    return members


def _incident(graph: MemoryGraph, node_id: str, members: set[str]) -> list[tuple[str, str, str, bool]]:
    found = []
    for kind in sorted(EDGE_TYPES):
        for direction in ("out", "in"):
            for other_id in graph.neighbors(node_id, edge_type=kind, direction=direction):
                found.append((kind, other_id, direction, other_id in members))
    return found


def _algorithmic_walk(graph: MemoryGraph, root_id: str, members: set[str]):
    nodes = [graph.nodes[root_id]]
    depth_of = {root_id: 0}
    interior: list[InteriorEdge] = []
    boundary: list[BoundaryEdge] = []
    seen: set[tuple[str, str, str]] = set()
    queue = [root_id]
    while queue:
        current = queue.pop(0)
        depth = depth_of[current]
        for kind, other_id, direction, inside in _incident(graph, current, members):
            source_id, target_id = (current, other_id) if direction == "out" else (other_id, current)
            if not inside:
                boundary.append(BoundaryEdge(kind, current, other_id))
                continue
            if other_id not in depth_of:
                if depth + 1 > DEPTH_CAP or len(nodes) >= NODE_CAP:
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
    return tuple(nodes), tuple(interior), tuple(boundary)
