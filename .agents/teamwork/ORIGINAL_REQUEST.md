# Original User Request

## 2026-12-11T13:43:06Z

This is a single self-contained fix; keep it small and focused. Fix all 7 findings identified in the code review of the MCP server and file-context ingestion changes in `episodic-engine`, implementing and verifying each fix sequentially one by one (`uv run pytest -q`) before moving on to the next.

Working directory: /Users/pranav/dev/episodic-engine
Integrity mode: development

## Verification Resources

- Existing test suite: `uv run pytest -q` (currently 52 passing tests in `tests/`)
- Reviewed source files: `src/episodic/mcp_server.py`, `src/episodic/ingest/markdown_node.py`, `src/episodic/graph.py`, `src/episodic/ingest/folder.py`

## Requirements

### R1. Safe concurrent writes and atomic temp files (Finding 1)
Ensure atomic file writes use unique temporary filenames so concurrent threads in the same process cannot collide, and synchronize graph load-modify-save operations so concurrent tool calls on the same graph cannot silently overwrite each other's updates.

### R2. Unique registered graph names (Finding 2)
Prevent creating or registering a second graph whose name is already registered in `~/.episodic/graphs.json`, keeping name-based lookup and deletion unambiguous.

### R3. HTTP transport hardening (Finding 3)
Reject non-loopback `--host` values unless an explicit opt-in flag (`--allow-remote`) or bearer token (`--token`) is provided (and enforce bearer-token auth when `--token` is configured). When running over HTTP transports (`streamable-http`, `sse`), restrict `create_graph` directory writes so graphs stay inside the managed `~/.episodic/graphs/` directory.

### R4. Clean re-ingestion of updated context Markdown (Finding 4)
When re-ingesting an updated file via `ingest_file_context`, prune stale chunk nodes and outgoing edges from the prior version of that context document (when not referenced elsewhere) and ensure the document node label reflects the updated top heading.

### R5. Complete MCP payload and SSE coverage (Finding 5)
Verify `get_payload` behavior when a node has no stored payload (e.g., Python file/symbol nodes) and when a node stores binary base64 payloads, and verify the SSE transport app exposes `/sse`.

### R6. Deduplicate graph-name path validation (Finding 6)
Consolidate the duplicate graph-name path-escape validation into a single shared helper used by both folder ingestion and MCP graph creation.

### R7. Bounded `list_nodes` responses (Finding 7)
Enforce a maximum upper bound of 2,000 on `list_nodes` `limit` (rejecting out-of-range values) so callers cannot trigger unbounded JSON payloads.

## Acceptance Criteria

### Sequential Implementation & Verification
- [ ] Fixes 1 through 7 are applied and verified one by one in order, with tests passing after each step
- [ ] Full suite `uv run pytest -q` passes after the final fix with zero skipped or weakened assertions
- [ ] All existing CLI (`episodic`) and MCP (`episodic-mcp`) interfaces remain backwards-compatible

### Per-Fix Regression Checks
- [ ] Concurrent threaded/parallel calls writing to the same graph succeed without temp-file errors and preserve all added nodes and edges
- [ ] Attempting to create/register a duplicate graph name fails cleanly without corrupting `~/.episodic/graphs.json`
- [ ] Non-loopback `--host` fails unless `--allow-remote` or `--token` is supplied, `--token` rejects unauthenticated HTTP requests, and HTTP `create_graph` rejects arbitrary paths outside `~/.episodic/graphs/`
- [ ] Re-ingesting a file with changed headings removes obsolete chunk nodes/edges and updates the document label
- [ ] Tests cover `get_payload` with `None` payload, binary payload, and `sse_app()` `/sse` route
- [ ] Path-escape validation exists in one shared helper with no duplicate copy
- [ ] `list_nodes` rejects `limit < 1` or `limit > 2000`
