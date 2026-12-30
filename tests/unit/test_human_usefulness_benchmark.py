import json
import socket
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import benchmarks.human_usefulness as human_usefulness
from benchmarks.human_usefulness import (
    FixedTask,
    load_fixed_tasks,
    run_human_usefulness_benchmark,
)
from episodic.graph import registry_path
from episodic.model import MemoryGraph
from episodic.search.context import ALGORITHMIC_WALK

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "human_usefulness"


def test_load_fixed_tasks_reads_committed_fixture():
    tasks = load_fixed_tasks(FIXTURE)

    assert len(tasks) == 11
    assert all(isinstance(task, FixedTask) for task in tasks)
    first = tasks[0]
    assert first.id == "isaacus-16"
    assert first.dataset == "isaacus/legal-rag-bench"
    assert first.question
    assert first.relevant_doc_ids == ("4-3-evidence-of-good-character",)

    raw = json.loads((FIXTURE / "tasks.json").read_text(encoding="utf-8"))
    assert raw["version"] == 1
    assert set(raw["datasets"]) == {
        "isaacus/legal-rag-bench",
        "reglab/housing_qa",
        "reglab/barexam_qa",
        "onyx-dot-app/EnterpriseRAG-Bench",
    }
    for metadata in raw["datasets"].values():
        for field in ("name", "url", "revision", "license", "corpus"):
            assert isinstance(metadata[field], str) and metadata[field]


def test_fixture_benchmark_passes(tmp_path: Path):
    report = run_human_usefulness_benchmark(FIXTURE, work_dir=tmp_path / "work")

    assert report["passed"] is True
    assert report["tasks"] == 11
    assert report["documents"] == 54
    assert report["model_call_count"] == 0
    assert len(report["results"]) == 11
    assert all(isinstance(row["passed"], bool) for row in report["results"])
    for row in report["results"]:
        assert row["passed"] is True
        assert row["completeness"] == 1.0
        assert row["answerability"] == 1.0
        assert row["evidence_quality"] == 1.0
        assert row["recall_at_20"] is True
        assert row["model_call_count"] == 0

    assert {name: agg["documents"] for name, agg in report["aggregates"].items()} == {
        "isaacus/legal-rag-bench": 10,
        "reglab/housing_qa": 12,
        "reglab/barexam_qa": 16,
        "onyx-dot-app/EnterpriseRAG-Bench": 16,
    }
    for aggregate in report["aggregates"].values():
        assert aggregate["completeness"] == 1.0
        assert aggregate["answerability"] == 1.0
        assert aggregate["evidence_quality"] == 1.0
        assert aggregate["recall_at_20"] == 1.0
        assert aggregate["passed"] is True
        assert aggregate["model_call_count"] == 0
        assert aggregate["latency_ms"]["p50"] >= 0.0
        assert aggregate["latency_ms"]["p95"] >= aggregate["latency_ms"]["p50"]


def _write_fixture(
    root: Path,
    docs: dict[str, str],
    tasks: list[dict[str, object]],
    *,
    dataset: str = "toy/dataset",
    corpus: str = "toy",
) -> Path:
    corpus_dir = root / "corpus" / corpus
    corpus_dir.mkdir(parents=True)
    for doc_id, text in docs.items():
        (corpus_dir / f"{doc_id}.md").write_text(text, encoding="utf-8")
    record = {
        "version": 1,
        "datasets": {
            dataset: {
                "name": "Toy dataset",
                "url": "https://example.invalid/toy",
                "revision": "fixture-v1",
                "license": "MIT",
                "corpus": corpus,
            }
        },
        "tasks": tasks,
    }
    (root / "tasks.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return root


def _toy_task(
    task_id: str,
    question: str,
    relevant: list[str],
    *,
    dataset: str = "toy/dataset",
) -> dict[str, object]:
    return {
        "id": task_id,
        "dataset": dataset,
        "question": question,
        "relevant_doc_ids": relevant,
        "source_relevant_ids": relevant,
    }


def test_single_expected_doc_ranked_scores_fully(tmp_path: Path):
    fixture = _write_fixture(
        tmp_path / "fixture",
        {
            "alpha": "# Alpha widgets\n\nalpha body\n",
            "beta": "# Beta gadgets\n\nbeta body\n",
        },
        [_toy_task("t1", "widgets", ["alpha"])],
    )

    report = run_human_usefulness_benchmark(fixture, work_dir=tmp_path / "work")

    row = report["results"][0]
    assert row["ranked_doc_ids"] == ["alpha"]
    assert row["relevance"] == 1.0
    assert row["completeness"] == 1.0
    assert row["evidence_quality"] == 1.0
    assert row["answerability"] == 1.0
    assert row["unnecessary_context"] == 0
    assert row["recall_at_1"] is True
    assert row["passed"] is True
    assert report["passed"] is True
    assert report["aggregates"]["toy/dataset"]["documents"] == 2


def test_absent_expected_doc_scores_zero_completeness(tmp_path: Path):
    fixture = _write_fixture(
        tmp_path / "fixture",
        {
            "alpha": "# Alpha widgets\n\nalpha body\n",
            "beta": "# Beta gadgets\n\nbeta body\n",
        },
        [_toy_task("t1", "widgets", ["beta"])],
    )

    report = run_human_usefulness_benchmark(fixture, work_dir=tmp_path / "work")

    row = report["results"][0]
    assert row["ranked_doc_ids"] == ["alpha"]
    assert row["relevance"] == 0.0
    assert row["completeness"] == 0.0
    assert row["answerability"] == 1.0
    assert row["unnecessary_context"] == 1
    assert row["passed"] is False
    assert report["passed"] is False


def test_two_expected_docs_with_one_ranked_scores_half_completeness(tmp_path: Path):
    fixture = _write_fixture(
        tmp_path / "fixture",
        {
            "alpha": "# Alpha widgets\n\nalpha body\n",
            "beta": "# Beta gadgets\n\nbeta body\n",
        },
        [_toy_task("t1", "widgets", ["alpha", "beta"])],
    )

    report = run_human_usefulness_benchmark(fixture, work_dir=tmp_path / "work")

    row = report["results"][0]
    assert row["ranked_doc_ids"] == ["alpha"]
    assert row["relevance"] == 1.0
    assert row["completeness"] == 0.5
    assert row["answerability"] == 1.0
    assert row["unnecessary_context"] == 0
    assert row["passed"] is False


def test_no_ranked_docs_scores_zero_evidence_quality(tmp_path: Path):
    fixture = _write_fixture(
        tmp_path / "fixture",
        {"alpha": "# Alpha widgets\n\nalpha body\n"},
        [_toy_task("t1", "nomatchterm", ["alpha"])],
    )

    report = run_human_usefulness_benchmark(fixture, work_dir=tmp_path / "work")

    row = report["results"][0]
    assert row["ranked_doc_ids"] == []
    assert row["relevance"] == 0.0
    assert row["completeness"] == 0.0
    assert row["evidence_quality"] == 0.0
    assert row["answerability"] == 1.0
    assert row["unnecessary_context"] == 0
    assert row["recall_at_1"] is False
    assert row["recall_at_5"] is False
    assert row["recall_at_20"] is False
    assert row["passed"] is False


def test_question_terms_match_case_insensitively(tmp_path: Path):
    fixture = _write_fixture(
        tmp_path / "fixture",
        {
            "alpha": "# Alpha Widgets\n\nalpha body\n",
            "beta": "# Beta Gadgets\n\nbeta body\n",
        },
        [_toy_task("t1", "WIDGETS", ["alpha"])],
    )

    report = run_human_usefulness_benchmark(fixture, work_dir=tmp_path / "work")

    row = report["results"][0]
    assert row["ranked_doc_ids"] == ["alpha"]
    assert row["completeness"] == 1.0
    assert row["passed"] is True


def test_ranking_adds_no_model_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    seen: list[tuple[str | None, int, int]] = []
    real_context_search = human_usefulness.context_search

    def spy(graph, root_id, question, **kwargs):
        package = real_context_search(graph, root_id, question, **kwargs)
        seen.append((kwargs.get("strategy"), len(package.ranked_documents), package.model_call_count))
        return package

    monkeypatch.setattr(human_usefulness, "context_search", spy)

    report = run_human_usefulness_benchmark(FIXTURE, work_dir=tmp_path / "work")

    assert len(seen) == 11
    assert all(strategy == ALGORITHMIC_WALK for strategy, _, _ in seen)
    assert all(ranked > 0 for _, ranked, _ in seen)
    assert all(calls == 0 for _, _, calls in seen)
    assert report["model_call_count"] == 0
    assert report["passed"] is True


def test_benchmark_runs_without_payload_reads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def fail(self, node_id):
        raise AssertionError(f"payload read during search: {node_id}")

    monkeypatch.setattr(MemoryGraph, "get_payload", fail)

    report = run_human_usefulness_benchmark(FIXTURE, work_dir=tmp_path / "work")

    assert report["passed"] is True
    assert report["tasks"] == 11


def test_benchmark_runs_offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def blocked(*args, **kwargs):
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)

    report = run_human_usefulness_benchmark(FIXTURE, work_dir=tmp_path / "work")

    assert report["passed"] is True
    assert report["tasks"] == 11


def _without_latency(report: dict) -> dict:
    return {
        dataset: {key: value for key, value in aggregate.items() if key != "latency_ms"}
        for dataset, aggregate in report["aggregates"].items()
    }


def test_benchmark_is_deterministic_for_one_checkout_path(tmp_path: Path):
    work = tmp_path / "work"
    first = run_human_usefulness_benchmark(FIXTURE, work_dir=work)
    second = run_human_usefulness_benchmark(FIXTURE, work_dir=work)

    assert first["results"] == second["results"]
    assert _without_latency(first) == _without_latency(second)
    assert first["passed"] is True
    assert second["passed"] is True


def test_driver_writes_only_inside_the_work_dir(tmp_path: Path):
    registry = registry_path()
    before = registry.read_bytes() if registry.is_file() else None
    work = tmp_path / "work"

    report = run_human_usefulness_benchmark(FIXTURE, work_dir=work)

    assert report["passed"] is True
    assert (registry.read_bytes() if registry.is_file() else None) == before
    assert list(work.rglob("graph.json"))


def test_work_dir_must_not_overlap_fixture(tmp_path: Path):
    fixture = _write_fixture(
        tmp_path / "fixture",
        {"alpha": "# Alpha widgets\n\nalpha body\n"},
        [_toy_task("t1", "widgets", ["alpha"])],
    )

    with pytest.raises(ValueError, match="must not overlap the fixture directory"):
        run_human_usefulness_benchmark(fixture, work_dir=fixture)


def test_benchmark_module_is_not_referenced_by_shipped_package():
    package_dir = REPO_ROOT / "src" / "episodic"

    assert not (package_dir / "human_usefulness.py").exists()
    for path in sorted(package_dir.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        assert "human_usefulness" not in text
        assert "human-usefulness" not in text
