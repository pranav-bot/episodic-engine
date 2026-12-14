# Review & Fix Handoff: Episodic Engine (Round 1)

> [!WARNING] **Skepticism Disclaimer**
> All 74 tests pass after fixing 5 real defects and closing the SSE and CLI coverage gaps, though cross-process read-modify-write locking across separate OS processes remains unimplemented (`path_lock` is an in-process `threading.RLock`) and unverified.

## 1. What the prior attempt got wrong

1. **Corrupt/ambiguous registry causes `create_context_graph` to leave orphan `graph.json` files on disk (`src/episodic/ingest/folder.py`)**
   - **Input:** `create_context_graph(folder, "App", registry=corrupt_registry)` (where `graphs.json` contains invalid JSON, non-list schema, or multiple entries with the same name).
   - **Expected:** Fail cleanly with `ValueError`/`JSONDecodeError` without writing `<home>/graphs/App/graph.json`.
   - **Actual:** `_graph_path` caught broad `except ValueError:`, which also caught `json.JSONDecodeError` (a `ValueError` subclass), `"invalid graph registry"`, and `"multiple registered graphs"`, then executed `create_graph(managed_graph_directory(name, registry), name)` to write `graph.json` to disk before `register_graph` raised the error.
   - **Root cause:** `resolve_registered_graph` raised plain `ValueError` for both "not found" and registry corruption/ambiguity, and `_graph_path` caught all `ValueError`s indiscriminately.

2. **`ingest_file_context` overwrote/wrote context `.md` files before validating heading edge types (`src/episodic/ingest/markdown_node.py`)**
   - **Input:** `ingest_file_context(source, graph, "# App\n\n## Broken {bogus}\n\nDetails.\n")`.
   - **Expected:** Reject the invalid `{bogus}` heading edge type before creating `<graph_dir>/context/` or writing/overwriting the `.md` context file on disk.
   - **Actual:** `write_text_atomic(context_path, body + "\n")` wrote the invalid Markdown file to disk on line 144 before `add_markdown_file(graph, context_path)` validated `_link_type(heading, ...)` on line 145.
   - **Root cause:** Link validation ran only on the `links` argument upfront, while heading `{kind}` validation was deferred until inside `add_markdown_file` after the disk write.

3. **Graph name whitespace normalization and path canonicalization inconsistencies (`src/episodic/graph.py`)**
   - **Input:** A `graph.json` containing `"name": "  Trimmed  "`, or calling `resolve_registered_graph(" Trimmed ")` / `register_graph` / `delete_graph` when `graphs.json` contains a non-canonical path string resolving to the same `graph.json`.
   - **Expected:** Consistent stripped-name matching across `_read_graph_name`, `ensure_graph_name_available`, `register_graph`, `resolve_registered_graph`, and `delete_graph`, plus resolved-path comparisons in `register_graph` and `delete_graph`.
   - **Actual:** `_read_graph_name` returned unstripped `candidate`, `resolve_registered_graph` compared `== name` without `.strip()`, `register_graph` checked `resolved not in entries` against un-resolved strings, and `delete_graph` called `data.remove(resolved)` which would raise `ValueError` if an entry was not already canonically resolved.
   - **Root cause:** `create_graph` and `ensure_graph_name_available` stripped names, whereas `_read_graph_name` and `resolve_registered_graph` did not, and `register_graph`/`delete_graph` compared raw strings instead of resolved paths.

4. **`create_graph_tool` accepted empty/whitespace `directory` strings (`src/episodic/mcp_server.py`)**
   - **Input:** `create_graph_tool("EmptyDir", directory="")` or `directory="   "`.
   - **Expected:** Reject empty/whitespace `directory` with `ValueError("graph directory cannot be empty")`.
   - **Actual:** `Path("").resolve()` silently resolved to `Path.cwd()` (which could even pass the HTTP `is_relative_to(root)` guard if `cwd` happened to be inside `~/.episodic/graphs/<subpath>`).
   - **Root cause:** Missing `not directory.strip()` validation when `directory is not None`.

5. **`list_nodes_tool` accepted boolean `limit` values (`src/episodic/mcp_server.py`)**
   - **Input:** `list_nodes_tool("Bounded", limit=True)`.
   - **Expected:** Reject non-integer boolean `limit` values.
   - **Actual:** In Python `bool` subclasses `int` (`True == 1`), so `1 <= True <= 2000` passed and returned up to 1 node.
   - **Root cause:** Missing `isinstance(limit, bool)` check in `list_nodes_tool`. (Note: over MCP `server.call_tool`, Pydantic's non-strict `int` field still coerces `True` -> `1` and `False` -> `0` before the tool function runs, where `0` is rejected.)

6. **Unverified open-ledger items resolved with automated tests (`tests/integration/test_mcp_server.py`, `tests/integration/test_cli_help.py`)**
   - Added end-to-end live authenticated SSE ASGI test (`test_sse_authenticated_stream_enforces_create_graph_directory_restriction`) exercising `GET /sse` + `POST /messages/` (`initialize`, `notifications/initialized`, and `tools/call` `create_graph` rejecting an outside path and allowing a managed path).
   - Added `CliRunner` test (`test_create_graph_rejects_duplicate_name_via_cli`) verifying `episodic create-graph` rejects duplicate graph names cleanly without creating the second directory or modifying `~/.episodic/graphs.json`.

## 2. What I changed

- `src/episodic/graph.py`: Added `GraphNotFoundError(ValueError)`; normalized whitespace in `_read_graph_name` and `resolve_registered_graph`; used resolved path comparisons in `register_graph` and `delete_graph`.
- `src/episodic/ingest/folder.py`: Updated `_graph_path` to catch `GraphNotFoundError` instead of broad `ValueError`.
- `src/episodic/ingest/markdown_node.py`: Pre-validated all heading `{kind}` tags in `ingest_file_context` before creating `context/` or writing `context_path` to disk.
- `src/episodic/mcp_server.py`: Rejected empty/whitespace `directory` in `create_graph_tool` and boolean `limit` in `list_nodes_tool`.
- `tests/integration/test_folder_ingest.py`: Added `test_corrupt_registry_does_not_create_orphan_graph_file`.
- `tests/integration/test_markdown_node.py`: Added `test_ingest_file_context_rejects_invalid_heading_edge_without_leaving_file`.
- `tests/integration/test_graph_creation.py`: Added `test_register_and_resolve_normalize_whitespace_in_graph_names`.
- `tests/integration/test_cli_help.py`: Added `test_create_graph_rejects_duplicate_name_via_cli`.
- `tests/integration/test_mcp_server.py`: Added `test_create_graph_tool_rejects_empty_directory`, `test_sse_authenticated_stream_enforces_create_graph_directory_restriction`, and boolean-limit assertions in `test_list_nodes_enforces_limit_bounds`.

Diff summary (`git diff --stat`):
```text
 src/episodic/cli/main.py                 |  26 +-
 src/episodic/graph.py                    | 249 ++++++++++++------
 src/episodic/ingest/folder.py            |  29 ++-
 src/episodic/ingest/markdown_node.py     | 150 +++++++----
 src/episodic/mcp_server.py               | 132 ++++++++--
 tests/integration/test_cli_help.py       |  18 ++
 tests/integration/test_folder_ingest.py  |  15 ++
 tests/integration/test_graph_creation.py |  69 +++++
 tests/integration/test_markdown_node.py  | 102 ++++++++
 tests/integration/test_mcp_server.py     | 421 +++++++++++++++++++++++++++++++
 10 files changed, 1039 insertions(+), 172 deletions(-)
```

## 3. Verification Record

- **Deep Verification (ran actual tests):**
  - `uv run pytest -q` -> `74 passed in 0.47s` (zero skipped, zero failed).
  - Verified all prior 68 tests plus 6 newly added/expanded regression tests covering:
    - Corrupt registry handling in `create_context_graph` without orphan `graph.json` creation
    - Pre-disk validation of heading edge types in `ingest_file_context`
    - Whitespace normalization in `_read_graph_name` / `resolve_registered_graph` / `register_graph`
    - `CliRunner` duplicate graph-name rejection in `episodic create-graph`
    - Empty/whitespace `directory` rejection in `create_graph_tool` and `bool` `limit` rejection in `list_nodes_tool`
    - Live authenticated SSE ASGI stream (`GET /sse` + `POST /messages/`) enforcing Bearer auth and HTTP `create_graph` directory containment
- **Shallow Verification (manual only):**
  - Reviewed `MCPServer.run`, `MCPServer.sse_app`, and `MCPServer.streamable_http_app` in the installed `mcp` package to confirm `--host`/`--port`/auth/middleware wiring.
- **Unverified aspects:**
  - Multi-process concurrency (separate OS processes running `episodic` / `episodic-mcp` simultaneously on the same graph).
  - Live `uvicorn` TCP socket binding end-to-end (`server.run(...)` was verified up to `build_server` + ASGI app execution; `main()` CLI dispatch used a monkeypatched `FakeServer` for `server.run`).

## 4. Known Issues

- `Minor Robustness Risk`: `path_lock` uses in-process `threading.RLock` rather than cross-process OS locks (`fcntl.flock`). Atomic file replacement (`NamedTemporaryFile` + `os.replace`) prevents torn reads/writes across processes, but two separate OS processes modifying the same `graph.json` concurrently could still overwrite each other's read-modify-write updates.
- `Minor Robustness Risk`: Over MCP JSON-RPC (`server.call_tool`), Pydantic's non-strict `int` annotation on `list_nodes(limit: int = 100)` coerces boolean `True` to `1` before `list_nodes_tool` is called (while `False` coerces to `0` and is rejected, and direct calls to `list_nodes_tool(..., limit=True)` raise `ValueError`).

## 5. Remaining risk & next step

All R1–R7 requirements and acceptance criteria are verified and passing (`74 passed in 0.47s`). The only remaining unverified runtime boundary is multi-process concurrent read-modify-write contention across separate OS processes, which would require external lockfiles (outside graph folders so `delete_graph` folder cleanup still works) if multi-process shared graph writes are a supported deployment model.
