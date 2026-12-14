# Issue Tracker: `SPEC-harness-graph-creation`

**Spec:** [`SPEC-harness-graph-creation.md`](../general-planning/SPEC-harness-graph-creation.md)  
**Tracker mode:** GitHub (`pranav-bot/episodic-engine` #3, #4, #5) mirrored in `.agent-resources/`

---

## Task Graph

| Ticket | GitHub | Title | Depends On | Status |
|---|---|---|---|---|
| `HGC-1` | [#3](https://github.com/pranav-bot/episodic-engine/issues/3) | Share stale-chunk pruning and label refresh across Markdown ingestion paths | — | `closed` |
| `HGC-2` | [#4](https://github.com/pranav-bot/episodic-engine/issues/4) | Add `on_exists` (`error`/`refresh`/`overwrite`) and compact summary output to `create_context_graph` | — | `closed` |
| `HGC-3` | [#5](https://github.com/pranav-bot/episodic-engine/issues/5) | Standardize MCP schemas, `name`-first params, structured outputs, error codes, `--tool-profile`, and instructions | `HGC-1`, `HGC-2` | `closed` |

---

## Ticket Details

### `HGC-1`: Share stale-chunk pruning and label refresh across Markdown ingestion paths
- **Description:** Extract stale-chunk pruning and document-label refresh into one helper in `markdown_node.py` so both `ingest_markdown_node` and `ingest_file_context` remove obsolete unreferenced chunks and update the document label on re-ingest.
- **Acceptance Criteria:**
  - Re-ingesting a modified `.md` file via `ingest_markdown_node` prunes deleted heading chunks/edges unless referenced externally and updates the document label.
  - `ingest_file_context` preserves existing pruning and label-refresh behavior.

### `HGC-2`: Add `on_exists` (`error`/`refresh`/`overwrite`) and compact summary output to `create_context_graph`
- **Description:** Support `on_exists="error" | "refresh" | "overwrite"` (default `"error"`) on `create_context_graph`, returning `{name, path, root_id, node_count, edge_count, top_level_nodes}` instead of dumping the entire graph.
- **Acceptance Criteria:**
  - `on_exists="error"` rejects existing registered graphs without modifying `graph.json`.
  - `on_exists="refresh"` updates folder-derived nodes/edges while preserving `ingest_file` context docs, chunks, and manual `link`s.
  - `on_exists="overwrite"` rebuilds cleanly from scratch.
  - Return payload is bounded to summary fields and top-level children of the root directory.

### `HGC-3`: Standardize MCP schemas, `name`-first params, structured outputs, error codes, `--tool-profile`, and instructions
- **Description:** Align MCP tool signatures (`name` first on `create_graph`, `create_context_graph`, `ingest_node`, `ingest_file`), use `EdgeType` / `LinkSpec` / `OnExistsMode` typed schemas, return structured typed dicts, prefix `ToolError` with `<NOT_FOUND|ALREADY_EXISTS|VALIDATION_ERROR|PATH_ESCAPE|PARSE_ERROR>`, add `--tool-profile creation|all`, and expand server instructions.
- **Acceptance Criteria:**
  - `list_tools()` advertises `EdgeType` enums, `LinkSpec` required fields, and structured `output_schema`.
  - Invalid schemas, unknown graph names, duplicates, path escapes, and parse errors produce consistent error code prefixes.
  - `--tool-profile creation` exposes only the 8 creation/inspection tools.
