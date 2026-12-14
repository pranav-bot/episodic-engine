# Commit 08: `0c14f90` — feat: added episodic reset

- **Full Hash:** `0c14f90b2a6ce51defcc4b751997fdcedc1ebd34`
- **Date:** 2026-10-24
- **Author:** pranav

## Context / Commit Message

_No extended commit body._

## Files Changed

- `M` `config.example.yaml`
- `M` `src/episodic/__init__.py`
- `M` `src/episodic/cli/main.py`
- `M` `src/episodic/config.py`
- `D` `src/episodic/drivers/local_blob_store.py`
- `M` `src/episodic/drivers/sqlite_episode_store.py`
- `M` `src/episodic/ingest/save_pipeline.py`
- `M` `src/episodic/init_service.py`
- `M` `src/episodic/models/episode.py`
- `M` `src/episodic/models/subgraph.py`
- `M` `tests/conftest.py`
- `M` `tests/e2e/test_cli_smoke.py`
- `M` `tests/integration/test_graph_creation.py`
- `M` `tests/integration/test_markdown_node.py`
- `M` `tests/integration/test_save_pipeline.py`

## Diffstat

```text
config.example.yaml                          |  3 -
 src/episodic/__init__.py                     |  3 +-
 src/episodic/cli/main.py                     | 50 ++++++++++-----
 src/episodic/config.py                       | 16 -----
 src/episodic/drivers/local_blob_store.py     | 95 ----------------------------
 src/episodic/drivers/sqlite_episode_store.py |  4 +-
 src/episodic/ingest/save_pipeline.py         | 43 +++----------
 src/episodic/init_service.py                 | 20 ++----
 src/episodic/models/episode.py               |  2 +-
 src/episodic/models/subgraph.py              |  4 +-
 tests/conftest.py                            | 11 +---
 tests/e2e/test_cli_smoke.py                  |  2 -
 tests/integration/test_graph_creation.py     | 41 +++++++++---
 tests/integration/test_markdown_node.py      |  3 +
 tests/integration/test_save_pipeline.py      | 75 +++++++---------------
 15 files changed, 117 insertions(+), 255 deletions(-)
```
