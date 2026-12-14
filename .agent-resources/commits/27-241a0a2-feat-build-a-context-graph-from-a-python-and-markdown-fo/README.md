# Commit 27: `241a0a2` — feat: build a context graph from a Python and Markdown folder

- **Full Hash:** `241a0a273b9dbb1eb7d5eadee60c2cecc9933b43`
- **Date:** 2026-10-28
- **Author:** Pranav Advani

## Context / Commit Message

Map directories, files, symbols, imports, and calls, and reuse Markdown ingest so a harness-named graph holds the folder's structure.

Co-authored-by: Cursor <cursoragent@cursor.com>

## Files Changed

- `A` `src/episodic/ingest/folder.py`
- `A` `tests/integration/test_folder_ingest.py`

## Diffstat

```text
src/episodic/ingest/folder.py           | 251 ++++++++++++++++++++++++++++++++
 tests/integration/test_folder_ingest.py |  50 +++++++
 2 files changed, 301 insertions(+)
```
