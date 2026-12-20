# Spec: harness-graph-creation

**Module id:** `harness-graph-creation`  
**Status:** Ready for agent (`ready-for-agent`, 2026-12-14)  
**Scope:** One-session hardening of the MCP graph-creation surface  
**Depends on:** [SPEC-graph-model.md](./SPEC-graph-model.md)  
**Background:** [ADR-001](../../docs/decisions/ADR-001-stdio-mcp-context-graph.md), [episodic-grand-plan.md](./episodic-grand-plan.md)

**Current implementation note:** Issue [#9](https://github.com/pranav-bot/episodic-engine/issues/9) supersedes this spec's earlier folder auto-parsing assumptions. `create_context_graph` initializes directory/file inventory only; semantic and Markdown enrichment is harness-driven.

## Problem Statement

AI coding harnesses (Claude Code, Cursor, OpenCode, Antigravity) can connect to Episodic over stdio and HTTP MCP today, but the graph-creation surface is unsafe and unpredictable for real repositories: re-running folder graph creation silently wipes previously ingested context files and manual links, folder creation returns the entire graph in one unbounded JSON string that can overflow MCP context limits, tool schemas lack typed edge-type enums and link field requirements, parameter order flips between sibling tools, outputs are double-encoded JSON strings without machine-readable error codes, and Markdown re-ingestion prunes stale chunks in one path (`ingest_file`) but leaves ghost chunks in the other (`ingest_node`).

## Solution

Harden and standardize Episodic's graph-creation MCP interface in a single focused session so harnesses get predictable, bounded, typed, and non-destructive graph creation: make folder graph creation explicit about existing graphs (supporting safe non-destructive refresh without losing enriched context), return compact graph summaries instead of full-graph dumps, enforce typed input schemas and consistent `name`-first parameter order, emit structured JSON outputs with machine-readable error codes, share stale-chunk pruning across both Markdown ingestion paths, and add an optional creation-scoped server mode with clear multi-tool harness instructions.

## User Stories

1. As a harness user, I want `create_context_graph` to refuse overwriting an already-registered graph by default, so that an accidental retry never wipes my existing context notes and manual links.
2. As a harness user, I want an explicit refresh mode on `create_context_graph`, so that I can synchronize the folder's directory/file skeleton while preserving enriched documents, chunks, and manual edges.
3. As a harness user, I want an explicit overwrite mode on `create_context_graph`, so that I can intentionally rebuild a folder graph from scratch when needed.
4. As a harness agent, I want `create_context_graph` to return a compact summary (graph name, path, node count, edge count, root directory node ID, and top-level child IDs) instead of every node and edge in the repository, so that indexing a medium or large codebase never exceeds MCP tool output limits.
5. As a harness agent, I want to inspect nodes created by `create_context_graph` incrementally through `list_nodes` and `neighbors`, so that I can explore large repositories within my context budget.
6. As a harness agent, I want `create_graph`, `create_context_graph`, `ingest_node`, and `ingest_file` to share a consistent parameter order with graph `name` first, so that I do not swap arguments when switching between creation tools.
7. As a harness agent, I want `ingest_file`'s `links` parameter schema to declare required `target` and `type` fields, optional `source`, and the five locked `EDGE_TYPES` as a schema enum, so that invalid link payloads are caught by schema validation before execution.
8. As a harness agent, I want `ingest_node` and `link` edge-type parameters to use the locked `EDGE_TYPES` enum in their MCP schemas, so that I know the valid edge types from tool discovery alone without trial-and-error failures.
9. As a harness agent, I want MCP tools to return structured JSON objects rather than stringified JSON wrapped inside a `result` string, so that tool output schemas are inspectable and typed.
10. As a harness agent, I want `ToolError` messages to begin with consistent machine-readable error codes (`NOT_FOUND`, `ALREADY_EXISTS`, `VALIDATION_ERROR`, `PATH_ESCAPE`, `PARSE_ERROR`), so that I can distinguish a missing graph from a duplicate name or invalid syntax and recover appropriately.
11. As a harness user, I want re-ingesting an edited Markdown file via `ingest_node` to prune obsolete heading chunks and update the document label just like `ingest_file`, so that both Markdown ingestion paths stay consistent and leave no ghost nodes.
12. As a harness operator, I want a server option to expose only graph-creation and discovery tools (`create_graph`, `create_context_graph`, `ingest_node`, `ingest_file`, `list_graphs`, `list_nodes`, `neighbors`, `link`), so that harnesses limited to graph creation cannot invoke destructive operations like `delete_graph`.
13. As a harness agent, I want MCP server initialization instructions to explain when to use `create_graph` vs. `create_context_graph` and `ingest_node` vs. `ingest_file`, so that I pick the right workflow on the first call.
14. As a harness user running existing CLI commands (`episodic create-graph`, `episodic ingest-node`, etc.), I want all CLI flags and behaviors to remain backwards-compatible, so that existing local scripts and tests keep working.

## Implementation Decisions

- **Explicit existence policy for folder graph creation:** Add an `on_exists` parameter to `create_context_graph` with allowed enum values `"error"` (default, matching `create_graph` semantics), `"refresh"` (synchronizes folder-owned directory/file inventory nodes and `contains` edges while preserving enriched documents, chunks, and manual cross-edges), and `"overwrite"` (replaces the graph cleanly from scratch).
- **Bounded response contract for `create_context_graph`:** Return a compact summary payload containing `name`, `path`, `node_count`, `edge_count`, `root_id`, and `top_level_nodes` (immediate children of the root folder) instead of serializing all nodes and edges. Keep full node/edge inspection routed through bounded `list_nodes` and `neighbors`.
- **Typed MCP input schemas:** Define a structured `LinkSpec` input shape (`target: str`, `type: EdgeType`, `source: str | None = None`) and an `EdgeType` literal (`"contains" | "imports" | "calls" | "references" | "describes"`) for MCP tools (`ingest_file`, `ingest_node`, `link`) so schema generation advertises exact field requirements and allowed values.
- **Consistent parameter ordering:** Standardize graph-creation and ingestion MCP tools on `name` first (`create_graph(name, directory=None)`, `create_context_graph(name, folder, on_exists="error")`, `ingest_node(name, source, edge_type="contains")`, `ingest_file(name, source, markdown, links=None)`). Keep the underlying library function signatures backwards-compatible for existing Python callers if needed, or update internal call sites cleanly within this single-repo session.
- **Structured tool outputs & unified error codes:** Return structured dictionaries/objects from MCP tool handlers (instead of `json.dumps` strings) so MCP clients receive real `output_schema` definitions, and format `ToolError` messages consistently as `<ERROR_CODE>: <message>` using a small closed code set (`NOT_FOUND`, `ALREADY_EXISTS`, `VALIDATION_ERROR`, `PATH_ESCAPE`, `PARSE_ERROR`).
- **Shared stale-chunk cleanup:** Extract stale-chunk pruning and document-label refresh into a single shared helper in the Markdown ingestion module and apply it identically in both `ingest_markdown_node` and `ingest_file_context`.
- **Optional creation-scoped server flag & updated instructions:** Add a CLI option on the MCP server entrypoint (e.g., `--tool-profile creation|all`, defaulting to `all` for backwards compatibility) so operators can restrict harnesses to graph-creation and inspection tools without exposing `delete_graph` or `merge_graphs`, and expand server `instructions` to cover the full creation decision tree (`create_context_graph` vs `create_graph` + `ingest_file`/`ingest_node`).
- **No external dependencies or storage changes:** Keep `MemoryGraph`, `path_lock`, and `graph.json` persistence unchanged; `create_context_graph` does not use AST or Markdown parsing.

```text
Structured MCP Tool Contract (graph creation surface):
- LinkSpec: { target: string, type: EdgeType, source?: string | null }
- EdgeType: "contains" | "imports" | "calls" | "references" | "describes"
- Error format: "<NOT_FOUND | ALREADY_EXISTS | VALIDATION_ERROR | PATH_ESCAPE | PARSE_ERROR>: <detail>"
- create_context_graph output: { name, path, root_id, node_count, edge_count, top_level_nodes }
```

## Testing Decisions

- **Behavior-only assertions:** Tests must verify observable tool inputs, schema constraints, returned JSON payloads, persisted `graph.json` state, and `ToolError` codes/messages without asserting on internal helper calls or private state.
- **Testing seams:**
  - **Primary seam (MCP server tool & protocol boundary):** Exercise `create_graph`, `create_context_graph`, `ingest_node`, `ingest_file`, `list_nodes`, and `neighbors` via `MCPServer` (`list_tools`, `call_tool`, and live stdio/HTTP transport checks), verifying schema rejection, `--tool-profile`, `on_exists` modes, bounded summary size, structured outputs, and error code prefixes.
  - **Secondary seam (shared Markdown & folder ingestion entry points):** Exercise `ingest_markdown_node`, `ingest_file_context`, and `create_context_graph` directly for stale-chunk pruning, non-destructive refresh preservation, and graph-registry persistence.
  - **Regression seam (CLI):** Verify existing `episodic` CLI commands stay backwards-compatible.
- **Prior art in codebase:** Follow the existing pattern in the MCP server, Markdown node, and folder ingestion integration test suites (using `tmp_path`, `monkeypatch.setenv("HOME", ...)`, `server.list_tools()`, `server.call_tool()`, and live `uvicorn` / stdio handshakes).

## Out of Scope

- Multi-hop BFS `walk`, label prefix search CLI, and 10k/100k/1M latency benchmarks (`graph-search`)
- PDF/image model organizers (`model-context`), `file-provenance` fallback, and relative provenance path migration (`corpus-ingestion`)
- Temporal episodes, `as_of` time-travel queries, working subgraphs, Neo4j projection, and context search (including System One hop choice and embeddings)
- Removing or breaking existing `episodic` CLI commands or `MemoryGraph` hot/cold invariants (`ADR-001` and `SPEC-graph-model`)

## Further Notes

- **One-session scope:** All changes sit within the existing MCP server, folder ingestion, Markdown ingestion, and integration tests, making this comfortably achievable in a single focused session.
- **ADR alignment:** Issue #9 supersedes ADR-001's automatic AST and Markdown extraction in `create_context_graph`; see the superseding decision in [ADR-002](../../docs/decisions/ADR-002-initialize-only-context-graph.md).
