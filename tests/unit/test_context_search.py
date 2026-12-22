import pytest

from episodic.model import Edge, HotNode, MemoryGraph, Provenance, edge_id, node_id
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


def link(graph, source, target, kind):
    graph.add_edge(Edge(edge_id(source.id, target.id, kind), kind, source.id, target.id))


def test_walk_stays_inside_the_subtree_and_names_the_exit():
    graph = MemoryGraph()
    parent = graph.add_node(node("parent"))
    root = graph.add_node(node("root"))
    child = graph.add_node(node("child"))
    outside = graph.add_node(node("outside"))
    link(graph, parent, root, "contains")
    link(graph, root, child, "contains")
    link(graph, root, outside, "calls")
    graph.put_payload(child.id, b"body")

    package = context_search(graph, root.id, "goal")

    assert [item.label for item in package.nodes] == ["root", "child"]
    assert [(edge.type, edge.target_id) for edge in package.interior_edges] == [("contains", child.id)]
    assert {(edge.type, edge.outside_id) for edge in package.boundary_edges} == {
        ("contains", parent.id),
        ("calls", outside.id),
    }
    assert outside.id not in {item.id for item in package.nodes}
    assert parent.id not in {item.id for item in package.nodes}
    assert graph.get_payload(child.id) == b"body"
    assert "body" not in repr(package)


def test_calls_inside_the_subtree_stay_on_the_package():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    left = graph.add_node(node("left"))
    right = graph.add_node(node("right"))
    grandchild = graph.add_node(node("grandchild"))
    link(graph, root, left, "contains")
    link(graph, root, right, "contains")
    link(graph, left, right, "calls")
    link(graph, left, grandchild, "contains")

    package = context_search(graph, root.id, "goal")

    assert {item.id for item in package.nodes} == {root.id, left.id, right.id, grandchild.id}
    assert ("calls", left.id, right.id) in {
        (edge.type, edge.source_id, edge.target_id) for edge in package.interior_edges
    }


def test_depth_cap_omits_the_sixth_step():
    graph = MemoryGraph()
    current = graph.add_node(node("n0"))
    root = current
    last = current
    for index in range(1, 7):
        nxt = graph.add_node(node(f"n{index}"))
        link(graph, current, nxt, "contains")
        current = nxt
        last = nxt

    package = context_search(graph, root.id, "goal")

    assert last.id not in {item.id for item in package.nodes}
    assert max(edge.destination_depth for edge in package.interior_edges) == 5
    assert package.model_call_count == 0


def test_question_does_not_change_the_algorithmic_nodes():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    child = graph.add_node(node("child"))
    link(graph, root, child, "contains")

    first = context_search(graph, root.id, "alpha")
    second = context_search(graph, root.id, "beta")

    assert [item.id for item in first.nodes] == [item.id for item in second.nodes]
    assert first.question == "alpha"
    assert second.question == "beta"
    assert first.model_call_count == 0


def test_nodes_are_ordered_by_depth_then_id():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    # b's id sorts after a's. Link the later id first so an unsorted walk fails.
    second = graph.add_node(node("b"))
    first = graph.add_node(node("a"))
    link(graph, root, second, "contains")
    link(graph, root, first, "contains")

    package = context_search(graph, root.id, "goal")

    child_ids = [item.id for item in package.nodes if item.id != root.id]
    assert child_ids == [first.id, second.id]
    assert package.nodes[0].id == root.id


def test_contains_cycle_fails_with_no_package():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    child = graph.add_node(node("child"))
    link(graph, root, child, "contains")
    link(graph, child, root, "contains")
    graph.put_payload(root.id, b"keep")

    with pytest.raises(ContextSearchError):
        context_search(graph, root.id, "goal")
    assert graph.get_payload(root.id) == b"keep"
