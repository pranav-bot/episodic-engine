# Commit 20: `4e5d4a4` — feat: stable hot-graph ids and locked edge types

- **Full Hash:** `4e5d4a4afcf74de2fcb4bc9e595131c072fbf629`
- **Date:** 2026-10-27
- **Author:** Pranav Advani

## Context / Commit Message

Fingerprint nodes from type, path, and symbol so re-ingest keeps the same id, and reject any edge type outside the five locked names.

Co-authored-by: Cursor <cursoragent@cursor.com>

## Files Changed

- `A` `src/episodic/model/__init__.py`
- `A` `src/episodic/model/identity.py`
- `A` `src/episodic/model/types.py`
- `A` `tests/unit/test_graph_model.py`

## Diffstat

```text
src/episodic/model/__init__.py | 14 ++++++++++++++
 src/episodic/model/identity.py | 19 +++++++++++++++++++
 src/episodic/model/types.py    | 41 +++++++++++++++++++++++++++++++++++++++++
 tests/unit/test_graph_model.py | 22 ++++++++++++++++++++++
 4 files changed, 96 insertions(+)
```
