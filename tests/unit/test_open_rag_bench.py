import json
import math
import shutil
import socket
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from benchmarks.open_rag_bench import (
    load_open_rag_slice,
    measure_open_rag_bench_recall,
    render_document_markdown,
    resolve_open_rag_bench_env,
    run_open_rag_bench,
)
from episodic.graph import registry_path
from episodic.search.context import (
    ALGORITHMIC_WALK,
    SYSTEM_ONE_HOP_CHOICE,
    HopDecision,
)

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "open_rag_bench"


class _StopAdapter:
    def __init__(self) -> None:
        self.calls = 0

    def choose(self, node_id, question, choices):
        self.calls += 1
        return HopDecision(probabilities={}, stop_score=1.0)


def test_default_run_and_measurement_record_algorithmic_walk(tmp_path: Path):
    dataset = _write_synthetic_recall_dataset(tmp_path / "dataset")

    run_report = run_open_rag_bench(FIXTURE, revision="fixture-v1", work_dir=tmp_path / "run-work")
    measure_report = measure_open_rag_bench_recall(
        dataset,
        revision="fixture-v1",
        work_dir=tmp_path / "measure-work",
        question_count=3,
        extra_document_count=2,
    )

    assert run_report["strategy"] == ALGORITHMIC_WALK
    assert measure_report["strategy"] == ALGORITHMIC_WALK


def test_run_with_adapter_uses_system_one_hop_choice(tmp_path: Path):
    adapter = _StopAdapter()

    report = run_open_rag_bench(
        FIXTURE,
        revision="fixture-v1",
        work_dir=tmp_path / "work",
        adapter=adapter,
    )

    assert report["strategy"] == SYSTEM_ONE_HOP_CHOICE
    assert report["mean_recall"] == pytest.approx(0.5)
    assert adapter.calls == len(report["results"])


def test_recall_measurement_with_adapter_uses_system_one_hop_choice(tmp_path: Path):
    dataset = _write_synthetic_recall_dataset(tmp_path / "dataset")
    adapter = _StopAdapter()

    report = measure_open_rag_bench_recall(
        dataset,
        revision="fixture-v1",
        work_dir=tmp_path / "work",
        question_count=3,
        extra_document_count=2,
        adapter=adapter,
    )

    assert report["strategy"] == SYSTEM_ONE_HOP_CHOICE
    assert report["product"]["recall_at_1"] == pytest.approx(1 / 3)
    assert report["product"]["recall_at_5"] == pytest.approx(2 / 3)
    assert report["product"]["recall_at_20"] == pytest.approx(2 / 3)
    assert adapter.calls == len(report["results"]) * 2  # warm-up + timed pass per result


class _BindingAdapter:
    def __init__(self) -> None:
        self.events: list[tuple[str, object]] = []

    def bind_graph(self, graph) -> None:
        self.events.append(("bind", graph))

    def choose(self, node_id, question, choices):
        self.events.append(("choose", node_id))
        return HopDecision(probabilities={}, stop_score=1.0)


def test_run_binds_compiled_graph_to_adapter_before_search(tmp_path: Path):
    adapter = _BindingAdapter()

    report = run_open_rag_bench(
        FIXTURE,
        revision="fixture-v1",
        work_dir=tmp_path / "work",
        adapter=adapter,
    )

    binds = [graph for kind, graph in adapter.events if kind == "bind"]
    assert report["strategy"] == SYSTEM_ONE_HOP_CHOICE
    assert len(binds) == 1
    assert adapter.events[0][0] == "bind"
    source_paths = {
        node.provenance_ref.source_path for node in binds[0].nodes.values()
    }
    assert any(path.endswith("doc-quantum.md") for path in source_paths)
    assert any(kind == "choose" for kind, _ in adapter.events)


def test_recall_measurement_binds_compiled_graph_to_adapter_before_search(
    tmp_path: Path,
):
    dataset = _write_synthetic_recall_dataset(tmp_path / "dataset")
    adapter = _BindingAdapter()

    report = measure_open_rag_bench_recall(
        dataset,
        revision="fixture-v1",
        work_dir=tmp_path / "work",
        question_count=3,
        extra_document_count=2,
        adapter=adapter,
    )

    binds = [graph for kind, graph in adapter.events if kind == "bind"]
    assert report["strategy"] == SYSTEM_ONE_HOP_CHOICE
    assert len(binds) == 1
    assert adapter.events[0][0] == "bind"
    source_paths = {
        node.provenance_ref.source_path for node in binds[0].nodes.values()
    }
    assert any(path.endswith("doc-gold-one.md") for path in source_paths)
    assert any(path.endswith("doc-extra-one.md") for path in source_paths)
    assert any(kind == "choose" for kind, _ in adapter.events)


def _assert_latency_report(latency_ms: dict[str, float]) -> None:
    assert set(latency_ms) == {"p50", "p95"}
    for value in latency_ms.values():
        assert isinstance(value, (int, float)) and not isinstance(value, bool)
        assert math.isfinite(value) and value >= 0
    assert latency_ms["p50"] <= latency_ms["p95"]


def test_fixture_recall_is_scored_from_ranked_documents(tmp_path: Path):
    report = run_open_rag_bench(FIXTURE, revision="fixture-v1", work_dir=tmp_path / "work")

    assert report["dataset"] == "vectara/open_ragbench"
    assert report["revision"] == "fixture-v1"
    assert report["mean_recall"] == pytest.approx(0.5)

    results = {row["question_id"]: row for row in report["results"]}
    assert set(results) == {"q-quantum", "q-exoplanet", "q-garden"}

    ranked = results["q-quantum"]
    assert ranked["question"] == "How do surface codes correct quantum errors?"
    assert ranked["relevant_doc_ids"] == ["doc-quantum"]
    assert ranked["ranked_doc_ids"] == ["doc-quantum"]
    assert ranked["recall"] == 1.0

    missing = results["q-exoplanet"]
    assert missing["relevant_doc_ids"] == ["doc-exoplanet"]
    assert missing["ranked_doc_ids"] == []
    assert missing["recall"] == 0.0

    partial = results["q-garden"]
    assert partial["relevant_doc_ids"] == ["doc-gardening", "doc-cooking"]
    assert partial["ranked_doc_ids"] == ["doc-gardening"]
    assert partial["recall"] == 0.5


def test_fixture_driver_runs_without_network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def blocked(*args, **kwargs):
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)

    report = run_open_rag_bench(FIXTURE, revision="offline", work_dir=tmp_path / "offline")

    assert report["dataset"] == "vectara/open_ragbench"
    assert report["mean_recall"] == pytest.approx(0.5)


def test_dataset_root_with_pdf_arxiv_slice_is_accepted(tmp_path: Path):
    root = tmp_path / "dataset"
    nested = root / "pdf" / "arxiv"
    nested.mkdir(parents=True)
    shutil.copytree(FIXTURE, nested, dirs_exist_ok=True)

    report = run_open_rag_bench(root, revision="root-layout", work_dir=tmp_path / "work")

    assert report["revision"] == "root-layout"
    assert report["mean_recall"] == pytest.approx(0.5)


def test_driver_writes_only_inside_the_work_dir(tmp_path: Path):
    registry = registry_path()
    before = registry.read_bytes() if registry.is_file() else None
    work = tmp_path / "work"

    report = run_open_rag_bench(FIXTURE, revision="isolated", work_dir=work)

    assert report["mean_recall"] == pytest.approx(0.5)
    assert (registry.read_bytes() if registry.is_file() else None) == before
    assert sorted(path.name for path in (work / "open_rag_bench" / "corpus").glob("*.md")) == [
        "doc-cooking.md",
        "doc-gardening.md",
        "doc-quantum.md",
    ]


def test_work_dir_never_overwrites_existing_corpus_or_dataset(tmp_path: Path):
    work = tmp_path / "work"
    (work / "corpus").mkdir(parents=True)
    keep = work / "corpus" / "keep.json"
    keep.write_text("{}", encoding="utf-8")
    slice_dir = tmp_path / "slice"
    shutil.copytree(FIXTURE, slice_dir)

    report = run_open_rag_bench(FIXTURE, revision="safe", work_dir=work)

    assert report["mean_recall"] == pytest.approx(0.5)
    assert keep.read_text(encoding="utf-8") == "{}"
    with pytest.raises(ValueError, match="must not overlap the dataset directory"):
        run_open_rag_bench(slice_dir, revision="safe", work_dir=slice_dir)
    assert sorted(path.name for path in (slice_dir / "corpus").iterdir()) == [
        "doc-cooking.json",
        "doc-gardening.json",
        "doc-quantum.json",
    ]


def test_multiline_document_title_renders_as_one_markdown_heading(tmp_path: Path):
    slice_dir = tmp_path / "slice"
    shutil.copytree(FIXTURE, slice_dir)
    quantum = slice_dir / "corpus" / "doc-quantum.json"
    record = json.loads(quantum.read_text(encoding="utf-8"))
    record["title"] = "Quantum Error Correction\n  for Surface Codes"
    quantum.write_text(json.dumps(record), encoding="utf-8")

    slice_ = load_open_rag_slice(slice_dir)
    document = next(item for item in slice_.documents if item.id == "doc-quantum")

    assert document.title == "Quantum Error Correction for Surface Codes"
    assert render_document_markdown(document).splitlines()[0] == "# Quantum Error Correction for Surface Codes"


def test_loader_rejects_missing_and_malformed_files(tmp_path: Path):
    with pytest.raises(FileNotFoundError, match="dataset directory"):
        load_open_rag_slice(tmp_path / "absent")

    slice_dir = tmp_path / "slice"
    shutil.copytree(FIXTURE, slice_dir)
    (slice_dir / "queries.json").write_text("", encoding="utf-8")
    with pytest.raises(ValueError, match="queries.json is empty"):
        load_open_rag_slice(slice_dir)

    (slice_dir / "queries.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="queries.json is not valid JSON"):
        load_open_rag_slice(slice_dir)

    shutil.copy(FIXTURE / "queries.json", slice_dir / "queries.json")
    (slice_dir / "qrels.json").write_text('{"q-quantum": {"section_id": 1}}', encoding="utf-8")
    with pytest.raises(ValueError, match="needs a doc_id"):
        load_open_rag_slice(slice_dir)

    shutil.copy(FIXTURE / "qrels.json", slice_dir / "qrels.json")
    (slice_dir / "answers.json").unlink()
    (slice_dir / "qrels.json").write_text('{"q-quantum": {"doc_id": "doc-quantum"}}', encoding="utf-8")
    with pytest.raises(ValueError, match="qrels missing for query: q-exoplanet"):
        load_open_rag_slice(slice_dir)


def test_opt_in_gate_reports_missing_dataset_dir(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("EPISODIC_OPEN_RAG_BENCH_DIR", raising=False)
    monkeypatch.delenv("EPISODIC_OPEN_RAG_BENCH_REVISION", raising=False)
    env = resolve_open_rag_bench_env()
    assert env.dataset_dir is None
    assert env.revision is None

    monkeypatch.setenv("EPISODIC_OPEN_RAG_BENCH_DIR", "   ")
    monkeypatch.setenv("EPISODIC_OPEN_RAG_BENCH_REVISION", "")
    env = resolve_open_rag_bench_env()
    assert env.dataset_dir is None
    assert env.revision is None


def test_loader_exposes_question_text():
    slice_ = load_open_rag_slice(FIXTURE)

    by_id = {question.id: question for question in slice_.questions}
    assert by_id["q-quantum"].question == "How do surface codes correct quantum errors?"
    assert by_id["q-quantum"].relevant_doc_ids == ("doc-quantum",)


def test_opt_in_gate_resolves_local_dataset_dir_and_revision(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    dataset = tmp_path / "open_ragbench"
    monkeypatch.setenv("EPISODIC_OPEN_RAG_BENCH_DIR", str(dataset))
    monkeypatch.setenv("EPISODIC_OPEN_RAG_BENCH_REVISION", "hf-sha")

    env = resolve_open_rag_bench_env()

    assert env.dataset_dir == dataset
    assert env.revision == "hf-sha"


def test_opt_in_gate_resolves_optional_limit(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("EPISODIC_OPEN_RAG_BENCH_LIMIT", raising=False)
    assert resolve_open_rag_bench_env().limit is None

    monkeypatch.setenv("EPISODIC_OPEN_RAG_BENCH_LIMIT", "   ")
    assert resolve_open_rag_bench_env().limit is None

    monkeypatch.setenv("EPISODIC_OPEN_RAG_BENCH_LIMIT", "5")
    assert resolve_open_rag_bench_env().limit == 5


@pytest.mark.parametrize("bad_limit", ["0", "-1", "abc", "2.5", "true"])
def test_opt_in_gate_rejects_invalid_limit(monkeypatch: pytest.MonkeyPatch, bad_limit: str):
    monkeypatch.setenv("EPISODIC_OPEN_RAG_BENCH_LIMIT", bad_limit)

    with pytest.raises(ValueError, match="positive integer"):
        resolve_open_rag_bench_env()


def test_report_records_dataset_and_revision_from_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("EPISODIC_OPEN_RAG_BENCH_REVISION", "env-sha")

    report = run_open_rag_bench(FIXTURE, work_dir=tmp_path / "work")

    assert report["dataset"] == "vectara/open_ragbench"
    assert report["revision"] == "env-sha"


def test_report_revision_argument_wins_over_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("EPISODIC_OPEN_RAG_BENCH_REVISION", "env-sha")

    report = run_open_rag_bench(FIXTURE, revision="arg-sha", work_dir=tmp_path / "work")

    assert report["dataset"] == "vectara/open_ragbench"
    assert report["revision"] == "arg-sha"


def test_report_revision_defaults_to_unknown_without_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.delenv("EPISODIC_OPEN_RAG_BENCH_REVISION", raising=False)

    report = run_open_rag_bench(FIXTURE, work_dir=tmp_path / "work")

    assert report["revision"] == "unknown"


def test_limit_bounds_questions_to_positive_slice(tmp_path: Path):
    report = run_open_rag_bench(FIXTURE, revision="limited", limit=1, work_dir=tmp_path / "work")

    assert len(report["results"]) == 1
    assert report["results"][0]["question_id"] == "q-quantum"
    assert report["dataset"] == "vectara/open_ragbench"


@pytest.mark.parametrize("bad_limit", [0, -1, True, "2", 1.5])
def test_limit_rejects_non_positive_integer(tmp_path: Path, bad_limit):
    with pytest.raises(ValueError, match="positive integer"):
        run_open_rag_bench(FIXTURE, limit=bad_limit, work_dir=tmp_path / "work")


@pytest.mark.open_rag_bench
def test_opt_in_local_open_rag_bench_run(tmp_path: Path):
    env = resolve_open_rag_bench_env()
    if env.dataset_dir is None:
        pytest.skip(
            "set EPISODIC_OPEN_RAG_BENCH_DIR to a local copy of vectara/open_ragbench "
            "(dataset root or pdf/arxiv) to run the full Open RAG Bench benchmark; "
            "optionally set EPISODIC_OPEN_RAG_BENCH_REVISION and "
            "EPISODIC_OPEN_RAG_BENCH_LIMIT to throttle a full run"
        )

    report = run_open_rag_bench(
        env.dataset_dir, revision=env.revision, work_dir=tmp_path / "work", limit=env.limit
    )

    assert report["dataset"] == "vectara/open_ragbench"
    assert report["revision"] == (env.revision or "unknown")
    assert report["results"]
    if env.limit is not None:
        assert len(report["results"]) <= env.limit


def _write_recall_dataset(
    root: Path,
    *,
    queries: dict,
    qrels: dict,
    pdf_urls: dict,
    documents: dict,
) -> Path:
    slice_root = root / "pdf" / "arxiv"
    corpus = slice_root / "corpus"
    corpus.mkdir(parents=True)
    (slice_root / "queries.json").write_text(json.dumps(queries), encoding="utf-8")
    (slice_root / "qrels.json").write_text(json.dumps(qrels), encoding="utf-8")
    (slice_root / "pdf_urls.json").write_text(json.dumps(pdf_urls), encoding="utf-8")
    for doc_id, record in documents.items():
        (corpus / f"{doc_id}.json").write_text(json.dumps(record), encoding="utf-8")
    return root


def _write_synthetic_recall_dataset(root: Path) -> Path:
    queries = {
        "q-02": {"query": "alpha beta", "type": "abstractive", "source": "text"},
        "q-00": {"query": "ignored image query", "type": "extractive", "source": "text-image"},
        "q-03": {"query": "hiddenneedle tunnel", "type": "extractive", "source": "text"},
        "q-01": {"query": "gamma delta", "type": "abstractive", "source": "text"},
    }
    qrels = {
        "q-00": {"doc_id": "doc-ignored", "section_id": 0},
        "q-01": {"doc_id": "doc-gold-one", "section_id": 0},
        "q-02": {"doc_id": "doc-gold-two", "section_id": 0},
        "q-03": {"doc_id": "doc-gold-three", "section_id": 0},
    }
    pdf_urls = {
        "doc-extra-one": "https://example.invalid/doc-extra-one",
        "doc-gold-one": "https://example.invalid/doc-gold-one",
        "doc-extra-two": "https://example.invalid/doc-extra-two",
        "doc-extra-three": "https://example.invalid/doc-extra-three",
        "doc-gold-two": "https://example.invalid/doc-gold-two",
        "doc-gold-three": "https://example.invalid/doc-gold-three",
    }
    documents = {
        "doc-gold-one": {
            "id": "doc-gold-one",
            "title": "Gamma Delta Study",
            "sections": [{"text": "#### Overview\n\ngamma delta analysis", "tables": {}, "images": {}}],
        },
        "doc-gold-two": {
            "id": "doc-gold-two",
            "title": "Alpha Notes",
            "sections": [{"text": "#### Alpha Notes\n\nalpha beta details", "tables": {}, "images": {}}],
        },
        "doc-gold-three": {
            "id": "doc-gold-three",
            "title": "Opaque Manuscript",
            "sections": [
                {
                    "text": "#### Exposure\n\nThe hiddenneedle and tunnel are discussed here.",
                    "tables": {},
                    "images": {},
                }
            ],
        },
        "doc-extra-one": {
            "id": "doc-extra-one",
            "title": "Alpha Beta Handbook",
            "sections": [{"text": "#### Intro\n\nunrelated narrative", "tables": {}, "images": {}}],
        },
        "doc-extra-two": {
            "id": "doc-extra-two",
            "title": "Unrelated Extra",
            "sections": [{"text": "#### Notes\n\nnothing relevant", "tables": {}, "images": {}}],
        },
        "doc-extra-three": {
            "id": "doc-extra-three",
            "title": "Never Selected",
            "sections": [{"text": "#### Notes\n\nnot part of the slice", "tables": {}, "images": {}}],
        },
        "doc-ignored": {
            "id": "doc-ignored",
            "title": "Ignored Source",
            "sections": [{"text": "#### Notes\n\nnot in qrels tests", "tables": {}, "images": {}}],
        },
    }
    return _write_recall_dataset(
        root, queries=queries, qrels=qrels, pdf_urls=pdf_urls, documents=documents
    )


def test_recall_measurement_selects_slice_and_scores_product_ranked_documents(tmp_path: Path):
    dataset = _write_synthetic_recall_dataset(tmp_path / "dataset")

    report = measure_open_rag_bench_recall(
        dataset,
        revision="fixture-v1",
        work_dir=tmp_path / "work",
        question_count=3,
        extra_document_count=2,
    )

    assert report["dataset"] == "vectara/open_ragbench"
    assert report["revision"] == "fixture-v1"
    assert report["questions"] == 3
    assert report["documents"] == 5
    assert report["product"]["recall_at_1"] == pytest.approx(1 / 3)
    assert report["product"]["recall_at_5"] == pytest.approx(2 / 3)
    assert report["product"]["recall_at_20"] == pytest.approx(2 / 3)
    assert [row["question_id"] for row in report["results"]] == ["q-01", "q-02", "q-03"]
    by_id = {row["question_id"]: row for row in report["results"]}
    assert by_id["q-01"]["relevant_doc_ids"] == ["doc-gold-one"]
    assert by_id["q-01"]["product"] == {"at_1": True, "at_5": True, "at_20": True}
    assert by_id["q-02"]["relevant_doc_ids"] == ["doc-gold-two"]
    assert by_id["q-02"]["product"] == {"at_1": False, "at_5": True, "at_20": True}
    assert by_id["q-03"]["relevant_doc_ids"] == ["doc-gold-three"]
    assert by_id["q-03"]["product"] == {"at_1": False, "at_5": False, "at_20": False}
    _assert_latency_report(report["latency_ms"])
    rendered = sorted(
        path.name for path in (tmp_path / "work" / "open_rag_bench" / "corpus").glob("*.md")
    )
    assert rendered == [
        "doc-extra-one.md",
        "doc-extra-two.md",
        "doc-gold-one.md",
        "doc-gold-three.md",
        "doc-gold-two.md",
    ]


def test_recall_measurement_cold_text_diagnostic_scores_section_bodies(tmp_path: Path):
    dataset = _write_synthetic_recall_dataset(tmp_path / "dataset")

    report = measure_open_rag_bench_recall(
        dataset,
        revision="fixture-v1",
        work_dir=tmp_path / "work",
        question_count=3,
        extra_document_count=2,
    )

    assert report["product"]["recall_at_1"] == pytest.approx(1 / 3)
    assert report["cold_text"]["recall_at_1"] == pytest.approx(1.0)
    assert report["cold_text"]["recall_at_5"] == pytest.approx(1.0)
    assert report["cold_text"]["recall_at_20"] == pytest.approx(1.0)
    assert report["cold_text"]["recall_at_1"] > report["product"]["recall_at_1"]
    by_id = {row["question_id"]: row for row in report["results"]}
    assert by_id["q-03"]["product"] == {"at_1": False, "at_5": False, "at_20": False}
    assert by_id["q-03"]["cold_text"]["at_20"] is True
    assert by_id["q-01"]["cold_text"] == {"at_1": True, "at_5": True, "at_20": True}


def test_recall_measurement_cold_text_uses_canonical_question_terms_and_word_boundaries(
    tmp_path: Path,
):
    dataset = _write_recall_dataset(
        tmp_path / "dataset",
        queries={
            "q-01": {"query": "CAT?", "type": "extractive", "source": "text"},
            "q-02": {"query": "mouse", "type": "extractive", "source": "text"},
        },
        qrels={
            "q-01": {"doc_id": "doc-a", "section_id": 0},
            "q-02": {"doc_id": "doc-b", "section_id": 0},
        },
        pdf_urls={
            "doc-a": "https://example.invalid/doc-a",
            "doc-b": "https://example.invalid/doc-b",
            "doc-c": "https://example.invalid/doc-c",
        },
        documents={
            "doc-a": {
                "id": "doc-a",
                "title": "Feline",
                "sections": [{"text": "feline animal", "tables": {}, "images": {}}],
            },
            "doc-b": {
                "id": "doc-b",
                "title": "Mouse",
                "sections": [{"text": "mouse facts", "tables": {}, "images": {}}],
            },
            "doc-c": {
                "id": "doc-c",
                "title": "Catalog",
                "sections": [{"text": "concatenate catalog", "tables": {}, "images": {}}],
            },
        },
    )

    report = measure_open_rag_bench_recall(
        dataset,
        revision="fixture-v1",
        work_dir=tmp_path / "work",
        question_count=2,
        extra_document_count=1,
    )

    by_id = {row["question_id"]: row for row in report["results"]}
    assert by_id["q-01"]["cold_text"] == {"at_1": False, "at_5": False, "at_20": False}
    assert by_id["q-02"]["cold_text"] == {"at_1": True, "at_5": True, "at_20": True}
    assert report["cold_text"]["recall_at_1"] == pytest.approx(0.5)


def test_recall_measurement_runs_without_network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def blocked(*args, **kwargs):
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)
    dataset = _write_synthetic_recall_dataset(tmp_path / "dataset")

    report = measure_open_rag_bench_recall(
        dataset,
        revision="offline",
        work_dir=tmp_path / "work",
        question_count=3,
        extra_document_count=2,
    )

    assert report["revision"] == "offline"
    assert report["questions"] == 3
    assert report["documents"] == 5
    assert report["cold_text"]["recall_at_1"] == pytest.approx(1.0)


@pytest.mark.parametrize("bad_count", [0, -1, True, "2", 1.5])
@pytest.mark.parametrize("key", ["question_count", "extra_document_count"])
def test_recall_measurement_rejects_non_positive_counts(tmp_path: Path, key: str, bad_count):
    dataset = _write_synthetic_recall_dataset(tmp_path / "dataset")

    with pytest.raises(ValueError, match="positive integer"):
        measure_open_rag_bench_recall(dataset, work_dir=tmp_path / "work", **{key: bad_count})


def test_recall_measurement_revision_comes_from_env_or_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    dataset = _write_synthetic_recall_dataset(tmp_path / "dataset")
    monkeypatch.setenv("EPISODIC_OPEN_RAG_BENCH_REVISION", "env-sha")
    report = measure_open_rag_bench_recall(
        dataset,
        work_dir=tmp_path / "from-env",
        question_count=1,
        extra_document_count=1,
    )
    assert report["revision"] == "env-sha"

    monkeypatch.delenv("EPISODIC_OPEN_RAG_BENCH_REVISION")
    report = measure_open_rag_bench_recall(
        dataset,
        work_dir=tmp_path / "unknown",
        question_count=1,
        extra_document_count=1,
    )
    assert report["revision"] == "unknown"


def _write_tied_recall_dataset(root: Path) -> Path:
    queries = {
        "q-01": {"query": "needle", "type": "extractive", "source": "text"},
        "q-02": {"query": "staple", "type": "extractive", "source": "text"},
    }
    qrels = {
        "q-01": {"doc_id": "doc-gold-a", "section_id": 0},
        "q-02": {"doc_id": "doc-gold-b", "section_id": 0},
    }
    pdf_urls = {
        "doc-gold-a": "https://example.invalid/doc-gold-a",
        "doc-gold-b": "https://example.invalid/doc-gold-b",
        "doc-extra-a": "https://example.invalid/doc-extra-a",
        "doc-extra-b": "https://example.invalid/doc-extra-b",
    }
    documents = {
        "doc-gold-a": {
            "id": "doc-gold-a",
            "title": "Needle Gold",
            "sections": [{"text": "#### Notes\n\nneedle body", "tables": {}, "images": {}}],
        },
        "doc-extra-a": {
            "id": "doc-extra-a",
            "title": "Needle Extra",
            "sections": [{"text": "#### Notes\n\nneedle body", "tables": {}, "images": {}}],
        },
        "doc-gold-b": {
            "id": "doc-gold-b",
            "title": "Staple Gold",
            "sections": [{"text": "#### Notes\n\nstaple body", "tables": {}, "images": {}}],
        },
        "doc-extra-b": {
            "id": "doc-extra-b",
            "title": "Staple Extra",
            "sections": [{"text": "#### Notes\n\nstaple body", "tables": {}, "images": {}}],
        },
    }
    return _write_recall_dataset(
        root, queries=queries, qrels=qrels, pdf_urls=pdf_urls, documents=documents
    )


def test_default_recall_measurement_is_reproducible_across_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    dataset = _write_tied_recall_dataset(tmp_path / "dataset")
    temp_root = tmp_path / "temp"
    temp_root.mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(temp_root))

    def forbid_random_temp_dir(*args, **kwargs):
        raise AssertionError(
            "default recall measurement must use a fixed work directory, not TemporaryDirectory"
        )

    monkeypatch.setattr(tempfile, "TemporaryDirectory", forbid_random_temp_dir)

    first = measure_open_rag_bench_recall(
        dataset,
        revision="fixture-v1",
        question_count=2,
        extra_document_count=2,
    )
    second = measure_open_rag_bench_recall(
        dataset,
        revision="fixture-v1",
        question_count=2,
        extra_document_count=2,
    )

    for key in ("dataset", "revision", "questions", "documents", "product", "cold_text", "results"):
        assert first[key] == second[key]


def test_concurrent_default_measurements_share_the_work_dir_safely(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    dataset = _write_tied_recall_dataset(tmp_path / "dataset")
    temp_root = tmp_path / "temp"
    temp_root.mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(temp_root))

    def run(_: int) -> dict:
        return measure_open_rag_bench_recall(
            dataset,
            revision="concurrent",
            question_count=2,
            extra_document_count=2,
        )

    with ThreadPoolExecutor(max_workers=3) as pool:
        reports = list(pool.map(run, range(3)))

    assert all(report["product"] == reports[0]["product"] for report in reports)
    assert all(report["results"] == reports[0]["results"] for report in reports)


def test_run_rejects_symlinked_runner_directory_without_touching_victim(tmp_path: Path):
    work = tmp_path / "work"
    work.mkdir()
    victim = tmp_path / "victim"
    victim.mkdir()
    marker = victim / "keep.txt"
    marker.write_text("keep", encoding="utf-8")
    (work / "open_rag_bench").symlink_to(victim, target_is_directory=True)

    with pytest.raises(ValueError, match="symlink"):
        run_open_rag_bench(FIXTURE, revision="unsafe", work_dir=work)

    assert marker.read_text(encoding="utf-8") == "keep"
    assert sorted(path.name for path in victim.iterdir()) == ["keep.txt"]


def test_recall_measurement_rejects_symlinked_runner_directory_without_touching_victim(
    tmp_path: Path,
):
    dataset = _write_synthetic_recall_dataset(tmp_path / "dataset")
    work = tmp_path / "work"
    work.mkdir()
    victim = tmp_path / "victim"
    victim.mkdir()
    marker = victim / "keep.txt"
    marker.write_text("keep", encoding="utf-8")
    (work / "open_rag_bench").symlink_to(victim, target_is_directory=True)

    with pytest.raises(ValueError, match="symlink"):
        measure_open_rag_bench_recall(
            dataset,
            revision="unsafe",
            work_dir=work,
            question_count=3,
            extra_document_count=2,
        )

    assert marker.read_text(encoding="utf-8") == "keep"
    assert sorted(path.name for path in victim.iterdir()) == ["keep.txt"]


def test_default_recall_measurement_rejects_symlinked_runner_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    dataset = _write_synthetic_recall_dataset(tmp_path / "dataset")
    temp_root = tmp_path / "temp"
    temp_root.mkdir()
    work_root = temp_root / "episodic-open-rag-bench-recall"
    work_root.mkdir()
    victim = tmp_path / "victim"
    victim.mkdir()
    marker = victim / "keep.txt"
    marker.write_text("keep", encoding="utf-8")
    (work_root / "open_rag_bench").symlink_to(victim, target_is_directory=True)
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(temp_root))

    with pytest.raises(ValueError, match="symlink"):
        measure_open_rag_bench_recall(
            dataset,
            revision="unsafe",
            question_count=3,
            extra_document_count=2,
        )

    assert marker.read_text(encoding="utf-8") == "keep"
    assert sorted(path.name for path in victim.iterdir()) == ["keep.txt"]


def test_loader_rejects_traversal_doc_id_in_qrels(tmp_path: Path):
    slice_dir = tmp_path / "slice"
    shutil.copytree(FIXTURE, slice_dir)
    qrels = json.loads((slice_dir / "qrels.json").read_text(encoding="utf-8"))
    qrels["q-quantum"]["doc_id"] = "../victim"
    (slice_dir / "qrels.json").write_text(json.dumps(qrels), encoding="utf-8")

    with pytest.raises(ValueError, match="document id"):
        load_open_rag_slice(slice_dir)


def test_loader_rejects_traversal_doc_id_in_queries_metadata(tmp_path: Path):
    slice_dir = tmp_path / "slice"
    shutil.copytree(FIXTURE, slice_dir)
    queries = json.loads((slice_dir / "queries.json").read_text(encoding="utf-8"))
    queries["q-quantum"]["doc_id"] = "../victim"
    (slice_dir / "queries.json").write_text(json.dumps(queries), encoding="utf-8")

    with pytest.raises(ValueError, match="document id"):
        load_open_rag_slice(slice_dir)


def test_loader_rejects_traversal_doc_id_in_corpus_metadata(tmp_path: Path):
    slice_dir = tmp_path / "slice"
    shutil.copytree(FIXTURE, slice_dir)
    corpus_doc = slice_dir / "corpus" / "doc-quantum.json"
    record = json.loads(corpus_doc.read_text(encoding="utf-8"))
    record["id"] = "../victim"
    corpus_doc.write_text(json.dumps(record), encoding="utf-8")

    with pytest.raises(ValueError, match="document id"):
        load_open_rag_slice(slice_dir)


def test_loader_rejects_corpus_file_resolving_outside_corpus_dir(tmp_path: Path):
    slice_dir = tmp_path / "slice"
    shutil.copytree(FIXTURE, slice_dir)
    outside = tmp_path / "outside.json"
    shutil.copy(slice_dir / "corpus" / "doc-quantum.json", outside)
    (slice_dir / "corpus" / "doc-quantum.json").unlink()
    (slice_dir / "corpus" / "doc-quantum.json").symlink_to(outside)

    with pytest.raises(ValueError, match="outside corpus"):
        load_open_rag_slice(slice_dir)


def test_recall_measurement_rejects_traversal_doc_id_before_reading_or_writing(tmp_path: Path):
    dataset = _write_synthetic_recall_dataset(tmp_path / "dataset")
    slice_root = dataset / "pdf" / "arxiv"
    outside_doc = slice_root / "victim.json"
    outside_doc.write_text("not json", encoding="utf-8")
    qrels = json.loads((slice_root / "qrels.json").read_text(encoding="utf-8"))
    qrels["q-01"]["doc_id"] = "../victim"
    (slice_root / "qrels.json").write_text(json.dumps(qrels), encoding="utf-8")
    work = tmp_path / "work"

    with pytest.raises(ValueError, match="document id"):
        measure_open_rag_bench_recall(
            dataset,
            revision="unsafe",
            work_dir=work,
            question_count=3,
            extra_document_count=2,
        )

    assert outside_doc.read_text(encoding="utf-8") == "not json"
    assert not (work / "open_rag_bench").exists()


def test_recall_measurement_rejects_traversal_doc_id_in_pdf_urls_before_reading_or_writing(
    tmp_path: Path,
):
    dataset = _write_synthetic_recall_dataset(tmp_path / "dataset")
    slice_root = dataset / "pdf" / "arxiv"
    pdf_urls = json.loads((slice_root / "pdf_urls.json").read_text(encoding="utf-8"))
    pdf_urls = {"../victim": "https://example.invalid/victim", **pdf_urls}
    (slice_root / "pdf_urls.json").write_text(json.dumps(pdf_urls), encoding="utf-8")
    work = tmp_path / "work"

    with pytest.raises(ValueError, match="document id"):
        measure_open_rag_bench_recall(
            dataset,
            revision="unsafe",
            work_dir=work,
            question_count=3,
            extra_document_count=2,
        )

    assert not (work / "open_rag_bench").exists()


def test_recall_measurement_rejects_selected_corpus_file_resolving_outside_corpus(
    tmp_path: Path,
):
    dataset = _write_synthetic_recall_dataset(tmp_path / "dataset")
    slice_root = dataset / "pdf" / "arxiv"
    corpus_doc = slice_root / "corpus" / "doc-gold-one.json"
    outside_doc = slice_root / "victim.json"
    shutil.copy(corpus_doc, outside_doc)
    corpus_doc.unlink()
    corpus_doc.symlink_to(outside_doc)
    work = tmp_path / "work"

    with pytest.raises(ValueError, match="outside corpus"):
        measure_open_rag_bench_recall(
            dataset,
            revision="unsafe",
            work_dir=work,
            question_count=3,
            extra_document_count=2,
        )

    assert not (work / "open_rag_bench").exists()


@pytest.mark.open_rag_bench
def test_opt_in_local_open_rag_bench_recall_measurement():
    env = resolve_open_rag_bench_env()
    if env.dataset_dir is None:
        pytest.skip(
            "set EPISODIC_OPEN_RAG_BENCH_DIR to a local copy of vectara/open_ragbench "
            "(dataset root or pdf/arxiv) to run the Open RAG Bench recall measurement; "
            "optionally set EPISODIC_OPEN_RAG_BENCH_REVISION"
        )

    report = measure_open_rag_bench_recall(
        env.dataset_dir,
        revision=env.revision,
    )
    print(json.dumps(report, indent=2))

    assert report["dataset"] == "vectara/open_ragbench"
    assert report["revision"] == (env.revision or "unknown")
    assert report["questions"] >= 1
    assert report["documents"] >= 1
    assert len(report["results"]) == report["questions"]
    for section in ("product", "cold_text"):
        scores = report[section]
        assert set(scores) == {"recall_at_1", "recall_at_5", "recall_at_20"}
        for value in scores.values():
            assert math.isfinite(value) and 0.0 <= value <= 1.0
        assert scores["recall_at_1"] <= scores["recall_at_5"] <= scores["recall_at_20"]
    _assert_latency_report(report["latency_ms"])


def test_loader_accepts_legitimate_document_id_with_double_dots(tmp_path: Path):
    slice_dir = tmp_path / "slice"
    shutil.copytree(FIXTURE, slice_dir)
    for path in (slice_dir / "queries.json", slice_dir / "qrels.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        text = json.dumps(data).replace("doc-quantum", "doc..quantum")
        path.write_text(text, encoding="utf-8")
    corpus_doc = slice_dir / "corpus" / "doc-quantum.json"
    record = json.loads(corpus_doc.read_text(encoding="utf-8"))
    record["id"] = "doc..quantum"
    corpus_doc.write_text(json.dumps(record), encoding="utf-8")

    slice_ = load_open_rag_slice(slice_dir)

    assert [document.id for document in slice_.documents] == [
        "doc-cooking",
        "doc-gardening",
        "doc..quantum",
    ]
