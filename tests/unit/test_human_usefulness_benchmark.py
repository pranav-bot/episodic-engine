import json
import shutil
import socket
import sys
import tempfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import benchmarks.human_usefulness as human_usefulness
from benchmarks.human_usefulness import (
    BASELINE_BM25_FULL_TEXT,
    BASELINE_HOT_LABEL_KEYWORD,
    BASELINE_NAMES,
    FixedTask,
    bm25_full_text,
    hot_label_keyword,
    load_fixed_tasks,
    run_human_usefulness_benchmark,
)
from episodic.graph import registry_path
from episodic.model import MemoryGraph
from episodic.search.context import ALGORITHMIC_WALK, SYSTEM_ONE_HOP_CHOICE, HopDecision

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "human_usefulness"


class _StopAdapter:
    def __init__(self) -> None:
        self.calls = 0

    def choose(self, node_id, question, choices):
        self.calls += 1
        return HopDecision(probabilities={}, stop_score=1.0)


def test_default_benchmark_report_records_algorithmic_walk(tmp_path: Path):
    report = run_human_usefulness_benchmark(FIXTURE, work_dir=tmp_path / "work")

    assert report["strategy"] == ALGORITHMIC_WALK
    assert report["model_call_count"] == 0


def test_reasoning_adapter_uses_system_one_hop_choice(tmp_path: Path):
    adapter = _StopAdapter()

    report = run_human_usefulness_benchmark(FIXTURE, work_dir=tmp_path / "work", adapter=adapter)

    assert report["strategy"] == SYSTEM_ONE_HOP_CHOICE
    assert adapter.calls == report["tasks"]
    assert report["model_call_count"] == report["tasks"]
    assert report["passed"] is True
    for row in report["results"]:
        assert row["model_call_count"] == 1
        assert row["passed"] is True


def test_adapter_receives_each_dataset_graph_before_its_tasks(tmp_path: Path):
    class BindingAdapter:
        def __init__(self) -> None:
            self.events: list[tuple[str, object]] = []

        def bind_graph(self, graph) -> None:
            self.events.append(("bind", graph))

        def choose(self, node_id, question, choices):
            self.events.append(("choose", node_id))
            return HopDecision(probabilities={}, stop_score=1.0)

    adapter = BindingAdapter()
    report = run_human_usefulness_benchmark(
        FIXTURE, work_dir=tmp_path / "work", adapter=adapter
    )

    slugs = [metadata["corpus"] for metadata in report["datasets"].values()]
    binds = [graph for kind, graph in adapter.events if kind == "bind"]
    assert len(binds) == len(slugs) == 4
    assert adapter.events[0][0] == "bind"
    assert len({id(graph) for graph in binds}) == len(slugs)
    for graph, slug in zip(binds, slugs):
        source_paths = [
            node.provenance_ref.source_path for node in graph.nodes.values()
        ]
        assert any(slug in path for path in source_paths)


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


def _without_baseline_latency(report: dict) -> dict:
    return {
        name: {
            dataset: {key: value for key, value in aggregate.items() if key != "latency_ms"}
            for dataset, aggregate in baseline["aggregates"].items()
        }
        for name, baseline in report["baselines"].items()
    }


def test_default_benchmark_run_is_reproducible_without_work_dir():
    first = run_human_usefulness_benchmark(FIXTURE)
    second = run_human_usefulness_benchmark(FIXTURE)

    assert first["passed"] is True
    assert second["passed"] is True
    assert first["results"] == second["results"]
    assert _without_latency(first) == _without_latency(second)
    for name in BASELINE_NAMES:
        assert first["baselines"][name]["results"] == second["baselines"][name]["results"]
    assert _without_baseline_latency(first) == _without_baseline_latency(second)


def test_default_benchmark_run_does_not_use_a_random_temp_dir(monkeypatch: pytest.MonkeyPatch):
    def fail(*args, **kwargs):
        raise AssertionError("random TemporaryDirectory used for the default run")

    monkeypatch.setattr(tempfile, "TemporaryDirectory", fail)

    report = run_human_usefulness_benchmark(FIXTURE)

    assert report["passed"] is True


def test_driver_writes_only_inside_the_work_dir(tmp_path: Path):
    registry = registry_path()
    before = registry.read_bytes() if registry.is_file() else None
    work = tmp_path / "work"

    report = run_human_usefulness_benchmark(FIXTURE, work_dir=work)

    assert report["passed"] is True
    assert (registry.read_bytes() if registry.is_file() else None) == before
    assert list(work.rglob("graph.json"))


@pytest.mark.parametrize("use_default_work_dir", [False, True], ids=["explicit", "default"])
def test_benchmark_rejects_symlinked_runner_directory_without_touching_victim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, use_default_work_dir: bool
):
    if use_default_work_dir:
        temp_root = tmp_path / "temp"
        temp_root.mkdir()
        work = temp_root / "episodic-human-usefulness"
        work.mkdir()
        monkeypatch.setattr(tempfile, "gettempdir", lambda: str(temp_root))
        kwargs = {}
    else:
        work = tmp_path / "work"
        work.mkdir()
        kwargs = {"work_dir": work}
    victim = tmp_path / "victim"
    victim.mkdir()
    marker = victim / "keep.txt"
    marker.write_text("keep", encoding="utf-8")
    (work / "human_usefulness").symlink_to(victim, target_is_directory=True)

    with pytest.raises(ValueError, match="symlink"):
        run_human_usefulness_benchmark(FIXTURE, **kwargs)

    assert marker.read_text(encoding="utf-8") == "keep"
    assert sorted(path.name for path in victim.iterdir()) == ["keep.txt"]


def test_work_dir_must_not_overlap_fixture(tmp_path: Path):
    fixture = _write_fixture(
        tmp_path / "fixture",
        {"alpha": "# Alpha widgets\n\nalpha body\n"},
        [_toy_task("t1", "widgets", ["alpha"])],
    )

    with pytest.raises(ValueError, match="must not overlap the fixture directory"):
        run_human_usefulness_benchmark(fixture, work_dir=fixture)


def test_tasks_require_source_relevant_ids(tmp_path: Path):
    tasks = json.loads((FIXTURE / "tasks.json").read_text(encoding="utf-8"))
    del tasks["tasks"][0]["source_relevant_ids"]
    fixture = tmp_path / "fixture"
    fixture.mkdir()
    (fixture / "tasks.json").write_text(json.dumps(tasks), encoding="utf-8")

    with pytest.raises(ValueError, match="needs source_relevant_ids"):
        load_fixed_tasks(fixture)


def test_source_relevant_ids_must_be_non_empty_strings(tmp_path: Path):
    tasks = json.loads((FIXTURE / "tasks.json").read_text(encoding="utf-8"))
    tasks["tasks"][0]["source_relevant_ids"] = [""]
    fixture = tmp_path / "fixture"
    fixture.mkdir()
    (fixture / "tasks.json").write_text(json.dumps(tasks), encoding="utf-8")

    with pytest.raises(ValueError, match="source_relevant_ids"):
        load_fixed_tasks(fixture)


def test_source_relevant_ids_must_be_a_non_empty_list(tmp_path: Path):
    tasks = json.loads((FIXTURE / "tasks.json").read_text(encoding="utf-8"))
    tasks["tasks"][0]["source_relevant_ids"] = []
    fixture = tmp_path / "fixture"
    fixture.mkdir()
    (fixture / "tasks.json").write_text(json.dumps(tasks), encoding="utf-8")

    with pytest.raises(ValueError, match="needs source_relevant_ids"):
        load_fixed_tasks(fixture)


def test_benchmark_module_is_not_referenced_by_shipped_package():
    package_dir = REPO_ROOT / "src" / "episodic"

    assert not (package_dir / "human_usefulness.py").exists()
    for path in sorted(package_dir.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        assert "human_usefulness" not in text
        assert "human-usefulness" not in text


def test_bm25_full_text_ranks_rare_term_above_common_term():
    documents = {
        "alpha": "# Alpha\n\nrare common\n",
        "beta": "# Beta\n\ncommon\n",
        "gamma": "# Gamma\n\ncommon\n",
        "delta": "# Delta\n\ncommon\n",
    }

    ranked = bm25_full_text(documents, "rare common")

    assert ranked[0] == "alpha"
    assert ranked == bm25_full_text(documents, "rare common")


def test_bm25_full_text_matches_hyphenated_and_slashed_question_terms():
    documents = {
        "alpha": "# Alpha\n\nopenai compatible api rollback procedure\n",
        "beta": "# Beta\n\nunrelated body\n",
    }

    ranked = bm25_full_text(documents, "openai-compatible flip/rollback")

    assert ranked == ["alpha"]


def test_bm25_full_text_breaks_ties_by_doc_id_deterministically():
    documents = {"zeta": "# Same\n\nshared\n", "alpha": "# Same\n\nshared\n"}

    first = bm25_full_text(documents, "shared")
    second = bm25_full_text(documents, "shared")

    assert first == ["alpha", "zeta"]
    assert first == second


def test_hot_label_keyword_matches_only_hot_label_text():
    labels = {
        "alpha": ("Alpha Widgets",),
        "beta": ("Beta Gadgets", "Gadget Details"),
        "gamma": ("Gamma",),
    }

    assert hot_label_keyword(labels, "widgets") == ["alpha"]
    assert hot_label_keyword(labels, "details") == ["beta"]
    assert hot_label_keyword(labels, "body") == []


def test_hot_label_keyword_matches_canonical_question_terms_and_word_boundaries():
    labels = {
        "alpha": ("Widget",),
        "beta": ("Widgets",),
        "gamma": ("a widget",),
    }

    assert hot_label_keyword(labels, "A WIDGET?") == ["alpha", "gamma"]
    assert hot_label_keyword(labels, "widgets") == ["beta"]
    assert hot_label_keyword(labels, "a") == []


def test_hot_label_keyword_ignores_cold_body_text(tmp_path: Path):
    fixture = _write_fixture(
        tmp_path / "fixture",
        {
            "alpha": "# Alpha\n\nwidgets appear only in this cold body\n",
            "beta": "# Beta Widgets\n\nplain body\n",
        },
        [_toy_task("t1", "widgets", ["beta"])],
    )

    report = run_human_usefulness_benchmark(fixture, work_dir=tmp_path / "work")

    bm25_row = report["baselines"]["bm25_full_text"]["results"][0]
    hot_row = report["baselines"]["hot_label_keyword"]["results"][0]
    assert "alpha" in bm25_row["ranked_doc_ids"]
    assert hot_row["ranked_doc_ids"] == ["beta"]


BASELINE_AGGREGATE_KEYS = {
    "relevance",
    "completeness",
    "recall_at_1",
    "recall_at_5",
    "recall_at_20",
    "unnecessary_context",
    "tasks",
    "latency_ms",
}
BASELINE_RESULT_KEYS = {
    "id",
    "dataset",
    "relevant_doc_ids",
    "ranked_doc_ids",
    "relevance",
    "completeness",
    "recall_at_1",
    "recall_at_5",
    "recall_at_20",
    "unnecessary_context",
}
EXPECTED_TASKS_PER_DATASET = {
    "isaacus/legal-rag-bench": 3,
    "reglab/housing_qa": 1,
    "reglab/barexam_qa": 2,
    "onyx-dot-app/EnterpriseRAG-Bench": 5,
}


def test_benchmark_report_includes_baseline_structure(tmp_path: Path):
    report = run_human_usefulness_benchmark(FIXTURE, work_dir=tmp_path / "work")

    assert set(report["baselines"]) == set(BASELINE_NAMES)
    for name in BASELINE_NAMES:
        baseline = report["baselines"][name]
        assert set(baseline) == {"aggregates", "results"}
        assert set(baseline["aggregates"]) == set(EXPECTED_TASKS_PER_DATASET)
        for dataset, aggregate in baseline["aggregates"].items():
            assert set(aggregate) == BASELINE_AGGREGATE_KEYS
            assert aggregate["tasks"] == EXPECTED_TASKS_PER_DATASET[dataset]
            for key in ("relevance", "completeness", "recall_at_1", "recall_at_5", "recall_at_20"):
                assert 0.0 <= aggregate[key] <= 1.0
            assert aggregate["unnecessary_context"] >= 0.0
            assert aggregate["latency_ms"]["p50"] >= 0.0
            assert aggregate["latency_ms"]["p95"] >= aggregate["latency_ms"]["p50"]
        assert len(baseline["results"]) == 11
        for row in baseline["results"]:
            assert set(row) == BASELINE_RESULT_KEYS
            assert row["ranked_doc_ids"]
            for key in ("relevance", "completeness", "recall_at_1", "recall_at_5", "recall_at_20"):
                assert 0.0 <= row[key] <= 1.0


def test_fixture_baselines_find_every_expected_document(tmp_path: Path):
    report = run_human_usefulness_benchmark(FIXTURE, work_dir=tmp_path / "work")

    for name in BASELINE_NAMES:
        for aggregate in report["baselines"][name]["aggregates"].values():
            assert aggregate["completeness"] == 1.0


def test_report_bm25_baseline_matches_public_bm25_helper(tmp_path: Path):
    docs = {
        "alpha": "# Alpha widgets\n\nalpha body\n",
        "beta": "# Beta gadgets\n\nbeta gadgets body\n",
    }
    tasks = [
        _toy_task("t1", "widgets", ["alpha"]),
        _toy_task("t2", "gadgets body", ["beta"]),
    ]
    fixture = _write_fixture(tmp_path / "fixture", docs, tasks)

    report = run_human_usefulness_benchmark(fixture, work_dir=tmp_path / "work")

    baseline = report["baselines"][BASELINE_BM25_FULL_TEXT]["results"]
    for task, row in zip(tasks, baseline):
        assert row["ranked_doc_ids"] == bm25_full_text(docs, str(task["question"]))


def test_fixture_bm25_ranks_at_least_as_well_as_episodic_at_rank_one(tmp_path: Path):
    report = run_human_usefulness_benchmark(FIXTURE, work_dir=tmp_path / "work")

    for dataset, aggregate in report["aggregates"].items():
        bm25 = report["baselines"]["bm25_full_text"]["aggregates"][dataset]
        assert bm25["recall_at_1"] >= aggregate["recall_at_1"]


@pytest.mark.benchmark
def test_benchmark_scale_with_distractor_documents_meets_latency_bar(tmp_path: Path):
    fixture = tmp_path / "fixture"
    shutil.copytree(FIXTURE, fixture)
    corpus_root = fixture / "corpus"
    for corpus_dir in sorted(path for path in corpus_root.iterdir() if path.is_dir()):
        for index in range(1500):
            (corpus_dir / f"zzq{index:05d}.md").write_text(
                f"# zzq{index:05d}\n\nzzq filler {index}\n",
                encoding="utf-8",
            )

    report = run_human_usefulness_benchmark(fixture, work_dir=tmp_path / "work")

    assert report["passed"] is True
    assert report["tasks"] == 11
    assert report["documents"] == 54 + 4 * 1500
    for dataset, aggregate in report["aggregates"].items():
        assert aggregate["passed"] is True
        assert aggregate["completeness"] == 1.0
        assert aggregate["evidence_quality"] == 1.0
        assert aggregate["latency_ms"]["p95"] < 1000.0
    for name in BASELINE_NAMES:
        for aggregate in report["baselines"][name]["aggregates"].values():
            assert aggregate["completeness"] == 1.0
