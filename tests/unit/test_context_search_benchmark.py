import json
import warnings
from pathlib import Path

import pytest

from episodic.model.adjacency import MemoryGraph
from episodic.search.benchmark import run_context_search_benchmark
from episodic.search.benchmark_graph import ensure_benchmark_graph
from episodic.search.context import ContextSearchError, HopDecision


class _Down:
    def choose(self, node_id: str, question: str, choices: tuple[object, ...]) -> HopDecision:
        raise ContextSearchError("model call failed")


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


@pytest.mark.benchmark
def test_ten_thousand_documents_algorithmic_p95_is_under_one_second(tmp_path: Path):
    report = run_context_search_benchmark(tmp_path / "bench", documents=10_000, iterations=1)

    assert report["documents"] == 10_000
    assert report["nodes"] >= 10_000
    assert report["strategies"]["algorithmic_walk"]["p95_ms"] < 1000
    assert report["strategies"]["algorithmic_walk"]["failed"] == 0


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
    assert comparison["same_corpus"] is True
    assert comparison["same_tasks"] is True
    assert comparison["model_calls"][
        "system_one_hop_choice"
    ] == strategies["system_one_hop_choice"]["total_model_calls"]
    assert comparison["model_calls"][
        "cooperative_walk"
    ] == strategies["cooperative_walk"]["total_model_calls"]
    assert comparison["model_calls_saved"] > 0
    assert comparison["model_call_reduction"] > 0
    assert comparison["cooperative_uses_algorithmic_walk"] is True
    assert comparison["cooperative_uses_system_one_hop_choice"] is True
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
        assert cooperative["total_model_calls"] <= system_one["total_model_calls"]
        assert cooperative["mean_recall"] >= system_one["mean_recall"]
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
