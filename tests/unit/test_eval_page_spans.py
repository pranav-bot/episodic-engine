from pathlib import Path

import pytest

from episodic.eval import ensure_eval_corpus
from episodic.eval.manifest import load_manifest, resolve_manifest
from episodic.ingest.markdown_node import add_markdown_file
from episodic.model import MemoryGraph


def _graph(root: Path, relative: str, text: str) -> MemoryGraph:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    graph = MemoryGraph()
    add_markdown_file(graph, path, text=text)
    return graph


def test_overlapping_pages_resolve_to_every_matching_chunk(tmp_path: Path):
    root = tmp_path / "corpus"
    text = "# Page 1-2\n\nAlpha\n\n# Page 2-3\n\nBeta\n"
    graph = _graph(root, "doc.md", text)
    manifest = load_manifest(
        {
            "version": 1,
            "preprocessor": "docling_v1",
            "tasks": [{"id": "t", "sources": [{"filename": "doc.md", "pages": [2]}]}],
        }
    )

    resolved = resolve_manifest(graph, root, manifest)
    chunks = [node for node in graph.nodes.values() if node.type == "chunk"]

    assert resolved[0].sources[0].resolution == "chunk_by_page"
    assert resolved[0].sources[0].node_ids == tuple(sorted(node.id for node in chunks))
    assert all(set(vars(node)) == {"id", "type", "label", "provenance_ref"} for node in chunks)


def test_empty_pages_stay_on_the_document(tmp_path: Path):
    root = tmp_path / "corpus"
    graph = _graph(root, "doc.md", "# Page 1\n\nAlpha\n")
    manifest = load_manifest(
        {
            "version": 1,
            "preprocessor": "docling_v1",
            "tasks": [{"id": "t", "sources": [{"filename": "doc.md", "pages": []}]}],
        }
    )

    resolved = resolve_manifest(graph, root, manifest)
    document_id = next(node.id for node in graph.nodes.values() if node.type == "document")

    assert resolved[0].sources[0].resolution == "document_only"
    assert resolved[0].sources[0].node_ids == (document_id,)


def test_missing_spans_fall_back_without_failing(tmp_path: Path):
    root = tmp_path / "corpus"
    graph = _graph(root, "doc.md", "# Intro\n\nAlpha\n")
    manifest = load_manifest(
        {
            "version": 1,
            "preprocessor": "docling_v1",
            "tasks": [{"id": "t", "sources": [{"filename": "doc.md", "pages": [4]}]}],
        }
    )

    resolved = resolve_manifest(graph, root, manifest)

    assert resolved[0].sources[0].resolution == "document_only"
    assert len(resolved[0].sources[0].node_ids) == 1


def test_preprocessor_none_ignores_page_markers(tmp_path: Path):
    root = tmp_path / "corpus"
    graph = _graph(root, "doc.md", "# Page 1\n\nAlpha\n")
    manifest = load_manifest(
        {
            "version": 1,
            "tasks": [{"id": "t", "sources": [{"filename": "doc.md", "pages": [1]}]}],
        }
    )

    resolved = resolve_manifest(graph, root, manifest)

    assert manifest.preprocessor == "none"
    assert resolved[0].sources[0].resolution == "document_only"


def test_sidecar_csv_assigns_a_span_to_a_heading(tmp_path: Path):
    root = tmp_path / "corpus"
    graph = _graph(root, "doc.md", "# Intro\n\nAlpha\n\n# Later\n\nBeta\n")
    (root / "spans.csv").write_text(
        "filename,locator,page_start,page_end\ndoc.md,Intro,5,6\n",
        encoding="utf-8",
    )
    manifest = load_manifest(
        {
            "version": 1,
            "preprocessor": "docling_v1",
            "tasks": [{"id": "t", "sources": [{"filename": "doc.md", "pages": [5]}]}],
        }
    )

    resolved = resolve_manifest(graph, root, manifest)
    intro = next(node for node in graph.nodes.values() if node.type == "chunk" and node.label == "Intro")

    assert resolved[0].sources[0].resolution == "chunk_by_page"
    assert resolved[0].sources[0].node_ids == (intro.id,)


def test_front_matter_range_covers_a_single_chunk(tmp_path: Path):
    root = tmp_path / "corpus"
    graph = _graph(root, "doc.md", "---\npage_start: 8\npage_end: 9\n---\n# Intro\n\nAlpha\n")
    manifest = load_manifest(
        {
            "version": 1,
            "preprocessor": "docling_v1",
            "tasks": [{"id": "t", "sources": [{"filename": "doc.md", "pages": [9]}]}],
        }
    )

    resolved = resolve_manifest(graph, root, manifest)
    intro = next(node for node in graph.nodes.values() if node.type == "chunk" and node.label == "Intro")

    assert resolved[0].sources[0].node_ids == (intro.id,)
    assert resolved[0].sources[0].resolution == "chunk_by_page"


def test_spans_csv_change_stores_a_new_corpus_version(tmp_path: Path):
    root = tmp_path / "corpus"
    root.mkdir()
    (root / "doc.md").write_text("# Intro\n\nAlpha\n", encoding="utf-8")
    manifest = {
        "version": 1,
        "preprocessor": "docling_v1",
        "tasks": [{"id": "t", "sources": [{"filename": "doc.md", "pages": [5]}]}],
    }
    versions = tmp_path / "versions"

    first = ensure_eval_corpus(root, manifest, versions_dir=versions)
    (root / "spans.csv").write_text(
        "filename,locator,page_start,page_end\ndoc.md,Intro,5,5\n",
        encoding="utf-8",
    )
    second = ensure_eval_corpus(root, manifest, versions_dir=versions)
    previous = ensure_eval_corpus(root, manifest, versions_dir=versions, fingerprint=first.fingerprint)

    assert first.tasks[0].sources[0].resolution == "document_only"
    assert second.fingerprint != first.fingerprint
    assert second.tasks[0].sources[0].resolution == "chunk_by_page"
    assert previous.tasks[0].sources[0].resolution == "document_only"


def test_unknown_preprocessor_is_rejected():
    with pytest.raises(ValueError, match="preprocessor"):
        load_manifest({"version": 1, "preprocessor": "ocr", "tasks": []})
