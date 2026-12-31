import json
import warnings
from pathlib import Path

import pytest

from episodic.model.adjacency import MemoryGraph
from episodic.search.benchmark import (
    profile_context_search_benchmark,
    run_context_search_benchmark,
)
from episodic.search.benchmark_graph import ensure_benchmark_graph
from episodic.search.context import ContextSearchError, HopDecision


class _Down:
    def choose(self, node_id: str, question: str, choices: tuple[object, ...]) -> HopDecision:
        raise ContextSearchError("model call failed")


class _BindingAdapter:
    def __init__(self) -> None:
        self.events: list[tuple[str, object]] = []

    def bind_graph(self, graph: MemoryGraph) -> None:
        self.events.append(("bind", graph))

    def choose(self, node_id, question, choices):
        self.events.append(("choose", node_id))
        return HopDecision(
            probabilities={choice.edge_id: 0.9 for choice in choices if choice.inside},
            stop_score=0.1,
        )


def test_runner_binds_compiled_graph_to_adapter_before_search(tmp_path: Path):
    adapter = _BindingAdapter()
    directory = tmp_path / "bench"

    report = run_context_search_benchmark(
        directory, documents=3, iterations=1, adapter=adapter
    )
    version = ensure_benchmark_graph(directory, documents=3)

    binds = [graph for kind, graph in adapter.events if kind == "bind"]
    assert report["system_one_adapter"] == "caller"
    assert len(binds) == 1
    assert adapter.events[0][0] == "bind"
    assert set(binds[0].nodes) == set(version.graph.nodes)
    assert set(binds[0].edges) == set(version.graph.edges)
    assert any(kind == "choose" for kind, _ in adapter.events)


def test_profiler_binds_compiled_graph_to_adapter_before_search(tmp_path: Path):
    adapter = _BindingAdapter()
    directory = tmp_path / "bench"

    profile_context_search_benchmark(
        directory, documents=3, iterations=1, adapter=adapter
    )
    version = ensure_benchmark_graph(directory, documents=3)

    binds = [graph for kind, graph in adapter.events if kind == "bind"]
    assert len(binds) == 1
    assert adapter.events[0][0] == "bind"
    assert set(binds[0].nodes) == set(version.graph.nodes)
    assert set(binds[0].edges) == set(version.graph.edges)


def test_recording_adapter_forwards_bind_graph_and_skips_plain_adapters():
    from episodic.search.benchmark import _RecordingAdapter

    adapter = _BindingAdapter()
    graph = MemoryGraph()
    _RecordingAdapter(adapter).bind_graph(graph)
    _RecordingAdapter(_Down()).bind_graph(graph)

    assert adapter.events == [("bind", graph)]


def test_benchmark_records_the_whole_graph_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    directory = tmp_path / "bench"
    version = ensure_benchmark_graph(directory, documents=3)

    def payload_read(self: MemoryGraph, node_id: str) -> bytes:
        raise AssertionError(node_id)

    monkeypatch.setattr(MemoryGraph, "get_payload", payload_read)
    report = run_context_search_benchmark(directory, documents=3, iterations=2)

    assert report["fingerprint"] == version.fingerprint
    assert report["documents"] == 3
    assert report["nodes"] == len(version.graph.nodes)
    assert report["edges"] == len(version.graph.edges)
    algorithmic = report["strategies"]["algorithmic_walk"]
    system_one = report["strategies"]["system_one_hop_choice"]
    assert algorithmic["failed"] == 0
    assert algorithmic["mean_recall"] == 1
    assert algorithmic["p95_ms"] < 1000
    assert system_one["mean_model_calls"] > 0
    assert report["system_one_adapter"] == "follow_inside"
    stored = json.loads((directory / "reports" / f"{version.fingerprint}.json").read_text())
    assert stored["fingerprint"] == version.fingerprint
    assert (directory / "reports" / f"{version.fingerprint}.md").is_file()

    later = run_context_search_benchmark(directory, documents=4, iterations=1)
    assert later["fingerprint"] != version.fingerprint
    assert (directory / "reports" / f"{version.fingerprint}.json").is_file()
    assert (directory / version.fingerprint / "graph.json").is_file()


def test_system_one_failure_does_not_fall_back_to_the_algorithmic_walk(tmp_path: Path):
    report = run_context_search_benchmark(tmp_path / "bench", documents=3, iterations=2, adapter=_Down())

    assert report["strategies"]["system_one_hop_choice"]["failed"] == 6
    assert report["strategies"]["algorithmic_walk"]["failed"] == 0
    assert report["strategies"]["algorithmic_walk"]["mean_recall"] == 1
    assert report["system_one_adapter"] == "caller"


@pytest.mark.parametrize("iterations", [0, -1])
def test_non_positive_iterations_write_no_report(tmp_path: Path, iterations: int):
    directory = tmp_path / "bench"

    with pytest.raises(ValueError, match="iterations must be a positive count"):
        run_context_search_benchmark(directory, documents=3, iterations=iterations)

    assert not directory.exists()


def test_times_past_ten_seconds_stay_in_the_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    clock = {"t": 0.0}

    def perf() -> float:
        clock["t"] += 11
        return clock["t"]

    monkeypatch.setattr("episodic.search.benchmark.time.perf_counter", perf)
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message="search exceeded 10 seconds",
            category=RuntimeWarning,
        )
        report = run_context_search_benchmark(tmp_path / "bench", documents=3, iterations=1)
    algorithmic = report["strategies"]["algorithmic_walk"]

    assert algorithmic["failed"] == 0
    assert algorithmic["over_10s"] == 3
    assert algorithmic["max_ms"] > 10_000
    assert algorithmic["mean_recall"] == 1


def test_profiler_reports_per_question_and_strategy_deltas(tmp_path: Path):
    directory = tmp_path / "bench"
    version = ensure_benchmark_graph(directory, documents=3)

    report = profile_context_search_benchmark(directory, documents=3, iterations=3)

    assert report["driver"] == "in-memory-adjacency"
    assert report["adapter_name"] == "follow_inside"
    assert report["fingerprint"] == version.fingerprint
    assert report["documents"] == 3
    assert report["iterations"] == 3
    assert report["task_count"] == len(version.questions)
    strategies = report["strategies"]
    assert set(strategies) == {
        "algorithmic_walk",
        "system_one_hop_choice",
        "cooperative_walk",
    }
    for strategy in strategies.values():
        assert strategy["failed"] == 0
        assert strategy["samples"] == len(version.questions) * 3
        assert strategy["p50_ms"] >= 0
        assert strategy["p95_ms"] >= strategy["p50_ms"]
        assert strategy["max_ms"] >= strategy["p95_ms"]
        assert 0 <= strategy["mean_recall"] <= 1
        assert len(strategy["per_question"]) == len(version.questions)
        for index, question in enumerate(strategy["per_question"]):
            assert question["question_index"] == index
            assert question["question"] == version.questions[index].question
            assert question["root_id"] == version.questions[index].root_id
            assert question["samples"] == 3
            assert len(question["samples_ms"]) == question["samples"]
            assert question["failed"] == 0
            assert question["p50_ms"] >= 0
            assert question["p95_ms"] >= question["p50_ms"]
            assert question["max_ms"] >= question["p95_ms"]
            assert 0 <= question["mean_recall"] <= 1
            assert question["max_ms"] == max(question["samples_ms"])
            assert question["total_model_calls"] >= 0
            assert question["mean_model_calls"] == pytest.approx(
                question["total_model_calls"] / question["samples"]
            )
    assert strategies["algorithmic_walk"]["mean_recall"] == 1
    assert strategies["cooperative_walk"]["mean_recall"] == 1
    assert strategies["algorithmic_walk"]["total_model_calls"] == 0
    assert strategies["system_one_hop_choice"]["total_model_calls"] > 0

    deltas = report["deltas"]
    assert set(deltas) == {
        "system_one_hop_choice_vs_algorithmic_walk",
        "cooperative_walk_vs_algorithmic_walk",
        "cooperative_walk_vs_system_one_hop_choice",
    }
    expected_pairs = {
        "system_one_hop_choice_vs_algorithmic_walk": (
            "system_one_hop_choice",
            "algorithmic_walk",
        ),
        "cooperative_walk_vs_algorithmic_walk": (
            "cooperative_walk",
            "algorithmic_walk",
        ),
        "cooperative_walk_vs_system_one_hop_choice": (
            "cooperative_walk",
            "system_one_hop_choice",
        ),
    }
    for name, (first_name, second_name) in expected_pairs.items():
        first = strategies[first_name]
        second = strategies[second_name]
        delta = deltas[name]
        assert delta["p50_ms"] == pytest.approx(first["p50_ms"] - second["p50_ms"])
        assert delta["p95_ms"] == pytest.approx(first["p95_ms"] - second["p95_ms"])
        assert delta["mean_recall"] == pytest.approx(
            first["mean_recall"] - second["mean_recall"]
        )
        assert delta["total_model_calls"] == (
            first["total_model_calls"] - second["total_model_calls"]
        )
        assert len(delta["per_question"]) == len(version.questions)
        for index, item in enumerate(delta["per_question"]):
            assert item["question_index"] == index
            assert item["question"] == version.questions[index].question
            assert item["root_id"] == version.questions[index].root_id
            assert item["p50_ms"] == pytest.approx(
                first["per_question"][index]["p50_ms"]
                - second["per_question"][index]["p50_ms"]
            )
            assert item["p95_ms"] == pytest.approx(
                first["per_question"][index]["p95_ms"]
                - second["per_question"][index]["p95_ms"]
            )


def test_profiler_complements_the_runner_report(tmp_path: Path):
    directory = tmp_path / "bench"
    version = ensure_benchmark_graph(directory, documents=3)

    report = profile_context_search_benchmark(directory, documents=3, iterations=2)

    fingerprint = report["fingerprint"]
    runner_path = directory / "reports" / f"{fingerprint}.json"
    profile_json = directory / "profiles" / f"{fingerprint}.json"
    profile_markdown = directory / "profiles" / f"{fingerprint}.md"
    assert runner_path.is_file()
    assert profile_json.is_file()
    assert profile_markdown.is_file()
    runner = json.loads(runner_path.read_text(encoding="utf-8"))
    stored = json.loads(profile_json.read_text(encoding="utf-8"))
    assert runner["fingerprint"] == report["fingerprint"]
    assert runner["strategies"]["algorithmic_walk"]["failed"] == 0
    assert stored == report
    markdown = profile_markdown.read_text(encoding="utf-8")
    assert "driver=in-memory-adjacency" in markdown
    assert (
        f"- question 0 (root_id={version.questions[0].root_id}, "
        f"question={version.questions[0].question}):"
    ) in markdown


def test_profiler_warms_up_each_strategy_before_timing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import episodic.search.benchmark as benchmark_module

    calls: list[str] = []
    real_search = benchmark_module._search

    def spy(version, question, strategy, adapter):
        calls.append(strategy)
        return real_search(version, question, strategy, adapter)

    monkeypatch.setattr(benchmark_module, "_search", spy)

    directory = tmp_path / "bench"
    report = profile_context_search_benchmark(directory, documents=3, iterations=2)

    questions = report["task_count"]
    for strategy in ("algorithmic_walk", "system_one_hop_choice", "cooperative_walk"):
        # One warmed-up pass per strategy: warm up once per question, then time
        # ``iterations`` calls per question.
        assert calls.count(strategy) == questions * (1 + 2)

    fingerprint = report["fingerprint"]
    for report_kind in ("reports", "profiles"):
        assert (directory / report_kind / f"{fingerprint}.json").is_file()
        assert (directory / report_kind / f"{fingerprint}.md").is_file()


def test_profiler_runs_adapter_once_per_standalone_pass(tmp_path: Path):
    class CountingAdapter:
        def __init__(self) -> None:
            self.calls = 0

        def choose(self, node_id, question, choices):
            self.calls += 1
            return HopDecision(
                probabilities={choice.edge_id: 0.9 for choice in choices if choice.inside},
                stop_score=0.1,
            )

    standalone_adapter = CountingAdapter()
    profile_adapter = CountingAdapter()

    run_context_search_benchmark(
        tmp_path / "runner",
        documents=3,
        iterations=2,
        adapter=standalone_adapter,
    )
    profile_context_search_benchmark(
        tmp_path / "profile",
        documents=3,
        iterations=2,
        adapter=profile_adapter,
    )

    assert standalone_adapter.calls > 0
    assert profile_adapter.calls == standalone_adapter.calls


def test_profiler_runner_and_profile_reports_share_schema_and_measurements(tmp_path: Path):
    profile_dir = tmp_path / "profile"
    runner_dir = tmp_path / "runner"

    profile_report = profile_context_search_benchmark(
        profile_dir, documents=3, iterations=2
    )
    standalone_report = run_context_search_benchmark(
        runner_dir, documents=3, iterations=2
    )

    fingerprint = profile_report["fingerprint"]
    runner = json.loads(
        (profile_dir / "reports" / f"{fingerprint}.json").read_text(encoding="utf-8")
    )
    profile = json.loads(
        (profile_dir / "profiles" / f"{fingerprint}.json").read_text(encoding="utf-8")
    )
    assert set(runner) == set(standalone_report)
    assert set(runner["comparison"]) == set(standalone_report["comparison"])
    for name, stats in runner["strategies"].items():
        assert set(stats) == set(standalone_report["strategies"][name])
    assert profile == profile_report
    assert set(profile) == {
        "driver",
        "fingerprint",
        "documents",
        "iterations",
        "task_count",
        "system_one_adapter",
        "adapter_name",
        "strategies",
        "deltas",
    }
    assert set(profile["strategies"]) == set(runner["strategies"])
    for name, profile_stats in profile["strategies"].items():
        runner_stats = runner["strategies"][name]
        for key in (
            "p50_ms",
            "p95_ms",
            "max_ms",
            "failed",
            "mean_recall",
            "mean_irrelevant_nodes",
            "mean_model_calls",
            "total_model_calls",
        ):
            assert profile_stats[key] == runner_stats[key]
    assert (profile_dir / "reports" / f"{fingerprint}.md").is_file()
    assert (profile_dir / "profiles" / f"{fingerprint}.md").is_file()


def test_profiler_counts_failing_adapter_without_fallback(tmp_path: Path):
    report = profile_context_search_benchmark(
        tmp_path / "bench", documents=3, iterations=2, adapter=_Down()
    )

    tasks = report["task_count"]
    algorithmic = report["strategies"]["algorithmic_walk"]
    assert algorithmic["failed"] == 0
    assert algorithmic["samples"] == tasks * 2
    system_one = report["strategies"]["system_one_hop_choice"]
    assert system_one["failed"] == tasks * 2
    assert system_one["samples"] == 0
    assert len(system_one["per_question"]) == tasks
    for question in system_one["per_question"]:
        assert question["failed"] == 2
        assert question["samples"] == 0
        assert question["samples_ms"] == []
        assert question["p50_ms"] == 0
        assert question["p95_ms"] == 0
    cooperative = report["strategies"]["cooperative_walk"]
    assert cooperative["failed"] == 0
    assert cooperative["samples"] == tasks * 2
    assert cooperative["total_model_calls"] == 0


@pytest.mark.parametrize("iterations", [0, -1])
def test_profiler_non_positive_iterations_write_nothing(
    tmp_path: Path, iterations: int
):
    directory = tmp_path / "bench"

    with pytest.raises(ValueError, match="iterations must be a positive count"):
        profile_context_search_benchmark(directory, documents=3, iterations=iterations)

    assert not directory.exists()


@pytest.mark.benchmark
def test_ten_thousand_documents_algorithmic_p95_is_under_one_second(tmp_path: Path):
    report = run_context_search_benchmark(tmp_path / "bench", documents=10_000, iterations=1)

    assert report["documents"] == 10_000
    assert report["nodes"] >= 10_000
    assert report["strategies"]["algorithmic_walk"]["p95_ms"] < 1000
    assert report["strategies"]["algorithmic_walk"]["failed"] == 0


@pytest.mark.benchmark
def test_ten_thousand_documents_profiler_reports_per_question_timings(tmp_path: Path):
    directory = tmp_path / "bench"

    report = profile_context_search_benchmark(directory, documents=10_000, iterations=1)

    assert report["driver"] == "in-memory-adjacency"
    assert report["task_count"] == 3
    strategies = report["strategies"]
    assert set(strategies) == {
        "algorithmic_walk",
        "system_one_hop_choice",
        "cooperative_walk",
    }
    for strategy in strategies.values():
        assert strategy["failed"] == 0
        assert strategy["p95_ms"] >= strategy["p50_ms"] >= 0
        per_question = strategy["per_question"]
        assert len(per_question) == 3
        assert [question["question_index"] for question in per_question] == [0, 1, 2]
        for question in per_question:
            assert question["failed"] == 0
            assert question["p95_ms"] >= question["p50_ms"] >= 0
    fingerprint = report["fingerprint"]
    assert (directory / "profiles" / f"{fingerprint}.json").is_file()
    assert (directory / "profiles" / f"{fingerprint}.md").is_file()


def test_benchmark_compares_cooperative_and_individual_strategies_on_same_tasks(tmp_path: Path):
    directory = tmp_path / "bench"
    version = ensure_benchmark_graph(directory, documents=3)

    report = run_context_search_benchmark(directory, documents=3, iterations=2)

    assert report["task_count"] == len(version.questions)
    strategies = report["strategies"]
    assert set(strategies) == {
        "algorithmic_walk",
        "system_one_hop_choice",
        "cooperative_walk",
    }
    assert strategies["algorithmic_walk"]["failed"] == 0
    assert strategies["system_one_hop_choice"]["failed"] == 0
    assert strategies["cooperative_walk"]["failed"] == 0
    assert strategies["cooperative_walk"]["mean_recall"] == 1
    comparison = report["comparison"]
    assert comparison["model_calls"][
        "system_one_hop_choice"
    ] == strategies["system_one_hop_choice"]["total_model_calls"]
    assert comparison["model_calls"][
        "cooperative_walk"
    ] == strategies["cooperative_walk"]["total_model_calls"]
    assert comparison["model_calls_saved"] > 0
    assert comparison["model_call_reduction"] > 0
    assert comparison["recall_delta_vs_algorithmic"] >= 0
    stored = json.loads(
        (directory / "reports" / f"{version.fingerprint}.json").read_text(encoding="utf-8")
    )
    assert stored["comparison"] == comparison
    markdown = (directory / "reports" / f"{version.fingerprint}.md").read_text(encoding="utf-8")
    assert "compared on the same 3 tasks" in markdown
    assert "cooperative_walk saved" in markdown


def test_cooperative_strategy_saves_model_calls_against_system_one(tmp_path: Path):
    directory = tmp_path / "bench"

    first = run_context_search_benchmark(directory, documents=12, iterations=1)
    second = run_context_search_benchmark(directory, documents=12, iterations=1)

    for report in (first, second):
        system_one = report["strategies"]["system_one_hop_choice"]
        cooperative = report["strategies"]["cooperative_walk"]
        algorithmic = report["strategies"]["algorithmic_walk"]
        assert cooperative["total_model_calls"] <= system_one["total_model_calls"]
        assert cooperative["mean_recall"] >= system_one["mean_recall"]
        assert cooperative["mean_recall"] >= algorithmic["mean_recall"]
        assert report["comparison"]["model_calls_saved"] >= 0
        assert report["comparison"]["model_call_reduction"] >= 0
    assert first["comparison"]["model_calls"] == second["comparison"]["model_calls"]
    assert first["comparison"]["model_calls_saved"] == second["comparison"]["model_calls_saved"]


def test_cooperative_strategy_keeps_working_when_system_one_stops(tmp_path: Path):
    class AlwaysStop:
        def choose(self, node_id, question, choices):
            return HopDecision(probabilities={}, stop_score=1.0)

    report = run_context_search_benchmark(
        tmp_path / "bench", documents=3, iterations=1, adapter=AlwaysStop()
    )

    system_one = report["strategies"]["system_one_hop_choice"]
    cooperative = report["strategies"]["cooperative_walk"]
    assert cooperative["failed"] == 0
    assert cooperative["mean_recall"] == 1
    assert cooperative["mean_model_calls"] <= system_one["mean_model_calls"]
    assert report["comparison"]["model_calls_saved"] >= 0


def test_profiler_records_adapter_name_and_per_call_trace(tmp_path: Path):
    class TracingAdapter:
        def choose(self, node_id, question, choices):
            return HopDecision(
                probabilities={choice.edge_id: 0.9 for choice in choices},
                stop_score=0.1,
                abstained=False,
                route="auto",
                model="fake-model",
                latency_ms=0.5,
                request_chars=123,
                criteria_chars=77,
            )

    report = profile_context_search_benchmark(
        tmp_path / "bench",
        documents=3,
        iterations=1,
        adapter=TracingAdapter(),
    )

    assert report["system_one_adapter"] == "caller"
    assert report["adapter_name"] == "TracingAdapter"
    algorithmic = report["strategies"]["algorithmic_walk"]
    assert all(question["calls"] == [] for question in algorithmic["per_question"])
    system_one = report["strategies"]["system_one_hop_choice"]
    calls = [call for question in system_one["per_question"] for call in question["calls"]]
    assert calls
    assert all(call["error"] is None for call in calls)
    assert all(call["option_count"] <= 64 for call in calls)
    assert any(
        call["abstained"] is False
        and call["route"] == "auto"
        and call["model"] == "fake-model"
        and call["latency_ms"] == 0.5
        and call["request_chars"] == 123
        and call["criteria_chars"] == 77
        and call["elapsed_ms"] >= 0
        and call["top_choice"] in call["probabilities"]
        for call in calls
    )
    markdown = (
        tmp_path / "bench" / "profiles" / f"{report['fingerprint']}.md"
    ).read_text(encoding="utf-8")
    assert "adapter: TracingAdapter" in markdown
    assert "call node=" in markdown


def test_profiler_trace_records_adapter_errors(tmp_path: Path):
    class ExplodingAdapter:
        def choose(self, node_id, question, choices):
            raise RuntimeError("boom")

    report = profile_context_search_benchmark(
        tmp_path / "bench",
        documents=3,
        iterations=1,
        adapter=ExplodingAdapter(),
    )

    system_one = report["strategies"]["system_one_hop_choice"]
    assert system_one["failed"] == 3
    errors = [
        call["error"]
        for question in system_one["per_question"]
        for call in question["calls"]
        if call["error"] is not None
    ]
    assert len(errors) == 3
    assert all("RuntimeError: boom" in error for error in errors)
    criteria_sizes = [
        call["criteria_chars"]
        for question in system_one["per_question"]
        for call in question["calls"]
    ]
    assert all(isinstance(size, int) and size > 0 for size in criteria_sizes)
