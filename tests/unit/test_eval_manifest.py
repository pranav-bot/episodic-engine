import json
from pathlib import Path

import pytest

from episodic.model import HotNode, MemoryGraph, Provenance, node_id
from episodic.eval.manifest import load_manifest, resolve_manifest
from episodic.eval.registry import load_dynamic_sources


def _document(root: Path, relative: str, label: str) -> HotNode:
    path = (root / relative).resolve()
    return HotNode(
        node_id("document", str(path), path.name),
        "document",
        label,
        Provenance(str(path), None),
    )


def _corpus(tmp_path: Path) -> tuple[Path, MemoryGraph, HotNode, HotNode]:
    root = tmp_path / "corpus"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "a.md").write_text("# A\n", encoding="utf-8")
    (root / "docs" / "b.md").write_text("# B\n", encoding="utf-8")
    (root / "notes" / "c.md").parent.mkdir()
    (root / "notes" / "c.md").write_text("# C\n", encoding="utf-8")
    graph = MemoryGraph()
    first = graph.add_node(_document(root, "docs/a.md", "A"))
    second = graph.add_node(_document(root, "docs/b.md", "B"))
    return root, graph, first, second


def test_resolve_manifest_maps_two_tasks_to_document_ids(tmp_path: Path):
    root, graph, first, second = _corpus(tmp_path)
    manifest = load_manifest(
        {
            "version": 1,
            "tasks": [
                {
                    "id": "one",
                    "question": "where is A",
                    "sources": [{"filename": "docs/a.md", "pages": [1, 2]}],
                },
                {
                    "id": "two",
                    "root_id": "root",
                    "relevant_ids": ["keep"],
                    "distractor_ids": ["drop"],
                    "sources": [{"filename": "docs\\b.md"}],
                },
            ],
        }
    )

    resolved = resolve_manifest(graph, root, manifest)

    assert manifest.version == 1
    assert resolved[0].question == "where is A"
    assert resolved[0].sources[0].resolution == "document_only"
    assert resolved[0].sources[0].node_ids == (first.id,)
    assert resolved[1].root_id == "root"
    assert resolved[1].relevant_ids == ("keep",)
    assert resolved[1].distractor_ids == ("drop",)
    assert resolved[1].sources[0].filename == "docs/b.md"
    assert resolved[1].sources[0].node_ids == (second.id,)


def test_load_manifest_reads_a_json_file(tmp_path: Path):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"version": 1, "tasks": [{"id": "only", "sources": [{"filename": "docs/a.md"}]}]}), encoding="utf-8")

    manifest = load_manifest(path)

    assert manifest.tasks[0].id == "only"
    assert manifest.tasks[0].sources[0].filename == "docs/a.md"


def test_missing_static_file_fails_before_resolution(tmp_path: Path):
    root, graph, _first, _second = _corpus(tmp_path)
    manifest = load_manifest(
        {"version": 1, "tasks": [{"id": "gone", "sources": [{"filename": "docs/missing.md"}]}]}
    )

    with pytest.raises(ValueError, match="docs/missing.md"):
        resolve_manifest(graph, root, manifest)


def test_file_without_a_document_node_is_unresolved(tmp_path: Path):
    root, graph, _first, _second = _corpus(tmp_path)
    manifest = load_manifest(
        {"version": 1, "tasks": [{"id": "loose", "sources": [{"filename": "notes/c.md"}]}]}
    )

    resolved = resolve_manifest(graph, root, manifest)

    assert resolved[0].sources[0].resolution == "unresolved"
    assert resolved[0].sources[0].node_ids == ()


def test_dynamic_source_needs_no_graph_node(tmp_path: Path):
    root, graph, _first, _second = _corpus(tmp_path)
    manifest = load_manifest(
        {"version": 1, "tasks": [{"id": "live", "sources": [{"filename": "finance_api"}]}]}
    )

    resolved = resolve_manifest(graph, root, manifest)

    assert resolved[0].sources[0].resolution == "external_api"
    assert resolved[0].sources[0].node_ids == ()
    assert resolved[0].sources[0].registry_id == node_id("external_api", "finance_api", "finance_api")


def test_dynamic_source_registry_version_must_be_one():
    with pytest.raises(ValueError, match="version"):
        load_dynamic_sources({"version": 2, "sources": []})


def test_manifest_version_must_be_one():
    with pytest.raises(ValueError, match="version"):
        load_manifest({"version": 2, "tasks": []})


@pytest.mark.parametrize("pages", [None, "1", "12", True, 1, {"1": 1}, [True], ["1"]])
def test_manifest_pages_must_be_a_list_of_integers(pages):
    manifest = {
        "version": 1,
        "tasks": [{"id": "bad", "sources": [{"filename": "docs/a.md", "pages": pages}]}],
    }

    with pytest.raises(ValueError, match="pages"):
        load_manifest(manifest)


def test_manifest_absent_pages_default_to_empty_tuple():
    manifest = load_manifest(
        {"version": 1, "tasks": [{"id": "default", "sources": [{"filename": "docs/a.md"}]}]}
    )

    assert manifest.tasks[0].sources[0].pages == ()
