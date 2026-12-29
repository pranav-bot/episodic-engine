import json
import statistics
import time
from pathlib import Path

import pytest

from episodic.graph import registry_path
from episodic.eval import ensure_eval_corpus, load_manifest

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
