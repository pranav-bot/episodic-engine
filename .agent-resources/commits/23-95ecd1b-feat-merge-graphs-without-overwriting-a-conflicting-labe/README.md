# Commit 23: `95ecd1b` — feat: merge graphs without overwriting a conflicting label

- **Full Hash:** `95ecd1b306fdb9620d18027ab43d1cf4cc4ae4ab`
- **Date:** 2026-10-27
- **Author:** Pranav Advani

## Context / Commit Message

Union source-only nodes and edges, keep the destination label on a clash, and record both provenance refs.

Co-authored-by: Cursor <cursoragent@cursor.com>

## Files Changed

- `M` `demo-graph/test-graph/adjacency.py`
- `M` `tests/unit/test_graph_model.py`

## Diffstat

```text
demo-graph/test-graph/adjacency.py | 26 +++++++++++++++++++++++++-
 tests/unit/test_graph_model.py     | 32 ++++++++++++++++++++++++++++++++
 2 files changed, 57 insertions(+), 1 deletion(-)
```
