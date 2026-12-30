import json
import shutil
from pathlib import Path

import pytest

from episodic.graph import resolve_registered_graph
from episodic.ingest.folder import create_context_graph, ingest_folder_markdown
from episodic.ingest.markdown_node import ingest_file_context
from episodic.model.document import load_graph, save_graph
from episodic.model.identity import edge_id, node_id
from episodic.model.types import Edge


def test_create_context_graph_seeds_all_files_without_reading_or_parsing(tmp_path):
    folder = tmp_path / "repo"
    (folder / "src").mkdir(parents=True)
    (folder / "src" / "broken.py").write_bytes(b"def broken(:\n\xff")
    (folder / "README.md").write_text("# Private title\n\nPrivate body.\n", encoding="utf-8")
    (folder / "asset.bin").write_bytes(b"\x00\xff")
    (folder / "photo.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    (folder / ".git" / "objects").mkdir(parents=True)
    (folder / ".git" / "objects" / "ignored").write_text("ignored", encoding="utf-8")
    (folder / "node_modules" / "pkg").mkdir(parents=True)
    registry = tmp_path / "home" / "graphs.json"

    result = create_context_graph(folder, "Todo", registry=registry)
    _, graph = load_graph(Path(result["path"]))

    assert set(result) == {"name", "path", "root_id", "node_count", "edge_count", "top_level_nodes"}
    assert result["root_id"] == node_id("directory", str(folder.resolve()), "repo")
    assert result["node_count"] == 6
    assert result["edge_count"] == 5
    assert {(node.type, node.label) for node in graph.nodes.values()} == {
        ("directory", "repo"),
        ("directory", "src"),
        ("file", "README.md"),
        ("file", "asset.bin"),
        ("file", "photo.png"),
        ("file", "broken.py"),
    }
    assert {node.type for node in graph.nodes.values()} == {"directory", "file"}
    assert graph.payloads == {}
    assert {edge.type for edge in graph.edges.values()} == {"contains"}
    assert "Private body" not in json.dumps(result)
    assert "ignored" not in {node.label for node in graph.nodes.values()}
    assert node_id("file", str((folder / "src" / "broken.py").resolve()), "broken.py") in graph.nodes


def test_refresh_preserves_enriched_and_manually_linked_stale_nodes(tmp_path):
    folder = tmp_path / "repo"
    folder.mkdir()
    kept = folder / "kept.ts"
    kept.write_text("export const kept = true;\n", encoding="utf-8")
    removed = folder / "removed.ts"
    removed.write_text("export const removed = true;\n", encoding="utf-8")
    linked_removed = folder / "linked.ts"
    linked_removed.write_text("export const linked = true;\n", encoding="utf-8")
    peer = folder / "peer.py"
    peer.write_text("pass\n", encoding="utf-8")
    registry = tmp_path / "home" / "graphs.json"

    result = create_context_graph(folder, "App", registry=registry)
    graph_path = Path(result["path"])
    kept_id = node_id("file", str(kept.resolve()), kept.name)
    removed_id = node_id("file", str(removed.resolve()), removed.name)
    linked_id = node_id("file", str(linked_removed.resolve()), linked_removed.name)
    peer_id = node_id("file", str(peer.resolve()), peer.name)
    context = ingest_file_context(kept, graph_path, "# Kept context\n\nBody.\n")

    name, graph = load_graph(graph_path)
    graph.add_edge(Edge(edge_id(linked_id, peer_id, "references"), "references", linked_id, peer_id))
    save_graph(graph_path, name, graph)
    before = graph_path.read_text(encoding="utf-8")
    with pytest.raises(FileExistsError, match="already"):
        create_context_graph(folder, "App", registry=registry)
    assert graph_path.read_text(encoding="utf-8") == before

    kept.unlink()
    removed.unlink()
    linked_removed.unlink()
    added = folder / "added.rs"
    added.write_text("fn main() {}\n", encoding="utf-8")
    refreshed = create_context_graph(folder, "App", registry=registry, on_exists="refresh")
    _, graph = load_graph(graph_path)

    assert removed_id not in graph.nodes
    assert linked_id in graph.nodes
    assert peer_id in graph.neighbors(linked_id, edge_type="references")
    assert kept_id in graph.nodes
    assert context["document_id"] in graph.nodes
    assert context["chunk_ids"][0] in graph.nodes
    assert node_id("file", str(added.resolve()), added.name) in graph.nodes
    assert refreshed["node_count"] == len(graph.nodes)

    context_path = Path(context["context_path"])
    assert context_path.is_file()
    overwritten = create_context_graph(folder, "App", registry=registry, on_exists="overwrite")
    _, clean = load_graph(Path(overwritten["path"]))
    assert context["document_id"] not in clean.nodes
    assert linked_id not in clean.nodes
    assert not context_path.exists()


def test_create_context_graph_does_not_register_when_initial_save_fails(monkeypatch, tmp_path):
    folder = tmp_path / "repo"
    folder.mkdir()
    registry = tmp_path / "home" / "graphs.json"

    def failing_save(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("episodic.ingest.folder.save_graph", failing_save)

    with pytest.raises(OSError, match="disk full"):
        create_context_graph(folder, "App", registry=registry)

    graph_json = registry.parent / "graphs" / "App" / "graph.json"
    assert not graph_json.exists()
    assert not registry.exists()


def test_overwrite_removes_owned_context_files_but_skips_symlinked_context_dir(tmp_path):
    folder = tmp_path / "repo"
    folder.mkdir()
    source = folder / "app.py"
    source.write_text("pass\n", encoding="utf-8")
    registry = tmp_path / "home" / "graphs.json"
    outside = tmp_path / "outside-context"
    outside.mkdir()

    summary = create_context_graph(folder, "App", registry=registry)
    graph_path = Path(summary["path"])
    context = ingest_file_context(source, graph_path, "# Context\n\nBody.\n")
    context_path = Path(context["context_path"])
    assert context_path.is_file()

    kept = context_path.read_text(encoding="utf-8")
    context_dir = graph_path.parent / "context"
    shutil.rmtree(context_dir)
    context_dir.symlink_to(outside)
    preserved = outside / context_path.name
    preserved.write_text(kept, encoding="utf-8")

    create_context_graph(folder, "App", registry=registry, on_exists="overwrite")
    assert preserved.is_file()


def test_create_context_graph_overwrite_drops_stale_token_ledger_entries(tmp_path):
    from episodic.ingest.tokens import load_ingest_tokens, record_ingest_tokens

    folder = tmp_path / "repo"
    folder.mkdir()
    kept = folder / "kept.py"
    kept.write_text("pass\n", encoding="utf-8")
    removed = folder / "removed.py"
    removed.write_text("pass\n", encoding="utf-8")
    registry = tmp_path / "home" / "graphs.json"

    summary = create_context_graph(folder, "App", registry=registry)
    graph_path = Path(summary["path"])
    kept_id = node_id("file", str(kept.resolve()), kept.name)
    removed_id = node_id("file", str(removed.resolve()), removed.name)
    record_ingest_tokens(graph_path, {kept_id: 5, removed_id: 7})

    removed.unlink()
    create_context_graph(folder, "App", registry=registry, on_exists="overwrite")
    tokens = load_ingest_tokens(graph_path)
    assert tokens.graph_tokens == 5
    assert dict(tokens.nodes) == {kept_id: 5}

    kept.unlink()
    create_context_graph(folder, "App", registry=registry, on_exists="overwrite")
    tokens = load_ingest_tokens(graph_path)
    assert tokens.graph_tokens == 0
    assert dict(tokens.nodes) == {}
    assert not (graph_path.parent / "ingest_tokens.json").exists()


def test_ingest_folder_markdown_overwrite_removes_owned_context_files(tmp_path):
    folder = tmp_path / "repo"
    folder.mkdir()
    source = folder / "app.py"
    source.write_text("pass\n", encoding="utf-8")
    registry = tmp_path / "home" / "graphs.json"

    ingest_folder_markdown(folder, "App", registry=registry)
    graph_path = resolve_registered_graph("App", registry)
    context = ingest_file_context(source, graph_path, "# Context\n\nBody.\n")
    context_path = Path(context["context_path"])

    ingest_folder_markdown(folder, "App", registry=registry, on_exists="overwrite")
    assert not context_path.exists()


def test_create_context_graph_rejects_bad_names_modes_and_registry(tmp_path):
    folder = tmp_path / "repo"
    folder.mkdir()
    registry = tmp_path / "home" / "graphs.json"

    with pytest.raises(FileNotFoundError):
        create_context_graph(folder / "missing", "App", registry=registry)
    with pytest.raises(ValueError, match="cannot be empty"):
        create_context_graph(folder, " ", registry=registry)
    with pytest.raises(ValueError, match="unknown on_exists"):
        create_context_graph(folder, "App", registry=registry, on_exists="invalid")
    with pytest.raises(ValueError, match="graphs directory"):
        create_context_graph(folder, "../../outside", registry=registry)
    assert not registry.exists()

    registry.parent.mkdir(parents=True)
    registry.write_text("{corrupt", encoding="utf-8")
    with pytest.raises(ValueError):
        create_context_graph(folder, "App", registry=registry)
    assert not (registry.parent / "graphs" / "App" / "graph.json").exists()
