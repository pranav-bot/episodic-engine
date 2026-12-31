import json
import os
import statistics
import time
from pathlib import Path

import pytest

from episodic.graph import registry_path
from episodic.eval import ensure_eval_corpus, load_manifest
from episodic.model import MemoryGraph, node_id
from episodic.model.document import load_graph

# Soft ceiling documented in PERF.md. The measured median was 0.774 ms.
# Tighten it only after a new sample row in that file.
FIXTURE_INGEST_SECONDS = 1.0


def _fixture_corpus(tmp_path: Path) -> tuple[Path, Path, dict]:
    root = tmp_path / "corpus"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "a.md").write_text("# Alpha\n\nOne.\n", encoding="utf-8")
    (root / "docs" / "b.md").write_text("# Beta\n\nTwo.\n", encoding="utf-8")
    (root / "notes" / "c.md").parent.mkdir()
    (root / "notes" / "c.md").write_text("# Gamma\n\nThree.\n", encoding="utf-8")
    manifest = {
        "version": 1,
        "tasks": [
            {
                "id": "alpha",
                "question": "where is Alpha",
                "sources": [{"filename": "docs/a.md", "pages": [1]}],
            },
            {
                "id": "beta",
                "sources": [{"filename": "docs/b.md"}],
            },
            {
                "id": "gamma",
                "sources": [{"filename": "notes/c.md"}],
            },
        ],
    }
    versions = tmp_path / "versions"
    return root, versions, manifest


def test_ensure_eval_corpus_writes_version_and_resolves_tasks(tmp_path: Path):
    corpus_root, versions_dir, manifest = _fixture_corpus(tmp_path)
    registry = registry_path()
    before = registry.read_bytes() if registry.is_file() else None

    first = ensure_eval_corpus(corpus_root, manifest, versions_dir=versions_dir)

    graph_file = versions_dir / first.fingerprint / "graph.json"
    assert first.ingest_cost.model_calls == 0
    assert first.ingest_cost.markdown_files == 3
    assert first.ingest_cost.bytes_read > 0
    assert first.ingest_cost.hot_node_count == len(first.graph.nodes)
    assert first.graph.payloads == {}
    assert len(first.tasks) == 3
    assert all(task.sources[0].resolution != "unresolved" for task in first.tasks)
    assert (versions_dir / first.fingerprint / "manifest.json").is_file()
    assert (versions_dir / first.fingerprint / "resolved_tasks.json").is_file()
    cost_file = versions_dir / first.fingerprint / "ingest_cost.json"
    recorded = json.loads(cost_file.read_text(encoding="utf-8"))
    assert recorded["model_calls"] == 0
    assert recorded["seconds"] == first.ingest_cost.seconds
    assert 0 < recorded["seconds"] < FIXTURE_INGEST_SECONDS
    original = graph_file.read_bytes()

    second = ensure_eval_corpus(corpus_root, manifest, versions_dir=versions_dir)

    assert second.fingerprint == first.fingerprint
    assert graph_file.read_bytes() == original
    assert (registry.read_bytes() if registry.is_file() else None) == before


def test_ensure_eval_corpus_reuse_is_fast_on_unchanged_bytes(tmp_path: Path):
    corpus_root, versions_dir, manifest = _fixture_corpus(tmp_path)
    ensure_eval_corpus(corpus_root, manifest, versions_dir=versions_dir)
    timings = []
    for _ in range(5):
        started = time.perf_counter()
        ensure_eval_corpus(corpus_root, manifest, versions_dir=versions_dir)
        timings.append(time.perf_counter() - started)
    assert statistics.median(timings) < 0.05


def test_missing_fingerprint_fails_without_writing(tmp_path: Path):
    corpus_root, versions_dir, manifest = _fixture_corpus(tmp_path)

    with pytest.raises(ValueError, match="eval corpus version is not on disk"):
        ensure_eval_corpus(
            corpus_root,
            manifest,
            versions_dir=versions_dir,
            fingerprint="0" * 64,
        )

    assert not versions_dir.exists()


def test_manifest_change_writes_new_version_and_old_fingerprint_still_loads(tmp_path: Path):
    corpus_root, versions_dir, manifest = _fixture_corpus(tmp_path)
    original_manifest = load_manifest(manifest)
    first = ensure_eval_corpus(corpus_root, original_manifest, versions_dir=versions_dir)
    original = (versions_dir / first.fingerprint / "graph.json").read_bytes()

    smaller = {**manifest, "tasks": manifest["tasks"][:2]}
    second = ensure_eval_corpus(corpus_root, smaller, versions_dir=versions_dir)

    assert second.fingerprint != first.fingerprint
    assert (versions_dir / first.fingerprint / "graph.json").read_bytes() == original
    loaded = ensure_eval_corpus(
        corpus_root,
        original_manifest,
        versions_dir=versions_dir,
        fingerprint=first.fingerprint,
    )
    assert len(loaded.tasks) == 3


def test_body_edit_creates_a_new_version_with_new_payloads(tmp_path: Path):
    corpus_root, versions_dir, manifest = _fixture_corpus(tmp_path)
    first = ensure_eval_corpus(corpus_root, manifest, versions_dir=versions_dir)
    document_id = node_id("document", str((corpus_root / "docs" / "a.md").resolve()), "a.md")

    (corpus_root / "docs" / "a.md").write_text("# Alpha\n\nChanged body.\n", encoding="utf-8")
    second = ensure_eval_corpus(corpus_root, manifest, versions_dir=versions_dir)

    assert second.fingerprint != first.fingerprint
    _first_name, first_graph = load_graph(versions_dir / first.fingerprint / "graph.json")
    _second_name, second_graph = load_graph(versions_dir / second.fingerprint / "graph.json")
    assert first_graph.payloads[document_id] == b"# Alpha\n\nOne.\n"
    assert second_graph.payloads[document_id] == b"# Alpha\n\nChanged body.\n"


def test_renamed_markdown_file_creates_a_new_version(tmp_path: Path):
    corpus_root, versions_dir, manifest = _fixture_corpus(tmp_path)
    first = ensure_eval_corpus(corpus_root, manifest, versions_dir=versions_dir)

    (corpus_root / "docs" / "a.md").rename(corpus_root / "docs" / "renamed.md")
    manifest["tasks"][0]["sources"][0]["filename"] = "docs/renamed.md"
    second = ensure_eval_corpus(corpus_root, manifest, versions_dir=versions_dir)

    assert second.fingerprint != first.fingerprint
    assert (versions_dir / second.fingerprint / "graph.json").is_file()


def test_adding_an_empty_markdown_file_creates_a_new_version(tmp_path: Path):
    corpus_root, versions_dir, manifest = _fixture_corpus(tmp_path)
    first = ensure_eval_corpus(corpus_root, manifest, versions_dir=versions_dir)

    (corpus_root / "empty.md").write_text("", encoding="utf-8")
    second = ensure_eval_corpus(corpus_root, manifest, versions_dir=versions_dir)

    assert second.fingerprint != first.fingerprint
    assert (versions_dir / second.fingerprint / "graph.json").is_file()


def test_tampered_eval_version_fails_fingerprint_check_without_returning_graph(tmp_path: Path):
    corpus_root, versions_dir, manifest = _fixture_corpus(tmp_path)
    corpus = ensure_eval_corpus(corpus_root, manifest, versions_dir=versions_dir)
    document_id = node_id("document", str((corpus_root / "docs" / "a.md").resolve()), "a.md")
    payload = versions_dir / corpus.fingerprint / "payloads" / f"{document_id}.json"
    payload.write_text(json.dumps({"text": "# Alpha\n\nTampered.\n"}), encoding="utf-8")

    with pytest.raises(ValueError, match="fingerprint"):
        ensure_eval_corpus(
            corpus_root,
            manifest,
            versions_dir=versions_dir,
            fingerprint=corpus.fingerprint,
        )


def test_tampered_inline_payload_fails_fingerprint_check(tmp_path: Path):
    corpus_root, versions_dir, manifest = _fixture_corpus(tmp_path)
    corpus = ensure_eval_corpus(corpus_root, manifest, versions_dir=versions_dir)
    document_id = node_id("document", str((corpus_root / "docs" / "a.md").resolve()), "a.md")
    graph_path = versions_dir / corpus.fingerprint / "graph.json"
    document = json.loads(graph_path.read_text(encoding="utf-8"))
    document["payloads"] = {document_id: {"text": "# Alpha\n\nInline tamper.\n"}}
    graph_path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")

    with pytest.raises(ValueError, match="fingerprint"):
        ensure_eval_corpus(
            corpus_root,
            manifest,
            versions_dir=versions_dir,
            fingerprint=corpus.fingerprint,
        )


def test_ensure_eval_corpus_walks_tree_once_and_never_creates_markdown_file_stubs(
    monkeypatch, tmp_path: Path
):
    corpus_root, versions_dir, manifest = _fixture_corpus(tmp_path)
    scandir_calls: list[Path] = []
    original_scandir = os.scandir

    def counting_scandir(path):
        candidate = Path(path)
        if candidate == corpus_root or corpus_root in candidate.parents:
            scandir_calls.append(candidate)
        return original_scandir(path)

    md_stub_ids = {
        node_id("file", str(path.resolve()), path.name)
        for path in (corpus_root / "docs" / "a.md", corpus_root / "docs" / "b.md", corpus_root / "notes" / "c.md")
    }
    added_ids: list[str] = []
    removed_ids: list[str] = []
    original_add = MemoryGraph.add_node
    original_remove = MemoryGraph.remove_node

    def tracking_add(self, node):
        added_ids.append(node.id)
        return original_add(self, node)

    def tracking_remove(self, node_id):
        removed_ids.append(node_id)
        return original_remove(self, node_id)

    monkeypatch.setattr("episodic.ingest.folder.os.scandir", counting_scandir)
    monkeypatch.setattr(MemoryGraph, "add_node", tracking_add)
    monkeypatch.setattr(MemoryGraph, "remove_node", tracking_remove)

    corpus = ensure_eval_corpus(corpus_root, manifest, versions_dir=versions_dir)

    assert scandir_calls == [corpus_root, corpus_root / "docs", corpus_root / "notes"]
    assert md_stub_ids.isdisjoint(added_ids)
    assert md_stub_ids.isdisjoint(removed_ids)
    assert corpus.ingest_cost.model_calls == 0
    assert corpus.graph.payloads == {}


def test_ensure_eval_corpus_skips_symlinked_markdown_and_directories(tmp_path: Path):
    root = tmp_path / "corpus"
    root.mkdir()
    (root / "inside.md").write_text("# Inside\n\nBody.\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_note = outside / "secret.md"
    outside_note.write_text("# Secret\n\nOutside.\n", encoding="utf-8")
    (root / "escaped.md").symlink_to(outside_note)
    (root / "vendor").symlink_to(outside, target_is_directory=True)
    manifest = {
        "version": 1,
        "tasks": [{"id": "inside", "sources": [{"filename": "inside.md"}]}],
    }

    corpus = ensure_eval_corpus(root, manifest, versions_dir=tmp_path / "versions")

    assert corpus.ingest_cost.markdown_files == 1
    assert corpus.ingest_cost.model_calls == 0
    assert all(
        Path(node.provenance_ref.source_path).is_relative_to(root.resolve())
        for node in corpus.graph.nodes.values()
    )


def test_stored_version_rejects_symlinked_payload_escaping_store(tmp_path: Path):
    corpus_root, versions_dir, manifest = _fixture_corpus(tmp_path)
    corpus = ensure_eval_corpus(corpus_root, manifest, versions_dir=versions_dir)
    document_id = node_id("document", str((corpus_root / "docs" / "a.md").resolve()), "a.md")
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"text": "# Alpha\n\nOne.\n"}), encoding="utf-8")
    payload = versions_dir / corpus.fingerprint / "payloads" / f"{document_id}.json"
    payload.unlink()
    payload.symlink_to(outside)

    with pytest.raises(ValueError, match="escapes payload store"):
        ensure_eval_corpus(
            corpus_root,
            manifest,
            versions_dir=versions_dir,
            fingerprint=corpus.fingerprint,
        )


def test_stored_version_verification_loads_hot_graph_without_payloads(
    monkeypatch, tmp_path: Path
):
    corpus_root, versions_dir, manifest = _fixture_corpus(tmp_path)
    corpus = ensure_eval_corpus(corpus_root, manifest, versions_dir=versions_dir)
    import episodic.eval.corpus as corpus_module

    original_load_graph = corpus_module.load_graph
    load_payloads_calls: list[bool] = []

    def recording_load_graph(path, load_payloads=True, **kwargs):
        load_payloads_calls.append(load_payloads)
        return original_load_graph(path, load_payloads=load_payloads, **kwargs)

    monkeypatch.setattr(corpus_module, "load_graph", recording_load_graph)

    loaded = ensure_eval_corpus(
        corpus_root,
        manifest,
        versions_dir=versions_dir,
        fingerprint=corpus.fingerprint,
    )

    assert load_payloads_calls
    assert all(load_payloads is False for load_payloads in load_payloads_calls)
    assert loaded.graph.payloads == {}
    assert loaded.ingest_cost == corpus.ingest_cost


@pytest.mark.ingest_cost
def test_refresh_ingest_cost_baseline(tmp_path: Path):
    """Seven fresh compiles. Run with -s and paste the median into PERF.md."""
    corpus_root, _, manifest = _fixture_corpus(tmp_path)
    samples: list[float] = []
    for index in range(7):
        versions = tmp_path / f"versions-{index}"
        corpus = ensure_eval_corpus(corpus_root, manifest, versions_dir=versions)
        recorded = json.loads(
            (versions / corpus.fingerprint / "ingest_cost.json").read_text(encoding="utf-8")
        )
        assert recorded["model_calls"] == 0
        assert recorded["seconds"] == corpus.ingest_cost.seconds
        assert recorded["seconds"] > 0
        samples.append(float(recorded["seconds"]))
    median = statistics.median(samples)
    print(
        "ingest fixture milliseconds median="
        f"{median * 1000:.3f} samples={','.join(f'{sample * 1000:.3f}' for sample in samples)}"
    )
    assert median < FIXTURE_INGEST_SECONDS
