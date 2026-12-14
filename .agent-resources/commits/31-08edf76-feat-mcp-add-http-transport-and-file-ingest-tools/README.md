# Commit 31: `08edf76` — feat(mcp): add HTTP transport and file ingest tools

- **Full Hash:** `08edf76b59c25bb978ef8df071c07109b520f936`
- **Date:** 2026-12-14
- **Author:** pranav

## Context / Commit Message

- Support streamable-http and sse alongside stdio so any MCP harness can connect over stdin/stdout or HTTP
- Expose all graph CRUD, traversal, payload, and merge operations and convert expected validation errors into ToolError responses
- Add ingest_file and list_nodes with server instructions so harnesses save context Markdown under <graph_dir>/context/ without modifying source repositories

## Files Changed

- `A` `.agents/teamwork/ORIGINAL_REQUEST.md`
- `A` `.agents/teamwork/sentinel_1/BRIEFING.md`
- `A` `.agents/teamwork/teamwork_preview_implementer_r1/handoff.md`
- `A` `.agents/teamwork/teamwork_preview_reviewer_r1/handoff.md`
- `A` `.agents/teamwork/teamwork_preview_swe_1/BRIEFING.md`
- `A` `.agents/teamwork/teamwork_preview_swe_1/DISPATCH.md`
- `A` `.agents/teamwork/teamwork_preview_swe_1/progress.md`
- `M` `src/episodic/cli/main.py`
- `M` `src/episodic/graph.py`
- `M` `src/episodic/ingest/folder.py`
- `M` `src/episodic/ingest/markdown_node.py`
- `M` `src/episodic/mcp_server.py`
- `M` `tests/integration/test_cli_help.py`
- `M` `tests/integration/test_folder_ingest.py`
- `M` `tests/integration/test_graph_creation.py`
- `M` `tests/integration/test_markdown_node.py`
- `M` `tests/integration/test_mcp_server.py`

## Diffstat

```text
.agents/teamwork/ORIGINAL_REQUEST.md               |  52 ++
 .agents/teamwork/sentinel_1/BRIEFING.md            |  37 ++
 .../teamwork_preview_implementer_r1/handoff.md     | 147 ++++++
 .../teamwork_preview_reviewer_r1/handoff.md        |  93 ++++
 .../teamwork/teamwork_preview_swe_1/BRIEFING.md    |  82 ++++
 .../teamwork/teamwork_preview_swe_1/DISPATCH.md    |  22 +
 .../teamwork/teamwork_preview_swe_1/progress.md    |  22 +
 src/episodic/cli/main.py                           |  26 +-
 src/episodic/graph.py                              | 280 +++++++----
 src/episodic/ingest/folder.py                      |  29 +-
 src/episodic/ingest/markdown_node.py               | 150 ++++--
 src/episodic/mcp_server.py                         | 134 +++++-
 tests/integration/test_cli_help.py                 |  18 +
 tests/integration/test_folder_ingest.py            |  15 +
 tests/integration/test_graph_creation.py           |  70 +++
 tests/integration/test_markdown_node.py            | 142 ++++++
 tests/integration/test_mcp_server.py               | 528 +++++++++++++++++++++
 17 files changed, 1674 insertions(+), 173 deletions(-)
```

## Agent Context & Teamwork Artifacts

- [ORIGINAL_REQUEST.md](./teamwork/ORIGINAL_REQUEST.md)
- [sentinel_1/BRIEFING.md](./teamwork/sentinel_1/BRIEFING.md)
- [teamwork_preview_swe_1/BRIEFING.md](./teamwork/teamwork_preview_swe_1/BRIEFING.md)
- [teamwork_preview_swe_1/DISPATCH.md](./teamwork/teamwork_preview_swe_1/DISPATCH.md)
- [teamwork_preview_swe_1/progress.md](./teamwork/teamwork_preview_swe_1/progress.md)
- [teamwork_preview_implementer_r1/handoff.md](./teamwork/teamwork_preview_implementer_r1/handoff.md)
- [teamwork_preview_reviewer_r1/handoff.md](./teamwork/teamwork_preview_reviewer_r1/handoff.md)
