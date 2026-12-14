import json
from pathlib import Path

import pytest

from episodic.ingest.folder import create_context_graph
from episodic.ingest.markdown_node import ingest_file_context
from episodic.model.document import load_graph
from episodic.model.identity import node_id


def test_create_context_graph_maps_calls_imports_and_markdown(tmp_path):
    folder = tmp_path / "repo"
    (folder / "backend").mkdir(parents=True)
    (folder / "backend" / "b.py").write_text("def ping():\n    return 1\n", encoding="utf-8")
    (folder / "backend" / "a.py").write_text(
        "from b import ping\n\ndef start():\n    ping()\n",
        encoding="utf-8",
    )
    (folder / "backend" / "note.md").write_text("# Auth\n\nDetails\n", encoding="utf-8")
    registry = tmp_path / "home" / "graphs.json"

    result = create_context_graph(folder, "Todo", registry=registry)

    assert result["name"] == "Todo"
    assert set(result) == {"name", "path", "root_id", "node_count", "edge_count", "top_level_nodes"}
    assert [item["label"] for item in result["top_level_nodes"]] == ["backend"]
    assert result["root_id"] == node_id("directory", str(folder.resolve()), "repo")

    _, graph = load_graph(Path(result["path"]))
    assert result["node_count"] == len(graph.nodes)
    assert result["edge_count"] == len(graph.edges)

    labels = {node.label: node for node in graph.nodes.values()}
    assert labels["backend"].type == "directory"
    assert labels["a.py"].type == "file"
    assert labels["start"].type == "symbol"
    assert labels["Auth"].type == "chunk"
    kinds = {(edge.source, edge.type, edge.target) for edge in graph.edges.values()}
    start = labels["start"].id
    ping = labels["ping"].id
    a_file = labels["a.py"].id
    b_file = labels["b.py"].id
    assert (start, "calls", ping) in kinds
    assert (a_file, "imports", b_file) in kinds
    assert (labels["backend"].id, "contains", a_file) in kinds
    note = folder / "backend" / "note.md"
    document = node_id("document", str(note.resolve()), "note.md")
    assert (labels["backend"].id, "contains", document) in kinds
    saved = json.loads((tmp_path / "home" / "graphs" / "Todo" / "graph.json").read_text(encoding="utf-8"))
    assert "payloads" in saved
    assert "Details" not in json.dumps(result)
    assert "ping()" not in json.dumps(result)
    assert "nodes" not in result and "edges" not in result


def test_create_context_graph_skips_a_call_through_a_variable(tmp_path):
    folder = tmp_path / "repo"
    folder.mkdir()
    (folder / "a.py").write_text("def run(fn):\n    fn()\n", encoding="utf-8")
    registry = tmp_path / "graphs.json"

    result = create_context_graph(folder, "Repo", registry=registry)
    _, graph = load_graph(Path(result["path"]))

    assert all(edge.type != "calls" for edge in graph.edges.values())


def test_same_function_name_stays_two_nodes(tmp_path):
    folder = tmp_path / "repo"
    folder.mkdir()
    source = folder / "a.py"
    source.write_text(
        "def outer():\n    def helper():\n        return 1\n    helper()\n\ndef helper():\n    return 2\n",
        encoding="utf-8",
    )
    registry = tmp_path / "graphs.json"

    result = create_context_graph(folder, "Repo", registry=registry)
    _, graph = load_graph(Path(result["path"]))

    resolved = str(source.resolve())
    nested = node_id("symbol", resolved, "outer.helper")
    module = node_id("symbol", resolved, "helper")
    outer = node_id("symbol", resolved, "outer")
    kinds = {(edge.source, edge.type, edge.target) for edge in graph.edges.values()}
    assert (outer, "calls", nested) in kinds
    assert (outer, "calls", module) not in kinds
    assert sum(node.label == "helper" for node in graph.nodes.values()) == 2


def test_graph_name_cannot_escape_the_graphs_directory(tmp_path):
    folder = tmp_path / "repo"
    folder.mkdir()
    (folder / "a.py").write_text("def start():\n    return 1\n", encoding="utf-8")
    registry = tmp_path / "home" / "graphs.json"

    with pytest.raises(ValueError, match="graphs directory"):
        create_context_graph(folder, "../../outside", registry=registry)

    assert not (tmp_path / "outside").exists()
    assert not registry.exists()


def test_bad_python_encoding_does_not_register_a_graph(tmp_path):
    folder = tmp_path / "repo"
    folder.mkdir()
    (folder / "a.py").write_bytes(b"\xff")
    registry = tmp_path / "graphs.json"

    with pytest.raises(ValueError, match="a.py"):
        create_context_graph(folder, "Bad", registry=registry)

    assert not registry.exists()
    assert not (tmp_path / "graphs").exists()


def test_corrupt_registry_does_not_create_orphan_graph_file(tmp_path):
    folder = tmp_path / "repo"
    folder.mkdir()
    (folder / "a.py").write_text("def start():\n    return 1\n", encoding="utf-8")
    registry = tmp_path / "home" / "graphs.json"
    registry.parent.mkdir(parents=True)
    registry.write_text("{corrupt", encoding="utf-8")

    with pytest.raises(ValueError):
        create_context_graph(folder, "App", registry=registry)

    assert not (tmp_path / "home" / "graphs" / "App" / "graph.json").exists()


def test_create_context_graph_on_exists_modes(tmp_path):
    folder = tmp_path / "repo"
    folder.mkdir()
    py_file = folder / "auth.py"
    py_file.write_text("def old_verify():\n    return True\n", encoding="utf-8")
    md_file = folder / "note.md"
    md_file.write_text("# Old Title\n\n## Removed\n\nGone.\n", encoding="utf-8")
    ui_file = folder / "checkout.tsx"
    ui_file.write_text("export const Checkout = () => null;\n", encoding="utf-8")
    registry = tmp_path / "home" / "graphs.json"

    created = create_context_graph(folder, "App", registry=registry)
    graph_path = Path(created["path"])

    # Default on_exists="error" refuses to overwrite existing graph.
    before_text = graph_path.read_text(encoding="utf-8")
    with pytest.raises(FileExistsError, match="already"):
        create_context_graph(folder, "App", registry=registry)
    assert graph_path.read_text(encoding="utf-8") == before_text

    # Enrich graph with harness-authored ingest_file context linking to auth.py.
    auth_file_id = node_id("file", str(py_file.resolve()), "auth.py")
    context_res = ingest_file_context(
        ui_file,
        graph_path,
        "# Checkout\n\nUI flow.\n",
        links=[{"target": auth_file_id, "type": "references"}],
    )

    # Update repo files and refresh non-destructively.
    py_file.write_text("def verify_token():\n    return True\n", encoding="utf-8")
    md_file.write_text("# New Title\n\n## Kept\n\nStill here.\n", encoding="utf-8")

    refreshed = create_context_graph(folder, "App", registry=registry, on_exists="refresh")
    _, after_refresh = load_graph(Path(refreshed["path"]))
    old_symbol_id = node_id("symbol", str(py_file.resolve()), "old_verify")
    new_symbol_id = node_id("symbol", str(py_file.resolve()), "verify_token")
    old_chunk_id = node_id("chunk", str(md_file.resolve()), "Removed")
    assert old_symbol_id not in after_refresh.nodes
    assert new_symbol_id in after_refresh.nodes
    assert old_chunk_id not in after_refresh.nodes
    assert after_refresh.nodes[node_id("document", str(md_file.resolve()), "note.md")].label == "New Title"
    # ingest_file context doc, file node, and cross-link must be preserved.
    assert context_res["document_id"] in after_refresh.nodes
    assert context_res["file_id"] in after_refresh.nodes
    assert auth_file_id in after_refresh.neighbors(context_res["document_id"], edge_type="references")

    # Overwrite replaces the graph from scratch.
    overwritten = create_context_graph(folder, "App", registry=registry, on_exists="overwrite")
    _, after_overwrite = load_graph(Path(overwritten["path"]))
    assert context_res["document_id"] not in after_overwrite.nodes
    assert new_symbol_id in after_overwrite.nodes

