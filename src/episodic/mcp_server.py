"""Stdio and HTTP MCP server any harness can launch."""

from __future__ import annotations

import argparse
import functools
import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

import episodic.graph as graph_store
from episodic.ingest.folder import create_context_graph
from episodic.ingest.markdown_node import ingest_file_context, ingest_markdown_node
from episodic.model.document import _encode_payload, load_graph, save_graph
from episodic.model.identity import edge_id
from episodic.model.types import EDGE_TYPES, Edge


def create_context_graph_tool(folder: str, name: str) -> str:
    """Build a context graph for a code folder. The harness chooses name.

    Returns ids, labels, types, and edges. File bytes stay on disk.
    """
    return json.dumps(create_context_graph(Path(folder), name))


def list_graphs_tool() -> str:
    """List every registered graph with its path, node count, and last update time."""
    rows = [
        {
            "name": name,
            "path": str(path),
            "node_count": node_count,
            "updated": updated,
        }
        for name, path, node_count, updated in graph_store.list_registered_graphs()
    ]
    return json.dumps({"graphs": rows})


def create_graph_tool(name: str, directory: str | None = None) -> str:
    """Create an empty graph.json and register it under name."""
    clean = name.strip()
    if not clean:
        raise ValueError("graph name cannot be empty")
    if directory is None:
        root = (graph_store.registry_path().parent / "graphs").resolve()
        target = (root / clean).resolve()
        if target == root or not target.is_relative_to(root):
            raise ValueError(f"graph name must stay inside the graphs directory: {name}")
    else:
        target = Path(directory)
    graph_path = graph_store.create_graph(target, clean)
    graph_store.register_graph(graph_path)
    return json.dumps({"name": clean, "path": str(graph_path)})


def ingest_node_tool(source: str, name: str, edge_type: str = "contains") -> str:
    """Add or update an existing Markdown file as a document node and heading chunks."""
    graph_path = graph_store.resolve_registered_graph(name)
    return json.dumps(ingest_markdown_node(Path(source), graph_path, edge_type=edge_type))


def ingest_file_tool(
    name: str,
    source: str,
    markdown: str,
    links: list[dict[str, str]] | None = None,
) -> str:
    """Ingest any file using harness-authored Markdown context.

    Read the source file first, write concise structured Markdown (headings become
    chunks and may end with {describes|references|calls|imports}), optionally call
    list_nodes to find related node ids, and pass links as
    [{"target": "<node_id>", "type": "<edge_type>", "source": "<optional_node_id>"}].
    Saves the .md context file under <graph_dir>/context/ and links it to the source file.
    """
    graph_path = graph_store.resolve_registered_graph(name)
    return json.dumps(ingest_file_context(Path(source), graph_path, markdown, links=links))


def list_nodes_tool(
    name: str,
    node_type: str | None = None,
    query: str | None = None,
    limit: int = 100,
) -> str:
    """List nodes in a registered graph, optionally filtered by type or label substring."""
    if limit < 1:
        raise ValueError("limit must be >= 1")
    _graph_name, graph = load_graph(graph_store.resolve_registered_graph(name))
    needle = query.casefold() if query else None
    matches = []
    for hot in graph.nodes.values():
        if node_type is not None and hot.type != node_type:
            continue
        if needle is not None and needle not in hot.label.casefold():
            continue
        matches.append(
            {
                "id": hot.id,
                "type": hot.type,
                "label": hot.label,
                "source_path": hot.provenance_ref.source_path,
                "locator": hot.provenance_ref.locator,
            }
        )
        if len(matches) >= limit:
            break
    return json.dumps({"name": name, "count": len(matches), "nodes": matches})


def link_tool(name: str, source: str, target: str, edge_type: str) -> str:
    """Add one typed edge between two nodes that are already in a registered graph."""
    if edge_type not in EDGE_TYPES:
        raise ValueError(f"unknown edge type: {edge_type}")
    graph_path = graph_store.resolve_registered_graph(name)
    graph_name, graph = load_graph(graph_path)
    edge = graph.add_edge(Edge(edge_id(source, target, edge_type), edge_type, source, target))
    save_graph(graph_path, graph_name, graph)
    return json.dumps({"id": edge.id, "type": edge.type, "source": edge.source, "target": edge.target})


def neighbors_tool(
    name: str,
    node: str,
    edge_type: str | None = None,
    direction: str = "out",
) -> str:
    """Return nodes one step from node without loading cold payloads."""
    _graph_name, graph = load_graph(graph_store.resolve_registered_graph(name))
    neighbor_ids = graph.neighbors(node, edge_type=edge_type, direction=direction)
    items = [
        {"id": nid, "type": graph.nodes[nid].type, "label": graph.nodes[nid].label}
        for nid in neighbor_ids
    ]
    return json.dumps({"node": node, "direction": direction, "neighbors": items})


def get_payload_tool(name: str, node: str) -> str:
    """Return a node's provenance and stored cold payload, if present."""
    _graph_name, graph = load_graph(graph_store.resolve_registered_graph(name))
    if node not in graph.nodes:
        raise KeyError(node)
    hot = graph.nodes[node]
    raw = graph.payloads.get(node)
    payload = None if raw is None else _encode_payload(raw)
    return json.dumps(
        {
            "id": hot.id,
            "type": hot.type,
            "label": hot.label,
            "provenance": {
                "source_path": hot.provenance_ref.source_path,
                "locator": hot.provenance_ref.locator,
            },
            "payload": payload,
        }
    )


def merge_graphs_tool(into: str, source: str) -> str:
    """Copy nodes, edges, and missing payloads from source into destination."""
    into_path = graph_store.resolve_registered_graph(into)
    source_path = graph_store.resolve_registered_graph(source)
    into_name, destination = load_graph(into_path)
    _source_name, source_graph = load_graph(source_path)
    destination.merge(source_graph)
    save_graph(into_path, into_name, destination)
    return json.dumps(
        {
            "into": into,
            "from": source,
            "conflicts": [
                {
                    "node_id": item.node_id,
                    "field": item.field,
                    "destination": item.destination,
                    "source": item.source,
                }
                for item in destination.conflicts
            ],
        }
    )


def delete_graph_tool(name: str) -> str:
    """Delete a registered graph and its registry entry."""
    graph_store.delete_graph(name)
    return json.dumps({"deleted": name})


def _mcp_tool(fn: Callable[..., str]) -> Callable[..., str]:
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> str:
        try:
            return fn(*args, **kwargs)
        except (
            FileExistsError,
            FileNotFoundError,
            KeyError,
            OSError,
            ValueError,
            json.JSONDecodeError,
        ) as exc:
            raise ToolError(str(exc)) from exc

    return wrapper


_INSTRUCTIONS = (
    "To ingest any non-Markdown file into an Episodic graph: "
    "1) Read the target file yourself. "
    "2) Call list_nodes to find related existing nodes in the graph to link to. "
    "3) Write concise structured Markdown (# Title and ## Sections, optionally tagged "
    "with {describes}, {references}, {calls}, or {imports}) summarizing purpose, key "
    "symbols/interfaces, and dependencies. "
    "4) Call ingest_file(name, source, markdown, links) to store the .md context file "
    "in the graph's context/ folder and connect it to the source file and related nodes."
)


def build_server() -> MCPServer:
    server = MCPServer("episodic", instructions=_INSTRUCTIONS)
    read_only = ToolAnnotations(readOnlyHint=True)
    destructive = ToolAnnotations(destructiveHint=True)
    server.tool(name="create_context_graph")(_mcp_tool(create_context_graph_tool))
    server.tool(name="list_graphs", annotations=read_only)(_mcp_tool(list_graphs_tool))
    server.tool(name="create_graph")(_mcp_tool(create_graph_tool))
    server.tool(name="ingest_node")(_mcp_tool(ingest_node_tool))
    server.tool(name="ingest_file")(_mcp_tool(ingest_file_tool))
    server.tool(name="list_nodes", annotations=read_only)(_mcp_tool(list_nodes_tool))
    server.tool(name="link")(_mcp_tool(link_tool))
    server.tool(name="neighbors", annotations=read_only)(_mcp_tool(neighbors_tool))
    server.tool(name="get_payload", annotations=read_only)(_mcp_tool(get_payload_tool))
    server.tool(name="merge_graphs")(_mcp_tool(merge_graphs_tool))
    server.tool(name="delete_graph", annotations=destructive)(_mcp_tool(delete_graph_tool))
    return server


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the Episodic MCP server over stdio or HTTP.")
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http", "sse"),
        default="stdio",
        help="MCP transport (default: stdio)",
    )
    parser.add_argument("--host", default="127.0.0.1", help="HTTP bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8000, help="HTTP bind port (default: 8000)")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    args = parse_args(argv)
    server = build_server()
    if args.transport == "stdio":
        server.run(transport="stdio")
    else:
        server.run(transport=args.transport, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
