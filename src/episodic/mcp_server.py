"""Stdio and HTTP MCP server any harness can launch."""

from __future__ import annotations

import argparse
import contextvars
import functools
import ipaddress
import json
import secrets
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Annotated, Any, Literal
from typing_extensions import NotRequired, TypedDict

from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import AnyHttpUrl, Field, StrictInt
from starlette.requests import Request
from starlette.responses import JSONResponse

import episodic.graph as graph_store
from episodic.ingest.folder import OnExistsMode, create_context_graph
from episodic.ingest.markdown_node import ingest_file_context, ingest_markdown_node
from episodic.model.document import _encode_payload, load_graph, save_graph
from episodic.model.identity import edge_id
from episodic.model.types import EDGE_TYPES, Edge

_HTTP_TRANSPORT: contextvars.ContextVar[bool] = contextvars.ContextVar("_HTTP_TRANSPORT", default=False)
_HTTP_WORKSPACE: contextvars.ContextVar[Path | None] = contextvars.ContextVar("_HTTP_WORKSPACE", default=None)
_MAX_LIST_NODES_LIMIT = 2000

EdgeType = Literal["contains", "imports", "calls", "references", "describes"]
Direction = Literal["out", "in"]
ToolProfile = Literal["creation", "all"]
OnExistsInput = Annotated[
    str,
    Field(json_schema_extra={"enum": ["error", "refresh", "overwrite"]}),
]


class LinkSpec(TypedDict):
    target: str
    type: EdgeType
    source: NotRequired[str | None]


class NodeSummary(TypedDict):
    id: str
    type: str
    label: str


class CreateContextGraphResult(TypedDict):
    name: str
    path: str
    root_id: str
    node_count: int
    edge_count: int
    top_level_nodes: list[NodeSummary]


class GraphRow(TypedDict):
    name: str
    path: str
    node_count: int | None
    updated: str | None


class ListGraphsResult(TypedDict):
    graphs: list[GraphRow]


class CreateGraphResult(TypedDict):
    name: str
    path: str


class IngestNodeResult(TypedDict):
    id: str
    label: str
    created: bool


class IngestFileResult(TypedDict):
    file_id: str
    document_id: str
    context_path: str
    chunk_ids: list[str]
    created: bool


class NodeRecord(TypedDict):
    id: str
    type: str
    label: str
    source_path: str
    locator: str | None


class ListNodesResult(TypedDict):
    name: str
    count: int
    nodes: list[NodeRecord]


class LinkResult(TypedDict):
    id: str
    type: str
    source: str
    target: str


class NeighborsResult(TypedDict):
    node: str
    direction: str
    neighbors: list[NodeSummary]


class ProvenanceRecord(TypedDict):
    source_path: str
    locator: str | None


class GetPayloadResult(TypedDict):
    id: str
    type: str
    label: str
    provenance: ProvenanceRecord
    payload: dict[str, str] | None


class ConflictRecord(TypedDict):
    node_id: str
    field: str
    destination: str
    source: str


class MergeGraphsResult(TypedDict):
    into: str
    source: str
    conflicts: list[ConflictRecord]


class DeleteGraphResult(TypedDict):
    deleted: str


class CleanGraphsResult(TypedDict):
    dry_run: bool
    removed_registry_entries: list[str]
    removed_directories: list[str]


class DeleteNodeResult(TypedDict):
    deleted: str
    removed_nodes: list[str]
    removed_edges: int
    removed_context_files: list[str]


class _PathEscapeError(ValueError):
    pass


def _http_workspace_path(path: str) -> Path:
    source = Path(path)
    if not _HTTP_TRANSPORT.get():
        return source
    workspace = _HTTP_WORKSPACE.get()
    if workspace is None:
        return source
    resolved = source.resolve()
    if not resolved.is_relative_to(workspace):
        raise _PathEscapeError(f"path is outside the configured workspace: {path}")
    return resolved


def create_context_graph_tool(
    name: str,
    folder: str,
    on_exists: OnExistsInput = "error",
) -> CreateContextGraphResult:
    """Initialize or refresh a folder's directory and file skeleton.

    This does not parse source code or read file bytes into cold payloads. Use
    list_nodes and neighbors to explore the hot inventory, then ingest_file,
    ingest_node, and link to add detailed, self-contained, heading-structured
    entrypoint context for any artifact: purpose, concepts/entities/APIs,
    structure, constraints/decisions, edge cases/caveats, and source references.
    Use verified typed links. Full context stays cold for get_payload. Returns
    a compact summary.
    """
    return create_context_graph(_http_workspace_path(folder), name, on_exists=on_exists)  # type: ignore[return-value]


def list_graphs_tool() -> ListGraphsResult:
    """List every registered graph with its path, node count, and last update time."""
    rows: list[GraphRow] = [
        {
            "name": name,
            "path": str(path),
            "node_count": node_count,
            "updated": updated,
        }
        for name, path, node_count, updated in graph_store.list_registered_graphs()
    ]
    return {"graphs": rows}


def create_graph_tool(name: str, directory: str | None = None) -> CreateGraphResult:
    """Create an empty graph for any domain.

    Add entrypoint-grade context with ingest_file: detailed, self-contained
    Markdown covering purpose, concepts/entities/APIs, structure, constraints
    and decisions, edge cases/caveats, and source references. Use verified
    typed links between known nodes. list_nodes and neighbors stay hot-only;
    get_payload loads the cold document or section text.
    """
    clean = name.strip()
    if not clean:
        raise ValueError("graph name cannot be empty")
    registry = graph_store.registry_path()
    if directory is None:
        target = graph_store.managed_graph_directory(name, registry)
    elif not directory.strip():
        raise ValueError("graph directory cannot be empty")
    elif _HTTP_TRANSPORT.get():
        root = (registry.parent / "graphs").resolve()
        target = Path(directory).resolve()
        if target == root or not target.is_relative_to(root):
            raise ValueError(f"graph directory must stay inside the graphs directory: {directory}")
    else:
        target = Path(directory)
    with graph_store.path_lock(registry):
        graph_store.ensure_graph_name_available(clean, registry)
        graph_path = graph_store.create_graph(target, clean)
        graph_store.register_graph(graph_path, registry)
    return {"name": clean, "path": str(graph_path)}


def ingest_node_tool(
    name: str,
    source: str,
    edge_type: EdgeType = "contains",
) -> IngestNodeResult:
    """Ingest Markdown as a document and heading chunks under its known parent directory."""
    source_path = _http_workspace_path(source)
    graph_path = graph_store.resolve_registered_graph(name)
    return ingest_markdown_node(source_path, graph_path, edge_type=edge_type)  # type: ignore[return-value]


def ingest_file_tool(
    name: str,
    source: Annotated[
        str,
        Field(description="Path to the code or non-code source artifact being documented and cited."),
    ],
    markdown: Annotated[
        str,
        Field(
            description=(
                "Detailed, self-contained, heading-structured entrypoint context for any domain. "
                "Cover purpose, concepts/entities/APIs, structure and relationships, "
                "constraints/decisions, edge cases/caveats, and source references. "
                "Use verified typed links as appropriate; load cold text with get_payload."
            )
        ),
    ],
    links: list[LinkSpec] | None = None,
) -> IngestFileResult:
    """Ingest any source artifact with detailed, self-contained Markdown context.

    Read the source first. Under descriptive headings, cover purpose,
    concepts/entities/APIs, structure, constraints/decisions, edge cases/caveats,
    and source references. Optionally tag headings with {describes},
    {references}, {calls}, or {imports}; headings become chunks. Find related IDs
    with list_nodes and pass verified typed links as
    [{"target": "<node_id>", "type": "<edge_type>", "source": "<optional_node_id>"}].
    Saves the Markdown under <graph_dir>/context/ and links it to the source node.
    list_nodes and neighbors remain hot-only; get_payload loads the cold text.
    """
    source_path = _http_workspace_path(source)
    graph_path = graph_store.resolve_registered_graph(name)
    raw_links = [dict(item) for item in links] if links is not None else None
    return ingest_file_context(source_path, graph_path, markdown, links=raw_links)  # type: ignore[return-value]


def list_nodes_tool(
    name: str,
    node_type: str | None = None,
    query: str | None = None,
    limit: StrictInt = 100,
) -> ListNodesResult:
    """List nodes in a registered graph, optionally filtered by type or label substring."""
    if isinstance(limit, bool) or limit < 1 or limit > _MAX_LIST_NODES_LIMIT:
        raise ValueError(f"limit must be between 1 and {_MAX_LIST_NODES_LIMIT}")
    _graph_name, graph = load_graph(graph_store.resolve_registered_graph(name), load_payloads=False)
    needle = query.casefold() if query else None
    matches: list[NodeRecord] = []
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
    return {"name": name, "count": len(matches), "nodes": matches}


def link_tool(name: str, source: str, target: str, edge_type: EdgeType) -> LinkResult:
    """Add one typed edge between two nodes that are already in a registered graph."""
    if edge_type not in EDGE_TYPES:
        raise ValueError(f"unknown edge type: {edge_type}")
    graph_path = graph_store.resolve_registered_graph(name)
    with graph_store.path_lock(graph_path):
        graph_name, graph = load_graph(graph_path)
        edge = graph.add_edge(Edge(edge_id(source, target, edge_type), edge_type, source, target))
        save_graph(graph_path, graph_name, graph)
    return {"id": edge.id, "type": edge.type, "source": edge.source, "target": edge.target}


def neighbors_tool(
    name: str,
    node: str,
    edge_type: EdgeType | None = None,
    direction: Direction = "out",
) -> NeighborsResult:
    """Return nodes one step from node without loading cold payloads."""
    _graph_name, graph = load_graph(graph_store.resolve_registered_graph(name), load_payloads=False)
    neighbor_ids = graph.neighbors(node, edge_type=edge_type, direction=direction)
    items: list[NodeSummary] = [
        {"id": nid, "type": graph.nodes[nid].type, "label": graph.nodes[nid].label}
        for nid in neighbor_ids
    ]
    return {"node": node, "direction": direction, "neighbors": items}


def get_payload_tool(name: str, node: str) -> GetPayloadResult:
    """Return a node's provenance and stored cold payload, if present."""
    _graph_name, graph = load_graph(graph_store.resolve_registered_graph(name))
    if node not in graph.nodes:
        raise KeyError(node)
    hot = graph.nodes[node]
    raw = graph.payloads.get(node)
    payload = None if raw is None else _encode_payload(raw)
    return {
        "id": hot.id,
        "type": hot.type,
        "label": hot.label,
        "provenance": {
            "source_path": hot.provenance_ref.source_path,
            "locator": hot.provenance_ref.locator,
        },
        "payload": payload,
    }


def merge_graphs_tool(into: str, source: str) -> MergeGraphsResult:
    """Copy nodes, edges, and missing payloads from source into destination."""
    into_path = graph_store.resolve_registered_graph(into)
    source_path = graph_store.resolve_registered_graph(source)
    with graph_store.path_lock(into_path, source_path):
        into_name, destination = load_graph(into_path)
        _source_name, source_graph = load_graph(source_path)
        destination.merge(source_graph)
        save_graph(into_path, into_name, destination)
    return {
        "into": into,
        "source": source,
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


def delete_graph_tool(name: str) -> DeleteGraphResult:
    """Delete a registered graph and its registry entry."""
    graph_store.delete_graph(name)
    return {"deleted": name}


def clean_graphs_tool(
    dry_run: bool = Field(False, description="Preview cleanup candidates without changing files."),
) -> CleanGraphsResult:
    """Prune stale graph registrations and unregistered managed graph folders."""
    return graph_store.clean_graphs(dry_run=dry_run)  # type: ignore[return-value]


def delete_node_tool(
    name: str = Field(..., description="Registered graph name."),
    node: str = Field(..., description="ID of the node to delete."),
    cascade: bool = Field(True, description="Also remove unreferenced child chunk nodes."),
) -> DeleteNodeResult:
    """Delete a node, its edges and payload, and eligible owned context files."""
    return graph_store.delete_node(name, node, cascade=cascade)  # type: ignore[return-value]


def _error_code(exc: Exception) -> str:
    if isinstance(exc, (graph_store.GraphNotFoundError, FileNotFoundError, KeyError)):
        return "NOT_FOUND"
    if isinstance(exc, _PathEscapeError):
        return "PATH_ESCAPE"
    message = str(exc)
    if isinstance(exc, FileExistsError) or "already registered" in message or "already exists" in message:
        return "ALREADY_EXISTS"
    if "graphs directory" in message or "unsafe graph directory" in message:
        return "PATH_ESCAPE"
    if "cannot parse" in message:
        return "PARSE_ERROR"
    return "VALIDATION_ERROR"


def _mcp_tool(fn: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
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
            hint = ""
            if isinstance(exc, graph_store.GraphNotFoundError):
                hint = " Try list_graphs, create_graph, or create_context_graph."
            elif isinstance(exc, KeyError) and fn in (
                link_tool,
                neighbors_tool,
                get_payload_tool,
                ingest_file_tool,
                delete_node_tool,
            ):
                hint = " Try list_nodes to find valid node IDs."
            elif (
                fn is create_context_graph_tool
                and _error_code(exc) == "ALREADY_EXISTS"
            ):
                hint = ' Use on_exists="refresh" to keep enrichments or "overwrite" to rebuild.'
            elif str(exc).startswith("unknown edge type:"):
                hint = f" Use one of: {', '.join(sorted(EDGE_TYPES))}."
            raise ToolError(f"{_error_code(exc)}: {exc}{hint}") from exc

    return wrapper


_INSTRUCTIONS = (
    "Episodic keeps hot graph structure separate from cold payloads: list_nodes and neighbors "
    "return summaries only; use get_payload to load document or section text. For any domain "
    "(code, documents, notes, specs, assets, research), author detailed, self-contained, "
    "heading-structured entrypoint context covering purpose, concepts/entities/APIs, structure/"
    "relationships, constraints/decisions, edge cases/caveats, and source references. Use verified "
    "typed links as appropriate.\n"
    "- For folders, create_context_graph initializes only the directory/file inventory; explore it "
    "with list_nodes and neighbors, then enrich artifacts with ingest_file or ingest_node. "
    "It does not read file bytes or parse source. on_exists accepts error, refresh, or overwrite.\n"
    "- For an empty graph, create_graph(name), then use the same ingest_file and link workflow.\n"
    "- ingest_node stores an existing .md file and turns real headings into chunks. "
    "ingest_file stores supplied Markdown under <graph_dir>/context/ and links it to its source. "
    "Use descriptive headings (optionally tagged {describes}, {references}, {calls}, {imports}); "
    "find related node IDs with list_nodes and pass verified typed links."
)


class _StaticTokenVerifier:
    def __init__(self, token: str) -> None:
        self._token = token

    async def verify_token(self, token: str) -> AccessToken | None:
        if secrets.compare_digest(token, self._token):
            return AccessToken(token=token, client_id="episodic-client", scopes=[])
        return None


class _HttpTransportMiddleware:
    def __init__(self, app: Any, workspace: Path | None) -> None:
        self.app = app
        self.workspace = workspace

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        transport_token = _HTTP_TRANSPORT.set(True)
        workspace_token = _HTTP_WORKSPACE.set(self.workspace)
        try:
            await self.app(scope, receive, send)
        finally:
            _HTTP_WORKSPACE.reset(workspace_token)
            _HTTP_TRANSPORT.reset(transport_token)


class _EpisodicMCPServer(MCPServer):
    def __init__(self, *args: Any, workspace: Path | None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.workspace = workspace

    def streamable_http_app(self, **kwargs: Any) -> Any:
        app = super().streamable_http_app(**kwargs)
        app.add_middleware(_HttpTransportMiddleware, workspace=self.workspace)
        return app

    def sse_app(self, **kwargs: Any) -> Any:
        app = super().sse_app(**kwargs)
        app.add_middleware(_HttpTransportMiddleware, workspace=self.workspace)
        return app


def build_server(
    token: str | None = None,
    tool_profile: ToolProfile = "all",
    workspace: str | Path | None = None,
) -> MCPServer:
    if tool_profile not in ("creation", "all"):
        raise ValueError(f"unknown tool profile: {tool_profile}")
    resolved_workspace: Path | None = None
    if workspace is not None:
        if not str(workspace).strip():
            raise ValueError("workspace directory cannot be empty")
        try:
            resolved_workspace = Path(workspace).expanduser().resolve(strict=True)
        except OSError as exc:
            raise ValueError(f"workspace directory does not exist: {workspace}") from exc
        if not resolved_workspace.is_dir():
            raise ValueError(f"workspace must be an existing directory: {workspace}")
    kwargs: dict[str, Any] = {"instructions": _INSTRUCTIONS}
    if token is not None:
        clean_token = token.strip()
        if not clean_token:
            raise ValueError("bearer token cannot be empty")
        kwargs["token_verifier"] = _StaticTokenVerifier(clean_token)
        kwargs["auth"] = AuthSettings(
            issuer_url=AnyHttpUrl("http://127.0.0.1"),
            resource_server_url=None,
        )
    server = _EpisodicMCPServer("episodic", workspace=resolved_workspace, **kwargs)

    @server.custom_route("/health", methods=["GET"])
    async def health_check(_request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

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
    if tool_profile == "all":
        server.tool(name="get_payload", annotations=read_only)(_mcp_tool(get_payload_tool))
        server.tool(name="merge_graphs")(_mcp_tool(merge_graphs_tool))
        server.tool(name="delete_graph", annotations=destructive)(_mcp_tool(delete_graph_tool))
        server.tool(name="delete_node", annotations=destructive)(_mcp_tool(delete_node_tool))
        server.tool(name="clean_graphs", annotations=destructive)(_mcp_tool(clean_graphs_tool))
    return server


def _is_loopback_host(host: str) -> bool:
    candidate = host.strip().strip("[]")
    if candidate.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(candidate).is_loopback
    except ValueError:
        return False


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
    parser.add_argument(
        "--allow-remote",
        action="store_true",
        help="Allow non-loopback HTTP binding without a bearer token (requires --workspace)",
    )
    parser.add_argument(
        "--token",
        default=None,
        help="Require bearer token authentication for HTTP transports",
    )
    parser.add_argument(
        "--workspace",
        default=None,
        help="Existing root for HTTP folder/file access; required on non-loopback HTTP binds",
    )
    parser.add_argument(
        "--tool-profile",
        choices=("creation", "all"),
        default="all",
        help="Expose graph creation/inspection tools only or all tools (default: all)",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    args = parse_args(argv)
    if args.token is not None and not args.token.strip():
        raise ValueError("bearer token cannot be empty")
    if args.transport != "stdio" and not _is_loopback_host(args.host) and not args.allow_remote and not args.token:
        raise ValueError(
            f"refusing to bind non-loopback host {args.host!r} without --allow-remote or --token"
        )
    if (
        args.transport != "stdio"
        and (args.allow_remote or not _is_loopback_host(args.host))
        and args.workspace is None
    ):
        raise ValueError("--workspace is required for remote HTTP access")
    server_kwargs: dict[str, Any] = {}
    if args.token is not None:
        server_kwargs["token"] = args.token
    if args.workspace is not None:
        server_kwargs["workspace"] = args.workspace
    if args.tool_profile != "all":
        server_kwargs["tool_profile"] = args.tool_profile
    server = build_server(**server_kwargs)
    if args.transport == "stdio":
        server.run(transport="stdio")
        return

    reset_token = _HTTP_TRANSPORT.set(True)
    try:
        server.run(transport=args.transport, host=args.host, port=args.port)
    finally:
        _HTTP_TRANSPORT.reset(reset_token)


if __name__ == "__main__":
    main()
