import asyncio
import json

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from episodic.mcp_server import build_server, create_context_graph_tool, main, parse_args


def _call_tool(server, name: str, arguments: dict) -> dict:
    result = asyncio.run(server.call_tool(name, arguments))
    assert not result.is_error
    return json.loads(result.content[0].text)


def test_create_context_graph_tool_returns_the_hot_map(tmp_path):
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
        payload = json.loads(create_context_graph_tool(str(folder), "Repo"))
    finally:
        graph_module.registry_path = original
        folder_module.registry_path = original

    assert payload["name"] == "Repo"
    assert any(node["label"] == "start" for node in payload["nodes"])
    assert "def start" not in json.dumps(payload)


def test_server_exposes_all_episodic_tools_over_mcp(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    server = build_server()

    names = {tool.name for tool in asyncio.run(server.list_tools())}
    assert names == {
        "create_context_graph",
        "list_graphs",
        "create_graph",
        "ingest_node",
        "ingest_file",
        "list_nodes",
        "link",
        "neighbors",
        "get_payload",
        "merge_graphs",
        "delete_graph",
    }
    assert "ingest_file" in (server.instructions or "")

    note = tmp_path / "note.md"
    note.write_text("# Login\n\nsecret\n\n# Check\n\npassword\n", encoding="utf-8")
    other = tmp_path / "other.md"
    other.write_text("# Extra\n\nmore\n", encoding="utf-8")

    created = _call_tool(server, "create_graph", {"name": "Code"})
    assert created["name"] == "Code"
    _call_tool(server, "create_graph", {"name": "Docs", "directory": str(tmp_path / "docs")})

    ingested = _call_tool(server, "ingest_node", {"source": str(note), "name": "Code"})
    _call_tool(server, "ingest_node", {"source": str(other), "name": "Docs"})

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


def test_harness_ingests_arbitrary_file_with_context_md_and_links(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "auth.py").write_text("def verify():\n    return True\n", encoding="utf-8")
    frontend = repo / "checkout.tsx"
    frontend.write_text("export function Checkout() { return null; }\n", encoding="utf-8")

    server = build_server()
    _call_tool(server, "create_context_graph", {"folder": str(repo), "name": "App"})

    found = _call_tool(server, "list_nodes", {"name": "App", "node_type": "symbol", "query": "verify"})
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


def test_parse_args_and_http_transport_dispatch(monkeypatch):
    defaults = parse_args([])
    assert (defaults.transport, defaults.host, defaults.port) == ("stdio", "127.0.0.1", 8000)

    http = parse_args(["--transport", "streamable-http", "--host", "0.0.0.0", "--port", "9100"])
    assert (http.transport, http.host, http.port) == ("streamable-http", "0.0.0.0", 9100)

    calls = []

    class FakeServer:
        def run(self, **kwargs):
            calls.append(kwargs)

    monkeypatch.setattr("episodic.mcp_server.build_server", lambda: FakeServer())
    main([])
    main(["--transport", "streamable-http", "--host", "127.0.0.1", "--port", "8123"])
    main(["--transport", "sse", "--port", "8124"])

    assert calls == [
        {"transport": "stdio"},
        {"transport": "streamable-http", "host": "127.0.0.1", "port": 8123},
        {"transport": "sse", "host": "127.0.0.1", "port": 8124},
    ]


def test_streamable_http_app_mounts_mcp_route():
    routes = {route.path for route in build_server().streamable_http_app().routes}
    assert "/mcp" in routes
