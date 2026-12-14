# Commit 29: `3d2192b` — fix: harden folder context graph ingest

- **Full Hash:** `3d2192b25e95feceb90f510c97775a0aa73eec9f`
- **Date:** 2026-10-29
- **Author:** Pranav Advani

## Context / Commit Message

Build the graph in memory with one save, use qualified symbol IDs, validate graph names, and fail before registration on bad Python encodings.

Co-authored-by: Cursor <cursoragent@cursor.com>

## Files Changed

- `M` `src/episodic/ingest/folder.py`
- `M` `src/episodic/ingest/markdown_node.py`
- `M` `tests/integration/test_folder_ingest.py`

## Diffstat

```text
src/episodic/ingest/folder.py           | 105 ++++++++++++++++++++------------
 src/episodic/ingest/markdown_node.py    |  51 ++++++++++------
 tests/integration/test_folder_ingest.py |  50 +++++++++++++++
 3 files changed, 149 insertions(+), 57 deletions(-)
```
