import asyncio
import inspect
import json
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

import episodic.graph as graph_store
from episodic.mcp_server import (
    build_server,
    clean_graphs_tool,
    create_context_graph_tool,
    delete_node_tool,
    main,
    parse_args,
)
from episodic.model.identity import node_id


def _call_tool(server, name: str, arguments: dict) -> dict:
    result = asyncio.run(server.call_tool(name, arguments))
    assert not result.is_error
    assert result.structured_content is not None
    assert json.loads(result.content[0].text) == result.structured_content
    return result.structured_content


def test_create_context_graph_tool_returns_compact_summary(tmp_path):
    folder = tmp_path / "repo"
    folder.mkdir()
    (folder / "a.py").write_text("def start():\n    return 1\n", encoding="utf-8")
    registry_home = tmp_path / "home"
    registry_home.mkdir()

    import episodic.graph as graph_module
    import episodic.ingest.folder as folder_module

    original = graph_module.registry_path
    graph_module.registry_path = lambda: registry_home / "graphs.json"
    folder_module.registry_path = graph_module.registry_path
    try:
        payload = create_context_graph_tool("Repo", str(folder))
    finally:
        graph_module.registry_path = original
        folder_module.registry_path = original

    assert payload["name"] == "Repo"
    assert payload["node_count"] == 2
    assert payload["edge_count"] == 1
    assert [item["label"] for item in payload["top_level_nodes"]] == ["a.py"]
    assert "def start" not in json.dumps(payload)
    assert "nodes" not in payload and "edges" not in payload


def test_ingest_folder_markdown_tool_passes_mode_and_rejects_unknown(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "first.md").write_text("# First\n\nFirst body.\n", encoding="utf-8")
    server = build_server()

    summary = _call_tool(
        server,
        "ingest_folder_markdown",
        {"name": "Notes", "folder": str(notes), "mode": "markdown"},
    )
    assert summary["markdown_files"] == 1
    assert summary["document_count"] == 1
    assert summary["chunk_count"] == 1

    with pytest.raises(ToolError, match="VALIDATION_ERROR: unknown ingest mode: unknown"):
        asyncio.run(
            server.call_tool(
                "ingest_folder_markdown",
                {"name": "Bad", "folder": str(notes), "mode": "unknown"},
            )
        )
    assert {row["name"] for row in _call_tool(server, "list_graphs", {})["graphs"]} == {"Notes"}


def test_create_context_graph_initializes_only_the_folder_skeleton(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "app.py").write_text("def run():\n    return 1\n", encoding="utf-8")
    (repo / "README.md").write_text("# Readme\n\nPrivate body.\n", encoding="utf-8")
    (repo / "data.bin").write_bytes(b"\x00\x01")
    (repo / ".git" / "objects").mkdir(parents=True)
    (repo / ".git" / "objects" / "ignored").write_text("ignored", encoding="utf-8")
    server = build_server()

    summary = _call_tool(
        server,
        "create_context_graph",
        {"name": "Repo", "folder": str(repo)},
    )
    nodes = _call_tool(server, "list_nodes", {"name": "Repo"})["nodes"]

    assert set(summary) == {
        "name",
        "path",
        "root_id",
        "node_count",
        "edge_count",
        "top_level_nodes",
    }
    assert {(node["type"], node["label"]) for node in nodes} == {
        ("directory", "repo"),
        ("directory", "src"),
        ("file", "README.md"),
        ("file", "data.bin"),
        ("file", "app.py"),
    }
    assert all(node["type"] not in {"symbol", "document", "chunk"} for node in nodes)
    assert len(_call_tool(server, "neighbors", {"name": "Repo", "node": summary["root_id"]})["neighbors"]) == 3
    app_id = next(node["id"] for node in nodes if node["label"] == "app.py")
    assert _call_tool(server, "get_payload", {"name": "Repo", "node": app_id})["payload"] is None


def test_create_context_graph_skips_external_symlinks_on_create_and_refresh(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    repo.mkdir()
    normal_file = repo / "normal.py"
    normal_file.write_text("pass\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    external_file = outside / "external.py"
    external_file.write_text("pass\n", encoding="utf-8")
    external_dir = outside / "vendor"
    external_dir.mkdir()
    (external_dir / "nested.py").write_text("pass\n", encoding="utf-8")
    file_link = repo / "linked.py"
    file_link.symlink_to(external_file)
    dir_link = repo / "vendor"
    dir_link.symlink_to(external_dir, target_is_directory=True)
    server = build_server()

    summary = _call_tool(server, "create_context_graph", {"name": "Repo", "folder": str(repo)})
    nodes = _call_tool(server, "list_nodes", {"name": "Repo"})["nodes"]

    assert {(node["type"], node["label"]) for node in nodes} == {
        ("directory", "repo"),
        ("file", "normal.py"),
    }
    assert all(
        Path(node["source_path"]).is_relative_to(repo.resolve())
        for node in nodes
    )
    normal_id = next(node["id"] for node in nodes if node["label"] == "normal.py")

    file_link.unlink()
    dir_link.unlink()
    refreshed = _call_tool(
        server,
        "create_context_graph",
        {"name": "Repo", "folder": str(repo), "on_exists": "refresh"},
    )
    nodes = _call_tool(server, "list_nodes", {"name": "Repo"})["nodes"]

    assert refreshed["node_count"] == 2
    assert {node["id"] for node in nodes} == {summary["root_id"], normal_id}
    assert all(
        Path(node["source_path"]).is_relative_to(repo.resolve())
        for node in nodes
    )


@pytest.mark.parametrize("on_exists", ["error", "refresh", "overwrite"])
def test_create_context_graph_fails_without_mutation_on_nested_traversal_error(
    monkeypatch, tmp_path, on_exists
):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    blocked = repo / "nested" / "inaccessible"
    blocked.mkdir(parents=True)
    server = build_server()

    registry = Path(graph_store.registry_path())
    graph_directory = graph_store.managed_graph_directory("Repo", registry)
    if on_exists != "error":
        initial = _call_tool(server, "create_context_graph", {"name": "Repo", "folder": str(repo)})
        graph_path = Path(initial["path"])
        graph_before = graph_path.read_bytes()
        registry_before = registry.read_bytes()
    else:
        graph_path = graph_directory / "graph.json"
        graph_before = None
        registry_before = None

    import episodic.ingest.folder as folder_module

    original_scandir = folder_module.os.scandir

    def fail_nested_scandir(path):
        if Path(path) == blocked:
            raise PermissionError(13, "permission denied", str(blocked))
        return original_scandir(path)

    monkeypatch.setattr(folder_module.os, "scandir", fail_nested_scandir)
    with pytest.raises(ToolError) as error:
        asyncio.run(
            server.call_tool(
                "create_context_graph",
                {"name": "Repo", "folder": str(repo), "on_exists": on_exists},
            )
        )

    assert "VALIDATION_ERROR:" in str(error.value)
    assert str(blocked) in str(error.value)
    assert "permission denied" in str(error.value)
    if on_exists == "error":
        assert not registry.exists()
        assert not graph_path.exists()
    else:
        assert graph_path.read_bytes() == graph_before
        assert registry.read_bytes() == registry_before


def test_ingest_node_replaces_markdown_stub_and_preserves_its_relationships(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    repo.mkdir()
    note = repo / "note.md"
    note.write_text("# Notes\n\nBody.\n", encoding="utf-8")
    other = repo / "other.py"
    other.write_text("pass\n", encoding="utf-8")
    server = build_server()

    summary = _call_tool(server, "create_context_graph", {"name": "Repo", "folder": str(repo)})
    nodes = _call_tool(server, "list_nodes", {"name": "Repo"})["nodes"]
    stub = next(node for node in nodes if node["label"] == "note.md")
    peer = next(node for node in nodes if node["label"] == "other.py")
    _call_tool(
        server,
        "link",
        {
            "name": "Repo",
            "source": peer["id"],
            "target": stub["id"],
            "edge_type": "references",
        },
    )

    ingested = _call_tool(server, "ingest_node", {"name": "Repo", "source": str(note)})
    nodes = _call_tool(server, "list_nodes", {"name": "Repo"})["nodes"]

    assert ingested["id"] in {node["id"] for node in nodes}
    assert not any(node["id"] == stub["id"] for node in nodes)
    top_level = _call_tool(
        server,
        "neighbors",
        {"name": "Repo", "node": summary["root_id"], "edge_type": "contains"},
    )["neighbors"]
    assert {node["id"] for node in top_level} == {ingested["id"], peer["id"]}
    assert ingested["id"] in {
        node["id"]
        for node in _call_tool(
            server,
            "neighbors",
            {"name": "Repo", "node": peer["id"], "edge_type": "references"},
        )["neighbors"]
    }


def test_ingest_node_keeps_a_markdown_file_node_that_is_already_enriched(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    repo.mkdir()
    note = repo / "note.md"
    note.write_text("# Notes\n\nBody.\n", encoding="utf-8")
    server = build_server()

    summary = _call_tool(server, "create_context_graph", {"name": "Repo", "folder": str(repo)})
    file_node = _call_tool(server, "list_nodes", {"name": "Repo", "node_type": "file"})["nodes"][0]
    context = _call_tool(
        server,
        "ingest_file",
        {"name": "Repo", "source": str(note), "markdown": "# Context\n\nReview notes.\n"},
    )
    markdown_doc = _call_tool(server, "ingest_node", {"name": "Repo", "source": str(note)})
    nodes = _call_tool(server, "list_nodes", {"name": "Repo"})["nodes"]

    assert file_node["id"] in {node["id"] for node in nodes}
    assert markdown_doc["id"] in {node["id"] for node in nodes}
    assert file_node["id"] in {
        node["id"]
        for node in _call_tool(
            server,
            "neighbors",
            {"name": "Repo", "node": context["document_id"], "edge_type": "describes"},
        )["neighbors"]
    }
    assert {node["id"] for node in _call_tool(
        server,
        "neighbors",
        {"name": "Repo", "node": summary["root_id"], "edge_type": "contains"},
    )["neighbors"]} == {file_node["id"], markdown_doc["id"]}


def test_ingest_node_preserves_duplicate_headings_and_prunes_removed_occurrences(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    note = tmp_path / "note.md"
    note.write_text(
        "# Guide\n\nOverview.\n\n## Examples\n\nFirst example.\n\n## Examples\n\n",
        encoding="utf-8",
    )
    server = build_server()
    _call_tool(server, "create_graph", {"name": "Repo"})

    document = _call_tool(server, "ingest_node", {"name": "Repo", "source": str(note)})
    chunks = _call_tool(
        server,
        "neighbors",
        {"name": "Repo", "node": document["id"], "edge_type": "contains"},
    )["neighbors"]
    examples = [chunk for chunk in chunks if chunk["label"] == "Examples"]

    assert len(examples) == 2
    first_id = node_id("chunk", str(note.resolve()), "Examples")
    first = next(chunk for chunk in examples if chunk["id"] == first_id)
    second = next(chunk for chunk in examples if chunk["id"] != first_id)
    assert _call_tool(server, "get_payload", {"name": "Repo", "node": first["id"]})["payload"] == {
        "text": "First example."
    }
    assert _call_tool(server, "get_payload", {"name": "Repo", "node": second["id"]})["payload"] is None

    note.write_text("# Guide\n\nOverview.\n\n## Examples\n\nFirst example.\n", encoding="utf-8")
    _call_tool(server, "ingest_node", {"name": "Repo", "source": str(note)})
    refreshed = _call_tool(
        server,
        "neighbors",
        {"name": "Repo", "node": document["id"], "edge_type": "contains"},
    )["neighbors"]

    assert [chunk["id"] for chunk in refreshed if chunk["label"] == "Examples"] == [first["id"]]
    assert _call_tool(server, "get_payload", {"name": "Repo", "node": first["id"]})["payload"] == {
        "text": "First example."
    }


def test_ingest_file_keeps_duplicate_heading_bodies_separate(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    source = tmp_path / "source.py"
    source.write_text("pass\n", encoding="utf-8")
    server = build_server()
    _call_tool(server, "create_graph", {"name": "Repo"})

    context = _call_tool(
        server,
        "ingest_file",
        {
            "name": "Repo",
            "source": str(source),
            "markdown": (
                "# Context\n\n## Examples\n\nFirst.\n\n## Examples\n\nSecond.\n"
                "\n## Examples\n\nSecond.\n"
            ),
        },
    )
    chunks = _call_tool(
        server,
        "neighbors",
        {"name": "Repo", "node": context["document_id"], "edge_type": "contains"},
    )["neighbors"]
    examples = [chunk for chunk in chunks if chunk["label"] == "Examples"]

    assert len(examples) == 3
    assert len({chunk["id"] for chunk in examples}) == 3
    assert sorted(
        _call_tool(server, "get_payload", {"name": "Repo", "node": chunk["id"]})["payload"]["text"]
        for chunk in examples
    ) == ["First.", "Second.", "Second."]


def test_ingest_file_avoids_collision_with_literal_heading_suffix(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    source = tmp_path / "source.py"
    source.write_text("pass\n", encoding="utf-8")
    server = build_server()
    _call_tool(server, "create_graph", {"name": "Repo"})

    context = _call_tool(
        server,
        "ingest_file",
        {
            "name": "Repo",
            "source": str(source),
            "markdown": (
                "# Context\n\n"
                "## Examples\n\nFirst occurrence.\n\n"
                "## Examples#2\n\nLiteral suffix heading.\n\n"
                "## Examples\n\nSecond occurrence.\n"
            ),
        },
    )
    chunks = _call_tool(
        server,
        "neighbors",
        {"name": "Repo", "node": context["document_id"], "edge_type": "contains"},
    )["neighbors"]
    examples = [chunk for chunk in chunks if chunk["label"] in {"Examples", "Examples#2"}]

    expected_ids = {
        node_id("chunk", context["context_path"], "Examples"),
        node_id("chunk", context["context_path"], "Examples#2"),
        node_id("chunk", context["context_path"], "Examples#3"),
    }
    assert {chunk["id"] for chunk in examples} == expected_ids
    assert {
        chunk["id"]: _call_tool(server, "get_payload", {"name": "Repo", "node": chunk["id"]})[
            "payload"
        ]["text"]
        for chunk in examples
    } == {
        node_id("chunk", context["context_path"], "Examples"): "First occurrence.",
        node_id("chunk", context["context_path"], "Examples#2"): "Literal suffix heading.",
        node_id("chunk", context["context_path"], "Examples#3"): "Second occurrence.",
    }


def test_ingest_file_leaves_graph_unchanged_when_context_write_fails(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    source = tmp_path / "source.py"
    source.write_text("pass\n", encoding="utf-8")
    other = tmp_path / "other.py"
    other.write_text("pass\n", encoding="utf-8")
    server = build_server()
    _call_tool(server, "create_graph", {"name": "Repo"})
    first = _call_tool(
        server,
        "ingest_file",
        {
            "name": "Repo",
            "source": str(source),
            "markdown": "# Context\n\nOriginal body.\n",
        },
    )
    graph_path = graph_store.resolve_registered_graph("Repo")
    context_path = Path(first["context_path"])
    original_graph = graph_path.read_bytes()
    original_context = context_path.read_bytes()

    def failing_write(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("episodic.ingest.markdown_node.write_text_atomic", failing_write)

    with pytest.raises(ToolError, match=r"VALIDATION_ERROR: disk full"):
        asyncio.run(
            server.call_tool(
                "ingest_file",
                {
                    "name": "Repo",
                    "source": str(other),
                    "markdown": "# Other\n\nNew body.\n",
                },
            )
        )

    assert graph_path.read_bytes() == original_graph
    assert context_path.read_bytes() == original_context
    assert sorted(path.name for path in context_path.parent.iterdir()) == [context_path.name]


def test_ingest_file_keeps_graph_when_save_fails_after_context_write(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    source = tmp_path / "source.py"
    source.write_text("pass\n", encoding="utf-8")
    server = build_server()
    _call_tool(server, "create_graph", {"name": "Repo"})
    graph_path = graph_store.resolve_registered_graph("Repo")
    original_graph = graph_path.read_bytes()

    def failing_save_graph(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("episodic.ingest.markdown_node.save_graph", failing_save_graph)

    with pytest.raises(ToolError, match=r"VALIDATION_ERROR: disk full"):
        asyncio.run(
            server.call_tool(
                "ingest_file",
                {
                    "name": "Repo",
                    "source": str(source),
                    "markdown": "# Context\n\nBody.\n",
                },
            )
        )

    context_dir = graph_path.parent / "context"
    assert graph_path.read_bytes() == original_graph
    assert not context_dir.exists() or list(context_dir.iterdir()) == []


def test_ingest_file_keeps_graph_when_save_fails_after_rewriting_context(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    source = tmp_path / "source.py"
    source.write_text("pass\n", encoding="utf-8")
    server = build_server()
    _call_tool(server, "create_graph", {"name": "Repo"})
    first = _call_tool(
        server,
        "ingest_file",
        {
            "name": "Repo",
            "source": str(source),
            "markdown": "# Context\n\nOriginal body.\n",
        },
    )
    context_path = Path(first["context_path"])
    graph_path = graph_store.resolve_registered_graph("Repo")
    original_graph = graph_path.read_bytes()
    original_context = context_path.read_bytes()

    def failing_save_graph(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("episodic.ingest.markdown_node.save_graph", failing_save_graph)

    with pytest.raises(ToolError, match=r"VALIDATION_ERROR: disk full"):
        asyncio.run(
            server.call_tool(
                "ingest_file",
                {
                    "name": "Repo",
                    "source": str(source),
                    "markdown": "# Context\n\nReplacement body.\n",
                },
            )
        )

    assert context_path.read_bytes() == original_context
    assert sorted(path.name for path in context_path.parent.iterdir()) == [context_path.name]
    assert graph_path.read_bytes() == original_graph


def test_ingest_file_writes_context_file_and_updates_graph_json(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    source = tmp_path / "source.py"
    source.write_text("pass\n", encoding="utf-8")
    server = build_server()
    _call_tool(server, "create_graph", {"name": "Repo"})

    first = _call_tool(
        server,
        "ingest_file",
        {
            "name": "Repo",
            "source": str(source),
            "markdown": "# Context\n\nOriginal body.\n",
        },
    )
    context_path = Path(first["context_path"])
    graph_path = graph_store.resolve_registered_graph("Repo")
    graph_text = graph_path.read_text(encoding="utf-8")

    assert first["created"] is True
    assert context_path.is_file()
    assert context_path.read_text(encoding="utf-8") == "# Context\n\nOriginal body.\n"
    assert first["document_id"] in graph_text
    assert first["file_id"] in graph_text
    assert first["context_path"] == str(context_path)
    assert len(first["chunk_ids"]) == 1

    second = _call_tool(
        server,
        "ingest_file",
        {
            "name": "Repo",
            "source": str(source),
            "markdown": "# Context\n\nUpdated body.\n",
        },
    )

    assert second["created"] is False
    assert second["context_path"] == first["context_path"]
    assert second["document_id"] == first["document_id"]
    assert context_path.read_text(encoding="utf-8") == "# Context\n\nUpdated body.\n"
    assert _call_tool(server, "get_payload", {"name": "Repo", "node": second["document_id"]})[
        "payload"
    ]["text"] == "# Context\n\nUpdated body.\n"


def test_refresh_preserves_enrichment_and_manual_links_while_syncing_skeleton(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    source_dir = repo / "src"
    source_dir.mkdir(parents=True)
    kept = source_dir / "kept.ts"
    kept.write_text("export const kept = true;\n", encoding="utf-8")
    removed = source_dir / "removed.ts"
    removed.write_text("export const removed = true;\n", encoding="utf-8")
    peer = repo / "peer.py"
    peer.write_text("pass\n", encoding="utf-8")
    note = repo / "note.md"
    note.write_text("# Markdown doc\n\nRetained.\n", encoding="utf-8")
    server = build_server()

    summary = _call_tool(server, "create_context_graph", {"name": "Repo", "folder": str(repo)})
    before = _call_tool(server, "list_nodes", {"name": "Repo"})["nodes"]
    kept_id = next(node["id"] for node in before if node["label"] == "kept.ts")
    removed_id = next(node["id"] for node in before if node["label"] == "removed.ts")
    peer_id = next(node["id"] for node in before if node["label"] == "peer.py")
    context = _call_tool(
        server,
        "ingest_file",
        {
            "name": "Repo",
            "source": str(kept),
            "markdown": "# Kept context\n\nImportant.\n",
            "links": [{"target": peer_id, "type": "references"}],
        },
    )
    markdown_doc = _call_tool(server, "ingest_node", {"name": "Repo", "source": str(note)})
    note.unlink()
    _call_tool(
        server,
        "link",
        {"name": "Repo", "source": kept_id, "target": peer_id, "edge_type": "calls"},
    )
    removed.unlink()
    added = source_dir / "new.rs"
    added.write_text("fn main() {}\n", encoding="utf-8")

    refreshed = _call_tool(
        server,
        "create_context_graph",
        {"name": "Repo", "folder": str(repo), "on_exists": "refresh"},
    )
    nodes = _call_tool(server, "list_nodes", {"name": "Repo"})["nodes"]
    node_ids = {node["id"] for node in nodes}

    assert refreshed["node_count"] == len(nodes)
    assert kept_id in node_ids
    assert removed_id not in node_ids
    assert context["document_id"] in node_ids
    assert context["chunk_ids"][0] in node_ids
    assert markdown_doc["id"] in node_ids
    added_id = next(node["id"] for node in nodes if node["label"] == "new.rs")
    assert added_id in node_ids
    assert peer_id in {
        node["id"]
        for node in _call_tool(
            server,
            "neighbors",
            {"name": "Repo", "node": kept_id, "edge_type": "calls"},
        )["neighbors"]
    }
    assert peer_id in {
        node["id"]
        for node in _call_tool(
            server,
            "neighbors",
            {"name": "Repo", "node": context["document_id"], "edge_type": "references"},
        )["neighbors"]
    }
    source_dir_id = next(node["id"] for node in nodes if node["label"] == "src" and node["type"] == "directory")
    assert kept_id in {
        node["id"]
        for node in _call_tool(
            server,
            "neighbors",
            {"name": "Repo", "node": source_dir_id, "edge_type": "contains"},
        )["neighbors"]
    }
    assert markdown_doc["id"] in {
        node["id"]
        for node in _call_tool(
            server,
            "neighbors",
            {"name": "Repo", "node": summary["root_id"], "edge_type": "contains"},
        )["neighbors"]
    }
    overwritten = _call_tool(
        server,
        "create_context_graph",
        {"name": "Repo", "folder": str(repo), "on_exists": "overwrite"},
    )
    after_overwrite = _call_tool(server, "list_nodes", {"name": "Repo"})["nodes"]
    assert overwritten["node_count"] == len(after_overwrite)
    assert not any(node["type"] in {"document", "chunk"} for node in after_overwrite)
    assert context["document_id"] not in {node["id"] for node in after_overwrite}
    assert markdown_doc["id"] not in {node["id"] for node in after_overwrite}


def test_refresh_keeps_ancestor_chain_for_retained_markdown_document(monkeypatch, tmp_path):
    import shutil

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    nested = repo / "area" / "nested"
    nested.mkdir(parents=True)
    note = nested / "guide.md"
    note.write_text("# Guide\n\nRetained document.\n", encoding="utf-8")
    server = build_server()

    summary = _call_tool(server, "create_context_graph", {"name": "Repo", "folder": str(repo)})
    ingested = _call_tool(server, "ingest_node", {"name": "Repo", "source": str(note)})
    shutil.rmtree(repo / "area")
    _call_tool(
        server,
        "create_context_graph",
        {"name": "Repo", "folder": str(repo), "on_exists": "refresh"},
    )

    root_children = _call_tool(
        server,
        "neighbors",
        {"name": "Repo", "node": summary["root_id"], "edge_type": "contains"},
    )["neighbors"]
    area = next(node for node in root_children if node["label"] == "area")
    nested_children = _call_tool(
        server,
        "neighbors",
        {"name": "Repo", "node": area["id"], "edge_type": "contains"},
    )["neighbors"]
    nested_dir = next(node for node in nested_children if node["label"] == "nested")
    documents = _call_tool(
        server,
        "neighbors",
        {"name": "Repo", "node": nested_dir["id"], "edge_type": "contains"},
    )["neighbors"]

    assert any(node["id"] == ingested["id"] and node["type"] == "document" for node in documents)


def test_refresh_does_not_resurrect_replaced_markdown_file_stub(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    repo.mkdir()
    note = repo / "note.md"
    note.write_text("# Notes\n\nBody.\n", encoding="utf-8")
    guide = repo / "guide.md"
    guide.write_text("# Guide\n\nInitial.\n", encoding="utf-8")
    server = build_server()

    summary = _call_tool(server, "create_context_graph", {"name": "Repo", "folder": str(repo)})
    guide_stub = next(
        node
        for node in _call_tool(server, "list_nodes", {"name": "Repo", "node_type": "file"})["nodes"]
        if node["label"] == "guide.md"
    )
    note_doc = _call_tool(server, "ingest_node", {"name": "Repo", "source": str(note)})
    guide_context = _call_tool(
        server,
        "ingest_file",
        {"name": "Repo", "source": str(guide), "markdown": "# Guide context\n\nDetails.\n"},
    )

    refreshed = _call_tool(
        server,
        "create_context_graph",
        {"name": "Repo", "folder": str(repo), "on_exists": "refresh"},
    )
    all_nodes = _call_tool(server, "list_nodes", {"name": "Repo"})["nodes"]
    files = _call_tool(server, "list_nodes", {"name": "Repo", "node_type": "file"})["nodes"]
    root_children = _call_tool(
        server,
        "neighbors",
        {"name": "Repo", "node": summary["root_id"], "edge_type": "contains"},
    )["neighbors"]

    assert [node["id"] for node in files] == [guide_stub["id"]]
    assert {node["id"] for node in root_children} == {note_doc["id"], guide_stub["id"]}
    assert {item["id"] for item in refreshed["top_level_nodes"]} == {note_doc["id"], guide_stub["id"]}
    assert refreshed["node_count"] == len(all_nodes)
    assert [
        n["id"]
        for n in all_nodes
        if n["source_path"] == str(note.resolve()) and n["type"] != "chunk"
    ] == [note_doc["id"]]
    assert guide_stub["id"] in {
        node["id"]
        for node in _call_tool(
            server,
            "neighbors",
            {"name": "Repo", "node": guide_context["document_id"], "edge_type": "describes"},
        )["neighbors"]
    }

    note.write_text("# Renamed Notes\n\nEdited on disk.\n", encoding="utf-8")
    extra = repo / "extra.md"
    extra.write_text("# Extra\n\nNew file.\n", encoding="utf-8")
    _call_tool(
        server,
        "create_context_graph",
        {"name": "Repo", "folder": str(repo), "on_exists": "refresh"},
    )
    files_after_edit = _call_tool(server, "list_nodes", {"name": "Repo", "node_type": "file"})["nodes"]
    children_after_edit = _call_tool(
        server,
        "neighbors",
        {"name": "Repo", "node": summary["root_id"], "edge_type": "contains"},
    )["neighbors"]

    assert {node["label"] for node in files_after_edit} == {"guide.md", "extra.md"}
    assert {(node["type"], node["label"]) for node in children_after_edit} == {
        ("document", "Notes"),
        ("file", "guide.md"),
        ("file", "extra.md"),
    }


def test_refresh_clears_extra_provenance_for_removed_conflicted_folder_node(monkeypatch, tmp_path):
    from episodic.model.document import load_graph, save_graph
    from episodic.model.types import HotNode, Provenance

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    repo.mkdir()
    kept = repo / "kept.py"
    kept.write_text("pass\n", encoding="utf-8")
    stale = repo / "stale.py"
    stale.write_text("pass\n", encoding="utf-8")

    server = build_server()
    repo_summary = _call_tool(server, "create_context_graph", {"name": "Repo", "folder": str(repo)})
    repo_graph_path = Path(repo_summary["path"])
    files = _call_tool(server, "list_nodes", {"name": "Repo", "node_type": "file"})["nodes"]
    by_label = {node["label"]: node["id"] for node in files}
    kept_id = by_label["kept.py"]
    stale_id = by_label["stale.py"]

    other = _call_tool(server, "create_graph", {"name": "Other"})
    other_graph_path = Path(other["path"])
    other_name, other_graph = load_graph(other_graph_path)
    other_graph.add_node(HotNode(kept_id, "file", "kept-alias.py", Provenance("docs/kept.md", None)))
    other_graph.add_node(HotNode(stale_id, "file", "stale-alias.py", Provenance("docs/stale.md", None)))
    save_graph(other_graph_path, other_name, other_graph)

    merged = _call_tool(server, "merge_graphs", {"into": "Repo", "source": "Other"})
    assert {item["node_id"] for item in merged["conflicts"]} == {kept_id, stale_id}
    merged_doc = json.loads(repo_graph_path.read_text(encoding="utf-8"))
    assert set(merged_doc["extra_provenance"]) == {kept_id, stale_id}

    stale.unlink()
    _call_tool(
        server,
        "create_context_graph",
        {"name": "Repo", "folder": str(repo), "on_exists": "refresh"},
    )

    refreshed_nodes = _call_tool(server, "list_nodes", {"name": "Repo"})["nodes"]
    assert stale_id not in {node["id"] for node in refreshed_nodes}
    assert kept_id in {node["id"] for node in refreshed_nodes}

    refreshed_doc = json.loads(repo_graph_path.read_text(encoding="utf-8"))
    assert stale_id not in refreshed_doc["extra_provenance"]
    assert refreshed_doc["extra_provenance"][kept_id] == [
        {"source_path": "docs/kept.md", "locator": None}
    ]


def test_merge_graphs_reports_only_clashes_added_by_this_call(monkeypatch, tmp_path):
    from episodic.model.document import load_graph, save_graph
    from episodic.model.types import HotNode, Provenance

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    server = build_server()
    repo = _call_tool(server, "create_graph", {"name": "Repo"})
    other = _call_tool(server, "create_graph", {"name": "Other"})
    _call_tool(server, "create_graph", {"name": "Third"})

    repo_path = Path(repo["path"])
    repo_name, repo_graph = load_graph(repo_path)
    kept_id = node_id("file", "kept.py", "kept.py")
    repo_graph.add_node(HotNode(kept_id, "file", "kept.py", Provenance("kept.py", None)))
    save_graph(repo_path, repo_name, repo_graph)

    other_path = Path(other["path"])
    other_name, other_graph = load_graph(other_path)
    other_graph.add_node(
        HotNode(kept_id, "file", "kept-alias.py", Provenance("docs/kept.md", None))
    )
    save_graph(other_path, other_name, other_graph)

    merged = _call_tool(server, "merge_graphs", {"into": "Repo", "source": "Other"})
    clash = {
        "node_id": kept_id,
        "field": "label",
        "destination": "kept.py",
        "source": "kept-alias.py",
    }
    assert merged["conflicts"] == [clash]

    again = _call_tool(server, "merge_graphs", {"into": "Repo", "source": "Third"})
    assert again["conflicts"] == []

    saved = json.loads(repo_path.read_text(encoding="utf-8"))
    assert saved["conflicts"] == [clash]
    kept = next(node for node in saved["nodes"] if node["id"] == kept_id)
    assert kept["label"] == "kept.py"
    assert kept["type"] == "file"


def test_server_exposes_all_episodic_tools_over_mcp(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    server = build_server()

    names = set(_discover_mcp_tools(server))
    assert names == {
        "create_context_graph",
        "ingest_folder_markdown",
        "list_graphs",
        "create_graph",
        "ingest_node",
        "ingest_file",
        "list_nodes",
        "link",
        "neighbors",
        "context_search",
        "get_payload",
        "merge_graphs",
        "delete_graph",
        "delete_node",
        "clean_graphs",
        "engine_version",
    }
    assert "ingest_file" in (server.instructions or "")

    note = tmp_path / "note.md"
    note.write_text("# Login\n\nsecret\n\n# Check\n\npassword\n", encoding="utf-8")
    other = tmp_path / "other.md"
    other.write_text("# Extra\n\nmore\n", encoding="utf-8")

    created = _call_tool(server, "create_graph", {"name": "Code"})
    assert created["name"] == "Code"
    _call_tool(server, "create_graph", {"name": "Docs", "directory": str(tmp_path / "docs")})

    ingested = _call_tool(server, "ingest_node", {"name": "Code", "source": str(note)})
    _call_tool(server, "ingest_node", {"name": "Docs", "source": str(other)})

    chunks = _call_tool(
        server,
        "neighbors",
        {"name": "Code", "node": ingested["id"], "edge_type": "contains"},
    )["neighbors"]
    by_label = {item["label"]: item["id"] for item in chunks}
    assert set(by_label) == {"Login", "Check"}

    _call_tool(
        server,
        "link",
        {"name": "Code", "source": by_label["Login"], "target": by_label["Check"], "edge_type": "calls"},
    )
    calls = _call_tool(
        server,
        "neighbors",
        {"name": "Code", "node": by_label["Login"], "edge_type": "calls"},
    )["neighbors"]
    assert [item["label"] for item in calls] == ["Check"]

    payload = _call_tool(server, "get_payload", {"name": "Code", "node": by_label["Check"]})
    assert payload["payload"] == {"text": "password"}

    merged = _call_tool(server, "merge_graphs", {"into": "Code", "source": "Docs"})
    assert merged["conflicts"] == []

    listed = _call_tool(server, "list_graphs", {})["graphs"]
    assert {item["name"] for item in listed} == {"Code", "Docs"}

    deleted = _call_tool(server, "delete_graph", {"name": "Docs"})
    assert deleted == {"deleted": "Docs"}
    assert [item["name"] for item in _call_tool(server, "list_graphs", {})["graphs"]] == ["Code"]




def _build_context_search_graph(server):
    from episodic.model import Edge, HotNode, Provenance, edge_id, node_id
    from episodic.model.document import load_graph, save_graph

    created = _call_tool(server, "create_graph", {"name": "Code"})
    graph_path = Path(created["path"])
    graph_name, graph = load_graph(graph_path)
    root = graph.add_node(
        HotNode(
            node_id("directory", "docs", "docs"),
            "directory",
            "docs",
            Provenance("docs", None),
        )
    )
    runbook = graph.add_node(
        HotNode(
            node_id("document", "docs/runbook.md", "runbook.md"),
            "document",
            "Runbook",
            Provenance("docs/runbook.md", None),
        )
    )
    runbook_chunk = graph.add_node(
        HotNode(
            node_id("chunk", "docs/runbook.md", "Section 39 mentioned"),
            "chunk",
            "Section 39 mentioned",
            Provenance("docs/runbook.md", "Section 39 mentioned"),
        )
    )
    design = graph.add_node(
        HotNode(
            node_id("document", "docs/design.md", "design.md"),
            "document",
            "Design",
            Provenance("docs/design.md", None),
        )
    )
    design_chunk = graph.add_node(
        HotNode(
            node_id("chunk", "docs/design.md", "Section 39"),
            "chunk",
            "Section 39",
            Provenance("docs/design.md", "Section 39"),
        )
    )
    for parent, child in (
        (root, runbook),
        (root, design),
        (runbook, runbook_chunk),
        (design, design_chunk),
    ):
        graph.add_edge(
            Edge(
                edge_id(parent.id, child.id, "contains"),
                "contains",
                parent.id,
                child.id,
            )
        )
    graph.put_payload(runbook.id, b"SECRET BODY 39")
    graph.put_payload(runbook_chunk.id, b"SECRET BODY 39")
    save_graph(graph_path, graph_name, graph)
    return root, runbook, design


def test_context_search_tool_returns_ranked_documents_without_payloads(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    server = build_server()
    root, runbook, design = _build_context_search_graph(server)

    import episodic.mcp_server as mcp_server

    original_load_graph = mcp_server.load_graph
    load_options = []

    def observed_load_graph(path, **kwargs):
        load_options.append(kwargs)
        return original_load_graph(path, **kwargs)

    monkeypatch.setattr(mcp_server, "load_graph", observed_load_graph)
    result = _call_tool(
        server,
        "context_search",
        {
            "name": "Code",
            "root_id": root.id,
            "question": "where is section 39 mentioned",
        },
    )

    assert load_options == [{"load_payloads": False}]
    assert result["strategy"] == "algorithmic_walk"
    assert result["model_call_count"] == 0
    assert result["latency_class"] in {"on_target", "missed_target"}
    assert [hit["id"] for hit in result["ranked_documents"]] == [runbook.id, design.id]
    assert [hit["rank"] for hit in result["ranked_documents"]] == [1, 2]
    assert result["ranked_documents"][0]["label"] == "Runbook"
    assert result["ranked_documents"][0]["provenance"] == {
        "source_path": "docs/runbook.md",
        "locator": None,
    }
    assert "SECRET BODY" not in json.dumps(result)
    assert "payload" not in json.dumps(result).lower()

    explicit = _call_tool(
        server,
        "context_search",
        {
            "name": "Code",
            "root_id": root.id,
            "question": "section 39",
            "strategy": "algorithmic_walk",
        },
    )
    assert explicit["strategy"] == "algorithmic_walk"


def test_context_search_tool_reports_structured_errors(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    server = build_server()
    root, _runbook, _design = _build_context_search_graph(server)

    with pytest.raises(ToolError, match=r"NOT_FOUND: graph is not registered: Missing"):
        asyncio.run(
            server.call_tool(
                "context_search",
                {"name": "Missing", "root_id": root.id, "question": "goal"},
            )
        )
    with pytest.raises(ToolError, match=r"NOT_FOUND: subtree root is unknown"):
        asyncio.run(
            server.call_tool(
                "context_search",
                {"name": "Code", "root_id": "missing-root", "question": "goal"},
            )
        )
    with pytest.raises(ToolError, match=r"VALIDATION_ERROR: strategy is unknown"):
        asyncio.run(
            server.call_tool(
                "context_search",
                {
                    "name": "Code",
                    "root_id": root.id,
                    "question": "goal",
                    "strategy": "page_rank",
                },
            )
        )
    with pytest.raises(ToolError, match=r"VALIDATION_ERROR: system one hop choice needs a model"):
        asyncio.run(
            server.call_tool(
                "context_search",
                {
                    "name": "Code",
                    "root_id": root.id,
                    "question": "goal",
                    "strategy": "system_one_hop_choice",
                },
            )
        )


def test_context_search_tool_warns_after_ten_seconds_and_returns_package(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    server = build_server()
    root, _runbook, _design = _build_context_search_graph(server)
    ticks = iter([0.0, 10.5])
    monkeypatch.setattr(
        "episodic.search.context.time.perf_counter", lambda: next(ticks)
    )

    with pytest.warns(RuntimeWarning, match="10 seconds"):
        result = _call_tool(
            server,
            "context_search",
            {"name": "Code", "root_id": root.id, "question": "section 39"},
        )

    assert result["latency_class"] == "missed_target"
    assert len(result["ranked_documents"]) == 2


def test_mcp_delete_node_and_clean_graphs_remove_owned_artifacts(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    server = build_server()
    created = _call_tool(server, "create_graph", {"name": "Managed"})
    graph_path = Path(created["path"])
    source = tmp_path / "repository" / "module.ts"
    source.parent.mkdir()
    source.write_text("export const value = 1;\n", encoding="utf-8")
    ingested = _call_tool(
        server,
        "ingest_file",
        {"name": "Managed", "source": str(source), "markdown": "# Context\n\nBody.\n"},
    )

    deleted = _call_tool(server, "delete_node", {"name": "Managed", "node": ingested["document_id"]})

    assert deleted["deleted"] == ingested["document_id"]
    assert set(deleted["removed_nodes"]) == {ingested["document_id"], *ingested["chunk_ids"]}
    assert deleted["removed_edges"] == len(ingested["chunk_ids"]) + 1
    assert deleted["removed_context_files"] == [ingested["context_path"]]
    assert not Path(ingested["context_path"]).exists()
    assert source.is_file()
    assert ingested["document_id"] not in {
        node["id"] for node in _call_tool(server, "list_nodes", {"name": "Managed"})["nodes"]
    }

    registry = Path(graph_store.registry_path())
    stale = graph_store.managed_graph_directory("stale", registry) / "graph.json"
    stale.parent.mkdir(parents=True)
    stale.write_text("{}\n", encoding="utf-8")
    graph_store.register_graph(stale, registry)
    stale.unlink()
    orphan = graph_store.managed_graph_directory("orphan", registry)
    orphan.mkdir()
    (orphan / "context").mkdir()
    before = registry.read_text(encoding="utf-8")

    preview = _call_tool(server, "clean_graphs", {"dry_run": True})

    assert preview == {
        "dry_run": True,
        "removed_registry_entries": [str(stale.resolve())],
        "removed_directories": sorted([str(stale.parent.resolve()), str(orphan.resolve())]),
    }
    assert registry.read_text(encoding="utf-8") == before
    cleaned = _call_tool(server, "clean_graphs", {})
    assert cleaned == {**preview, "dry_run": False}
    assert not orphan.exists()
    assert json.loads(registry.read_text(encoding="utf-8")) == {"Managed": str(graph_path.resolve())}
    assert graph_path.is_file()
    extra_source = tmp_path / "repository" / "extra.ts"
    extra_source.write_text("export const extra = true;\n", encoding="utf-8")
    retained = _call_tool(
        server,
        "ingest_file",
        {"name": "Managed", "source": str(extra_source), "markdown": "# Retained\n\nBody.\n"},
    )
    assert Path(retained["context_path"]).is_file()
    _call_tool(server, "delete_graph", {"name": "Managed"})
    assert not graph_path.parent.exists()
    assert extra_source.is_file()


def test_clean_graphs_tool_omitted_dry_run_removes_stale_entry_and_orphan(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    registry = Path(graph_store.registry_path())
    stale = graph_store.managed_graph_directory("stale", registry) / "graph.json"
    stale.parent.mkdir(parents=True)
    stale.write_text("{}\n", encoding="utf-8")
    graph_store.register_graph(stale, registry)
    stale.unlink()
    orphan = graph_store.managed_graph_directory("orphan", registry)
    orphan.mkdir()
    (orphan / "context").mkdir()

    cleaned = clean_graphs_tool()

    assert cleaned["dry_run"] is False
    assert cleaned["removed_registry_entries"] == [str(stale.resolve())]
    assert cleaned["removed_directories"] == sorted(
        [str(stale.parent.resolve()), str(orphan.resolve())]
    )
    assert not orphan.exists()
    assert not stale.parent.exists()
    assert json.loads(registry.read_text(encoding="utf-8")) == {}


def test_delete_node_tool_omitted_cascade_removes_document_and_chunks(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    server = build_server()
    _call_tool(server, "create_graph", {"name": "Managed"})
    source = tmp_path / "repository" / "module.ts"
    source.parent.mkdir()
    source.write_text("export const value = 1;\n", encoding="utf-8")
    ingested = _call_tool(
        server,
        "ingest_file",
        {"name": "Managed", "source": str(source), "markdown": "# Context\n\nBody.\n"},
    )

    deleted = delete_node_tool("Managed", ingested["document_id"])

    assert deleted["deleted"] == ingested["document_id"]
    assert set(deleted["removed_nodes"]) == {ingested["document_id"], *ingested["chunk_ids"]}
    assert deleted["removed_edges"] == len(ingested["chunk_ids"]) + 1
    assert deleted["removed_context_files"] == [ingested["context_path"]]
    assert not Path(ingested["context_path"]).exists()
    assert source.is_file()
    assert ingested["document_id"] not in {
        node["id"] for node in _call_tool(server, "list_nodes", {"name": "Managed"})["nodes"]
    }
    assert inspect.signature(delete_node_tool).parameters["cascade"].default is True
    assert inspect.signature(clean_graphs_tool).parameters["dry_run"].default is False


def test_mcp_delete_node_reports_not_found_without_changing_graph(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    server = build_server()
    created = _call_tool(server, "create_graph", {"name": "Existing"})
    graph_path = Path(created["path"])
    original = graph_path.read_text(encoding="utf-8")

    with pytest.raises(ToolError, match="NOT_FOUND"):
        asyncio.run(server.call_tool("delete_node", {"name": "Missing", "node": "absent"}))
    with pytest.raises(ToolError, match="NOT_FOUND"):
        asyncio.run(server.call_tool("delete_node", {"name": "Existing", "node": "absent"}))

    assert graph_path.read_text(encoding="utf-8") == original


def test_harness_ingests_arbitrary_file_with_context_md_and_links(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "auth.py").write_text("def verify():\n    return True\n", encoding="utf-8")
    frontend = repo / "checkout.tsx"
    frontend.write_text("export function Checkout() { return null; }\n", encoding="utf-8")

    server = build_server()
    _call_tool(server, "create_context_graph", {"name": "App", "folder": str(repo)})

    found = _call_tool(server, "list_nodes", {"name": "App", "node_type": "file", "query": "auth.py"})
    assert found["count"] == 1
    verify_id = found["nodes"][0]["id"]

    ingested = _call_tool(
        server,
        "ingest_file",
        {
            "name": "App",
            "source": str(frontend),
            "markdown": "# Checkout UI\n\nRenders checkout.\n\n## Auth {references}\n\nCalls verify.\n",
            "links": [{"target": verify_id, "type": "references"}],
        },
    )
    assert ingested["context_path"].endswith(".md")
    assert "graphs/App/context/" in ingested["context_path"]
    assert not (repo / "checkout.tsx.md").exists()

    linked = _call_tool(
        server,
        "neighbors",
        {"name": "App", "node": ingested["document_id"], "edge_type": "references"},
    )["neighbors"]
    assert verify_id in {item["id"] for item in linked}
    assert any(item["label"] == "Auth" and item["type"] == "chunk" for item in linked)

    doc_payload = _call_tool(server, "get_payload", {"name": "App", "node": ingested["document_id"]})
    assert "Renders checkout." in doc_payload["payload"]["text"]


def test_create_graph_tool_blocks_escaped_name(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    server = build_server()

    with pytest.raises(ToolError, match="graphs directory"):
        asyncio.run(server.call_tool("create_graph", {"name": "../../outside"}))


@pytest.mark.parametrize("bad_name", ["team/api", r"team\api"])
def test_mcp_create_tools_reject_path_separators_in_graph_name(monkeypatch, tmp_path, bad_name):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("def run():\n    return 1\n", encoding="utf-8")
    server = build_server()

    with pytest.raises(ToolError, match=r"PATH_ESCAPE:"):
        asyncio.run(server.call_tool("create_graph", {"name": bad_name}))
    with pytest.raises(ToolError, match=r"PATH_ESCAPE:"):
        asyncio.run(
            server.call_tool(
                "create_context_graph",
                {"name": bad_name, "folder": str(repo)},
            )
        )

    episodic_dir = home / ".episodic"
    assert not (episodic_dir / "graphs.json").exists()
    assert not (episodic_dir / "graphs").exists()


def test_parse_args_and_http_transport_dispatch(monkeypatch):
    defaults = parse_args([])
    assert (defaults.transport, defaults.host, defaults.port) == ("stdio", "127.0.0.1", 8000)

    http = parse_args(["--transport", "streamable-http", "--host", "0.0.0.0", "--port", "9100"])
    assert (http.transport, http.host, http.port) == ("streamable-http", "0.0.0.0", 9100)
    assert parse_args(["--workspace", "/workspace"]).workspace == "/workspace"

    calls = []

    class FakeServer:
        def run(self, **kwargs):
            calls.append(kwargs)

    monkeypatch.setattr("episodic.mcp_server.build_server", lambda: FakeServer())
    main([])
    main(["--allow-remote"])
    main(["--transport", "streamable-http", "--host", "127.0.0.1", "--port", "8123"])
    main(["--transport", "sse", "--port", "8124"])

    assert calls == [
        {"transport": "stdio"},
        {"transport": "stdio"},
        {"transport": "streamable-http", "host": "127.0.0.1", "port": 8123},
        {"transport": "sse", "host": "127.0.0.1", "port": 8124},
    ]


def test_streamable_http_app_mounts_mcp_route():
    routes = {route.path for route in build_server().streamable_http_app().routes}
    assert "/mcp" in routes


def test_build_server_requires_an_existing_workspace_directory(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    file_path = tmp_path / "file.txt"
    file_path.write_text("not a directory", encoding="utf-8")

    assert build_server(workspace=workspace) is not None
    with pytest.raises(ValueError, match="workspace directory does not exist"):
        build_server(workspace=tmp_path / "missing")
    with pytest.raises(ValueError, match="workspace must be an existing directory"):
        build_server(workspace=file_path)


@pytest.fixture
def workspace_ingestion_scenario(tmp_path):
    workspace = tmp_path / "workspace"
    repo = workspace / "repo"
    repo.mkdir(parents=True)
    workspace_alias = tmp_path / "workspace-alias"
    workspace_alias.symlink_to(workspace, target_is_directory=True)
    note = repo / "note.md"
    note.write_text("# Notes\n\nInside workspace.\n", encoding="utf-8")
    source = repo / "source.py"
    source.write_text("inside workspace\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_note = outside / "note.md"
    outside_note.write_text("# Outside\n\nPrivate.\n", encoding="utf-8")
    outside_source = outside / "source.py"
    outside_source.write_text("outside workspace\n", encoding="utf-8")
    (workspace / "escaped-folder").symlink_to(outside, target_is_directory=True)
    (workspace / "escaped-note.md").symlink_to(outside_note)
    (workspace / "escaped-source.py").symlink_to(outside_source)

    allowed_calls = [
        ("create_context_graph", {"name": "Workspace", "folder": str(repo)}),
        ("ingest_node", {"name": "Workspace", "source": str(note)}),
        (
            "ingest_file",
            {"name": "Workspace", "source": str(source), "markdown": "# Source\n\nInside.\n"},
        ),
    ]
    rejected_calls = [
        (
            "create_context_graph",
            {"name": "Traversal", "folder": str(workspace / ".." / "outside")},
        ),
        ("create_context_graph", {"name": "SymlinkFolder", "folder": str(workspace / "escaped-folder")}),
        ("ingest_node", {"name": "Workspace", "source": str(workspace / ".." / "outside" / "note.md")}),
        ("ingest_node", {"name": "Workspace", "source": str(workspace / "escaped-note.md")}),
        (
            "ingest_file",
            {
                "name": "Workspace",
                "source": str(workspace / ".." / "outside" / "source.py"),
                "markdown": "# Source\n\nOutside.\n",
            },
        ),
        (
            "ingest_file",
            {
                "name": "Workspace",
                "source": str(workspace / "escaped-source.py"),
                "markdown": "# Source\n\nOutside.\n",
            },
        ),
    ]
    return workspace, workspace_alias, allowed_calls, rejected_calls


def test_streamable_http_confines_folder_and_file_ingestion_to_workspace(
    monkeypatch, tmp_path, workspace_ingestion_scenario
):
    from starlette.testclient import TestClient

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    _, workspace_alias, allowed_calls, rejected_calls = workspace_ingestion_scenario

    server = build_server(workspace=workspace_alias)
    with TestClient(server.streamable_http_app(), base_url="http://127.0.0.1:8000") as client:
        headers = {"Accept": "application/json, text/event-stream"}
        initialized = client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "workspace-test", "version": "1.0"},
                },
            },
        )
        assert initialized.status_code == 200
        headers["mcp-session-id"] = initialized.headers["mcp-session-id"]
        client.post(
            "/mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )

        def call_tool(identifier: int, name: str, arguments: dict) -> dict:
            response = client.post(
                "/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": identifier,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": arguments},
                },
            )
            assert response.status_code == 200
            return _parse_sse_or_json(response)["result"]

        for identifier, (tool_name, arguments) in enumerate(allowed_calls, start=2):
            result = call_tool(identifier, tool_name, arguments)
            assert not result.get("isError", False)
        for identifier, (tool_name, arguments) in enumerate(rejected_calls, start=5):
            result = call_tool(identifier, tool_name, arguments)
            assert result["isError"] is True
            assert "PATH_ESCAPE:" in result["content"][0]["text"]


def test_concurrent_writes_to_same_graph_preserve_all_updates(monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    repo.mkdir()
    files = []
    for i in range(10):
        f = repo / f"mod_{i}.ts"
        f.write_text(f"export const v{i} = {i};\n", encoding="utf-8")
        files.append(f)

    server = build_server()
    _call_tool(server, "create_graph", {"name": "Concurrent"})

    def ingest_one(index: int) -> dict:
        return _call_tool(
            server,
            "ingest_file",
            {
                "name": "Concurrent",
                "source": str(files[index]),
                "markdown": f"# Module {index}\n\nDetails {index}.\n",
            },
        )

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(ingest_one, range(len(files))))

    def link_one(index: int) -> dict:
        nxt = (index + 1) % len(results)
        return _call_tool(
            server,
            "link",
            {
                "name": "Concurrent",
                "source": results[index]["file_id"],
                "target": results[nxt]["file_id"],
                "edge_type": "calls",
            },
        )

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(link_one, range(len(files))))

    nodes = _call_tool(server, "list_nodes", {"name": "Concurrent", "limit": 200})["nodes"]
    file_labels = {n["label"] for n in nodes if n["type"] == "file"}
    assert file_labels == {f"mod_{i}.ts" for i in range(10)}
    for i in range(len(results)):
        nxt = (i + 1) % len(results)
        neighbors = _call_tool(
            server,
            "neighbors",
            {"name": "Concurrent", "node": results[i]["file_id"], "edge_type": "calls"},
        )["neighbors"]
        assert [item["id"] for item in neighbors] == [results[nxt]["file_id"]]


def test_concurrent_bidirectional_mcp_merge_graphs_completes_without_deadlock(
    monkeypatch, tmp_path
):
    from concurrent.futures import ThreadPoolExecutor
    import threading

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    repo.mkdir()
    alpha_files = [repo / "alpha_0.py", repo / "alpha_1.py"]
    beta_files = [repo / "beta_0.py", repo / "beta_1.py"]
    for file_path in (*alpha_files, *beta_files):
        file_path.write_text(f"# {file_path.name}\n", encoding="utf-8")

    server = build_server()
    _call_tool(server, "create_graph", {"name": "Alpha"})
    _call_tool(server, "create_graph", {"name": "Beta"})

    a_ingested = [
        _call_tool(
            server,
            "ingest_file",
            {
                "name": "Alpha",
                "source": str(path),
                "markdown": f"# {path.name}\n\nAlpha body {idx}.\n",
            },
        )
        for idx, path in enumerate(alpha_files)
    ]
    b_ingested = [
        _call_tool(
            server,
            "ingest_file",
            {
                "name": "Beta",
                "source": str(path),
                "markdown": f"# {path.name}\n\nBeta body {idx}.\n",
            },
        )
        for idx, path in enumerate(beta_files)
    ]
    _call_tool(
        server,
        "link",
        {
            "name": "Alpha",
            "source": a_ingested[0]["file_id"],
            "target": a_ingested[1]["file_id"],
            "edge_type": "calls",
        },
    )
    _call_tool(
        server,
        "link",
        {
            "name": "Beta",
            "source": b_ingested[0]["file_id"],
            "target": b_ingested[1]["file_id"],
            "edge_type": "references",
        },
    )

    pool = ThreadPoolExecutor(max_workers=4)
    try:
        for _ in range(5):
            barrier = threading.Barrier(4, timeout=5)

            def run_merge(into: str, source: str, gate: threading.Barrier = barrier) -> dict:
                gate.wait()
                return _call_tool(server, "merge_graphs", {"into": into, "source": source})

            directions = [("Alpha", "Beta"), ("Beta", "Alpha"), ("Alpha", "Beta"), ("Beta", "Alpha")]
            futures = [pool.submit(run_merge, into, src) for into, src in directions]
            for future in futures:
                assert future.result(timeout=10)["conflicts"] == []
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    expected_node_ids = {
        *(item["file_id"] for item in (*a_ingested, *b_ingested)),
        *(item["document_id"] for item in (*a_ingested, *b_ingested)),
        *(cid for item in (*a_ingested, *b_ingested) for cid in item["chunk_ids"]),
    }
    for graph_name in ("Alpha", "Beta"):
        nodes = _call_tool(server, "list_nodes", {"name": graph_name, "limit": 200})["nodes"]
        assert {node["id"] for node in nodes} == expected_node_ids
        assert _call_tool(
            server,
            "neighbors",
            {"name": graph_name, "node": a_ingested[0]["file_id"], "edge_type": "calls"},
        )["neighbors"][0]["id"] == a_ingested[1]["file_id"]
        assert _call_tool(
            server,
            "neighbors",
            {"name": graph_name, "node": b_ingested[0]["file_id"], "edge_type": "references"},
        )["neighbors"][0]["id"] == b_ingested[1]["file_id"]
        payload = _call_tool(
            server, "get_payload", {"name": graph_name, "node": b_ingested[0]["document_id"]}
        )["payload"]
        assert payload is not None and "Beta body 0." in payload["text"]


def test_create_graph_tool_rejects_duplicate_name_cleanly(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    server = build_server()

    created = _call_tool(server, "create_graph", {"name": "Shared"})
    other_dir = tmp_path / "other"

    with pytest.raises(ToolError, match="already registered"):
        asyncio.run(server.call_tool("create_graph", {"name": "Shared", "directory": str(other_dir)}))

    assert not (other_dir / "graph.json").exists()
    listed = _call_tool(server, "list_graphs", {})["graphs"]
    assert [(item["name"], item["path"]) for item in listed] == [("Shared", created["path"])]


def test_list_graphs_continues_after_non_object_graph_json(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    server = build_server()
    healthy = _call_tool(server, "create_graph", {"name": "Healthy"})
    invalid_graph = tmp_path / "damaged" / "graph.json"
    invalid_graph.parent.mkdir()
    invalid_graph.write_text('["not", "an object"]\n', encoding="utf-8")
    graph_store.register_graph(invalid_graph)
    invalid_content = invalid_graph.read_text(encoding="utf-8")
    registry = graph_store.registry_path()
    registry_content = registry.read_text(encoding="utf-8")

    listed = _call_tool(server, "list_graphs", {})["graphs"]
    by_name = {graph["name"]: graph for graph in listed}

    assert set(by_name) == {"Healthy", "damaged"}
    assert by_name["Healthy"]["path"] == healthy["path"]
    assert by_name["Healthy"]["node_count"] == 0
    assert by_name["Healthy"]["updated"]
    assert by_name["damaged"] == {
        "name": "damaged",
        "path": str(invalid_graph.resolve()),
        "node_count": None,
        "updated": None,
    }
    assert invalid_graph.read_text(encoding="utf-8") == invalid_content
    assert registry.read_text(encoding="utf-8") == registry_content


def test_list_graphs_counts_hot_nodes_without_decoding_payloads(monkeypatch, tmp_path):
    from datetime import datetime

    import episodic.model.document as document
    from episodic.model import HotNode, Provenance
    from episodic.model.document import load_graph, save_graph

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    server = build_server()
    created = _call_tool(server, "create_graph", {"name": "Payloads"})
    graph_path = Path(created["path"])
    graph_name, graph = load_graph(graph_path)
    binary = graph.add_node(
        HotNode(
            node_id("file", "diagram.bin", "diagram.bin"),
            "file",
            "diagram.bin",
            Provenance("diagram.bin", None),
        )
    )
    note = graph.add_node(
        HotNode(
            node_id("file", "note.txt", "note.txt"),
            "file",
            "note.txt",
            Provenance("note.txt", None),
        )
    )
    graph.put_payload(binary.id, b"\x89PNG\r\n\x1a\n\x00\xff\xfe\xfd")
    graph.put_payload(note.id, b'{"payloads": {"text": "brace }"}}')
    save_graph(graph_path, graph_name, graph)
    missing = tmp_path / "gone" / "graph.json"
    graph_store.register_graph(missing)

    def fail_decode(_payload):
        raise AssertionError("payload decoded")

    parsed = []
    original_loads = graph_store.json.loads

    def spy_loads(text, *args, **kwargs):
        value = original_loads(text, *args, **kwargs)
        parsed.append(value)
        return value

    monkeypatch.setattr(document, "_decode_payload", fail_decode)
    monkeypatch.setattr(graph_store.json, "loads", spy_loads)
    listed = _call_tool(server, "list_graphs", {})["graphs"]
    by_name = {item["name"]: item for item in listed}
    updated = datetime.fromtimestamp(graph_path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
    counted = [item for item in parsed if isinstance(item, dict) and "nodes" in item]

    assert len(counted) == 1
    assert graph_path.read_text(encoding="utf-8").count('"payloads"') == 1
    assert "base64" in (graph_path.parent / "payloads" / f"{binary.id}.json").read_text(encoding="utf-8")
    assert by_name["Payloads"] == {
        "name": "Payloads",
        "path": created["path"],
        "node_count": 2,
        "updated": updated,
    }
    assert by_name["gone"] == {
        "name": "gone",
        "path": str(missing.resolve()),
        "node_count": None,
        "updated": None,
    }


def test_http_transport_rejects_non_loopback_without_allow_remote_or_token(monkeypatch):
    calls = []
    build_calls = []
    workspace = Path("workspace")

    class FakeServer:
        def run(self, **kwargs):
            calls.append(kwargs)

    monkeypatch.setattr(
        "episodic.mcp_server.build_server",
        lambda *a, **kw: build_calls.append(kw) or FakeServer(),
    )

    with pytest.raises(ValueError, match="non-loopback"):
        main(["--transport", "streamable-http", "--host", "0.0.0.0"])
    with pytest.raises(ValueError, match="non-loopback"):
        main(["--transport", "sse", "--host", "192.168.1.20"])
    with pytest.raises(ValueError, match="bearer token"):
        main(["--transport", "streamable-http", "--host", "0.0.0.0", "--token", "   "])
    with pytest.raises(ValueError, match="--workspace"):
        main(["--transport", "streamable-http", "--host", "0.0.0.0", "--allow-remote"])
    with pytest.raises(ValueError, match="--workspace"):
        main(["--transport", "sse", "--host", "0.0.0.0", "--allow-remote"])
    with pytest.raises(ValueError, match="--workspace"):
        main(["--transport", "streamable-http", "--host", "0.0.0.0", "--token", "secret-token"])
    with pytest.raises(ValueError, match="--workspace"):
        main(["--transport", "sse", "--host", "0.0.0.0", "--token", "secret-token"])

    main(["--transport", "streamable-http", "--host", "localhost"])
    main(["--transport", "streamable-http", "--host", "::1"])
    main([
        "--transport",
        "streamable-http",
        "--host",
        "0.0.0.0",
        "--allow-remote",
        "--workspace",
        str(workspace),
    ])
    main([
        "--transport",
        "sse",
        "--host",
        "0.0.0.0",
        "--token",
        "secret-token",
        "--workspace",
        str(workspace),
    ])

    assert calls == [
        {"transport": "streamable-http", "host": "localhost", "port": 8000},
        {"transport": "streamable-http", "host": "::1", "port": 8000},
        {"transport": "streamable-http", "host": "0.0.0.0", "port": 8000},
        {"transport": "sse", "host": "0.0.0.0", "port": 8000},
    ]
    assert build_calls == [
        {},
        {},
        {"workspace": "workspace"},
        {"token": "secret-token", "workspace": "workspace"},
    ]


def test_http_transport_enforces_bearer_token_and_restricts_create_graph_directory(monkeypatch, tmp_path):
    from starlette.testclient import TestClient

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    server = build_server(token="top-secret")

    with TestClient(server.sse_app(), base_url="http://127.0.0.1:8000") as sse_client:
        health = sse_client.get("/health")
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}
        assert sse_client.get("/sse").status_code == 401
        assert sse_client.post("/messages/", json={}).status_code == 401

    with TestClient(server.streamable_http_app(), base_url="http://127.0.0.1:8000") as client:
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}
        assert client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"}).status_code == 401
        assert (
            client.post(
                "/mcp",
                headers={"Authorization": "Bearer wrong"},
                json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
            ).status_code
            == 401
        )

        headers = {
            "Authorization": "Bearer top-secret",
            "Accept": "application/json, text/event-stream",
        }
        init = client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1.0"},
                },
            },
        )
        assert init.status_code == 200
        headers["mcp-session-id"] = init.headers["mcp-session-id"]

        client.post(
            "/mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )

        outside = tmp_path / "outside"
        rejected = client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "create_graph",
                    "arguments": {"name": "Escaped", "directory": str(outside)},
                },
            },
        )
        assert rejected.status_code == 200
        rejected_body = _parse_sse_or_json(rejected)
        assert rejected_body["result"]["isError"] is True
        assert "graphs directory" in rejected_body["result"]["content"][0]["text"]
        assert not (outside / "graph.json").exists()

        managed = tmp_path / "home" / ".episodic" / "graphs" / "custom-dir"
        allowed = client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "create_graph",
                    "arguments": {"name": "Managed", "directory": str(managed)},
                },
            },
        )
        assert allowed.status_code == 200
        allowed_body = _parse_sse_or_json(allowed)
        assert not allowed_body["result"].get("isError", False)
        assert (managed / "graph.json").is_file()


def _parse_sse_or_json(response) -> dict:
    if response.headers.get("content-type", "").startswith("application/json"):
        return response.json()
    for line in response.text.splitlines():
        if line.startswith("data: "):
            return json.loads(line[len("data: "):])
    raise AssertionError(f"unexpected response payload: {response.text}")


def test_get_payload_handles_missing_and_binary_payloads(monkeypatch, tmp_path):
    import base64

    import episodic.graph as graph_store
    from episodic.model.document import load_graph, save_graph

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "mod.py").write_text("def compute():\n    return 42\n", encoding="utf-8")

    server = build_server()
    summary = _call_tool(server, "create_context_graph", {"name": "Payloads", "folder": str(repo)})

    file_node = _call_tool(server, "list_nodes", {"name": "Payloads", "node_type": "file"})["nodes"][0]
    file_payload = _call_tool(server, "get_payload", {"name": "Payloads", "node": file_node["id"]})
    assert file_payload["payload"] is None
    assert file_payload["provenance"]["source_path"].endswith("mod.py")

    raw_binary = b"\x89PNG\r\n\x1a\n\x00\xff\xfe\xfd"
    graph_path = graph_store.resolve_registered_graph("Payloads")
    gname, graph = load_graph(graph_path)
    graph.put_payload(summary["root_id"], b"root text payload")
    graph.put_payload(file_node["id"], raw_binary)
    save_graph(graph_path, gname, graph)
    linked = _call_tool(
        server,
        "link",
        {
            "name": "Payloads",
            "source": summary["root_id"],
            "target": file_node["id"],
            "edge_type": "references",
        },
    )
    assert linked["type"] == "references"

    import episodic.mcp_server as mcp_server

    original_load_graph = mcp_server.load_graph
    load_options = []

    def observed_load_graph(path, **kwargs):
        load_options.append(kwargs)
        return original_load_graph(path, **kwargs)

    monkeypatch.setattr(mcp_server, "load_graph", observed_load_graph)
    listed = _call_tool(server, "list_nodes", {"name": "Payloads"})
    assert listed["count"] == 2
    assert {node["id"] for node in listed["nodes"]} == {summary["root_id"], file_node["id"]}
    neighbors = _call_tool(server, "neighbors", {"name": "Payloads", "node": summary["root_id"]})
    assert neighbors["neighbors"] == [
        {"id": file_node["id"], "type": file_node["type"], "label": file_node["label"]}
    ]
    binary_payload = _call_tool(server, "get_payload", {"name": "Payloads", "node": file_node["id"]})

    assert load_options == [
        {"load_payloads": False, "load_edges": False},
        {"load_payloads": False},
        {"load_payloads": False},
    ]
    assert binary_payload["payload"] == {"base64": base64.b64encode(raw_binary).decode("ascii")}
    assert base64.b64decode(binary_payload["payload"]["base64"]) == raw_binary


def test_get_payload_prefers_inline_body_over_side_store(monkeypatch, tmp_path):
    from episodic.model import HotNode, Provenance
    from episodic.model.document import load_graph, save_graph

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    server = build_server()
    created = _call_tool(server, "create_graph", {"name": "Payloads"})
    graph_path = Path(created["path"])
    graph_name, graph = load_graph(graph_path)
    node = graph.add_node(
        HotNode("inline-node", "document", "Inline", Provenance("inline.md", None))
    )
    graph.put_payload(node.id, b"side-store body")
    save_graph(graph_path, graph_name, graph)

    saved = json.loads(graph_path.read_text(encoding="utf-8"))
    saved["payloads"] = {node.id: {"text": "inline canonical"}}
    graph_path.write_text(json.dumps(saved, indent=2) + "\n", encoding="utf-8")
    (graph_path.parent / "payloads" / f"{node.id}.json").write_text(
        '{"text": "stale side store"}\n', encoding="utf-8"
    )

    payload = _call_tool(server, "get_payload", {"name": "Payloads", "node": node.id})

    assert payload["payload"] == {"text": "inline canonical"}


def test_mcp_hot_mutation_and_save_preserve_side_store_bodies(monkeypatch, tmp_path):
    from episodic.model import HotNode, Provenance
    from episodic.model.document import load_graph, save_graph

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    server = build_server()
    created = _call_tool(server, "create_graph", {"name": "Payloads"})
    graph_path = Path(created["path"])
    graph_name, graph = load_graph(graph_path)
    dropped = graph.add_node(
        HotNode("dropped-node", "document", "Dropped", Provenance("dropped.md", None))
    )
    kept = graph.add_node(
        HotNode("kept-node", "document", "Kept", Provenance("kept.md", None))
    )
    graph.put_payload(dropped.id, b"dropped body")
    graph.put_payload(kept.id, b"kept body")
    save_graph(graph_path, graph_name, graph)

    _name, hot = load_graph(graph_path, load_payloads=False)
    hot.nodes[kept.id] = HotNode(kept.id, "document", "Kept renamed", kept.provenance_ref)
    hot.payloads.pop(dropped.id, None)
    save_graph(graph_path, graph_name, hot)

    assert _call_tool(server, "get_payload", {"name": "Payloads", "node": dropped.id})[
        "payload"
    ] is None
    assert _call_tool(server, "get_payload", {"name": "Payloads", "node": kept.id})[
        "payload"
    ] == {"text": "kept body"}
    labels = {
        node["id"]: node["label"]
        for node in _call_tool(server, "list_nodes", {"name": "Payloads"})["nodes"]
    }
    assert labels[kept.id] == "Kept renamed"

    _call_tool(
        server,
        "link",
        {
            "name": "Payloads",
            "source": dropped.id,
            "target": kept.id,
            "edge_type": "references",
        },
    )
    assert _call_tool(server, "get_payload", {"name": "Payloads", "node": kept.id})[
        "payload"
    ] == {"text": "kept body"}


def test_sse_app_mounts_sse_route():
    routes = {route.path for route in build_server().sse_app().routes}
    assert "/sse" in routes


def test_list_nodes_enforces_limit_bounds(monkeypatch, tmp_path):
    from episodic.mcp_server import list_nodes_tool

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    server = build_server()
    _call_tool(server, "create_graph", {"name": "Bounded"})

    for bad_limit in (0, -1, 2001):
        with pytest.raises(ToolError, match="limit must be between 1 and 2000"):
            asyncio.run(server.call_tool("list_nodes", {"name": "Bounded", "limit": bad_limit}))

    for bool_limit in (True, False):
        with pytest.raises(ToolError, match="valid integer"):
            asyncio.run(server.call_tool("list_nodes", {"name": "Bounded", "limit": bool_limit}))
        with pytest.raises(ValueError, match="limit must be between 1 and 2000"):
            list_nodes_tool("Bounded", limit=bool_limit)

    assert _call_tool(server, "list_nodes", {"name": "Bounded", "limit": 1})["count"] == 0
    assert _call_tool(server, "list_nodes", {"name": "Bounded", "limit": 2000})["count"] == 0


def test_list_nodes_pages_with_offset_total_and_truncated(monkeypatch, tmp_path):
    from episodic.model.document import load_graph, save_graph
    from episodic.model.types import HotNode, Provenance

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    server = build_server()
    created = _call_tool(server, "create_graph", {"name": "Paged"})
    graph_path = Path(created["path"])
    graph_name, graph = load_graph(graph_path)
    ordered_ids = ["c", "a", "b", "e", "d"]
    for node_id in ordered_ids:
        graph.add_node(HotNode(node_id, "note", node_id, Provenance(f"{node_id}.md", None)))
    save_graph(graph_path, graph_name, graph)

    pages = [
        _call_tool(server, "list_nodes", {"name": "Paged", "limit": 2, "offset": offset})
        for offset in (0, 2, 4)
    ]
    assert [page["total"] for page in pages] == [5, 5, 5]
    assert [page["truncated"] for page in pages] == [True, True, False]
    assert [page["count"] for page in pages] == [2, 2, 1]
    seen: list[str] = []
    for page in pages:
        assert page["count"] == len(page["nodes"])
        ids = [node["id"] for node in page["nodes"]]
        assert not set(ids) & set(seen)
        seen.extend(ids)
    assert seen == ordered_ids

    past = _call_tool(server, "list_nodes", {"name": "Paged", "limit": 2, "offset": 6})
    assert past["nodes"] == []
    assert past["count"] == 0
    assert past["truncated"] is False
    assert past["total"] == 5


def test_list_nodes_pagination_follows_the_filtered_match_set(monkeypatch, tmp_path):
    from episodic.model.document import load_graph, save_graph
    from episodic.model.types import HotNode, Provenance

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    server = build_server()
    created = _call_tool(server, "create_graph", {"name": "Filtered"})
    graph_path = Path(created["path"])
    graph_name, graph = load_graph(graph_path)
    for node_id, node_type, label in (
        ("c", "file", "Alpha"),
        ("a", "note", "Alpha note"),
        ("b", "file", "beta"),
        ("e", "note", "gamma"),
        ("d", "file", "alphabet"),
    ):
        graph.add_node(HotNode(node_id, node_type, label, Provenance(f"{node_id}.md", None)))
    save_graph(graph_path, graph_name, graph)

    files = [
        _call_tool(
            server,
            "list_nodes",
            {"name": "Filtered", "node_type": "file", "limit": 2, "offset": offset},
        )
        for offset in (0, 2)
    ]
    assert [page["total"] for page in files] == [3, 3]
    assert [page["truncated"] for page in files] == [True, False]
    assert [page["count"] for page in files] == [2, 1]
    assert [[node["id"] for node in page["nodes"]] for page in files] == [["c", "b"], ["d"]]

    alpha = [
        _call_tool(
            server,
            "list_nodes",
            {"name": "Filtered", "query": "alpha", "limit": 2, "offset": offset},
        )
        for offset in (0, 2)
    ]
    assert [page["total"] for page in alpha] == [3, 3]
    assert [page["truncated"] for page in alpha] == [True, False]
    assert [[node["id"] for node in page["nodes"]] for page in alpha] == [["c", "a"], ["d"]]

    both = _call_tool(
        server,
        "list_nodes",
        {"name": "Filtered", "node_type": "file", "query": "alpha", "limit": 1, "offset": 1},
    )
    assert both["total"] == 2
    assert both["truncated"] is False
    assert both["count"] == 1
    assert [node["id"] for node in both["nodes"]] == ["d"]


def test_list_nodes_rejects_invalid_offset(monkeypatch, tmp_path):
    from episodic.mcp_server import list_nodes_tool

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    server = build_server()
    _call_tool(server, "create_graph", {"name": "Bounded"})

    with pytest.raises(ToolError, match="VALIDATION_ERROR"):
        asyncio.run(server.call_tool("list_nodes", {"name": "Bounded", "offset": -1}))
    with pytest.raises(ValueError):
        list_nodes_tool("Bounded", offset=-1)

    with pytest.raises(ToolError, match="valid integer"):
        asyncio.run(server.call_tool("list_nodes", {"name": "Bounded", "offset": True}))
    with pytest.raises(ValueError):
        list_nodes_tool("Bounded", offset=True)


def test_create_graph_tool_rejects_empty_directory(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    server = build_server()

    for empty_dir in ("", "   "):
        with pytest.raises(ToolError, match="cannot be empty"):
            asyncio.run(server.call_tool("create_graph", {"name": "EmptyDir", "directory": empty_dir}))


def test_sse_authenticated_stream_enforces_create_graph_directory_restriction(monkeypatch, tmp_path):
    import anyio

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    server = build_server(token="top-secret")
    app = server.sse_app()

    async def exercise() -> tuple[dict, dict]:
        to_client_send, to_client_recv = anyio.create_memory_object_stream(100)
        from_client_send, from_client_recv = anyio.create_memory_object_stream(100)

        async def sse_send(msg):
            await to_client_send.send(msg)

        async def sse_recv():
            return await from_client_recv.receive()

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/sse",
            "raw_path": b"/sse",
            "query_string": b"",
            "headers": [
                (b"host", b"127.0.0.1:8000"),
                (b"authorization", b"Bearer top-secret"),
            ],
            "client": ("127.0.0.1", 12345),
            "server": ("127.0.0.1", 8000),
        }

        async def post_msg(path_and_query: str, body: dict) -> list[dict]:
            path, _, qs = path_and_query.partition("?")
            payload = json.dumps(body).encode("utf-8")
            sent = False

            async def recv():
                nonlocal sent
                if not sent:
                    sent = True
                    return {"type": "http.request", "body": payload, "more_body": False}
                return {"type": "http.disconnect"}

            responses: list[dict] = []

            async def snd(msg):
                responses.append(msg)

            await app(
                {
                    "type": "http",
                    "asgi": {"version": "3.0"},
                    "http_version": "1.1",
                    "method": "POST",
                    "scheme": "http",
                    "path": path,
                    "raw_path": path.encode(),
                    "query_string": qs.encode(),
                    "headers": [
                        (b"host", b"127.0.0.1:8000"),
                        (b"authorization", b"Bearer top-secret"),
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(payload)).encode()),
                    ],
                    "client": ("127.0.0.1", 12345),
                    "server": ("127.0.0.1", 8000),
                },
                recv,
                snd,
            )
            return responses

        outside = tmp_path / "outside"
        managed = tmp_path / "home" / ".episodic" / "graphs" / "sse-managed"
        results: dict[int, dict] = {}

        async with anyio.create_task_group() as tg:
            tg.start_soon(app, scope, sse_recv, sse_send)
            endpoint = None
            while True:
                msg = await to_client_recv.receive()
                if msg["type"] == "http.response.start":
                    assert msg["status"] == 200
                elif msg["type"] == "http.response.body":
                    text = msg.get("body", b"").decode("utf-8")
                    for line in text.splitlines():
                        if not line.startswith("data: "):
                            continue
                        data = line[len("data: "):]
                        if endpoint is None:
                            endpoint = data
                            res = await post_msg(
                                endpoint,
                                {
                                    "jsonrpc": "2.0",
                                    "id": 1,
                                    "method": "initialize",
                                    "params": {
                                        "protocolVersion": "2025-03-26",
                                        "capabilities": {},
                                        "clientInfo": {"name": "test", "version": "1.0"},
                                    },
                                },
                            )
                            assert res[0]["status"] == 202
                        else:
                            parsed = json.loads(data)
                            results[parsed["id"]] = parsed
                            if parsed["id"] == 1:
                                await post_msg(endpoint, {"jsonrpc": "2.0", "method": "notifications/initialized"})
                                res = await post_msg(
                                    endpoint,
                                    {
                                        "jsonrpc": "2.0",
                                        "id": 2,
                                        "method": "tools/call",
                                        "params": {
                                            "name": "create_graph",
                                            "arguments": {"name": "BadSSE", "directory": str(outside)},
                                        },
                                    },
                                )
                                assert res[0]["status"] == 202
                            elif parsed["id"] == 2:
                                res = await post_msg(
                                    endpoint,
                                    {
                                        "jsonrpc": "2.0",
                                        "id": 3,
                                        "method": "tools/call",
                                        "params": {
                                            "name": "create_graph",
                                            "arguments": {"name": "GoodSSE", "directory": str(managed)},
                                        },
                                    },
                                )
                                assert res[0]["status"] == 202
                            elif parsed["id"] == 3:
                                await from_client_send.send({"type": "http.disconnect"})
                                tg.cancel_scope.cancel()
                                return results[2], results[3]

    rejected, allowed = anyio.run(exercise)
    assert rejected["result"]["isError"] is True
    assert "graphs directory" in rejected["result"]["content"][0]["text"]
    assert not (tmp_path / "outside" / "graph.json").exists()
    assert not allowed["result"].get("isError", False)
    assert (tmp_path / "home" / ".episodic" / "graphs" / "sse-managed" / "graph.json").is_file()


def test_sse_confines_folder_and_file_ingestion_to_workspace(
    monkeypatch, tmp_path, workspace_ingestion_scenario
):
    import anyio

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    workspace, _, allowed_calls, rejected_calls = workspace_ingestion_scenario
    server = build_server(workspace=workspace)
    app = server.sse_app()
    calls = [*allowed_calls, *rejected_calls]

    async def exercise() -> list[dict]:
        to_client_send, to_client_recv = anyio.create_memory_object_stream(100)
        from_client_send, from_client_recv = anyio.create_memory_object_stream(100)

        async def sse_send(message):
            await to_client_send.send(message)

        async def sse_recv():
            return await from_client_recv.receive()

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/sse",
            "raw_path": b"/sse",
            "query_string": b"",
            "headers": [(b"host", b"127.0.0.1:8000")],
            "client": ("127.0.0.1", 12345),
            "server": ("127.0.0.1", 8000),
        }

        async def post_message(path_and_query: str, body: dict) -> None:
            path, _, query = path_and_query.partition("?")
            payload = json.dumps(body).encode("utf-8")
            sent = False

            async def receive():
                nonlocal sent
                if not sent:
                    sent = True
                    return {"type": "http.request", "body": payload, "more_body": False}
                return {"type": "http.disconnect"}

            responses = []

            async def send(message):
                responses.append(message)

            await app(
                {
                    "type": "http",
                    "asgi": {"version": "3.0"},
                    "http_version": "1.1",
                    "method": "POST",
                    "scheme": "http",
                    "path": path,
                    "raw_path": path.encode(),
                    "query_string": query.encode(),
                    "headers": [
                        (b"host", b"127.0.0.1:8000"),
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(payload)).encode()),
                    ],
                    "client": ("127.0.0.1", 12345),
                    "server": ("127.0.0.1", 8000),
                },
                receive,
                send,
            )
            assert next(item["status"] for item in responses if item["type"] == "http.response.start") == 202

        results: dict[int, dict] = {}
        async with anyio.create_task_group() as task_group:
            task_group.start_soon(app, scope, sse_recv, sse_send)
            endpoint = None
            while True:
                message = await to_client_recv.receive()
                if message["type"] == "http.response.start":
                    assert message["status"] == 200
                elif message["type"] == "http.response.body":
                    text = message.get("body", b"").decode("utf-8")
                    for line in text.splitlines():
                        if not line.startswith("data: "):
                            continue
                        data = line[len("data: "):]
                        if endpoint is None:
                            endpoint = data
                            await post_message(
                                endpoint,
                                {
                                    "jsonrpc": "2.0",
                                    "id": 1,
                                    "method": "initialize",
                                    "params": {
                                        "protocolVersion": "2025-03-26",
                                        "capabilities": {},
                                        "clientInfo": {"name": "workspace-test", "version": "1.0"},
                                    },
                                },
                            )
                            continue

                        response = json.loads(data)
                        if response["id"] == 1:
                            await post_message(
                                endpoint,
                                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                            )
                            call_index = 0
                        else:
                            results[response["id"]] = response["result"]
                            call_index = len(results)

                        if call_index < len(calls):
                            tool_name, arguments = calls[call_index]
                            await post_message(
                                endpoint,
                                {
                                    "jsonrpc": "2.0",
                                    "id": call_index + 2,
                                    "method": "tools/call",
                                    "params": {"name": tool_name, "arguments": arguments},
                                },
                            )
                        else:
                            await from_client_send.send({"type": "http.disconnect"})
                            task_group.cancel_scope.cancel()
                            return [results[index] for index in range(2, len(calls) + 2)]

    results = anyio.run(exercise)
    assert all(not result.get("isError", False) for result in results[:3])
    assert all(result["isError"] is True for result in results[3:])
    assert all("PATH_ESCAPE:" in result["content"][0]["text"] for result in results[3:])


def _free_port() -> int:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.mark.parametrize(
    ("transport", "method", "path", "body", "headers"),
    [
        (
            "streamable-http",
            "POST",
            "/mcp",
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "tcp-test", "version": "1.0"},
                    },
                }
            ).encode("utf-8"),
            {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
        ),
        ("sse", "GET", "/sse", None, {"Accept": "text/event-stream"}),
    ],
)
def test_live_uvicorn_tcp_http_and_sse_auth_and_handshake(
    tmp_path, transport, method, path, body, headers
):
    import os
    import subprocess
    import sys
    import time
    import urllib.error
    import urllib.request

    port = _free_port()
    token = "live-secret"
    env = {**os.environ, "HOME": str(tmp_path / "home")}
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "episodic.mcp_server",
            "--transport",
            transport,
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--token",
            token,
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    url = f"http://127.0.0.1:{port}{path}"
    try:
        # Wait for socket readiness: unauthenticated request must be rejected with 401.
        for _ in range(50):
            if proc.poll() is not None:
                raise AssertionError(f"server exited early: {proc.stderr.read()}")
            req = urllib.request.Request(url, data=body, headers=headers, method=method)
            try:
                urllib.request.urlopen(req, timeout=2)
                raise AssertionError("expected 401 for unauthenticated request")
            except urllib.error.HTTPError as exc:
                assert exc.code == 401
                break
            except urllib.error.URLError:
                time.sleep(0.1)
        else:
            raise AssertionError(f"live {transport} server did not start on port {port}")

        authed_req = urllib.request.Request(
            url,
            data=body,
            headers={**headers, "Authorization": f"Bearer {token}"},
            method=method,
        )
        with urllib.request.urlopen(authed_req, timeout=5) as resp:
            assert resp.status == 200
            if transport == "streamable-http":
                text = resp.read().decode("utf-8")
                assert '"serverInfo"' in text
            else:
                first_chunk = resp.readline().decode("utf-8")
                assert first_chunk.startswith("event: endpoint")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def test_mcp_schemas_advertise_typed_enums_and_structured_outputs():
    server = build_server()
    tools = _discover_mcp_tools(server)

    assert list(tools["delete_node"].input_schema["properties"]) == ["name", "node", "cascade"]
    assert "deleted" in tools["delete_node"].output_schema["properties"]
    assert "removed_registry_entries" in tools["clean_graphs"].output_schema["properties"]
    assert tools["delete_node"].annotations.destructive_hint is True
    assert tools["clean_graphs"].annotations.destructive_hint is True
    assert tools["delete_node"].input_schema["properties"]["cascade"]["description"]
    assert tools["clean_graphs"].input_schema["properties"]["dry_run"]["description"]
    delete_node_schema = tools["delete_node"].input_schema
    assert delete_node_schema["required"] == ["name", "node"]
    assert delete_node_schema["properties"]["name"] == {
        "description": "Registered graph name.",
        "title": "Name",
        "type": "string",
    }
    assert delete_node_schema["properties"]["node"] == {
        "description": "Node ID of the node to delete.",
        "title": "Node",
        "type": "string",
    }
    assert delete_node_schema["properties"]["cascade"]["description"] == (
        "Also remove unreferenced child chunk nodes."
    )
    assert delete_node_schema["properties"]["cascade"]["type"] == "boolean"
    assert delete_node_schema["properties"]["cascade"]["default"] is True
    assert "cascade" not in delete_node_schema["required"]
    dry_run_schema = tools["clean_graphs"].input_schema["properties"]["dry_run"]
    assert dry_run_schema["description"] == "Preview cleanup candidates without changing files."
    assert dry_run_schema["type"] == "boolean"
    assert dry_run_schema["default"] is False
    assert "dry_run" not in tools["clean_graphs"].input_schema.get("required", [])
    assert list(tools["create_context_graph"].input_schema["properties"]) == ["name", "folder", "on_exists"]
    assert list(tools["ingest_node"].input_schema["properties"]) == ["name", "source", "edge_type", "tokens"]
    assert list(tools["ingest_file"].input_schema["properties"]) == ["name", "source", "markdown", "links", "tokens"]
    assert tools["ingest_node"].input_schema["properties"]["edge_type"]["enum"] == [
        "contains",
        "imports",
        "calls",
        "references",
        "describes",
    ]
    assert tools["create_context_graph"].input_schema["properties"]["on_exists"]["enum"] == [
        "error",
        "refresh",
        "overwrite",
    ]
    assert tools["ingest_folder_markdown"].input_schema["properties"]["mode"]["enum"] == [
        "markdown",
    ]
    link_def = tools["ingest_file"].input_schema["$defs"]["LinkSpec"]
    assert set(link_def["required"]) == {"target", "type"}
    assert link_def["properties"]["type"]["enum"] == [
        "contains",
        "imports",
        "calls",
        "references",
        "describes",
    ]
    assert "node_count" in tools["create_context_graph"].output_schema["properties"]
    assert "graphs" in tools["list_graphs"].output_schema["properties"]
    assert "offset" in tools["list_nodes"].input_schema["properties"]
    listed_output = tools["list_nodes"].output_schema["properties"]
    for field in ("name", "count", "nodes", "total", "truncated"):
        assert field in listed_output
    assert "create_context_graph" in (server.instructions or "")
    assert "initialize" in tools["create_context_graph"].description.lower()
    assert "does not parse" in tools["create_context_graph"].description.lower()
    assert "ingest_node" in (server.instructions or "")


def _discover_mcp_tools(server=None):
    server = server or build_server()
    return {tool.name: tool for tool in asyncio.run(server.list_tools())}


def _iter_schema_properties(tool):
    schema = tool.input_schema or {}
    for prop_name, prop_schema in schema.get("properties", {}).items():
        yield prop_name, prop_schema
    for def_name, definition in schema.get("$defs", {}).items():
        for prop_name, prop_schema in definition.get("properties", {}).items():
            yield f"{def_name}.{prop_name}", prop_schema


def test_mcp_tool_descriptions_are_compact_and_within_budget():
    tools = _discover_mcp_tools()

    descriptions = {}
    surfaces = []
    for name, tool in tools.items():
        description = (tool.description or "").strip()
        assert description, f"{name} must expose a non-empty description"
        assert len(description) <= 700, f"{name} description is {len(description)} chars"
        lowered = description.lower()
        assert "code-only" not in lowered
        assert '{"target"' not in description
        assert "[{" not in description
        surfaces.append((name, lowered))
        for prop_name, prop_schema in _iter_schema_properties(tool):
            parameter_description = (prop_schema.get("description") or "").strip()
            assert parameter_description, f"{name} has a parameter without a description"
            assert parameter_description not in description, (
                f"{name} repeats a parameter description in its tool description"
            )
            surfaces.append((f"{name}.{prop_name}", parameter_description.lower()))
        descriptions[name] = description

    assert sum(len(description) for description in descriptions.values()) <= 1800

    # Tool and parameter descriptions should not repeat 40+ character boilerplate across tools/list.
    for idx, (first_name, first_text) in enumerate(surfaces):
        for second_name, second_text in surfaces[idx + 1 :]:
            for start in range(max(0, len(first_text) - 39)):
                snippet = first_text[start : start + 40]
                assert snippet not in second_text, (
                    f"{first_name} and {second_name} repeat boilerplate: {snippet!r}"
                )


def test_mcp_every_input_schema_property_has_a_description():
    tools = _discover_mcp_tools()
    for tool_name, tool in tools.items():
        for prop_name, prop_schema in _iter_schema_properties(tool):
            description = (prop_schema.get("description") or "").strip()
            assert description, f"{tool_name}.{prop_name} must have a description"
            assert len(description) <= 700

    link_properties = tools["ingest_file"].input_schema["$defs"]["LinkSpec"]["properties"]
    assert set(link_properties) == {"target", "type", "source"}


def test_mcp_parameter_descriptions_disambiguate_source_and_key_parameters():
    tools = _discover_mcp_tools()

    def prop(tool_name, prop_name):
        return tools[tool_name].input_schema["properties"][prop_name]["description"].lower()

    assert "file path" in prop("ingest_node", "source")
    assert "file path" in prop("ingest_file", "source")
    link_source = prop("link", "source")
    assert "node id" in link_source
    assert "not a file path" in link_source
    assert "node id" in prop("link", "target")
    assert "graph name" in prop("merge_graphs", "source")
    assert "graph name" in prop("merge_graphs", "into")

    link_spec = tools["ingest_file"].input_schema["$defs"]["LinkSpec"]["properties"]
    assert "node id" in link_spec["target"]["description"].lower()
    assert "node id" in link_spec["source"]["description"].lower()
    assert "optional" in link_spec["source"]["description"].lower()
    assert (
        "defaults to the created context document node id"
        in link_spec["source"]["description"].lower()
    )

    node_type = prop("list_nodes", "node_type")
    for value in ("directory", "file", "document", "chunk"):
        assert value in node_type
    query = prop("list_nodes", "query")
    assert "case-insensitive" in query
    assert "label substring" in query
    assert "not a file path" in query
    limit = prop("list_nodes", "limit")
    assert "1" in limit and "2000" in limit

    on_exists = prop("create_context_graph", "on_exists")
    for phrase in ("error", "fail", "refresh", "skeleton", "enrich", "overwrite", "rebuild"):
        assert phrase in on_exists

    assert "node id" in prop("neighbors", "node")
    assert "optional" in prop("neighbors", "edge_type")
    direction = prop("neighbors", "direction")
    assert "out" in direction and "in" in direction

    markdown = prop("ingest_file", "markdown")
    for phrase in (
        "any domain",
        "detailed",
        "self-contained",
        "heading-structured",
        "entrypoint",
        "usable as an entrypoint for future sessions",
        "{describes}",
        "{references}",
        "{calls}",
        "{imports}",
    ):
        assert phrase in markdown


def test_mcp_tool_descriptions_keep_key_behavioral_cues():
    tools = _discover_mcp_tools()

    def desc(tool_name):
        return (tools[tool_name].description or "").lower()

    context_graph = desc("create_context_graph")
    for phrase in ("any domain", "skeleton", "read file", "compact summary"):
        assert phrase in context_graph
    create_graph = desc("create_graph")
    for phrase in ("any domain", "entrypoint", "ingest_file", "ingest_node", "link"):
        assert phrase in create_graph
    ingest_file = desc("ingest_file")
    for phrase in (
        "entrypoint",
        "source artifact",
        "read the source first",
        "<graph_dir>/context/",
        "source node",
    ):
        assert phrase in ingest_file
    list_nodes = desc("list_nodes")
    assert "hot-only" in list_nodes
    assert "no cold payloads" in list_nodes
    neighbors = desc("neighbors")
    assert "get_payload" in neighbors
    assert "hot summaries" in neighbors
    assert "destructive" in desc("delete_graph")
    merge = desc("merge_graphs")
    assert "non-destructive" in merge
    assert "keeps destination values" in merge
    assert "conflict" in merge


@pytest.mark.parametrize("ingest_tool", ["ingest_file", "ingest_node"])
def test_mcp_ingestion_ignores_headings_inside_fenced_blocks(
    monkeypatch, tmp_path, ingest_tool
):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    source = tmp_path / ("artifact.md" if ingest_tool == "ingest_node" else "artifact.ts")
    markdown = (
        "# Entry point {describes}\n\n"
        "Purpose and overview.\n\n"
        "````python\n"
        "# backtick comment\n"
        "## fake backtick heading\n"
        "```\n"
        "### still inside: shorter fence does not close\n"
        "~~~~yaml\n"
        "# a different fence does not close it\n"
        "````\n"
        "## Real section {references}\n\n"
        "Detailed context.\n\n"
        "~~~yaml\n"
        "# tilde comment\n"
        "## fake tilde heading\n"
        "```\n"
        "#### still inside: different fence does not close\n"
        "~~~~~\n"
        "### Final section\n\n"
        "Edge cases and caveats.\n"
    )
    source.write_text(markdown, encoding="utf-8")
    server = build_server()
    _call_tool(server, "create_graph", {"name": "Artifacts"})

    if ingest_tool == "ingest_node":
        ingested = _call_tool(server, ingest_tool, {"name": "Artifacts", "source": str(source)})
        document_id = ingested["id"]
        chunk_ids = {
            node["id"]
            for node in _call_tool(
                server, "neighbors", {"name": "Artifacts", "node": document_id}
            )["neighbors"]
        }
    else:
        ingested = _call_tool(
            server,
            ingest_tool,
            {"name": "Artifacts", "source": str(source), "markdown": markdown},
        )
        document_id = ingested["document_id"]
        chunk_ids = set(ingested["chunk_ids"])

    chunks = _call_tool(server, "neighbors", {"name": "Artifacts", "node": document_id})[
        "neighbors"
    ]
    assert {node["id"] for node in chunks if node["type"] == "chunk"} == chunk_ids
    assert {node["label"] for node in chunks if node["type"] == "chunk"} == {
        "Entry point",
        "Real section",
        "Final section",
    }

    entry_id = next(node["id"] for node in chunks if node["label"] == "Entry point")
    entry_payload = _call_tool(
        server, "get_payload", {"name": "Artifacts", "node": entry_id}
    )["payload"]["text"]
    assert entry_payload == (
        "Purpose and overview.\n\n"
        "````python\n"
        "# backtick comment\n"
        "## fake backtick heading\n"
        "```\n"
        "### still inside: shorter fence does not close\n"
        "~~~~yaml\n"
        "# a different fence does not close it\n"
        "````"
    )
    real_section_id = next(node["id"] for node in chunks if node["label"] == "Real section")
    real_section_payload = _call_tool(
        server, "get_payload", {"name": "Artifacts", "node": real_section_id}
    )["payload"]["text"]
    assert real_section_payload == (
        "Detailed context.\n\n"
        "~~~yaml\n"
        "# tilde comment\n"
        "## fake tilde heading\n"
        "```\n"
        "#### still inside: different fence does not close\n"
        "~~~~~"
    )
    document_payload = _call_tool(
        server, "get_payload", {"name": "Artifacts", "node": document_id}
    )["payload"]["text"]
    assert document_payload == markdown
    document_provenance = _call_tool(
        server, "get_payload", {"name": "Artifacts", "node": document_id}
    )["provenance"]["source_path"]
    assert document_provenance == (
        ingested["context_path"] if ingest_tool == "ingest_file" else str(source.resolve())
    )
    if ingest_tool == "ingest_file":
        file_provenance = _call_tool(
            server, "get_payload", {"name": "Artifacts", "node": ingested["file_id"]}
        )["provenance"]["source_path"]
        assert file_provenance == str(source.resolve())
    assert [
        node["label"]
        for node in _call_tool(
            server,
            "neighbors",
            {"name": "Artifacts", "node": document_id, "edge_type": "describes"},
        )["neighbors"]
        if node["type"] == "chunk"
    ] == ["Entry point"]
    assert [
        node["label"]
        for node in _call_tool(
            server,
            "neighbors",
            {"name": "Artifacts", "node": document_id, "edge_type": "references"},
        )["neighbors"]
    ] == ["Real section"]

    listed = _call_tool(server, "list_nodes", {"name": "Artifacts"})
    assert {node["label"] for node in listed["nodes"] if node["type"] == "chunk"} == {
        "Entry point",
        "Real section",
        "Final section",
    }
    hot_results = json.dumps(
        [listed, _call_tool(server, "neighbors", {"name": "Artifacts", "node": document_id})]
    )
    assert "backtick comment" not in hot_results
    assert "tilde comment" not in hot_results
    assert all("payload" not in node for node in listed["nodes"])
    assert all(
        set(node) == {"id", "type", "label"}
        for node in chunks
        if node["type"] == "chunk"
    )


def test_mcp_ingestion_guidance_is_compact_and_entrypoint_grade():
    server = build_server()
    tools = _discover_mcp_tools(server)
    instructions = server.instructions or ""
    ingestion_description = tools["ingest_file"].description or ""
    markdown_description = (
        tools["ingest_file"].input_schema["properties"]["markdown"]["description"]
    )
    source_description = tools["ingest_file"].input_schema["properties"]["source"]["description"]
    guidance = " ".join(
        (
            instructions,
            tools["create_graph"].description or "",
            tools["create_context_graph"].description or "",
            ingestion_description,
            markdown_description,
            source_description,
        )
    ).lower()

    assert len(instructions) <= 1800
    for phrase in (
        "any domain",
        "detailed",
        "self-contained",
        "heading",
        "purpose",
        "concepts",
        "entities",
        "apis",
        "structure",
        "constraints",
        "decisions",
        "edge cases",
        "caveats",
        "source references",
        "typed",
        "list_nodes",
        "neighbors",
        "get_payload",
    ):
        assert phrase in guidance
    assert "code-only" not in guidance
    assert "entrypoint" in tools["create_graph"].description.lower()

    all_tools_text = [(tool.description or "").lower() for tool in tools.values()]
    all_tools_text.extend(
        (prop_schema.get("description") or "").lower()
        for tool in tools.values()
        for _, prop_schema in _iter_schema_properties(tool)
    )
    joined_tools_text = "\n".join(all_tools_text)

    for unique_clause in (
        "detailed, self-contained, heading-structured",
        "covering purpose, concepts/entities/apis",
        "structure/relationships, constraints/decisions",
        "edge cases/caveats, and source references",
        "usable as an entrypoint for future sessions",
        "for any domain (code, documents, notes, specs, assets, research)",
        "created context document node id",
    ):
        assert joined_tools_text.count(unique_clause) == 1, (
            f"{unique_clause!r} should appear once across tools/list"
        )


def test_mcp_tool_errors_use_machine_readable_codes(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    repo.mkdir()
    bad_py = repo / "broken.py"
    bad_py.write_text("def broken(:\n", encoding="utf-8")
    server = build_server()

    with pytest.raises(ToolError, match=r"NOT_FOUND:"):
        asyncio.run(server.call_tool("list_nodes", {"name": "Missing"}))

    _call_tool(server, "create_graph", {"name": "Dup"})
    with pytest.raises(ToolError, match=r"ALREADY_EXISTS:"):
        asyncio.run(server.call_tool("create_graph", {"name": "Dup"}))

    with pytest.raises(ToolError, match=r"PATH_ESCAPE:"):
        asyncio.run(server.call_tool("create_graph", {"name": "../../outside"}))
    with pytest.raises(ToolError, match=r"PATH_ESCAPE:"):
        asyncio.run(
            server.call_tool(
                "create_context_graph",
                {"name": "../../outside", "folder": str(repo)},
            )
        )
    with pytest.raises(ToolError, match=r"VALIDATION_ERROR:"):
        asyncio.run(server.call_tool("create_context_graph", {"name": " ", "folder": str(repo)}))
    with pytest.raises(ToolError, match=r"NOT_FOUND:"):
        asyncio.run(
            server.call_tool(
                "link",
                {
                    "name": "Dup",
                    "source": "missing-source",
                    "target": "missing-target",
                    "edge_type": "references",
                },
            )
        )

    invalid = asyncio.run(
        server.call_tool("create_context_graph", {"name": "Broken", "folder": str(repo)})
    )
    assert not invalid.is_error
    assert invalid.structured_content["node_count"] == 2

    with pytest.raises(ToolError, match=r"VALIDATION_ERROR:"):
        asyncio.run(server.call_tool("list_nodes", {"name": "Dup", "limit": 9999}))
    with pytest.raises(ToolError, match=r"NOT_FOUND:"):
        asyncio.run(server.call_tool("create_context_graph", {"name": "Missing", "folder": str(repo / "missing")}))
    with pytest.raises(ToolError, match=r"VALIDATION_ERROR:"):
        asyncio.run(
            server.call_tool(
                "create_context_graph",
                {"name": "InvalidMode", "folder": str(repo), "on_exists": "invalid"},
            )
        )

    ok_repo = tmp_path / "ok_repo"
    ok_repo.mkdir()
    (ok_repo / "app.py").write_text("def hello():\n    return 1\n", encoding="utf-8")
    summary = _call_tool(server, "create_context_graph", {"name": "FolderApp", "folder": str(ok_repo)})
    assert summary["node_count"] == 2
    with pytest.raises(ToolError, match=r"ALREADY_EXISTS:"):
        asyncio.run(server.call_tool("create_context_graph", {"name": "FolderApp", "folder": str(ok_repo)}))
    refreshed = _call_tool(
        server,
        "create_context_graph",
        {"name": "FolderApp", "folder": str(ok_repo), "on_exists": "refresh"},
    )
    assert refreshed["node_count"] == 2


def test_mcp_tool_errors_include_compact_recovery_hints(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("def hello():\n    return 1\n", encoding="utf-8")
    server = build_server()

    def tool_error(name, arguments):
        with pytest.raises(ToolError) as error:
            asyncio.run(server.call_tool(name, arguments))
        return str(error.value)

    _call_tool(server, "create_context_graph", {"name": "App", "folder": str(repo)})

    duplicate = tool_error("create_context_graph", {"name": "App", "folder": str(repo)})
    assert ": ALREADY_EXISTS: graph already exists: App" in duplicate
    assert 'on_exists="refresh"' in duplicate and '"overwrite"' in duplicate

    unknown_graph = tool_error("list_nodes", {"name": "Missing"})
    assert ": NOT_FOUND: graph is not registered: Missing" in unknown_graph
    assert all(
        hint in unknown_graph
        for hint in ("list_graphs", "create_graph", "create_context_graph")
    )

    invalid_edge_type_file = repo / "unknown-edge.md"
    invalid_edge_type_file.write_text(
        "# Relationship {depends_on}\nUnrecognized relation.\n",
        encoding="utf-8",
    )
    invalid_edge_type = tool_error(
        "ingest_node",
        {"name": "App", "source": str(invalid_edge_type_file)},
    )
    assert ": VALIDATION_ERROR: unknown edge type: depends_on" in invalid_edge_type
    assert all(
        edge_type in invalid_edge_type
        for edge_type in ("contains", "imports", "calls", "references", "describes")
    )

    invalid_mode = tool_error(
        "create_context_graph",
        {"name": "Other", "folder": str(repo), "on_exists": "invalid"},
    )
    assert ": VALIDATION_ERROR: unknown on_exists mode: invalid" in invalid_mode

    unsafe_graph = tool_error("create_graph", {"name": "../../outside"})
    assert ": PATH_ESCAPE:" in unsafe_graph
    assert "../../outside" in unsafe_graph

    missing_node_calls = (
        (
            "link",
            {
                "name": "App",
                "source": "missing-source",
                "target": "missing-target",
                "edge_type": "references",
            },
            "missing-source",
        ),
        ("neighbors", {"name": "App", "node": "missing-node"}, "missing-node"),
        ("get_payload", {"name": "App", "node": "missing-node"}, "missing-node"),
        (
            "ingest_file",
            {
                "name": "App",
                "source": str(repo / "app.py"),
                "markdown": "# Context\nUseful context.",
                "links": [{"target": "missing-target", "type": "references"}],
            },
            "missing-target",
        ),
    )
    for tool_name, arguments, missing_id in missing_node_calls:
        message = tool_error(tool_name, arguments)
        assert f": NOT_FOUND: '{missing_id}'" in message
        assert "list_nodes" in message
        assert len(message) <= 220

    assert len(duplicate) <= 220
    assert len(unknown_graph) <= 220


def test_engine_version_reports_the_installed_distribution(monkeypatch, tmp_path):
    from importlib.metadata import PackageNotFoundError, version

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    expected = version("episodic-engine")
    server = build_server(tool_profile="all")
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    tool = tools["engine_version"]
    assert tool.input_schema.get("properties", {}) == {}
    assert (tool.description or "").strip()
    assert tool.annotations is not None and tool.annotations.read_only_hint is True
    assert _call_tool(server, "engine_version", {})["version"] == expected
    assert not (tmp_path / "home" / ".episodic").exists()

    def missing(_name: str) -> str:
        raise PackageNotFoundError("episodic-engine")

    monkeypatch.setattr("episodic.mcp_server.version", missing)
    with pytest.raises(ToolError, match=r"VALIDATION_ERROR: episodic-engine is not installed"):
        asyncio.run(server.call_tool("engine_version", {}))


def test_creation_tool_profile_exposes_only_creation_and_inspection_tools(monkeypatch):
    creation = build_server(tool_profile="creation")
    names = {tool.name for tool in asyncio.run(creation.list_tools())}
    assert names == {
        "create_graph",
        "create_context_graph",
        "ingest_folder_markdown",
        "ingest_node",
        "ingest_file",
        "list_graphs",
        "list_nodes",
        "neighbors",
        "link",
    }
    assert not {"delete_node", "clean_graphs", "delete_graph"} & names

    parsed = parse_args(["--tool-profile", "creation"])
    assert parsed.tool_profile == "creation"

    calls = []

    class FakeServer:
        def run(self, **kwargs):
            calls.append(kwargs)

    seen_kwargs = []
    monkeypatch.setattr(
        "episodic.mcp_server.build_server",
        lambda **kw: seen_kwargs.append(kw) or FakeServer(),
    )
    main(["--tool-profile", "creation"])
    assert seen_kwargs == [{"tool_profile": "creation"}]
    assert calls == [{"transport": "stdio"}]


def test_mcp_instructions_are_compact_and_scoped_by_tool_profile():
    default_server = build_server()
    all_server = build_server(tool_profile="all")
    creation_server = build_server(tool_profile="creation")

    all_instructions = all_server.instructions or ""
    creation_instructions = creation_server.instructions or ""

    assert default_server.instructions == all_instructions
    assert 0 < len(all_instructions) < 700
    assert 0 < len(creation_instructions) < len(all_instructions)

    all_tools = {tool.name for tool in asyncio.run(all_server.list_tools())}
    creation_tools = {tool.name for tool in asyncio.run(creation_server.list_tools())}
    unavailable_tools = all_tools - creation_tools
    assert unavailable_tools == {
        "context_search",
        "get_payload",
        "merge_graphs",
        "delete_graph",
        "delete_node",
        "clean_graphs",
        "engine_version",
    }
    for tool_name in creation_tools:
        assert tool_name in creation_instructions
    for tool_name in all_tools:
        assert tool_name in all_instructions
    for tool_name in unavailable_tools:
        assert tool_name not in creation_instructions


def test_mcp_instructions_guide_domain_neutral_workflow_and_hot_cold_rules():
    creation_instructions = build_server(tool_profile="creation").instructions or ""
    all_instructions = build_server(tool_profile="all").instructions or ""

    for instructions in (creation_instructions, all_instructions):
        lower = instructions.lower()
        assert "- Discover/Init:" in instructions
        assert "- Explore (hot-only):" in instructions
        assert "- Enrich (cold entrypoint for future sessions):" in instructions
        assert not any(
            line.lstrip().startswith(("1.", "2.", "3.", "4."))
            for line in instructions.splitlines()
        )

        assert "any domain" in lower
        for domain_term in ("code", "docs", "notes", "configs", "media"):
            assert domain_term in lower
        for code_only_term in ("code-only", "python", "typescript"):
            assert code_only_term not in lower

        init_end = max(
            instructions.index("list_graphs"),
            instructions.index("create_context_graph"),
            instructions.index("ingest_folder_markdown"),
            instructions.index("create_graph"),
        )
        explore_start = min(
            instructions.index("list_nodes"),
            instructions.index("neighbors"),
        )
        explore_end = max(
            instructions.index("list_nodes"),
            instructions.index("neighbors"),
        )
        enrich_start = min(
            instructions.index("ingest_node"),
            instructions.index("ingest_file"),
            instructions.index("link"),
        )
        assert init_end < explore_start
        assert explore_end < enrich_start

        assert "skeleton" in lower
        assert "empty" in lower
        assert 'on_exists="refresh"' in instructions
        assert "prefer" in lower
        assert '"overwrite"' not in instructions
        assert "hot-only" in lower
        assert "cold" in lower
        assert "future sessions" in lower

        for entrypoint_term in (
            "detailed",
            "self-contained",
            "heading-structured",
            "entrypoint",
            "purpose",
            "concepts/entities/apis",
            "relationships",
            "constraints",
            "edge cases",
            "{describes|references|calls|imports} heading tags",
            "verified links",
        ):
            assert entrypoint_term in lower

    all_lower = all_instructions.lower()
    assert "- Cold/Manage:" in all_instructions
    assert all_instructions.count("list_nodes") == 1
    assert all_instructions.count("neighbors") == 1
    assert all_lower.index("hot-only") < all_instructions.index("get_payload")
    assert all_instructions.index("list_nodes") < all_instructions.index("get_payload")
    assert all_instructions.index("neighbors") < all_instructions.index("get_payload")


def test_ingest_node_edge_type_describes_chunks_and_keeps_parent_contains(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "note.md").write_text("# Title\n\n## Part\n\ntext\n", encoding="utf-8")
    server = build_server()
    description = _discover_mcp_tools(server)["ingest_node"].input_schema["properties"]["edge_type"]["description"]
    assert "heading" in description.lower()
    assert "parent directory to the document" not in description.lower()

    summary = _call_tool(server, "create_context_graph", {"name": "Notes", "folder": str(repo)})
    ingested = _call_tool(
        server,
        "ingest_node",
        {"name": "Notes", "source": str(repo / "note.md"), "edge_type": "describes"},
    )
    children = _call_tool(
        server,
        "neighbors",
        {"name": "Notes", "node": summary["root_id"], "edge_type": "contains"},
    )
    assert ingested["id"] in {item["id"] for item in children["neighbors"]}
    described = _call_tool(
        server,
        "neighbors",
        {"name": "Notes", "node": ingested["id"], "edge_type": "describes"},
    )
    assert any(item["label"] == "Part" for item in described["neighbors"])


def test_workspace_confines_stdio_tool_calls(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    workspace = tmp_path / "workspace"
    inside = workspace / "repo"
    inside.mkdir(parents=True)
    (inside / "note.md").write_text("# Inside\n\n## Bit\n\nok\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("# Secret\n", encoding="utf-8")
    (outside / "code.py").write_text("x = 1\n", encoding="utf-8")
    escaped = inside / "escape.md"
    escaped.symlink_to(outside / "secret.md")

    server = build_server(workspace=workspace)
    with pytest.raises(ToolError, match=r"PATH_ESCAPE:"):
        asyncio.run(server.call_tool("create_context_graph", {"name": "Out", "folder": str(outside)}))
    with pytest.raises(ToolError, match=r"PATH_ESCAPE:"):
        asyncio.run(server.call_tool("ingest_node", {"name": "In", "source": str(outside / "secret.md")}))
    with pytest.raises(ToolError, match=r"PATH_ESCAPE:"):
        asyncio.run(
            server.call_tool(
                "ingest_file",
                {"name": "In", "source": str(outside / "code.py"), "markdown": "# Context\n"},
            )
        )
    summary = _call_tool(server, "create_context_graph", {"name": "In", "folder": str(inside)})
    assert summary["name"] == "In"
    with pytest.raises(ToolError, match=r"PATH_ESCAPE:"):
        asyncio.run(server.call_tool("ingest_node", {"name": "In", "source": str(escaped)}))

    free = tmp_path / "free"
    free.mkdir()
    (free / "free.md").write_text("# Free\n", encoding="utf-8")
    opened = _call_tool(build_server(), "create_context_graph", {"name": "Free", "folder": str(free)})
    assert opened["name"] == "Free"


def test_stdio_main_sets_workspace_while_running(monkeypatch, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    import episodic.mcp_server as mcp_server

    seen = {}

    def run(self, **kwargs):
        seen["transport"] = kwargs.get("transport")
        seen["workspace"] = mcp_server._HTTP_WORKSPACE.get()

    monkeypatch.setattr(mcp_server._EpisodicMCPServer, "run", run)
    main(["--workspace", str(workspace)])
    assert seen["transport"] == "stdio"
    assert seen["workspace"] == workspace.resolve()


def test_corrupt_graph_json_is_a_parse_error(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    server = build_server()
    _call_tool(server, "create_graph", {"name": "Broken"})
    broken = graph_store.resolve_registered_graph("Broken")
    broken.write_text("{", encoding="utf-8")
    with pytest.raises(ToolError, match=r"PARSE_ERROR:"):
        asyncio.run(server.call_tool("list_nodes", {"name": "Broken"}))
    broken.write_text("[]", encoding="utf-8")
    with pytest.raises(ToolError, match=r"PARSE_ERROR:"):
        asyncio.run(server.call_tool("list_nodes", {"name": "Broken"}))
