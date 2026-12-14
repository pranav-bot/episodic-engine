# Commit 21: `185739e` — feat: answer graph neighbors from an adjacency map

- **Full Hash:** `185739ebbbabe6571be8a3eb49a3dec0794b3504`
- **Date:** 2026-10-27
- **Author:** Pranav Advani

## Context / Commit Message

Ship the in-memory graph at demo-graph/test-graph so a typed neighbor lookup reads one bucket instead of scanning every edge.

Co-authored-by: Cursor <cursoragent@cursor.com>

## Files Changed

- `A` `demo-graph/test-graph/README.md`
- `A` `demo-graph/test-graph/adjacency.py`
- `M` `tests/unit/test_graph_model.py`

## Diffstat

```text
demo-graph/test-graph/README.md    | 14 +++++++
 demo-graph/test-graph/adjacency.py | 52 ++++++++++++++++++++++++
 tests/unit/test_graph_model.py     | 83 +++++++++++++++++++++++++++++++++++++-
 3 files changed, 148 insertions(+), 1 deletion(-)
```
