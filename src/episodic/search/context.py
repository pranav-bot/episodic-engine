"""Context search over one contains subtree."""

from __future__ import annotations

from dataclasses import dataclass

from episodic.model.adjacency import MemoryGraph
from episodic.model.types import HotNode

ALGORITHMIC_WALK = "algorithmic_walk"


class ContextSearchError(ValueError):
    """The search failed and produced no package."""


@dataclass(frozen=True)
class ContextPackage:
    nodes: tuple[HotNode, ...]
    interior_edges: tuple[object, ...]
    boundary_edges: tuple[object, ...]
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
    # shortcut: returns only the root, upgrade when contains-walking lands (issue 81)
    # shortcut: latency_class is always on_target, upgrade when the clock lands (issue 85)
    return ContextPackage(
        nodes=(graph.nodes[root_id],),
        interior_edges=(),
        boundary_edges=(),
        question=question,
        strategy=ALGORITHMIC_WALK,
        model_call_count=0,
        latency_class="on_target",
    )
