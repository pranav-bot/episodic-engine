# Commit 22: `0fe4c98` — feat: keep graph payloads off neighbor lookup

- **Full Hash:** `0fe4c980c24fccf1f766526888f869899661cb98`
- **Date:** 2026-10-27
- **Author:** Pranav Advani

## Context / Commit Message

Store file bytes beside the hot node so changing a payload cannot change who a node points to.

Co-authored-by: Cursor <cursoragent@cursor.com>

## Files Changed

- `M` `demo-graph/test-graph/adjacency.py`
- `M` `tests/unit/test_graph_model.py`

## Diffstat

```text
demo-graph/test-graph/adjacency.py |  9 +++++++++
 tests/unit/test_graph_model.py     | 26 ++++++++++++++++++++++++++
 2 files changed, 35 insertions(+)
```
