import json
import os
from collections import Counter
from pathlib import Path

import pytest

from episodic.ingest.folder import create_context_graph, ingest_folder, ingest_folder_markdown
from episodic.ingest.markdown_node import ingest_file_context
from episodic.model import MemoryGraph
from episodic.model.document import load_graph, save_graph
from episodic.model.identity import edge_id, node_id
from episodic.model.types import Edge


def test_ingest_folder_markdown_ingests_every_markdown_once(tmp_path):
    folder = tmp_path / "repo"
    (folder / "docs").mkdir(parents=True)
    (folder / "docs" / "guide.md").write_text("# Guide\n\nBody.\n", encoding="utf-8")
    (folder / "plain.md").write_text("No headings here.\n", encoding="utf-8")
    (folder / "tagged.md").write_text("# API {calls}\n\nCall details.\n", encoding="utf-8")
    (folder / "main.py").write_text("pass\n", encoding="utf-8")
    (folder / "node_modules" / "secret").mkdir(parents=True)
    (folder / "node_modules" / "secret" / "hidden.md").write_text("# Hidden\n", encoding="utf-8")
    registry = tmp_path / "home" / "graphs.json"

    summary = ingest_folder_markdown(folder, "Repo", registry=registry)
    _, graph = load_graph(Path(summary["path"]))

    assert set(summary) == {
        "name",
        "path",
        "root_id",
        "markdown_files",
        "document_count",
        "chunk_count",
        "node_count",
        "edge_count",
    }
    assert summary["markdown_files"] == 3
    assert summary["document_count"] == 3
    assert summary["chunk_count"] == 2
    assert "Body." not in json.dumps(summary)
    py_id = node_id("file", str((folder / "main.py").resolve()), "main.py")
    assert graph.nodes[py_id].type == "file"
    plain_id = node_id("document", str((folder / "plain.md").resolve()), "plain.md")
    assert plain_id in graph.nodes
    assert graph.neighbors(plain_id, edge_type="contains") == ()
    tagged_id = node_id("document", str((folder / "tagged.md").resolve()), "tagged.md")
    chunk_id = graph.neighbors(tagged_id, edge_type="calls")[0]
    assert graph.nodes[chunk_id].label == "API"
    _, loaded = load_graph(Path(summary["path"]))
    assert loaded.payloads[plain_id] == b"No headings here.\n"


@pytest.mark.parametrize(
    "mode_kwargs",
    [pytest.param({}, id="default-mode"), pytest.param({"mode": "markdown"}, id="explicit-mode")],
)
def test_ingest_folder_in_markdown_mode_yields_documents_chunks_and_cold_bodies(tmp_path, mode_kwargs):
    folder = tmp_path / "notes"
    folder.mkdir()
    first = folder / "first.md"
    first.write_text("# First\n\nFirst body.\n", encoding="utf-8")
    second = folder / "second.md"
    second.write_text("# Second\n\nSecond body.\n\n## Details\n\nMore.\n", encoding="utf-8")
    registry = tmp_path / "home" / "graphs.json"

    summary = ingest_folder(folder, "Notes", registry=registry, **mode_kwargs)
    _, graph = load_graph(Path(summary["path"]))

    assert summary["markdown_files"] == 2
    assert summary["document_count"] == 2
    assert summary["chunk_count"] == 3
    documents = [node for node in graph.nodes.values() if node.type == "document"]
    chunks = [node for node in graph.nodes.values() if node.type == "chunk"]
    assert {node.label for node in documents} == {"First", "Second"}
    assert {node.label for node in chunks} == {"First", "Second", "Details"}
    first_id = node_id("document", str(first.resolve()), first.name)
    assert graph.payloads[first_id] == b"# First\n\nFirst body.\n"


def test_unknown_ingest_mode_fails_before_parsing_and_leaves_graph_unchanged(monkeypatch, tmp_path):
    folder = tmp_path / "notes"
    folder.mkdir()
    (folder / "note.md").write_text("# Note\n\nBody.\n", encoding="utf-8")
    registry = tmp_path / "home" / "graphs.json"

    existing = ingest_folder(folder, "Existing", mode="markdown", registry=registry)
    graph_path = Path(existing["path"])
    before = graph_path.read_bytes()
    registry_before = registry.read_bytes()

    def fail_parse(*_args, **_kwargs):
        raise AssertionError("markdown parsing must not run for an unknown mode")

    monkeypatch.setattr("episodic.ingest.markdown_node.add_markdown_file", fail_parse)
    monkeypatch.setattr("episodic.ingest.markdown_node.parse_markdown_node", fail_parse)

    bad_calls = [
        ((folder, "New"), {"mode": "unknown"}),
        ((folder, "Existing"), {"mode": "unknown"}),
        ((folder, "New"), {"mode": []}),
        (
            (folder / "missing", "New"),
            {"mode": "unknown", "on_exists": "invalid", "edge_type": "invalid"},
        ),
    ]
    for args, kwargs in bad_calls:
        with pytest.raises(ValueError, match="unknown ingest mode"):
            ingest_folder(*args, registry=registry, **kwargs)

    assert not (registry.parent / "graphs" / "New" / "graph.json").exists()
    assert graph_path.read_bytes() == before
    assert registry.read_bytes() == registry_before


def test_ingest_folder_markdown_keeps_ids_on_repeat(tmp_path):
    folder = tmp_path / "repo"
    folder.mkdir()
    note = folder / "note.md"
    note.write_text("# One\n\nFirst.\n", encoding="utf-8")
    registry = tmp_path / "home" / "graphs.json"

    first = ingest_folder_markdown(folder, "Repo", registry=registry)
    doc_id = node_id("document", str(note.resolve()), note.name)
    chunk_id = graph_neighbors_chunk(first["path"], doc_id)

    note.write_text("# One\n\nSecond.\n", encoding="utf-8")
    second = ingest_folder_markdown(folder, "Repo", registry=registry, on_exists="refresh")
    assert second["chunk_count"] == 1
    assert graph_neighbors_chunk(second["path"], doc_id) == chunk_id
    _, loaded = load_graph(Path(second["path"]))
    assert loaded.payloads[chunk_id].decode("utf-8") == "Second."


def test_refresh_preserves_hand_added_note_and_link(tmp_path):
    folder = tmp_path / "repo"
    folder.mkdir()
    kept = folder / "kept.ts"
    kept.write_text("export const kept = true;\n", encoding="utf-8")
    removed = folder / "removed.ts"
    removed.write_text("export const removed = true;\n", encoding="utf-8")
    note = folder / "note.md"
    note.write_text("# Note\n\nStable.\n", encoding="utf-8")
    registry = tmp_path / "home" / "graphs.json"

    summary = ingest_folder_markdown(folder, "Notes", registry=registry)
    graph_path = Path(summary["path"])
    context = ingest_file_context(kept, graph_path, "# Kept context\n\nBody.\n")
    name, graph = load_graph(graph_path)
    linked_id = node_id("file", str(removed.resolve()), removed.name)
    peer_id = next(
        node.id
        for node in graph.nodes.values()
        if node.type == "document" and node.provenance_ref.source_path == str(note.resolve())
    )
    graph.add_edge(Edge(edge_id(linked_id, peer_id, "references"), "references", linked_id, peer_id))
    save_graph(graph_path, name, graph)

    removed.unlink()
    added = folder / "added.md"
    added.write_text("# Added\n\nNew.\n", encoding="utf-8")
    refreshed = ingest_folder_markdown(folder, "Notes", registry=registry, on_exists="refresh")
    _, graph = load_graph(graph_path)

    assert linked_id in graph.nodes
    assert peer_id in graph.neighbors(linked_id, edge_type="references")
    assert context["document_id"] in graph.nodes
    assert node_id("document", str(added.resolve()), added.name) in graph.nodes
    assert refreshed["node_count"] == len(graph.nodes)


def test_ingest_folder_markdown_overwrite_drops_stale_token_ledger_entries(tmp_path):
    from episodic.ingest.tokens import load_ingest_tokens, record_ingest_tokens

    folder = tmp_path / "repo"
    folder.mkdir()
    old = folder / "old.md"
    old.write_text("# Old\n\nOld body.\n", encoding="utf-8")
    kept = folder / "kept.md"
    kept.write_text("# Kept\n\nKept body.\n", encoding="utf-8")
    registry = tmp_path / "home" / "graphs.json"

    summary = ingest_folder_markdown(folder, "Notes", registry=registry)
    graph_path = Path(summary["path"])
    _, graph = load_graph(graph_path)
    old_document = node_id("document", str(old.resolve()), old.name)
    kept_document = node_id("document", str(kept.resolve()), kept.name)
    old_chunk = graph.neighbors(old_document, edge_type="contains")[0]
    record_ingest_tokens(graph_path, {old_document: 6, old_chunk: 2, kept_document: 4})

    old.unlink()
    ingest_folder_markdown(folder, "Notes", registry=registry, on_exists="overwrite")
    tokens = load_ingest_tokens(graph_path)
    assert tokens.graph_tokens == 4
    assert dict(tokens.nodes) == {kept_document: 4}


def test_ingest_folder_markdown_rejects_bad_input_without_writing(tmp_path):
    folder = tmp_path / "repo"
    folder.mkdir()
    registry = tmp_path / "home" / "graphs.json"
    create_context_graph(folder, "Repo", registry=registry)
    before = (registry.parent / "graphs" / "Repo" / "graph.json").read_text(encoding="utf-8")

    with pytest.raises(FileNotFoundError):
        ingest_folder_markdown(folder / "missing", "Repo", registry=registry)
    with pytest.raises(ValueError, match="cannot be empty"):
        ingest_folder_markdown(folder, " ", registry=registry)
    with pytest.raises(FileExistsError):
        ingest_folder_markdown(folder, "Repo", registry=registry, on_exists="error")

    assert (
        registry.parent / "graphs" / "Repo" / "graph.json"
    ).read_text(encoding="utf-8") == before


def graph_neighbors_chunk(graph_path: str, document_id: str) -> str:
    _, graph = load_graph(Path(graph_path))
    chunks = graph.neighbors(document_id, edge_type="contains")
    if not chunks:
        chunks = [
            nid
            for nid in graph.neighbors(document_id)
            if graph.nodes[nid].type == "chunk"
        ]
    assert len(chunks) == 1
    return chunks[0]


def test_ingest_folder_markdown_walks_tree_once_and_resolves_entries_once(monkeypatch, tmp_path):
    folder = tmp_path / "repo"
    (folder / "docs").mkdir(parents=True)
    (folder / "docs" / "guide.md").write_text("# Guide\n\nBody.\n", encoding="utf-8")
    (folder / "root.md").write_text("# Root\n\nBody.\n", encoding="utf-8")
    (folder / "app.py").write_text("pass\n", encoding="utf-8")
    (folder / "node_modules").mkdir()
    (folder / "node_modules" / "ignored.md").write_text("# Ignored\n", encoding="utf-8")
    registry = tmp_path / "home" / "graphs.json"

    scandir_calls: list[Path] = []
    original_scandir = os.scandir

    def counting_scandir(path):
        candidate = Path(path)
        if candidate == folder or folder in candidate.parents:
            scandir_calls.append(candidate)
        return original_scandir(path)

    resolve_calls: Counter[Path] = Counter()
    original_resolve = Path.resolve

    def counting_resolve(self, *args, **kwargs):
        if self == folder or folder in self.parents:
            resolve_calls[self] += 1
        return original_resolve(self, *args, **kwargs)

    monkeypatch.setattr("episodic.ingest.folder.os.scandir", counting_scandir)
    monkeypatch.setattr(Path, "resolve", counting_resolve)

    ingest_folder_markdown(folder, "Repo", registry=registry)

    assert scandir_calls == [folder, folder / "docs"]
    for entry in (
        folder / "docs",
        folder / "docs" / "guide.md",
        folder / "root.md",
        folder / "app.py",
    ):
        assert resolve_calls[entry] == 1, (entry, resolve_calls)
    assert resolve_calls[folder / "node_modules"] == 0


def test_ingest_folder_markdown_never_creates_markdown_file_stubs(monkeypatch, tmp_path):
    folder = tmp_path / "repo"
    folder.mkdir()
    note = folder / "note.md"
    note.write_text("# Note\n\nBody.\n", encoding="utf-8")
    registry = tmp_path / "home" / "graphs.json"
    stub_id = node_id("file", str(note.resolve()), note.name)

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

    monkeypatch.setattr(MemoryGraph, "add_node", tracking_add)
    monkeypatch.setattr(MemoryGraph, "remove_node", tracking_remove)

    summary = ingest_folder_markdown(folder, "Repo", registry=registry)

    assert stub_id not in added_ids
    assert stub_id not in removed_ids
    _, graph = load_graph(Path(summary["path"]))
    assert stub_id not in graph.nodes
    document_id = node_id("document", str(note.resolve()), note.name)
    assert document_id in graph.nodes
    assert graph.neighbors(folder_root_id(folder), edge_type="contains") == (document_id,)


def folder_root_id(folder: Path) -> str:
    resolved = folder.resolve()
    return node_id("directory", str(resolved), resolved.name)


def test_ingest_folder_markdown_skips_symlinks_without_creating_nodes(tmp_path):
    folder = tmp_path / "repo"
    folder.mkdir()
    inside = folder / "inside.md"
    inside.write_text("# Inside\n\nBody.\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_note = outside / "secret.md"
    outside_note.write_text("# Secret\n\nOutside.\n", encoding="utf-8")
    (folder / "escaped.md").symlink_to(outside_note)
    (folder / "vendor").symlink_to(outside, target_is_directory=True)
    registry = tmp_path / "home" / "graphs.json"

    summary = ingest_folder_markdown(folder, "Repo", registry=registry)

    assert summary["markdown_files"] == 1
    assert summary["document_count"] == 1
    _, graph = load_graph(Path(summary["path"]))
    assert all(
        Path(node.provenance_ref.source_path).is_relative_to(folder.resolve())
        for node in graph.nodes.values()
    )
    assert {node.label for node in graph.nodes.values() if node.type == "document"} == {"Inside"}


def test_refresh_from_skeleton_preserves_manual_links_and_replaces_markdown_stubs(tmp_path):
    folder = tmp_path / "repo"
    folder.mkdir()
    note = folder / "note.md"
    note.write_text("# Note\n\nBody.\n", encoding="utf-8")
    other = folder / "other.py"
    other.write_text("pass\n", encoding="utf-8")
    registry = tmp_path / "home" / "graphs.json"

    created = create_context_graph(folder, "Repo", registry=registry)
    graph_path = Path(created["path"])
    note_stub_id = node_id("file", str(note.resolve()), note.name)
    other_stub_id = node_id("file", str(other.resolve()), other.name)
    _, skeleton = load_graph(graph_path)
    skeleton.add_edge(Edge(edge_id(other_stub_id, note_stub_id, "references"), "references", other_stub_id, note_stub_id))
    save_graph(graph_path, "Repo", skeleton)

    ingest_folder_markdown(folder, "Repo", registry=registry, on_exists="refresh")

    _, graph = load_graph(graph_path)
    document_id = node_id("document", str(note.resolve()), note.name)
    assert note_stub_id not in graph.nodes
    assert other_stub_id in graph.nodes
    assert document_id in graph.nodes
    assert document_id in graph.neighbors(other_stub_id, edge_type="references")
    assert document_id in graph.neighbors(created["root_id"], edge_type="contains")