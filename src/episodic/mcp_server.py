"""Stdio and HTTP MCP server any harness can launch."""

from __future__ import annotations

import argparse
import contextvars
import functools
import ipaddress
import json
import secrets
from importlib.metadata import PackageNotFoundError, version
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Annotated, Any, Literal
# Pydantic rejects typing.TypedDict on Python 3.11.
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
from episodic.ingest.folder import OnExistsMode, create_context_graph, ingest_folder
from episodic.ingest.markdown_node import ingest_file_context, ingest_markdown_node
from episodic.model.document import _encode_payload, load_graph, read_payload
from episodic.model.types import EDGE_TYPES, Provenance
from episodic.search.context import ContextPackage, ContextSearchError, context_search

_HTTP_TRANSPORT: contextvars.ContextVar[bool] = contextvars.ContextVar("_HTTP_TRANSPORT", default=False)
_HTTP_WORKSPACE: contextvars.ContextVar[Path | None] = contextvars.ContextVar("_HTTP_WORKSPACE", default=None)
_MAX_LIST_NODES_LIMIT = 2000

_REGISTERED_GRAPH_NAME_DESCRIPTION = "Registered graph name."
_CREATE_GRAPH_NAME_DESCRIPTION = "Registered graph name to create."
_ENTRYPOINT_STYLE = "detailed, self-contained, heading-structured"
_ENTRYPOINT_CUE = "entrypoint context"
_ENTRYPOINT_GUIDANCE = (
    f"{_ENTRYPOINT_STYLE} {_ENTRYPOINT_CUE} covering purpose, "
    "concepts/entities/APIs, structure/relationships, constraints/decisions, edge cases/caveats, "
    "and source references."
)
_MARKDOWN_GUIDANCE = (
    f"For any domain (code, documents, notes, specs, assets, research), author {_ENTRYPOINT_GUIDANCE} "
    "Usable as an entrypoint for future sessions. Headings become chunks; optionally tag "
    "headings {describes}, {references}, {calls}, or {imports}."
)

EdgeType = Literal["contains", "imports", "calls", "references", "describes"]
Direction = Literal["out", "in"]
ToolProfile = Literal["creation", "all"]
OnExistsInput = Annotated[
    str,
    Field(
        json_schema_extra={"enum": ["error", "refresh", "overwrite"]},
        description=(
            "Existing-graph behavior: error fails, refresh updates the skeleton and keeps "
            "enrichments, overwrite rebuilds."
        ),
    ),
]
IngestFolderOnExistsInput = Annotated[
    str,
    Field(
        json_schema_extra={"enum": ["error", "refresh", "overwrite"]},
        description="error | refresh (default) | overwrite; same semantics as create_context_graph.",
    ),
]
IngestFolderModeInput = Annotated[
    str,
    Field(
        json_schema_extra={"enum": ["markdown"]},
        description="Folder ingest mode; only markdown is currently supported.",
    ),
]


class LinkSpec(TypedDict):
    target: Annotated[str, Field(description="Target node ID.")]
    type: Annotated[
        EdgeType,
        Field(description="Typed edge to add."),
    ]
    source: NotRequired[
        Annotated[
            str | None,
            Field(
                description=(
                    "Optional source node ID; defaults to the created context document node ID "
                    "when omitted."
                )
            ),
        ]
    ]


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


class IngestFolderMarkdownResult(TypedDict):
    name: str
    path: str
    root_id: str
    markdown_files: int
    document_count: int
    chunk_count: int
    node_count: int
    edge_count: int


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


class IngestTokenReport(TypedDict):
    graph: int
    nodes: dict[str, int]


class IngestNodeResult(TypedDict):
    id: str
    label: str
    created: bool
    tokens: IngestTokenReport


class IngestFileResult(TypedDict):
    file_id: str
    document_id: str
    context_path: str
    chunk_ids: list[str]
    created: bool
    tokens: IngestTokenReport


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
    total: int
    truncated: bool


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

class ContextNodeRecord(TypedDict):
    id: str
    type: str
    label: str
    provenance: ProvenanceRecord


class InteriorEdgeRecord(TypedDict):
    type: str
    source_id: str
    target_id: str
    destination_depth: int


class BoundaryEdgeRecord(TypedDict):
    type: str
    inside_id: str
    outside_id: str


class RankedDocumentRecord(TypedDict):
    id: str
    type: str
    label: str
    provenance: ProvenanceRecord
    score: int
    rank: int


class ContextSearchResult(TypedDict):
    nodes: list[ContextNodeRecord]
    interior_edges: list[InteriorEdgeRecord]
    boundary_edges: list[BoundaryEdgeRecord]
    question: str
    strategy: str
    model_call_count: int
    latency_class: str
    ranked_documents: list[RankedDocumentRecord]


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


class EngineVersionResult(TypedDict):
    version: str


class _PathEscapeError(ValueError):
    pass


def _http_workspace_path(path: str) -> Path:
    source = Path(path)
    workspace = _HTTP_WORKSPACE.get()
    if workspace is None:
        return source
    resolved = source.resolve()
    if not resolved.is_relative_to(workspace):
        raise _PathEscapeError(f"path is outside the configured workspace: {path}")
    return resolved


def create_context_graph_tool(
    name: Annotated[str, Field(description=_CREATE_GRAPH_NAME_DESCRIPTION)],
    folder: Annotated[
        str,
        Field(description="Path to the folder to initialize as a directory/file skeleton."),
    ],
    on_exists: OnExistsInput = "error",
) -> CreateContextGraphResult:
    return create_context_graph(_http_workspace_path(folder), name, on_exists=on_exists)  # type: ignore[return-value]


def ingest_folder_markdown_tool(
    name: Annotated[str, Field(description=_REGISTERED_GRAPH_NAME_DESCRIPTION)],
    folder: Annotated[
        str,
        Field(description="Path to the folder whose existing Markdown files to ingest."),
    ],
    mode: IngestFolderModeInput = "markdown",
    on_exists: IngestFolderOnExistsInput = "refresh",
    edge_type: Annotated[
        EdgeType,
        Field(description="Default document-to-chunk edge type when a heading omits a tag."),
    ] = "contains",
) -> IngestFolderMarkdownResult:
    """Ingest every file under a folder for the selected mode into a skeleton graph."""
    return ingest_folder(  # type: ignore[return-value]
        _http_workspace_path(folder),
        name,
        mode=mode,
        on_exists=on_exists,
        edge_type=edge_type,
    )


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


def create_graph_tool(
    name: Annotated[str, Field(description=_CREATE_GRAPH_NAME_DESCRIPTION)],
    directory: Annotated[
        str | None,
        Field(
            description=(
                "Optional directory for graph files; defaults to the managed graphs directory."
            )
        ),
    ] = None,
) -> CreateGraphResult:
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
    graph_path = graph_store.create_registered_graph(clean, target, registry)
    return {"name": clean, "path": str(graph_path)}


def ingest_node_tool(
    name: Annotated[str, Field(description=_REGISTERED_GRAPH_NAME_DESCRIPTION)],
    source: Annotated[str, Field(description="File path to the Markdown file to ingest.")],
    edge_type: Annotated[
        EdgeType,
        Field(description="Heading chunks use this type unless the heading includes {type}."),
    ] = "contains",
    tokens: Annotated[
        int | None,
        Field(description="Model tokens the harness spent ingesting this document. Omit if unknown."),
    ] = None,
) -> IngestNodeResult:
    """Ingest a local Markdown file as a document with heading chunks under its parent directory."""
    source_path = _http_workspace_path(source)
    graph_path = graph_store.resolve_registered_graph(name)
    return ingest_markdown_node(source_path, graph_path, edge_type=edge_type, tokens=tokens)  # type: ignore[return-value]


def ingest_file_tool(
    name: Annotated[str, Field(description=_REGISTERED_GRAPH_NAME_DESCRIPTION)],
    source: Annotated[
        str,
        Field(description="File path to the source artifact being documented and cited."),
    ],
    markdown: Annotated[
        str,
        Field(description=_MARKDOWN_GUIDANCE),
    ],
    links: Annotated[
        list[LinkSpec] | None,
        Field(
            description=(
                "Optional verified typed links from the created context document or explicit "
                "node IDs."
            )
        ),
    ] = None,
    tokens: Annotated[
        int | None,
        Field(description="Model tokens the harness spent writing this context. Omit if unknown."),
    ] = None,
) -> IngestFileResult:
    source_path = _http_workspace_path(source)
    graph_path = graph_store.resolve_registered_graph(name)
    raw_links = [dict(item) for item in links] if links is not None else None
    return ingest_file_context(source_path, graph_path, markdown, links=raw_links, tokens=tokens)  # type: ignore[return-value]


def list_nodes_tool(
    name: Annotated[str, Field(description=_REGISTERED_GRAPH_NAME_DESCRIPTION)],
    node_type: Annotated[
        str | None,
        Field(description="Optional node type filter, e.g. directory, file, document, or chunk."),
    ] = None,
    query: Annotated[
        str | None,
        Field(
            description=(
                "Optional case-insensitive label substring match (not a file path filter)."
            )
        ),
    ] = None,
    limit: Annotated[
        StrictInt,
        Field(
            description=f"Maximum nodes to return, from 1 to {_MAX_LIST_NODES_LIMIT} (default 100)."
        ),
    ] = 100,
    offset: Annotated[
        StrictInt,
        Field(description="Number of matching nodes to skip before this page (default 0)."),
    ] = 0,
) -> ListNodesResult:
    """List nodes as hot-only summaries (no cold payloads), optionally filtered by node type or label substring."""
    if isinstance(limit, bool) or limit < 1 or limit > _MAX_LIST_NODES_LIMIT:
        raise ValueError(f"limit must be between 1 and {_MAX_LIST_NODES_LIMIT}")
    if isinstance(offset, bool) or offset < 0:
        raise ValueError("offset must be a non-negative integer")
    _graph_name, graph = load_graph(
        graph_store.resolve_registered_graph(name),
        load_payloads=False,
        load_edges=False,
    )
    needle = query.casefold() if query else None
    matches: list[NodeRecord] = []
    total = 0
    end = offset + limit
    for hot in graph.nodes.values():
        if node_type is not None and hot.type != node_type:
            continue
        if needle is not None and needle not in hot.label.casefold():
            continue
        if offset <= total < end:
            matches.append(
                {
                    "id": hot.id,
                    "type": hot.type,
                    "label": hot.label,
                    "source_path": hot.provenance_ref.source_path,
                    "locator": hot.provenance_ref.locator,
                }
            )
        total += 1
    return {
        "name": name,
        "count": len(matches),
        "nodes": matches,
        "total": total,
        "truncated": offset + len(matches) < total,
    }


def link_tool(
    name: Annotated[str, Field(description=_REGISTERED_GRAPH_NAME_DESCRIPTION)],
    source: Annotated[str, Field(description="Source node ID (not a file path).")],
    target: Annotated[str, Field(description="Target node ID.")],
    edge_type: Annotated[
        EdgeType,
        Field(description="Edge type to add."),
    ],
) -> LinkResult:
    """Add one verified typed edge between two existing nodes in a registered graph."""
    edge = graph_store.link_nodes(name, source, target, edge_type)
    return {"id": edge.id, "type": edge.type, "source": edge.source, "target": edge.target}


def neighbors_tool(
    name: Annotated[str, Field(description=_REGISTERED_GRAPH_NAME_DESCRIPTION)],
    node: Annotated[str, Field(description="Node ID whose neighbors to return.")],
    edge_type: Annotated[
        EdgeType | None,
        Field(description="Optional edge type filter."),
    ] = None,
    direction: Annotated[
        Direction,
        Field(description="Edge direction to traverse: out (default) or in."),
    ] = "out",
) -> NeighborsResult:
    """Return one-step neighbor hot summaries (use get_payload for cold text), optionally filtered by edge_type and direction."""
    _graph_name, graph = load_graph(graph_store.resolve_registered_graph(name), load_payloads=False)
    neighbor_ids = graph.neighbors(node, edge_type=edge_type, direction=direction)
    items: list[NodeSummary] = [
        {"id": nid, "type": graph.nodes[nid].type, "label": graph.nodes[nid].label}
        for nid in neighbor_ids
    ]
    return {"node": node, "direction": direction, "neighbors": items}


def context_search_tool(
    name: Annotated[str, Field(description=_REGISTERED_GRAPH_NAME_DESCRIPTION)],
    root_id: Annotated[
        str,
        Field(description="Node ID of the subtree root to search from; not a file path."),
    ],
    question: Annotated[
        str,
        Field(description="Ordinary-language question; ranked documents match its terms."),
    ],
    strategy: Annotated[
        str | None,
        Field(
            description=(
                "Optional strategy: omit or algorithmic_walk. system_one_hop_choice and "
                "cooperative_walk need a System One adapter; this server configures none."
            )
        ),
    ] = None,
) -> ContextSearchResult:
    """Read-only context search over one registered graph subtree; returns hot ranked documents."""
    _graph_name, graph = load_graph(
        graph_store.resolve_registered_graph(name), load_payloads=False
    )
    package = context_search(graph, root_id, question, strategy=strategy)
    return _context_search_result(package)


def _provenance_record(provenance: Provenance) -> ProvenanceRecord:
    return {"source_path": provenance.source_path, "locator": provenance.locator}


def _context_search_result(package: ContextPackage) -> ContextSearchResult:
    return {
        "nodes": [
            {
                "id": node.id,
                "type": node.type,
                "label": node.label,
                "provenance": _provenance_record(node.provenance_ref),
            }
            for node in package.nodes
        ],
        "interior_edges": [
            {
                "type": edge.type,
                "source_id": edge.source_id,
                "target_id": edge.target_id,
                "destination_depth": edge.destination_depth,
            }
            for edge in package.interior_edges
        ],
        "boundary_edges": [
            {
                "type": edge.type,
                "inside_id": edge.inside_id,
                "outside_id": edge.outside_id,
            }
            for edge in package.boundary_edges
        ],
        "question": package.question,
        "strategy": package.strategy,
        "model_call_count": package.model_call_count,
        "latency_class": package.latency_class,
        "ranked_documents": [
            {
                "id": hit.id,
                "type": hit.type,
                "label": hit.label,
                "provenance": _provenance_record(hit.provenance),
                "score": hit.score,
                "rank": hit.rank,
            }
            for hit in package.ranked_documents
        ],
    }


def get_payload_tool(
    name: Annotated[str, Field(description=_REGISTERED_GRAPH_NAME_DESCRIPTION)],
    node: Annotated[
        str,
        Field(description="Node ID whose provenance and stored cold payload to return."),
    ],
) -> GetPayloadResult:
    """Return a node's provenance and stored cold payload, if present."""
    graph_path = graph_store.resolve_registered_graph(name)
    with graph_store.path_lock(graph_path):
        _graph_name, graph = load_graph(graph_path, load_payloads=False)
        if node not in graph.nodes:
            raise KeyError(node)
        hot = graph.nodes[node]
        raw = read_payload(graph_path, node)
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


def merge_graphs_tool(
    into: Annotated[
        str,
        Field(
            description=(
                "Destination graph name to copy into; its existing values win on conflict."
            )
        ),
    ],
    source: Annotated[
        str,
        Field(description="Source graph name to copy from (not a file path or node ID)."),
    ],
) -> MergeGraphsResult:
    """Non-destructively copy nodes, edges, and missing payloads from source into destination.

    Keeps destination values on conflict and reports conflicts.
    """
    added = graph_store.merge_graphs(into, source)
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
            for item in added
        ],
    }


def delete_graph_tool(
    name: Annotated[str, Field(description="Registered graph name to delete.")],
) -> DeleteGraphResult:
    """Destructively delete a registered graph, its files, and its registry entry."""
    graph_store.delete_graph(name)
    return {"deleted": name}


def clean_graphs_tool(
    dry_run: Annotated[bool, Field(description="Preview cleanup candidates without changing files.")] = False,
) -> CleanGraphsResult:
    """Destructively prune stale graph registrations and unregistered managed graph folders."""
    return graph_store.clean_graphs(dry_run=dry_run)  # type: ignore[return-value]


def engine_version_tool() -> EngineVersionResult:
    """Return the installed engine version."""
    try:
        return {"version": version("episodic-engine")}
    except PackageNotFoundError as exc:
        raise ValueError("episodic-engine is not installed") from exc


def delete_node_tool(
    name: Annotated[str, Field(description=_REGISTERED_GRAPH_NAME_DESCRIPTION)],
    node: Annotated[str, Field(description="Node ID of the node to delete.")],
    cascade: Annotated[bool, Field(description="Also remove unreferenced child chunk nodes.")] = True,
) -> DeleteNodeResult:
    """Destructively delete a node, its edges and payload, and eligible owned context files."""
    return graph_store.delete_node(name, node, cascade=cascade)  # type: ignore[return-value]


def _is_unknown_root_error(exc: Exception) -> bool:
    return isinstance(exc, ContextSearchError) and "root is unknown" in str(exc)


def _error_code(exc: Exception) -> str:
    if isinstance(exc, (graph_store.GraphNotFoundError, FileNotFoundError, KeyError)):
        return "NOT_FOUND"
    if _is_unknown_root_error(exc):
        return "NOT_FOUND"
    if isinstance(exc, _PathEscapeError):
        return "PATH_ESCAPE"
    message = str(exc)
    if isinstance(exc, FileExistsError) or "already registered" in message or "already exists" in message:
        return "ALREADY_EXISTS"
    if "graphs directory" in message or "unsafe graph directory" in message:
        return "PATH_ESCAPE"
    if isinstance(exc, json.JSONDecodeError) or message.startswith("invalid graph.json"):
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
            elif _is_unknown_root_error(exc):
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


_CREATE_CONTEXT_GRAPH_DESCRIPTION = (
    "Initialize a registered graph for any domain from a folder's directory/file skeleton; this "
    "does not parse or read file bytes. Returns a compact summary. Explore with list_nodes and "
    "neighbors, then enrich with ingest_file, ingest_node, and link."
)
_CREATE_GRAPH_DESCRIPTION = (
    f"Create an empty registered graph for any domain. Author {_ENTRYPOINT_CUE} via ingest_file, "
    "add Markdown via ingest_node, and connect verified typed links via link."
)
_INGEST_FILE_DESCRIPTION = (
    f"Ingest any source artifact as {_ENTRYPOINT_CUE} in a registered graph. Read the source "
    "first, then supply Markdown to save under <graph_dir>/context/ and link to the source node."
)
create_context_graph_tool.__doc__ = _CREATE_CONTEXT_GRAPH_DESCRIPTION
ingest_folder_markdown_tool.__doc__ = (
    "Ingest every file under a folder using the selected mode into a skeleton graph "
    "without sending file text. Returns counts only."
)
create_graph_tool.__doc__ = _CREATE_GRAPH_DESCRIPTION
ingest_file_tool.__doc__ = _INGEST_FILE_DESCRIPTION

_CREATION_INSTRUCTIONS = (
    "Any domain (code, docs, notes, configs, media):\n"
    "- Discover/Init: list_graphs; create_context_graph (skeleton, no reads; "
    'prefer on_exists="refresh"); ingest_folder_markdown; create_graph (empty).\n'
    "- Explore (hot-only): list_nodes, neighbors.\n"
    "- Enrich (cold entrypoint for future sessions): ingest_node; ingest_file "
    "(detailed self-contained heading-structured entrypoint; purpose; "
    "concepts/entities/APIs; relationships; constraints; edge cases; "
    "{describes|references|calls|imports} heading tags; verified links); link."
)
_ALL_INSTRUCTIONS = (
    _CREATION_INSTRUCTIONS
    + "\n- Search: context_search (read-only hot package plus ranked documents)."
    + "\n- Cold/Manage: get_payload; merge_graphs, delete_node, "
    "delete_graph, clean_graphs, engine_version."
)
_INSTRUCTIONS_BY_PROFILE: dict[ToolProfile, str] = {
    "creation": _CREATION_INSTRUCTIONS,
    "all": _ALL_INSTRUCTIONS,
}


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

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Any = None):
        token = _HTTP_WORKSPACE.set(self.workspace)
        try:
            return await super().call_tool(name, arguments, context=context)
        finally:
            _HTTP_WORKSPACE.reset(token)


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
    kwargs: dict[str, Any] = {"instructions": _INSTRUCTIONS_BY_PROFILE[tool_profile]}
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
    server.tool(name="ingest_folder_markdown")(_mcp_tool(ingest_folder_markdown_tool))
    server.tool(name="list_graphs", annotations=read_only)(_mcp_tool(list_graphs_tool))
    server.tool(name="create_graph")(_mcp_tool(create_graph_tool))
    server.tool(name="ingest_node")(_mcp_tool(ingest_node_tool))
    server.tool(name="ingest_file")(_mcp_tool(ingest_file_tool))
    server.tool(name="list_nodes", annotations=read_only)(_mcp_tool(list_nodes_tool))
    server.tool(name="link")(_mcp_tool(link_tool))
    server.tool(name="neighbors", annotations=read_only)(_mcp_tool(neighbors_tool))
    if tool_profile == "all":
        # creation profile's tool list is fixed by the mcp-sonar contract.
        server.tool(name="context_search", annotations=read_only)(
            _mcp_tool(context_search_tool)
        )
        server.tool(name="engine_version", annotations=read_only)(_mcp_tool(engine_version_tool))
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
        workspace_token = _HTTP_WORKSPACE.set(getattr(server, "workspace", None))
        try:
            server.run(transport="stdio")
        finally:
            _HTTP_WORKSPACE.reset(workspace_token)
        return

    reset_token = _HTTP_TRANSPORT.set(True)
    try:
        server.run(transport=args.transport, host=args.host, port=args.port)
    finally:
        _HTTP_TRANSPORT.reset(reset_token)


if __name__ == "__main__":
    main()
