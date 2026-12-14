# Commit 24: `d19c703` — fix: protect graph files and neighbor results

- **Full Hash:** `d19c703d92550dcc760a586466b820ba088cc0b3`
- **Date:** 2026-10-27
- **Author:** Pranav Advani

## Context / Commit Message

Delete a folder only when it holds graph.json alone, replace JSON in one step so readers never see a torn file, and keep source payloads when merging an existing node.

Co-authored-by: Cursor <cursoragent@cursor.com>

## Files Changed

- `M` `demo-graph/test-graph/adjacency.py`
- `M` `pyproject.toml`
- `M` `src/episodic/cli/main.py`
- `M` `src/episodic/graph.py`
- `M` `src/episodic/ingest/markdown_node.py`
- `M` `tests/integration/test_graph_creation.py`
- `M` `tests/unit/test_graph_model.py`
- `M` `uv.lock`

## Diffstat

```text
demo-graph/test-graph/adjacency.py       | 32 ++++++++++--------
 pyproject.toml                           |  1 -
 src/episodic/cli/main.py                 |  7 ++--
 src/episodic/graph.py                    | 32 +++++++++++++-----
 src/episodic/ingest/markdown_node.py     |  7 ++--
 tests/integration/test_graph_creation.py | 37 +++++++++++++++++++++
 tests/unit/test_graph_model.py           | 49 +++++++++++++++++++++++++++
 uv.lock                                  | 57 --------------------------------
 8 files changed, 137 insertions(+), 85 deletions(-)
```
