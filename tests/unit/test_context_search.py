import pytest

from episodic.model import Edge, HotNode, MemoryGraph, Provenance, edge_id, node_id
from episodic.search.context import ContextSearchError, HopDecision, context_search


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


class FakeAdapter:
    def __init__(self, decisions, fail=False):
        self.decisions = decisions
        self.fail = fail
        self.calls = []

    def choose(self, node_id, question, choices):
        self.calls.append((node_id, question, choices))
        if self.fail:
            raise RuntimeError("adapter down")
        return self.decisions.get(node_id, HopDecision(probabilities={}, stop_score=1.0))


def test_system_one_follows_an_inside_edge_and_names_the_exit():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    child = graph.add_node(node("child"))
    outside = graph.add_node(node("outside"))
    link(graph, root, child, "contains")
    link(graph, root, outside, "calls")
    contains_edge = edge_id(root.id, child.id, "contains")
    adapter = FakeAdapter({root.id: HopDecision(probabilities={contains_edge: 0.9}, stop_score=0.2)})

    package = context_search(graph, root.id, "find the child", adapter=adapter)

    assert package.strategy == "system_one_hop_choice"
    assert {item.id for item in package.nodes} == {root.id, child.id}
    assert ("calls", outside.id) in {(edge.type, edge.outside_id) for edge in package.boundary_edges}
    assert outside.id not in {item.id for item in package.nodes}
    assert package.model_call_count == len(adapter.calls)
    assert adapter.calls[0][1] == "find the child"
    assert all(choice.other_id != "invented" for choice in adapter.calls[0][2])


def test_system_one_without_an_adapter_fails():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    with pytest.raises(ContextSearchError):
        context_search(graph, root.id, "goal", strategy="system_one_hop_choice")


def test_adapter_failure_does_not_fall_back():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    child = graph.add_node(node("child"))
    link(graph, root, child, "contains")
    adapter = FakeAdapter({}, fail=True)
    with pytest.raises(ContextSearchError):
        context_search(graph, root.id, "goal", adapter=adapter)


def test_named_algorithmic_walk_skips_the_adapter():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    adapter = FakeAdapter({})
    package = context_search(graph, root.id, "goal", strategy="algorithmic_walk", adapter=adapter)
    assert package.strategy == "algorithmic_walk"
    assert package.model_call_count == 0
    assert adapter.calls == []


def test_beam_keeps_three_children_and_the_call_budget():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    children = [graph.add_node(node(f"child-{index}")) for index in range(4)]
    for child in children:
        link(graph, root, child, "contains")
    edge_ids = sorted(edge_id(root.id, child.id, "contains") for child in children)
    kept = set(edge_ids[:3])

    class WideAdapter:
        def __init__(self):
            self.calls = 0

        def choose(self, node_id, question, choices):
            self.calls += 1
            probabilities = {choice.edge_id: 0.9 for choice in choices if choice.inside}
            return HopDecision(probabilities=probabilities, stop_score=0.1)

    adapter = WideAdapter()
    package = context_search(graph, root.id, "goal", adapter=adapter)
    child_ids = {item.id for item in package.nodes if item.id != root.id}
    expected = {child.id for child in children if edge_id(root.id, child.id, "contains") in kept}

    assert child_ids == expected
    assert adapter.calls <= 8
    assert package.model_call_count <= 8


def test_system_one_depth_cap_omits_depth_six():
    graph = MemoryGraph()
    current = graph.add_node(node("hop-0"))
    root = current
    last = current
    for index in range(1, 7):
        nxt = graph.add_node(node(f"hop-{index}"))
        link(graph, current, nxt, "contains")
        current = nxt
        last = nxt

    class ChainAdapter:
        def __init__(self):
            self.calls = 0

        def choose(self, node_id, question, choices):
            self.calls += 1
            probabilities = {
                choice.edge_id: 0.9
                for choice in choices
                if choice.inside and choice.direction == "out" and choice.edge_type == "contains"
            }
            return HopDecision(probabilities=probabilities, stop_score=0.1)

    adapter = ChainAdapter()
    package = context_search(graph, root.id, "goal", adapter=adapter)

    assert last.id not in {item.id for item in package.nodes}
    assert adapter.calls <= 8


def test_system_one_records_a_boundary_once_when_a_hop_returns():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    child = graph.add_node(node("child"))
    outside = graph.add_node(node("outside"))
    link(graph, root, child, "contains")
    link(graph, root, outside, "calls")

    class LoopAdapter:
        def choose(self, node_id, question, choices):
            probabilities = {choice.edge_id: 0.9 for choice in choices if choice.inside}
            return HopDecision(probabilities=probabilities, stop_score=0.1)

    package = context_search(graph, root.id, "goal", adapter=LoopAdapter())
    exits = [edge for edge in package.boundary_edges if edge.outside_id == outside.id]

    assert len(exits) == 1
    assert package.model_call_count == 2


def clock_at(*samples: float):
    pending = iter(samples)
    return lambda: next(pending)


def test_between_one_and_five_seconds_is_a_missed_target():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    package = context_search(graph, root.id, "goal", clock=clock_at(0.0, 1.5))
    assert package.latency_class == "missed_target"
    assert package.nodes[0].id == root.id


def test_over_five_seconds_fails_with_no_package():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    with pytest.raises(ContextSearchError):
        context_search(graph, root.id, "goal", clock=clock_at(0.0, 5.01))


@pytest.mark.parametrize(
    "bad_edge_types",
    [
        "calls",
        b"calls",
        "",
        42,
        [],
        set(),
        (),
        (kind for kind in ()),
        ["unknown"],
        ["calls", "unknown"],
        ["CALLS"],
    ],
)
def test_invalid_edge_types_fail_before_walking_or_calling_adapter(bad_edge_types):
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    child = graph.add_node(node("child"))
    link(graph, root, child, "contains")
    graph.put_payload(root.id, b"secret")
    adapter = FakeAdapter({})

    with pytest.raises(ContextSearchError):
        context_search(graph, root.id, "goal", adapter=adapter, edge_types=bad_edge_types)

    assert adapter.calls == []
    assert graph.get_payload(root.id) == b"secret"


def test_algorithmic_walk_filters_by_edge_types_and_stays_deterministic():
    graph = MemoryGraph()
    parent = graph.add_node(node("parent"))
    root = graph.add_node(node("root"))
    child = graph.add_node(node("child"))
    grandchild = graph.add_node(node("grandchild"))
    outside_call = graph.add_node(node("outside_call"))
    outside_import = graph.add_node(node("outside_import"))
    link(graph, parent, root, "contains")
    link(graph, root, child, "contains")
    link(graph, root, child, "calls")
    link(graph, root, child, "imports")
    link(graph, child, grandchild, "contains")
    link(graph, root, outside_call, "calls")
    link(graph, root, outside_import, "imports")

    calls_only = context_search(graph, root.id, "goal", edge_types=["calls"])

    assert [item.id for item in calls_only.nodes] == [root.id, child.id]
    assert [(edge.type, edge.source_id, edge.target_id, edge.destination_depth) for edge in calls_only.interior_edges] == [
        ("calls", root.id, child.id, 1)
    ]
    assert [(edge.type, edge.inside_id, edge.outside_id) for edge in calls_only.boundary_edges] == [
        ("calls", root.id, outside_call.id)
    ]
    assert calls_only.model_call_count == 0

    from_generator = context_search(
        graph,
        root.id,
        "goal",
        edge_types=(kind for kind in ("imports", "calls")),
    )
    from_list = context_search(graph, root.id, "goal", edge_types=["calls", "imports"])

    assert from_generator == from_list
    assert [(edge.type, edge.target_id) for edge in from_list.interior_edges] == [
        ("calls", child.id),
        ("imports", child.id),
    ]
    assert [(edge.type, edge.outside_id) for edge in from_list.boundary_edges] == [
        ("calls", outside_call.id),
        ("imports", outside_import.id),
    ]


def test_contains_cycle_fails_even_when_edge_types_omits_contains():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    child = graph.add_node(node("child"))
    link(graph, root, child, "contains")
    link(graph, child, root, "contains")
    link(graph, root, child, "calls")
    adapter = FakeAdapter({})

    with pytest.raises(ContextSearchError):
        context_search(graph, root.id, "goal", edge_types=["calls"])
    with pytest.raises(ContextSearchError):
        context_search(graph, root.id, "goal", adapter=adapter, edge_types=["calls"])
    assert adapter.calls == []


def test_system_one_filters_choices_interior_and_boundary_by_edge_types():
    graph = MemoryGraph()
    parent = graph.add_node(node("parent"))
    root = graph.add_node(node("root"))
    child = graph.add_node(node("child"))
    grandchild = graph.add_node(node("grandchild"))
    outside_call = graph.add_node(node("outside_call"))
    outside_import = graph.add_node(node("outside_import"))
    link(graph, parent, root, "contains")
    link(graph, root, child, "contains")
    link(graph, root, child, "calls")
    link(graph, root, child, "imports")
    link(graph, child, grandchild, "contains")
    link(graph, root, outside_call, "calls")
    link(graph, root, outside_import, "imports")

    class GreedyAdapter:
        def __init__(self):
            self.calls = []

        def choose(self, node_id, question, choices):
            self.calls.append((node_id, question, choices))
            return HopDecision(
                probabilities={choice.edge_id: 0.9 for choice in choices if choice.inside},
                stop_score=0.1,
            )

    adapter = GreedyAdapter()
    package = context_search(graph, root.id, "goal", adapter=adapter, edge_types=["calls"])

    assert [item.id for item in package.nodes] == [root.id, child.id]
    assert [(edge.type, edge.source_id, edge.target_id, edge.destination_depth) for edge in package.interior_edges] == [
        ("calls", root.id, child.id, 1)
    ]
    assert [(edge.type, edge.inside_id, edge.outside_id) for edge in package.boundary_edges] == [
        ("calls", root.id, outside_call.id)
    ]
    assert {(choice.edge_type, choice.other_id, choice.inside) for choice in adapter.calls[0][2]} == {
        ("calls", child.id, True),
        ("calls", outside_call.id, False),
    }
    assert [(choice.edge_type, choice.direction, choice.other_id) for choice in adapter.calls[1][2]] == [
        ("calls", "in", root.id),
    ]

    first = GreedyAdapter()
    second = GreedyAdapter()
    pkg_a = context_search(graph, root.id, "goal", adapter=first, edge_types={"imports", "calls"})
    pkg_b = context_search(graph, root.id, "goal", adapter=second, edge_types=["calls", "imports"])
    assert pkg_a == pkg_b
    assert first.calls == second.calls


def test_edge_types_none_defaults_to_all_locked_edge_types():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    for kind in ("contains", "imports", "calls", "references", "describes"):
        target = graph.add_node(node(kind))
        link(graph, root, target, "contains")
        if kind != "contains":
            link(graph, root, target, kind)

    omitted = context_search(graph, root.id, "goal")
    explicit_none = context_search(graph, root.id, "goal", edge_types=None)

    assert omitted == explicit_none
    assert {edge.type for edge in omitted.interior_edges} == {
        "contains",
        "imports",
        "calls",
        "references",
        "describes",
    }
