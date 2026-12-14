# Commit 30: `06cf64d` — feat(mcp): add HTTP transport and file ingest tools

- **Full Hash:** `06cf64de0fabecb2a076efa9ad018631106f2370`
- **Date:** 2026-12-11
- **Author:** pranav

## Context / Commit Message

- Support streamable-http and sse alongside stdio so any MCP harness
      can connect over stdin/stdout or HTTP
    - Expose all graph CRUD, traversal, payload, and merge operations and
      convert expected validation errors into ToolError responses
    - Add ingest_file and list_nodes with server instructions so
  harnesses
      save context Markdown under <graph_dir>/context/ without modifying
      source repositories

## Files Changed

- `M` `src/episodic/ingest/markdown_node.py`
- `M` `src/episodic/mcp_server.py`
- `M` `tests/integration/test_markdown_node.py`
- `M` `tests/integration/test_mcp_server.py`

## Diffstat

```text
src/episodic/ingest/markdown_node.py    |  73 ++++++++++
 src/episodic/mcp_server.py              | 247 +++++++++++++++++++++++++++++++-
 tests/integration/test_markdown_node.py |  84 ++++++++++-
 tests/integration/test_mcp_server.py    | 157 +++++++++++++++++++-
 4 files changed, 554 insertions(+), 7 deletions(-)
```
