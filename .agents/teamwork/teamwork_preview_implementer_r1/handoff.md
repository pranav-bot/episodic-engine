# Handoff Report: Episodic Engine Code Review Fixes (R1–R7)

> [!WARNING] **Skepticism Disclaimer**
> All 68 tests in the suite pass after sequential implementation of R1 through R7, though cross-process file locking (separate OS processes writing simultaneously), live authenticated SSE streaming beyond 401/route checks, and duplicate-name rejection specifically via the Typer CLI entrypoint were not exercised by dedicated automated tests.

## 1. Sequential Implementation & Per-Fix Verification (R1–R7)

### R1. Safe concurrent writes and atomic temp files (Finding 1)
- **Changes:**
  - `src/episodic/graph.py`: Replaced PID-only temp filename in `write_text_atomic` with `tempfile.NamedTemporaryFile(..., dir=path.parent, prefix=f".{path.name}.{os.getpid()}.", suffix=".tmp", delete=False)` so concurrent threads in the same process never collide on `.tmp` paths. Added `path_lock(*paths)` (canonical sorted acquisition of per-resolved-path `threading.RLock`s) and wrapped `create_graph`, `register_graph`, `resolve_registered_graph`, `delete_graph`, and `list_registered_graphs`.
  - `src/episodic/ingest/markdown_node.py`: Wrapped graph load-modify-save cycles in `ingest_markdown_node` and `ingest_file_context` with `path_lock(graph_path)`.
  - `src/episodic/mcp_server.py`: Wrapped load-modify-save cycles in `link_tool` and `merge_graphs_tool` with `graph_store.path_lock(...)`.
  - `src/episodic/ingest/folder.py`: Wrapped `_graph_path` + `save_graph` in `create_context_graph` with `path_lock(registry)` and `path_lock(graph_path)`.
  - `src/episodic/cli/main.py`: Wrapped `link_cmd` and `merge_graphs_cmd` load-modify-save operations with `path_lock(...)`.
- **Tests added:**
  - `tests/integration/test_graph_creation.py::test_concurrent_write_text_atomic_and_register_graph`
  - `tests/integration/test_mcp_server.py::test_concurrent_writes_to_same_graph_preserve_all_updates`
- **Verification (`uv run pytest -q` after R1):**
  ```text
  ......................................................                   [100%]
  54 passed in 0.44s
  ```

### R2. Unique registered graph names (Finding 2)
- **Changes:**
  - `src/episodic/graph.py`: Added `_read_graph_name`, `_read_registry_entries`, and `ensure_graph_name_available`. Updated `register_graph` to reject registering a second graph path whose name matches an already-registered graph (while keeping re-registration of the same resolved path idempotent) without modifying `graphs.json`.
  - `src/episodic/mcp_server.py`: Updated `create_graph_tool` to acquire `path_lock(registry)` and call `ensure_graph_name_available` before creating `graph.json` or calling `register_graph`.
  - `src/episodic/cli/main.py`: Updated `create_graph_cmd` to acquire `path_lock(registry)` and call `ensure_graph_name_available` before creating `graph.json` or calling `register_graph`.
- **Tests added:**
  - `tests/integration/test_graph_creation.py::test_register_graph_rejects_duplicate_graph_name_without_corrupting_registry`
  - `tests/integration/test_mcp_server.py::test_create_graph_tool_rejects_duplicate_name_cleanly`
- **Verification (`uv run pytest -q` after R2):**
  ```text
  ........................................................                 [100%]
  56 passed in 0.40s
  ```

### R3. HTTP transport hardening (Finding 3)
- **Changes:**
  - `src/episodic/mcp_server.py`:
    - Added `--allow-remote` and `--token` CLI options to `parse_args`, plus `_is_loopback_host` (`localhost` and `ipaddress.ip_address(...).is_loopback`, handling IPv6 brackets).
    - Updated `main` to reject non-loopback `--host` values on HTTP transports (`streamable-http`, `sse`) unless `--allow-remote` or `--token` is provided, and to reject whitespace-only/empty `--token`.
    - Added `_StaticTokenVerifier` (using `secrets.compare_digest`) and `AuthSettings(issuer_url=AnyHttpUrl("http://127.0.0.1"), resource_server_url=None)` in `build_server(token=...)` so `MCPServer` enforces Bearer token authentication on `/mcp`, `/sse`, and `/messages/`.
    - Added `_HTTP_TRANSPORT` contextvar, pure ASGI `_HttpTransportMiddleware`, and `_EpisodicMCPServer` subclass overriding `streamable_http_app` and `sse_app`. In `create_graph_tool`, when `_HTTP_TRANSPORT.get()` is active, any explicit `directory` outside `~/.episodic/graphs/` (or equal to `~/.episodic/graphs/`) is rejected with `ValueError`.
- **Tests added:**
  - `tests/integration/test_mcp_server.py::test_http_transport_rejects_non_loopback_without_allow_remote_or_token`
  - `tests/integration/test_mcp_server.py::test_http_transport_enforces_bearer_token_and_restricts_create_graph_directory`
- **Verification (`uv run pytest -q` after R3):**
  ```text
  ..........................................................               [100%]
  58 passed in 0.41s
  ```

### R4. Clean re-ingestion of updated context Markdown (Finding 4)
- **Changes:**
  - `src/episodic/ingest/markdown_node.py`:
    - Updated `add_markdown_file` to update the existing document `HotNode` in `graph.nodes[document.id]` when its label/metadata changes instead of silently keeping the stale node, and to clear stale chunk payloads when a re-ingested heading has an empty body.
    - Updated `ingest_file_context` to record `prior_chunks`, remove prior outgoing edges from `document_id` via `_remove_outgoing_edges`, re-ingest the updated Markdown and edges, and prune any `prior_chunks` no longer present in `current_chunks` that have no remaining incoming or outgoing edges (`_has_edges`).
- **Tests added:**
  - `tests/integration/test_markdown_node.py::test_ingest_file_context_reingest_prunes_stale_chunks_edges_and_updates_label`
- **Verification (`uv run pytest -q` after R4):**
  ```text
  ...........................................................              [100%]
  59 passed in 0.42s
  ```

### R5. Complete MCP payload and SSE coverage (Finding 5)
- **Changes:**
  - `tests/integration/test_mcp_server.py`: Added tests verifying `get_payload` returns `payload: None` for Python `file` and `symbol` nodes without stored payloads, returns `{"base64": ...}` for binary payloads, and verifies `sse_app()` exposes `/sse`.
- **Tests added:**
  - `tests/integration/test_mcp_server.py::test_get_payload_handles_missing_and_binary_payloads`
  - `tests/integration/test_mcp_server.py::test_sse_app_mounts_sse_route`
- **Verification (`uv run pytest -q` after R5):**
  ```text
  .............................................................            [100%]
  61 passed in 0.43s
  ```

### R6. Deduplicate graph-name path validation (Finding 6)
- **Changes:**
  - `src/episodic/graph.py`: Added shared helper `managed_graph_directory(name, registry=None)` to validate graph names and enforce containment inside `~/.episodic/graphs/`.
  - `src/episodic/ingest/folder.py`: Removed `_reject_escaped_name` and updated `create_context_graph` and `_graph_path` to call `managed_graph_directory`.
  - `src/episodic/mcp_server.py`: Replaced duplicated graph-name path-escape check in `create_graph_tool` with `graph_store.managed_graph_directory(name, registry)`.
- **Tests added:**
  - `tests/integration/test_graph_creation.py::test_managed_graph_directory_rejects_escapes`
  - `tests/integration/test_graph_creation.py::test_managed_graph_directory_resolves_valid_name`
- **Verification (`uv run pytest -q` after R6):**
  ```text
  ...................................................................      [100%]
  67 passed in 0.43s
  ```

### R7. Bounded `list_nodes` responses (Finding 7)
- **Changes:**
  - `src/episodic/mcp_server.py`: Added `_MAX_LIST_NODES_LIMIT = 2000` and enforced `1 <= limit <= 2000` in `list_nodes_tool`.
- **Tests added:**
  - `tests/integration/test_mcp_server.py::test_list_nodes_enforces_limit_bounds`
- **Verification (`uv run pytest -q` after R7):**
  ```text
  ....................................................................     [100%]
  68 passed in 0.44s
  ```

## 2. Final Diff & Suite Summary
`git diff --stat`:
```text
 src/episodic/cli/main.py                 |  26 ++--
 src/episodic/graph.py                    | 245 ++++++++++++++++++++----------
 src/episodic/ingest/folder.py            |  26 ++--
 src/episodic/ingest/markdown_node.py     | 148 ++++++++++++------
 src/episodic/mcp_server.py               | 130 +++++++++++++---
 tests/integration/test_graph_creation.py |  52 +++++++
 tests/integration/test_markdown_node.py  |  87 +++++++++++
 tests/integration/test_mcp_server.py     | 252 +++++++++++++++++++++++++++++++
 8 files changed, 795 insertions(+), 171 deletions(-)
```

Final `uv run pytest -q`:
```text
....................................................................     [100%]
68 passed in 0.44s
```

## 3. Verification Record
- **Deep Verification (ran actual tests):**
  - Full `uv run pytest -q` suite (68 tests) passing after all 7 sequential fixes, including:
    - Concurrent `write_text_atomic`, `register_graph`, `ingest_file`, and `link` writes on the same graph via `ThreadPoolExecutor`.
    - Duplicate graph name rejection in `register_graph` and MCP `create_graph`.
    - Non-loopback host rejection without `--allow-remote`/`--token`, Bearer token enforcement (401 on missing/invalid token, 200 on valid token) via Starlette `TestClient`, and HTTP `create_graph` rejection of directories outside `~/.episodic/graphs/`.
    - Re-ingestion pruning of stale chunks/outgoing edges, preservation of externally referenced chunks, and document label update in `ingest_file_context`.
    - `get_payload` with `None` and binary base64 payloads, and `/sse` route presence on `sse_app()`.
    - Shared `managed_graph_directory` helper across valid and escaped names.
    - `list_nodes` boundary checks (`0`, `-1`, `1`, `2000`, `2001`).
- **Shallow Verification (manual inspection only):**
  - Confirmed `create_graph_cmd` in `src/episodic/cli/main.py` calls the same `ensure_graph_name_available` and `register_graph` helpers tested via `graph.py` and `mcp_server.py`.
- **Unverified aspects:**
  - Multi-process concurrency (separate OS processes calling `episodic` / `episodic-mcp` simultaneously on the same graph).
  - Live authenticated `GET /sse` event-stream tool invocation (only unauthenticated 401 rejection on `/sse` and `/messages/` plus `/sse` route mounting were exercised; authenticated `tools/call` was exercised over `streamable_http_app()`).
  - Duplicate graph-name rejection specifically through `CliRunner` on `episodic create-graph`.

## 4. Known Issues
- `Minor Robustness Risk`: `path_lock` uses in-process `threading.RLock` rather than OS-level `fcntl.flock` to avoid leaving `.lock` files inside graph directories (which would prevent `delete_graph` from removing empty graph folders). Concurrent writes from separate OS processes to the same `graph.json` remain atomic at the file level (`os.replace`) but are not serialized across processes.
- `Shallow Verification`: Authenticated SSE streaming (`GET /sse` + `POST /messages/` with a valid Bearer token) was not exercised end-to-end with an SSE client; auth middleware wiring is shared with `streamable_http_app()` and 401 enforcement on `/sse` and `/messages/` was tested.

## 5. Untested Edge Cases & Next Step
- Test multi-process concurrent updates if separate OS processes are expected to share a single graph concurrently.
- Optionally add a `CliRunner` test for `episodic create-graph` rejecting a duplicate graph name and an authenticated SSE client smoke test.
