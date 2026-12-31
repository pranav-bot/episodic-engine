import warnings

import pytest

import episodic.search.context
from episodic.model import Edge, HotNode, MemoryGraph, Provenance, edge_id, node_id
from episodic.search.context import (
    COOPERATIVE_MAX_CHOICES,
    MAX_SYSTEM_ONE_CHOICES,
    ContextSearchError,
    HopDecision,
    QuestionInterpreter,
    context_search,
)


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
        context_search(graph, root.id, None)  # type: ignore[arg-type]
    with pytest.raises(ContextSearchError):
        context_search(graph, root.id, 123)  # type: ignore[arg-type]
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
    assert package.model_call_count == 1


def clock_at(*samples: float):
    pending = iter(samples)
    return lambda: next(pending)


def test_between_one_and_ten_seconds_is_a_missed_target():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        at_one_and_a_half = context_search(graph, root.id, "goal", clock=clock_at(0.0, 1.5))
        at_five = context_search(graph, root.id, "goal", clock=clock_at(0.0, 5.01))
    assert at_one_and_a_half.latency_class == "missed_target"
    assert at_five.latency_class == "missed_target"
    assert at_five.nodes[0].id == root.id


def test_over_ten_seconds_warns_and_returns_the_package():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    with pytest.warns(RuntimeWarning, match="search exceeded 10 seconds"):
        package = context_search(graph, root.id, "goal", clock=clock_at(0.0, 10.01))
    assert package.latency_class == "missed_target"
    assert package.nodes[0].id == root.id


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


def _edge_filter_graph() -> tuple[MemoryGraph, HotNode, HotNode, HotNode, HotNode]:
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
    return graph, root, child, outside_call, outside_import


def test_algorithmic_walk_filters_by_edge_types_and_stays_deterministic():
    graph, root, child, outside_call, outside_import = _edge_filter_graph()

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
    graph, root, child, outside_call, outside_import = _edge_filter_graph()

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
    }
    assert len(adapter.calls) == 1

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


class FakeInterpreter:
    def __init__(self, rewritten: object = "interpreted goal", *, error: Exception | None = None):
        self.rewritten = rewritten
        self.error = error
        self.calls: list[tuple[str, str]] = []

    def interpret(self, question: str, root_id: str) -> str:
        self.calls.append((question, root_id))
        if self.error is not None:
            raise self.error
        return self.rewritten  # type: ignore[return-value]


def test_interpreter_runs_once_passes_question_to_hops_and_preserves_original():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    child = graph.add_node(node("child"))
    grandchild = graph.add_node(node("grandchild"))
    link(graph, root, child, "contains")
    link(graph, child, grandchild, "contains")
    e1 = edge_id(root.id, child.id, "contains")
    e2 = edge_id(child.id, grandchild.id, "contains")
    adapter = FakeAdapter(
        {
            root.id: HopDecision(probabilities={e1: 0.9}, stop_score=0.1),
            child.id: HopDecision(probabilities={e2: 0.9}, stop_score=0.1),
        }
    )
    interpreter: QuestionInterpreter = FakeInterpreter("locate token validator")

    package = context_search(
        graph,
        root.id,
        "where do we validate tokens?",
        adapter=adapter,
        interpreter=interpreter,
    )

    assert interpreter.calls == [("where do we validate tokens?", root.id)]
    assert len(adapter.calls) == 2
    assert [call[1] for call in adapter.calls] == ["locate token validator"] * 2
    assert package.question == "where do we validate tokens?"
    assert package.model_call_count == 3
    assert [item.id for item in package.nodes] == [root.id, child.id, grandchild.id]


def test_interpreter_counts_one_call_on_algorithmic_walk_and_skips_adapter():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    child = graph.add_node(node("child"))
    link(graph, root, child, "contains")

    implicit_interp = FakeInterpreter("find child")
    implicit_pkg = context_search(graph, root.id, "original question", interpreter=implicit_interp)
    assert implicit_interp.calls == [("original question", root.id)]
    assert implicit_pkg.strategy == "algorithmic_walk"
    assert implicit_pkg.question == "original question"
    assert implicit_pkg.model_call_count == 1
    assert [item.id for item in implicit_pkg.nodes] == [root.id, child.id]

    explicit_interp = FakeInterpreter("find child")
    adapter = FakeAdapter({})
    explicit_pkg = context_search(
        graph,
        root.id,
        "original question",
        strategy="algorithmic_walk",
        adapter=adapter,
        interpreter=explicit_interp,
    )
    assert explicit_interp.calls == [("original question", root.id)]
    assert adapter.calls == []
    assert explicit_pkg.strategy == "algorithmic_walk"
    assert explicit_pkg.question == "original question"
    assert explicit_pkg.model_call_count == 1


@pytest.mark.parametrize("bad_output", ["", "   ", "\n\t", None, 42, b"rewritten", ["rewritten"]])
def test_interpreter_blank_or_non_string_output_fails_with_no_fallback(bad_output):
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    child = graph.add_node(node("child"))
    link(graph, root, child, "contains")
    adapter = FakeAdapter({})
    interpreter = FakeInterpreter(bad_output)

    with pytest.raises(ContextSearchError):
        context_search(graph, root.id, "goal", adapter=adapter, interpreter=interpreter)

    assert len(interpreter.calls) == 1
    assert adapter.calls == []


def test_interpreter_exceptions_are_wrapped_or_preserved_without_fallback():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    adapter = FakeAdapter({})

    boom = RuntimeError("interpreter down")
    with pytest.raises(ContextSearchError) as wrapped_exc:
        context_search(graph, root.id, "goal", adapter=adapter, interpreter=FakeInterpreter(error=boom))
    assert wrapped_exc.value.__cause__ is boom
    assert adapter.calls == []

    with pytest.raises(ContextSearchError, match="custom interpreter error"):
        context_search(
            graph,
            root.id,
            "goal",
            adapter=adapter,
            interpreter=FakeInterpreter(error=ContextSearchError("custom interpreter error")),
        )
    assert adapter.calls == []


def test_pre_walk_validations_run_before_interpreter_and_root_check_runs_after():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    interpreter = FakeInterpreter("rewritten")
    adapter = FakeAdapter({})

    bad_calls = [
        lambda: context_search(None, root.id, "goal", interpreter=interpreter),
        lambda: context_search(graph, root.id, "  ", interpreter=interpreter),
        lambda: context_search(graph, root.id, None, interpreter=interpreter),  # type: ignore[arg-type]
        lambda: context_search(graph, root.id, "goal", strategy="page_rank", interpreter=interpreter),
        lambda: context_search(
            graph, root.id, "goal", strategy="system_one_hop_choice", interpreter=interpreter
        ),
        lambda: context_search(graph, root.id, "goal", edge_types=[], interpreter=interpreter),
        lambda: context_search(graph, root.id, "goal", edge_types=["bogus"], interpreter=interpreter),
    ]
    for bad_call in bad_calls:
        with pytest.raises(ContextSearchError):
            bad_call()
    assert interpreter.calls == []

    with pytest.raises(ContextSearchError):
        context_search(graph, "missing", "goal", adapter=adapter, interpreter=interpreter)
    assert interpreter.calls == [("goal", "missing")]
    assert adapter.calls == []


def test_interpreter_latency_counts_inside_search_clock():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    events: list[str] = []

    class TimedInterpreter:
        def interpret(self, question: str, root_id: str) -> str:
            events.append("interpret")
            return "rewritten"

    samples = iter([0.0, 1.5])

    def recording_clock() -> float:
        events.append("clock")
        return next(samples)

    package = context_search(
        graph,
        root.id,
        "goal",
        interpreter=TimedInterpreter(),
        clock=recording_clock,
    )
    assert events == ["clock", "interpret", "clock"]
    assert package.latency_class == "missed_target"

    with pytest.warns(RuntimeWarning, match="search exceeded 10 seconds"):
        package = context_search(
            graph,
            root.id,
            "goal",
            interpreter=FakeInterpreter("rewritten"),
            clock=clock_at(0.0, 10.01),
        )
    assert package.latency_class == "missed_target"


def document(name: str, path: str, locator: str | None = None) -> HotNode:
    return HotNode(node_id("document", path, name), "document", name, Provenance(path, locator))


def chunk(name: str, path: str, locator: str | None = None) -> HotNode:
    return HotNode(node_id("chunk", path, name), "chunk", name, Provenance(path, locator))


def test_question_with_no_matching_terms_returns_an_empty_ranked_list():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    guide = graph.add_node(document("guide", "docs/guide.md"))
    link(graph, root, guide, "contains")

    package = context_search(graph, root.id, "unrelated vocabulary")

    assert [item.id for item in package.nodes] == [root.id, guide.id]
    assert package.ranked_documents == ()


def test_ranked_documents_list_every_matching_document_best_first():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    runbook = graph.add_node(document("runbook", "docs/runbook.md"))
    config = graph.add_node(chunk("where is the config stored", "docs/runbook.md"))
    incident = graph.add_node(chunk("section 39 mentioned", "docs/runbook.md"))
    design = graph.add_node(document("design notes", "docs/design.md"))
    heading = graph.add_node(chunk("section 39", "docs/design.md"))
    glossary = graph.add_node(document("glossary", "docs/glossary.md"))
    terms = graph.add_node(chunk("terms and definitions", "docs/glossary.md"))
    link(graph, root, runbook, "contains")
    link(graph, root, design, "contains")
    link(graph, root, glossary, "contains")
    link(graph, runbook, config, "contains")
    link(graph, runbook, incident, "contains")
    link(graph, design, heading, "contains")
    link(graph, glossary, terms, "contains")

    package = context_search(graph, root.id, "where is section 39 mentioned")

    assert [hit.id for hit in package.ranked_documents] == [runbook.id, design.id]
    first, second = package.ranked_documents
    assert first.id == runbook.id
    assert first.type == "document"
    assert first.label == "runbook"
    assert first.provenance == runbook.provenance_ref
    assert first.score == 5
    assert first.rank == 1
    assert second.id == design.id
    assert second.type == "document"
    assert second.label == "design notes"
    assert second.provenance == design.provenance_ref
    assert second.score == 2
    assert second.rank == 2
    assert glossary.id not in {hit.id for hit in package.ranked_documents}
    assert {item.id for item in package.nodes} == {
        root.id,
        runbook.id,
        design.id,
        glossary.id,
        config.id,
        incident.id,
        heading.id,
        terms.id,
    }
    repeat = context_search(graph, root.id, "where is section 39 mentioned")
    assert repeat.ranked_documents == package.ranked_documents


def test_the_root_counts_when_itself_a_document():
    graph = MemoryGraph()
    root = graph.add_node(document("section 39 overview", "docs/overview.md"))

    package = context_search(graph, root.id, "section 39")

    assert [(hit.id, hit.score, hit.rank) for hit in package.ranked_documents] == [(root.id, 2, 1)]


def test_locators_count_toward_the_score():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    index = graph.add_node(document("index", "docs/index.md", "section 39"))
    intro = graph.add_node(chunk("intro", "docs/index.md", "mentioned"))
    link(graph, root, index, "contains")
    link(graph, index, intro, "contains")

    package = context_search(graph, root.id, "section 39 mentioned")

    assert [(hit.id, hit.score, hit.rank) for hit in package.ranked_documents] == [(index.id, 3, 1)]


def test_a_describes_linked_chunk_gives_no_credit_to_the_document():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    guide = graph.add_node(document("guide", "docs/guide.md"))
    heading = graph.add_node(chunk("section 39", "docs/guide.md"))
    link(graph, root, guide, "contains")
    link(graph, guide, heading, "describes")

    package = context_search(graph, root.id, "where is section 39 mentioned")

    assert [item.id for item in package.nodes] == [root.id, guide.id]
    assert [(edge.type, edge.inside_id, edge.outside_id) for edge in package.boundary_edges] == [
        ("describes", guide.id, heading.id)
    ]
    assert package.ranked_documents == ()


def test_a_references_edge_to_another_documents_chunk_gives_no_credit():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    alpha = graph.add_node(document("alpha", "docs/alpha.md"))
    design = graph.add_node(document("design", "docs/design.md"))
    heading = graph.add_node(chunk("section 39", "docs/design.md"))
    link(graph, root, alpha, "contains")
    link(graph, root, design, "contains")
    link(graph, design, heading, "contains")
    link(graph, alpha, heading, "references")

    package = context_search(graph, root.id, "where is section 39 mentioned")

    assert [(hit.id, hit.score) for hit in package.ranked_documents] == [(design.id, 2)]


def test_matching_folds_case_in_the_question_and_the_labels():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    design = graph.add_node(document("Design Notes", "docs/design.md"))
    heading = graph.add_node(chunk("Section 39", "docs/design.md"))
    link(graph, root, design, "contains")
    link(graph, design, heading, "contains")

    lower = context_search(graph, root.id, "section 39")
    upper = context_search(graph, root.id, "SECTION 39")

    assert [hit.id for hit in lower.ranked_documents] == [design.id]
    assert lower.ranked_documents[0].score == 2
    assert lower.ranked_documents[0].label == "Design Notes"
    assert upper.ranked_documents == lower.ranked_documents


def test_question_punctuation_does_not_change_the_ranked_documents():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    design = graph.add_node(document("design notes", "docs/design.md"))
    heading = graph.add_node(chunk("section 39", "docs/design.md"))
    link(graph, root, design, "contains")
    link(graph, design, heading, "contains")

    plain = context_search(graph, root.id, "where is section 39")
    punctuated = context_search(graph, root.id, "Where is section 39?")

    assert punctuated.question == "Where is section 39?"
    assert [(hit.id, hit.score, hit.rank) for hit in plain.ranked_documents] == [(design.id, 2, 1)]
    assert punctuated.ranked_documents == plain.ranked_documents


def test_a_term_only_matches_on_word_boundaries():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    near = graph.add_node(document("section 39", "docs/near.md"))
    far = graph.add_node(document("section 1399", "docs/far.md"))
    link(graph, root, near, "contains")
    link(graph, root, far, "contains")

    package = context_search(graph, root.id, "where is section 39 mentioned")

    assert [(hit.id, hit.score, hit.rank) for hit in package.ranked_documents] == [
        (near.id, 2, 1),
        (far.id, 1, 2),
    ]


def test_terms_shorter_than_two_characters_are_ignored():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    guide = graph.add_node(document("a i section 39", "docs/guide.md"))
    link(graph, root, guide, "contains")

    package = context_search(graph, root.id, "a i section 39")

    assert [(hit.id, hit.score) for hit in package.ranked_documents] == [(guide.id, 2)]
    assert context_search(graph, root.id, "a i").ranked_documents == ()


def test_ranked_documents_break_ties_by_id_and_cap_at_twenty():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    guides = [graph.add_node(document(f"guide {index}", f"docs/guide{index}.md")) for index in range(22)]
    for guide in guides:
        link(graph, root, guide, "contains")

    package = context_search(graph, root.id, "guide")

    assert len(package.ranked_documents) == 20
    assert [hit.id for hit in package.ranked_documents] == sorted(guide.id for guide in guides)[:20]
    assert [hit.score for hit in package.ranked_documents] == [1] * 20
    assert [hit.rank for hit in package.ranked_documents] == list(range(1, 21))


class NoPayloadReads:
    """Any read of graph.payloads during a search fails the test."""

    def __getattr__(self, name: str) -> object:
        raise AssertionError(f"graph.payloads.{name} was read during the search")

    def __getitem__(self, key: str) -> bytes:
        raise AssertionError("graph.payloads was read during the search")


def test_ranking_reads_no_payloads_and_returns_the_full_package(monkeypatch):
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    runbook = graph.add_node(document("runbook", "docs/runbook.md"))
    incident = graph.add_node(chunk("section 39 mentioned", "docs/runbook.md"))
    design = graph.add_node(document("design", "docs/design.md"))
    heading = graph.add_node(chunk("section 39", "docs/design.md"))
    glossary = graph.add_node(document("glossary", "docs/glossary.md"))
    definitions = graph.add_node(chunk("terms and definitions", "docs/glossary.md"))
    link(graph, root, runbook, "contains")
    link(graph, root, design, "contains")
    link(graph, root, glossary, "contains")
    link(graph, runbook, incident, "contains")
    link(graph, design, heading, "contains")
    link(graph, glossary, definitions, "contains")
    graph.put_payload(runbook.id, b"BODY-39-HIDDEN")
    graph.put_payload(incident.id, b"BODY-39-HIDDEN")

    def refuse(self, node_id):
        raise AssertionError("a payload was read during the search")

    monkeypatch.setattr(MemoryGraph, "get_payload", refuse)
    kept_payloads = graph.payloads
    graph.payloads = NoPayloadReads()

    package = context_search(graph, root.id, "where is section 39 mentioned")

    graph.payloads = kept_payloads
    monkeypatch.undo()

    assert package.strategy == "algorithmic_walk"
    assert package.nodes[0].id == root.id
    assert {item.id for item in package.nodes} == {
        root.id,
        runbook.id,
        design.id,
        glossary.id,
        incident.id,
        heading.id,
        definitions.id,
    }
    assert {(edge.type, edge.source_id, edge.target_id) for edge in package.interior_edges} == {
        ("contains", root.id, runbook.id),
        ("contains", root.id, design.id),
        ("contains", root.id, glossary.id),
        ("contains", runbook.id, incident.id),
        ("contains", design.id, heading.id),
        ("contains", glossary.id, definitions.id),
    }
    assert package.boundary_edges == ()
    assert [(hit.id, hit.score, hit.rank) for hit in package.ranked_documents] == [
        (runbook.id, 3, 1),
        (design.id, 2, 2),
    ]
    assert package.ranked_documents[0].provenance == runbook.provenance_ref
    assert "BODY-39-HIDDEN" not in repr(package)
    assert graph.get_payload(runbook.id) == b"BODY-39-HIDDEN"
    assert graph.get_payload(incident.id) == b"BODY-39-HIDDEN"


def test_stop_score_wins_walks_one_node_but_ranks_other_subtree_documents():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    runbook = graph.add_node(document("runbook", "docs/runbook.md"))
    incident = graph.add_node(chunk("section 39 mentioned", "docs/runbook.md"))
    design = graph.add_node(document("design", "docs/design.md"))
    heading = graph.add_node(chunk("section 39", "docs/design.md"))
    link(graph, root, runbook, "contains")
    link(graph, runbook, incident, "contains")
    link(graph, root, design, "contains")
    link(graph, design, heading, "contains")
    adapter = FakeAdapter({})

    package = context_search(graph, root.id, "where is section 39 mentioned", adapter=adapter)

    assert package.strategy == "system_one_hop_choice"
    assert [item.id for item in package.nodes] == [root.id]
    assert package.interior_edges == ()
    assert package.boundary_edges == ()
    assert len(adapter.calls) == 1
    assert package.model_call_count == 1
    assert [(hit.id, hit.score, hit.rank) for hit in package.ranked_documents] == [
        (runbook.id, 3, 1),
        (design.id, 2, 2),
    ]


def test_ranking_scores_the_original_question_not_the_interpreted_one():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    runbook = graph.add_node(document("runbook", "docs/runbook.md"))
    incident = graph.add_node(chunk("section 39 mentioned", "docs/runbook.md"))
    link(graph, root, runbook, "contains")
    link(graph, runbook, incident, "contains")
    interpreter = FakeInterpreter("completely unrelated wording")

    package = context_search(graph, root.id, "where is section 39 mentioned", interpreter=interpreter)

    assert interpreter.calls == [("where is section 39 mentioned", root.id)]
    assert package.question == "where is section 39 mentioned"
    assert [(hit.id, hit.score, hit.rank) for hit in package.ranked_documents] == [(runbook.id, 3, 1)]
    assert package.model_call_count == 1


def test_edge_types_filter_the_walk_but_not_the_ranked_subtree():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    caller = graph.add_node(node("caller"))
    runbook = graph.add_node(document("runbook", "docs/runbook.md"))
    incident = graph.add_node(chunk("section 39 mentioned", "docs/runbook.md"))
    link(graph, root, caller, "calls")
    link(graph, root, runbook, "contains")
    link(graph, runbook, incident, "contains")

    package = context_search(graph, root.id, "where is section 39 mentioned", edge_types=["calls"])

    assert [item.id for item in package.nodes] == [root.id]
    assert package.interior_edges == ()
    assert [(edge.type, edge.inside_id, edge.outside_id) for edge in package.boundary_edges] == [
        ("calls", root.id, caller.id)
    ]
    assert [(hit.id, hit.score, hit.rank) for hit in package.ranked_documents] == [(runbook.id, 3, 1)]


def test_ranking_time_counts_inside_the_latency_clock(monkeypatch):
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    guide = graph.add_node(document("guide", "docs/guide.md"))
    link(graph, root, guide, "contains")
    real_rank_documents = episodic.search.context._rank_documents
    fake_clock = {"elapsed": 0.0}

    def slow_rank_documents(graph_argument, members, question, terms=None):
        ranked = real_rank_documents(graph_argument, members, question, terms)
        fake_clock["elapsed"] += 11.0
        return ranked

    monkeypatch.setattr(episodic.search.context, "_rank_documents", slow_rank_documents)

    with pytest.warns(RuntimeWarning, match="search exceeded 10 seconds"):
        package = context_search(graph, root.id, "guide", clock=lambda: fake_clock["elapsed"])

    assert package.latency_class == "missed_target"
    assert [hit.id for hit in package.ranked_documents] == [guide.id]


def test_missing_root_fails_before_ranking_runs(monkeypatch):
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    runbook = graph.add_node(document("runbook", "docs/runbook.md"))
    incident = graph.add_node(chunk("section 39 mentioned", "docs/runbook.md"))
    link(graph, root, runbook, "contains")
    link(graph, runbook, incident, "contains")
    graph.put_payload(runbook.id, b"BODY-39-HIDDEN")

    def refuse(self, node_id):
        raise AssertionError("a payload was read during the search")

    monkeypatch.setattr(MemoryGraph, "get_payload", refuse)

    with pytest.raises(ContextSearchError, match="subtree root is unknown"):
        context_search(graph, "missing-root", "where is section 39 mentioned")

    monkeypatch.undo()
    assert graph.get_payload(runbook.id) == b"BODY-39-HIDDEN"


def test_cooperative_walk_without_an_adapter_fails():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))

    with pytest.raises(ContextSearchError, match="cooperative walk needs a model"):
        context_search(graph, root.id, "goal", strategy="cooperative_walk")


def test_cooperative_walk_skips_the_model_on_an_unambiguous_chain():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    child = graph.add_node(node("child"))
    grandchild = graph.add_node(node("grandchild"))
    link(graph, root, child, "contains")
    link(graph, child, grandchild, "contains")

    class FailIfCalled:
        def choose(self, node_id, question, choices):
            raise AssertionError("adapter should not be called on an unambiguous chain")

    package = context_search(
        graph,
        root.id,
        "goal",
        strategy="cooperative_walk",
        adapter=FailIfCalled(),
    )

    assert package.strategy == "cooperative_walk"
    assert {item.id for item in package.nodes} == {root.id, child.id, grandchild.id}
    assert package.model_call_count == 0


def _capped_branch_graph():
    graph = MemoryGraph()
    root = graph.add_node(HotNode("root", "directory", "root", Provenance("root", None)))
    slow_branch = graph.add_node(
        HotNode("a-branch", "directory", "A branch", Provenance("a", None))
    )
    guided_branch = graph.add_node(
        HotNode("z-branch", "directory", "Z branch", Provenance("z", None))
    )
    target = graph.add_node(HotNode("target", "document", "Target", Provenance("target", None)))
    link(graph, root, slow_branch, "contains")
    link(graph, root, guided_branch, "contains")
    link(graph, guided_branch, target, "contains")
    for index in range(1997):
        child = graph.add_node(
            HotNode(f"a-child-{index:04d}", "file", f"child {index}", Provenance("a", None))
        )
        link(graph, slow_branch, child, "contains")
    return graph, root, target


def test_cooperative_walk_skips_the_model_when_the_algorithmic_walk_fits():
    graph = MemoryGraph()
    root = graph.add_node(HotNode("root", "directory", "root", Provenance("root", None)))
    first = graph.add_node(HotNode("doc-a", "document", "A", Provenance("a.md", None)))
    second = graph.add_node(HotNode("doc-b", "document", "B", Provenance("b.md", None)))
    link(graph, root, first, "contains")
    link(graph, root, second, "contains")

    class FailIfCalled:
        def choose(self, node_id, question, choices):
            raise AssertionError("adapter should not be called when the walk fits")

    package = context_search(
        graph,
        root.id,
        "goal",
        strategy="cooperative_walk",
        adapter=FailIfCalled(),
    )

    assert package.strategy == "cooperative_walk"
    assert {item.id for item in package.nodes} == {root.id, first.id, second.id}
    assert package.model_call_count == 0


def test_cooperative_walk_prioritizes_the_system_one_branch_under_the_node_cap():
    graph, root, target = _capped_branch_graph()
    baseline = context_search(graph, root.id, "find target")

    class PreferGuidedBranch:
        def __init__(self):
            self.calls = 0

        def choose(self, node_id, question, choices):
            self.calls += 1
            return HopDecision(
                probabilities={
                    choice.edge_id: 0.9
                    for choice in choices
                    if choice.other_id == "z-branch"
                },
                stop_score=0.1,
            )

    adapter = PreferGuidedBranch()
    guided = context_search(
        graph,
        root.id,
        "find target",
        strategy="cooperative_walk",
        adapter=adapter,
    )

    assert target.id not in {item.id for item in baseline.nodes}
    assert target.id in {item.id for item in guided.nodes}
    assert adapter.calls == 1
    assert guided.model_call_count == 1
    assert guided.strategy == "cooperative_walk"


def test_cooperative_walk_stop_keeps_the_algorithmic_package_and_stops_spending():
    graph, root, _target = _capped_branch_graph()
    baseline = context_search(graph, root.id, "goal")

    class AlwaysStop:
        def __init__(self):
            self.calls = 0

        def choose(self, node_id, question, choices):
            self.calls += 1
            return HopDecision(probabilities={}, stop_score=1.0)

    adapter = AlwaysStop()
    package = context_search(
        graph,
        root.id,
        "goal",
        strategy="cooperative_walk",
        adapter=adapter,
    )

    assert adapter.calls == 1
    assert package.model_call_count == 1
    assert package.nodes == baseline.nodes
    assert package.interior_edges == baseline.interior_edges
    assert package.boundary_edges == baseline.boundary_edges


def test_cooperative_walk_adapter_failure_falls_back_to_algorithmic_package():
    graph, root, _target = _capped_branch_graph()
    baseline = context_search(graph, root.id, "goal")

    class Broken:
        def choose(self, node_id, question, choices):
            raise RuntimeError("adapter down")

    with pytest.warns(RuntimeWarning, match="cooperative walk guidance skipped"):
        package = context_search(
            graph,
            root.id,
            "goal",
            strategy="cooperative_walk",
            adapter=Broken(),
        )

    assert package.strategy == "cooperative_walk"
    assert package.model_call_count == 0
    assert package.nodes == baseline.nodes
    assert package.interior_edges == baseline.interior_edges
    assert package.boundary_edges == baseline.boundary_edges


def test_cooperative_walk_does_not_spend_calls_for_a_depth_cap_only(monkeypatch):
    graph = MemoryGraph()
    root = graph.add_node(HotNode("root", "directory", "root", Provenance("root", None)))
    leaf = graph.add_node(HotNode("z-leaf", "document", "Leaf", Provenance("z.md", None)))
    link(graph, root, leaf, "contains")
    current = root
    ids = []
    for index in range(6):
        child = graph.add_node(
            HotNode(f"a-{index}", "document", f"Doc {index}", Provenance("a.md", None))
        )
        link(graph, current, child, "contains")
        current = child
        ids.append(child.id)

    class FailIfCalled:
        def choose(self, node_id, question, choices):
            raise AssertionError("depth-cap truncation cannot be improved by branch priority")

    package = context_search(
        graph,
        root.id,
        "goal",
        strategy="cooperative_walk",
        adapter=FailIfCalled(),
    )

    assert package.strategy == "cooperative_walk"
    assert package.model_call_count == 0
    assert ids[-1] not in {item.id for item in package.nodes}
    assert leaf.id in {item.id for item in package.nodes}


def test_cooperative_walk_stops_after_the_call_budget(monkeypatch):
    monkeypatch.setattr("episodic.search.context.NODE_CAP", 10)
    graph = MemoryGraph()
    root = graph.add_node(HotNode("root", "directory", "root", Provenance("root", None)))
    for branch in range(4):
        child = graph.add_node(
            HotNode(f"branch-{branch}", "directory", f"Branch {branch}", Provenance("b", None))
        )
        link(graph, root, child, "contains")
        for index in range(4):
            grandchild = graph.add_node(
                HotNode(
                    f"branch-{branch}-child-{index}",
                    "file",
                    f"File {index}",
                    Provenance("b", None),
                )
            )
            link(graph, child, grandchild, "contains")

    class FollowAll:
        def __init__(self):
            self.calls = 0

        def choose(self, node_id, question, choices):
            self.calls += 1
            return HopDecision(
                probabilities={choice.edge_id: 0.9 for choice in choices if choice.inside},
                stop_score=0.1,
            )

    adapter = FollowAll()
    package = context_search(
        graph,
        root.id,
        "goal",
        strategy="cooperative_walk",
        adapter=adapter,
    )

    assert adapter.calls == 3
    assert package.model_call_count == 3
    assert package.strategy == "cooperative_walk"


def test_system_one_caps_choices_and_keeps_question_matching_target():
    graph = MemoryGraph()
    root = graph.add_node(HotNode("root", "directory", "root", Provenance("root", None)))
    target = graph.add_node(
        HotNode("z-target", "document", "Target handbook", Provenance("docs/target.md", None))
    )
    link(graph, root, target, "contains")
    for index in range(120):
        child = graph.add_node(
            HotNode(
                f"a-{index:04d}",
                "document",
                f"Noise {index}",
                Provenance(f"docs/noise-{index}.md", None),
            )
        )
        link(graph, root, child, "contains")

    class Recorder:
        def __init__(self):
            self.calls = []

        def choose(self, node_id, question, choices):
            self.calls.append((node_id, choices))
            return HopDecision(
                probabilities={choice.edge_id: 0.9 for choice in choices},
                stop_score=0.1,
            )

    adapter = Recorder()
    package = context_search(graph, root.id, "find target handbook", adapter=adapter)

    assert package.strategy == "system_one_hop_choice"
    assert len(adapter.calls) == 1
    offered = adapter.calls[0][1]
    assert len(offered) == MAX_SYSTEM_ONE_CHOICES
    assert all(choice.inside for choice in offered)
    assert offered[0].other_id == target.id


def test_cooperative_walk_skips_model_guidance_for_large_choice_lists(monkeypatch):
    monkeypatch.setattr("episodic.search.context.NODE_CAP", 5)
    graph = MemoryGraph()
    root = graph.add_node(HotNode("root", "directory", "root", Provenance("root", None)))
    for index in range(COOPERATIVE_MAX_CHOICES + 4):
        child = graph.add_node(
            HotNode(f"child-{index:02d}", "document", f"Child {index}", Provenance("c.md", None))
        )
        link(graph, root, child, "contains")

    class FailIfCalled:
        def choose(self, node_id, question, choices):
            raise AssertionError("oversized cooperative guidance should be skipped")

    baseline = context_search(graph, root.id, "goal")
    package = context_search(
        graph,
        root.id,
        "goal",
        strategy="cooperative_walk",
        adapter=FailIfCalled(),
    )

    assert package.strategy == "cooperative_walk"
    assert package.model_call_count == 0
    assert package.nodes == baseline.nodes


@pytest.mark.parametrize(
    ("abstained", "route"),
    [(True, None), (False, "review")],
)
def test_cooperative_walk_ignores_abstained_or_review_guidance(
    monkeypatch, abstained, route
):
    monkeypatch.setattr("episodic.search.context.NODE_CAP", 10)
    graph = MemoryGraph()
    root = graph.add_node(HotNode("root", "directory", "root", Provenance("root", None)))
    for branch in range(2):
        child = graph.add_node(
            HotNode(f"branch-{branch}", "directory", f"Branch {branch}", Provenance("b", None))
        )
        link(graph, root, child, "contains")
        for index in range(4):
            grandchild = graph.add_node(
                HotNode(
                    f"branch-{branch}-child-{index}",
                    "file",
                    f"File {index}",
                    Provenance("b", None),
                )
            )
            link(graph, child, grandchild, "contains")

    class Abstaining:
        def __init__(self):
            self.calls = 0

        def choose(self, node_id, question, choices):
            self.calls += 1
            return HopDecision(
                probabilities={choice.edge_id: 0.9 for choice in choices},
                stop_score=0.1,
                abstained=abstained,
                route=route,
            )

    adapter = Abstaining()
    baseline = context_search(graph, root.id, "goal")
    package = context_search(
        graph,
        root.id,
        "goal",
        strategy="cooperative_walk",
        adapter=adapter,
    )

    assert adapter.calls == 1
    assert package.strategy == "cooperative_walk"
    assert package.model_call_count == 1
    assert package.nodes == baseline.nodes


def test_system_one_excludes_visited_nodes_on_later_hops_and_keeps_boundaries():
    graph = MemoryGraph()
    root = graph.add_node(HotNode("root", "directory", "root", Provenance("root", None)))
    child = graph.add_node(HotNode("child", "document", "Child", Provenance("child.md", None)))
    grandchild = graph.add_node(
        HotNode("grandchild", "chunk", "Grandchild", Provenance("child.md", "Grandchild"))
    )
    outside = graph.add_node(HotNode("outside", "file", "Outside", Provenance("outside.py", None)))
    link(graph, root, child, "contains")
    link(graph, child, grandchild, "contains")
    link(graph, root, outside, "calls")

    class Recorder:
        def __init__(self):
            self.calls = []

        def choose(self, node_id, question, choices):
            self.calls.append((node_id, choices))
            return HopDecision(
                probabilities={choice.edge_id: 0.9 for choice in choices},
                stop_score=0.1,
            )

    adapter = Recorder()
    package = context_search(graph, root.id, "goal", adapter=adapter)

    assert len(adapter.calls) == 2
    assert [(c.edge_type, c.other_id, c.inside) for c in adapter.calls[0][1]] == [
        ("contains", child.id, True)
    ]
    assert [(c.edge_type, c.other_id, c.inside) for c in adapter.calls[1][1]] == [
        ("contains", grandchild.id, True)
    ]
    assert all(c.other_id != root.id for c in adapter.calls[1][1])
    assert [(e.type, e.outside_id) for e in package.boundary_edges] == [("calls", outside.id)]


def test_cooperative_walk_failure_after_one_call_keeps_the_call_count(monkeypatch):
    monkeypatch.setattr("episodic.search.context.NODE_CAP", 10)
    graph = MemoryGraph()
    root = graph.add_node(HotNode("root", "directory", "root", Provenance("root", None)))
    for branch in range(2):
        child = graph.add_node(
            HotNode(f"branch-{branch}", "directory", f"Branch {branch}", Provenance("b", None))
        )
        link(graph, root, child, "contains")
        for index in range(4):
            grandchild = graph.add_node(
                HotNode(
                    f"branch-{branch}-child-{index}",
                    "file",
                    f"File {index}",
                    Provenance("b", None),
                )
            )
            link(graph, child, grandchild, "contains")

    class FailOnSecondCall:
        def __init__(self):
            self.calls = 0

        def choose(self, node_id, question, choices):
            self.calls += 1
            if self.calls == 1:
                return HopDecision(
                    probabilities={choice.edge_id: 0.9 for choice in choices},
                    stop_score=0.1,
                )
            raise RuntimeError("adapter down")

    adapter = FailOnSecondCall()
    with pytest.warns(RuntimeWarning, match="cooperative walk guidance skipped"):
        package = context_search(
            graph,
            root.id,
            "goal",
            strategy="cooperative_walk",
            adapter=adapter,
        )

    assert adapter.calls == 2
    assert package.strategy == "cooperative_walk"
    assert package.model_call_count == 1


def test_question_patterns_are_prepared_once_and_reused_for_hops_and_ranking(monkeypatch):
    graph = MemoryGraph()
    root = graph.add_node(HotNode("root", "directory", "root", Provenance("root", None)))
    alpha = graph.add_node(
        HotNode("doc-alpha", "document", "Alpha handbook section 39", Provenance("alpha.md", None))
    )
    alpha_chunk = graph.add_node(
        HotNode("chunk-alpha", "chunk", "section 39 details", Provenance("alpha.md", "39"))
    )
    beta = graph.add_node(
        HotNode("doc-beta", "document", "Beta handbook", Provenance("beta.md", None))
    )
    link(graph, root, alpha, "contains")
    link(graph, alpha, alpha_chunk, "contains")
    link(graph, root, beta, "contains")

    real_prepare = episodic.search.context.prepare_question_terms
    prepared_questions = []

    def spy(question):
        prepared_questions.append(question)
        return real_prepare(question)

    monkeypatch.setattr(episodic.search.context, "prepare_question_terms", spy)

    class FollowAll:
        def __init__(self):
            self.calls = []

        def choose(self, node_id, question, choices):
            self.calls.append((node_id, choices))
            return HopDecision(
                probabilities={choice.edge_id: 0.9 for choice in choices if choice.inside},
                stop_score=0.1,
            )

    adapter = FollowAll()
    package = context_search(graph, root.id, "where is section 39 handbook", adapter=adapter)

    assert prepared_questions == ["where is section 39 handbook"]
    assert len(adapter.calls) >= 2
    assert [(hit.id, hit.score, hit.rank) for hit in package.ranked_documents] == [
        (alpha.id, 3, 1),
        (beta.id, 1, 2),
    ]


def test_interpreter_prepares_original_ranking_terms_and_interpreted_search_terms(monkeypatch):
    graph = MemoryGraph()
    root = graph.add_node(HotNode("root", "directory", "root", Provenance("root", None)))
    guide = graph.add_node(
        HotNode("guide", "document", "guide handbook", Provenance("guide.md", None))
    )
    link(graph, root, guide, "contains")

    real_prepare = episodic.search.context.prepare_question_terms
    prepared_questions = []

    def spy(question):
        prepared_questions.append(question)
        return real_prepare(question)

    monkeypatch.setattr(episodic.search.context, "prepare_question_terms", spy)

    package = context_search(
        graph,
        root.id,
        "original guide question",
        interpreter=FakeInterpreter("rewritten handbook question"),
    )

    assert prepared_questions == ["original guide question", "rewritten handbook question"]
    assert [(hit.id, hit.score) for hit in package.ranked_documents] == [(guide.id, 1)]


def test_wide_fanout_walk_keeps_all_children_sorted_once():
    graph = MemoryGraph()
    root = graph.add_node(HotNode("root", "directory", "root", Provenance("root", None)))
    children = [
        graph.add_node(
            HotNode(f"child-{index:03d}", "document", f"Child {index}", Provenance("c.md", None))
        )
        for index in reversed(range(150))
    ]
    for child in children:
        link(graph, root, child, "contains")

    package = context_search(graph, root.id, "goal")

    assert [node.id for node in package.nodes] == [root.id, *sorted(child.id for child in children)]
    assert max(edge.destination_depth for edge in package.interior_edges) == 1
    assert len(package.interior_edges) == len(children)

