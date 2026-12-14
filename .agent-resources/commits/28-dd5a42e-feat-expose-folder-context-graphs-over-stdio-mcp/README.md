# Commit 28: `dd5a42e` — feat: expose folder context graphs over stdio MCP

- **Full Hash:** `dd5a42edf86e73a894bd333d6282ee24a5b528ce`
- **Date:** 2026-10-28
- **Author:** Pranav Advani

## Context / Commit Message

A harness chooses the graph name and receives the hot map of directories, symbols, imports, and calls, without the file bodies.

Co-authored-by: Cursor <cursoragent@cursor.com>

## Files Changed

- `M` `pyproject.toml`
- `A` `src/episodic/mcp_server.py`
- `A` `tests/integration/test_mcp_server.py`
- `M` `uv.lock`

## Diffstat

```text
pyproject.toml                       |   2 +
 src/episodic/mcp_server.py           |  32 ++
 tests/integration/test_mcp_server.py |  27 ++
 uv.lock                              | 768 +++++++++++++++++++++++++++++++++++
 4 files changed, 829 insertions(+)
```
