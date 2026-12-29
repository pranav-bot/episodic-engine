from pathlib import Path

import pytest

from episodic.eval import ensure_eval_corpus
from episodic.ingest.markdown_node import add_markdown_file
from episodic.model import MemoryGraph


def _note(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "note.md"
    path.write_text(text, encoding="utf-8")
    return path


def test_token_chunks_are_stable_and_replace_old_ones(tmp_path: Path):
    path = _note(tmp_path, "one two three four\n")
    graph = MemoryGraph()

    add_markdown_file(graph, path, chunking="token", max_tokens=2)
    first = [node for node in graph.nodes.values() if node.type == "chunk"]
    assert [node.label for node in sorted(first, key=lambda node: node.provenance_ref.locator or "")] == [
        "one two",
        "three four",
    ]
    first_ids = {node.id for node in first}

    add_markdown_file(graph, path, text="one two three four\n", chunking="token", max_tokens=2)
    again = {node.id for node in graph.nodes.values() if node.type == "chunk"}
    assert again == first_ids

    add_markdown_file(graph, path, text="one two three five\n", chunking="token", max_tokens=2)
    edited = [node for node in graph.nodes.values() if node.type == "chunk"]
    assert {node.label for node in edited} == {"one two", "three five"}
    kept = next(node for node in edited if node.label == "one two")
    assert kept.id in first_ids
    assert {node.id for node in edited}.isdisjoint(first_ids - {kept.id})

    add_markdown_file(graph, path, text="one two three four\n", chunking="token", max_tokens=4)
    replaced = [node for node in graph.nodes.values() if node.type == "chunk"]
    assert len(replaced) == 1
    assert first_ids.isdisjoint({node.id for node in replaced})
    assert replaced[0].label == "one two three four"


def test_token_chunks_keep_the_source_slice(tmp_path: Path):
    path = _note(tmp_path, "# Notes {draft}\n\none  two\nthree\n")
    graph = MemoryGraph()

    add_markdown_file(graph, path, chunking="token", max_tokens=2)

    document = next(node for node in graph.nodes.values() if node.type == "document")
    chunks = [node for node in graph.nodes.values() if node.type == "chunk"]
    assert document.label == "note"
    assert {graph.payloads[node.id].decode() for node in chunks} == {"# Notes", "{draft}\n\none", "two\nthree"}


def test_heading_mode_does_not_create_token_chunks(tmp_path: Path):
    path = _note(tmp_path, "# Title\n\none two three\n")
    graph = MemoryGraph()

    add_markdown_file(graph, path)

    labels = {node.label for node in graph.nodes.values() if node.type == "chunk"}
    assert labels == {"Title"}
    assert all(not (node.provenance_ref.locator or "").startswith("token:") for node in graph.nodes.values())


def test_token_mode_changes_the_corpus_version(tmp_path: Path):
    root = tmp_path / "corpus"
    root.mkdir()
    (root / "note.md").write_text("one two three four\n", encoding="utf-8")
    manifest = {"version": 1, "tasks": [{"id": "t", "sources": [{"filename": "note.md"}]}]}
    versions = tmp_path / "versions"

    heading = ensure_eval_corpus(root, manifest, versions_dir=versions)
    small = ensure_eval_corpus(root, manifest, versions_dir=versions, chunking="token", max_tokens=2)
    wide = ensure_eval_corpus(root, manifest, versions_dir=versions, chunking="token", max_tokens=4)

    assert heading.ingest_cost.model_calls == 0
    assert small.fingerprint != heading.fingerprint
    assert wide.fingerprint != small.fingerprint
    assert small.ingest_cost.markdown_files == 1
    assert {node.label for node in small.graph.nodes.values() if node.type == "chunk"} == {"one two", "three four"}


def test_token_chunking_requires_a_positive_budget(tmp_path: Path):
    root = tmp_path / "corpus"
    root.mkdir()
    (root / "note.md").write_text("one\n", encoding="utf-8")
    manifest = {"version": 1, "tasks": [{"id": "t", "sources": [{"filename": "note.md"}]}]}

    with pytest.raises(ValueError, match="max_tokens"):
        ensure_eval_corpus(root, manifest, versions_dir=tmp_path / "versions", chunking="token")
    with pytest.raises(ValueError, match="max_tokens"):
        add_markdown_file(MemoryGraph(), tmp_path / "note.md", max_tokens=2)


def test_same_words_with_two_budgets_stay_separate_versions(tmp_path: Path):
    root = tmp_path / "corpus"
    root.mkdir()
    (root / "note.md").write_text("one\n", encoding="utf-8")
    manifest = {"version": 1, "tasks": [{"id": "t", "sources": [{"filename": "note.md"}]}]}
    versions = tmp_path / "versions"

    narrow = ensure_eval_corpus(root, manifest, versions_dir=versions, chunking="token", max_tokens=2)
    wide = ensure_eval_corpus(root, manifest, versions_dir=versions, chunking="token", max_tokens=4)
    again = ensure_eval_corpus(root, manifest, versions_dir=versions, chunking="token", max_tokens=2)

    assert narrow.fingerprint != wide.fingerprint
    assert again.fingerprint == narrow.fingerprint
