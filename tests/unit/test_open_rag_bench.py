import shutil
import socket
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from benchmarks.open_rag_bench import load_open_rag_slice, run_open_rag_bench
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
    assert sorted(path.name for path in (work / "corpus").glob("*.md")) == [
        "doc-cooking.md",
        "doc-gardening.md",
        "doc-quantum.md",
    ]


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
