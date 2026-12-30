import json
import shutil
import socket
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from benchmarks.open_rag_bench import (
    load_open_rag_slice,
    render_document_markdown,
    resolve_open_rag_bench_env,
    run_open_rag_bench,
)
from episodic.graph import registry_path

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "open_rag_bench"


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
