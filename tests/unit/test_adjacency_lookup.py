import pytest

import episodic.search.context as context_module
from episodic.model import Edge, HotNode, MemoryGraph, Provenance, edge_id, node_id
from episodic.search.context import HopDecision, IncidentChoice, context_search


def make_node(node_type: str, name: str) -> HotNode:
    return HotNode(
        node_id(node_type, f"src/{name}", name),
        node_type,
        name,
        Provenance(f"src/{name}", None),
    )


def link(graph: MemoryGraph, source: HotNode, target: HotNode, kind: str) -> str:
    eid = edge_id(source.id, target.id, kind)
    graph.add_edge(Edge(eid, kind, source.id, target.id))
    return eid


def build_graph() -> tuple[MemoryGraph, HotNode, HotNode, HotNode, HotNode]:
    graph = MemoryGraph()
    root = graph.add_node(make_node("directory", "root"))
    guide = graph.add_node(
        HotNode(
            node_id("document", "docs/guide.md", "guide"),
            "document",
            "section 39 guide",
            Provenance("docs/guide.md", None),
        )
    )
    chunk = graph.add_node(
        HotNode(
            node_id("chunk", "docs/guide.md", "details"),
            "chunk",
            "section 39 details",
            Provenance("docs/guide.md", "section 39"),
        )
    )
    outside = graph.add_node(make_node("file", "outside.py"))
    link(graph, root, guide, "contains")
    link(graph, guide, chunk, "contains")
    link(graph, root, outside, "calls")
    return graph, root, guide, chunk, outside


def test_context_search_uses_internal_adjacency_without_neighbors_or_edge_hashing(monkeypatch):
    graph, root, guide, chunk, outside = build_graph()
    guide_edge = edge_id(root.id, guide.id, "contains")
    outside_edge = edge_id(root.id, outside.id, "calls")

    def refuse_neighbors(self, *args, **kwargs):
        raise AssertionError("context_search must use internal adjacency iteration")

    def refuse_edge_id(*args, **kwargs):
        raise AssertionError("context_search must reuse stored edge identifiers")

    class Recorder:
        def __init__(self):
            self.calls = []

        def choose(self, node_id, question, choices):
            self.calls.append((node_id, choices))
            return HopDecision(
                probabilities={choice.edge_id: 0.9 for choice in choices if choice.inside},
                stop_score=0.1,
            )

    algorithmic = context_search(graph, root.id, "where is section 39 guide")
    assert [node.id for node in algorithmic.nodes] == [root.id, guide.id, chunk.id]
    assert [(edge.type, edge.inside_id, edge.outside_id) for edge in algorithmic.boundary_edges] == [
        ("calls", root.id, outside.id)
    ]
    assert [hit.id for hit in algorithmic.ranked_documents] == [guide.id]

    monkeypatch.setattr(MemoryGraph, "neighbors", refuse_neighbors)
    monkeypatch.setattr(context_module, "edge_id", refuse_edge_id)

    algorithm = context_search(graph, root.id, "where is section 39 guide")
    assert [node.id for node in algorithm.nodes] == [root.id, guide.id, chunk.id]
    assert algorithm == algorithmic

    adapter = Recorder()
    system_one = context_search(
        graph,
        root.id,
        "where is section 39 guide",
        strategy="system_one_hop_choice",
        adapter=adapter,
    )
    assert {node.id for node in system_one.nodes} == {root.id, guide.id, chunk.id}
    assert len(adapter.calls) == 2
    offered = {choice.edge_id for choice in adapter.calls[0][1]}
    assert guide_edge in offered
    assert outside_edge not in offered

    monkeypatch.setattr(context_module, "NODE_CAP", 2)
    guided = context_search(
        graph,
        root.id,
        "where is section 39 guide",
        strategy="cooperative_walk",
        adapter=Recorder(),
    )
    assert guided.strategy == "cooperative_walk"
    assert guide.id in {node.id for node in guided.nodes}
    assert [hit.id for hit in guided.ranked_documents] == [guide.id]


def test_memory_graph_internal_adjacency_yields_deduped_neighbors_and_stored_edge_ids():
    graph, root, guide, chunk, outside = build_graph()
    self_loop = link(graph, root, root, "calls")
    guide_edge = edge_id(root.id, guide.id, "contains")

    outgoing_pairs = list(graph._iter_neighbor_edges(root.id, direction="out"))
    assert (guide.id, guide_edge) in outgoing_pairs
    assert (root.id, self_loop) in outgoing_pairs
    assert len(outgoing_pairs) == len(set(outgoing_pairs))
    assert len([pair for pair in outgoing_pairs if pair[0] == root.id]) == 1

    contains_pairs = list(graph._iter_neighbor_edges(root.id, edge_type="contains", direction="out"))
    assert contains_pairs == [(guide.id, guide_edge)]
    assert list(graph._iter_neighbors(root.id, edge_type="contains", direction="out")) == [guide.id]
    assert set(graph._iter_neighbors(root.id)) == {guide.id, outside.id, root.id}

    incoming_contains = list(
        graph._iter_neighbor_edges(guide.id, edge_type="contains", direction="in")
    )
    assert incoming_contains == [(root.id, guide_edge)]
    assert len(list(graph._iter_neighbor_edges(root.id, edge_type="calls", direction="in"))) == 1

    # Public neighbors keeps its sorted, deduplicated contract.
    assert graph.neighbors(root.id) == tuple(sorted({guide.id, outside.id, root.id}))
    assert graph.neighbors(root.id, edge_type="calls") == tuple(
        sorted((outside.id, root.id))
    )

    with pytest.raises(KeyError):
        list(graph._iter_neighbor_edges("missing"))
    with pytest.raises(ValueError):
        list(graph._iter_neighbor_edges(root.id, direction="sideways"))


def test_context_search_preserves_deterministic_choice_order_for_unsorted_insertions():
    graph = MemoryGraph()
    root = graph.add_node(make_node("directory", "root"))
    zeta = graph.add_node(HotNode("zeta", "document", "Zeta", Provenance("z", None)))
    alpha = graph.add_node(HotNode("alpha", "document", "Alpha", Provenance("a", None)))
    link(graph, root, zeta, "contains")
    link(graph, root, alpha, "contains")
    link(graph, root, alpha, "calls")

    seen = []

    class Capture:
        def choose(self, node_id, question, choices):
            seen.extend(
                (choice.edge_type, choice.direction, choice.other_id) for choice in choices
            )
            return HopDecision(probabilities={}, stop_score=1.0)

    context_search(graph, root.id, "goal", strategy="system_one_hop_choice", adapter=Capture())

    assert seen == [
        ("calls", "out", alpha.id),
        ("contains", "out", alpha.id),
        ("contains", "out", zeta.id),
    ]
