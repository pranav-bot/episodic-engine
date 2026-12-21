import pytest

from episodic.model import HotNode, MemoryGraph, Provenance, node_id
from episodic.search.context import ContextSearchError, context_search


def node(name: str) -> HotNode:
    return HotNode(node_id("symbol", "src/app.py", name), "symbol", name, Provenance("src/app.py", name))


def test_bad_calls_fail_before_a_walk():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    graph.put_payload(root.id, b"secret")

    with pytest.raises(ContextSearchError):
        context_search(None, root.id, "goal")
    with pytest.raises(ContextSearchError):
        context_search(graph, "missing", "goal")
    with pytest.raises(ContextSearchError):
        context_search(graph, root.id, "  ")
    with pytest.raises(ContextSearchError):
        context_search(graph, root.id, "goal", strategy="page_rank")
    assert graph.get_payload(root.id) == b"secret"


def test_one_node_subtree_returns_the_root():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    graph.put_payload(root.id, b"secret")

    package = context_search(graph, root.id, "where is the root", strategy="algorithmic_walk")

    assert [item.id for item in package.nodes] == [root.id]
    assert package.interior_edges == ()
    assert package.boundary_edges == ()
    assert package.question == "where is the root"
    assert package.strategy == "algorithmic_walk"
    assert package.model_call_count == 0
    assert package.latency_class == "on_target"
    assert not hasattr(package, "body")
    assert graph.get_payload(root.id) == b"secret"
