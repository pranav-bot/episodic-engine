# Commit 26: `aca2155` — docs: accept stdio MCP context graph for a code folder

- **Full Hash:** `aca2155a86662e6502b770aa2706f37a998a00c8`
- **Date:** 2026-10-28
- **Author:** Pranav Advani

## Context / Commit Message

Record that the harness names the graph, any stdio client can launch the server, and code flow is the call graph rather than a branch map.

Co-authored-by: Cursor <cursoragent@cursor.com>

## Files Changed

- `M` `.agent-resources/README.md`
- `M` `.agent-resources/SPEC-corpus-ingestion.md`
- `A` `docs/decisions/ADR-001-stdio-mcp-context-graph.md`
- `A` `docs/ideas/context-graph-from-folder.md`

## Diffstat

```text
.agent-resources/README.md                        |  2 +
 .agent-resources/SPEC-corpus-ingestion.md         |  2 +-
 docs/decisions/ADR-001-stdio-mcp-context-graph.md | 79 +++++++++++++++++++++++
 docs/ideas/context-graph-from-folder.md           | 48 ++++++++++++++
 4 files changed, 130 insertions(+), 1 deletion(-)
```
