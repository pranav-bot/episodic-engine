# Commit 09: `1483429` — chore: code cleaned

- **Full Hash:** `14834295dcfa26e4185b0bb58e5f1fdec22d0151`
- **Date:** 2026-10-24
- **Author:** pranav

## Context / Commit Message

_No extended commit body._

## Files Changed

- `D` `config.example.yaml`
- `M` `pyproject.toml`
- `M` `src/episodic/__init__.py`
- `M` `src/episodic/cli/main.py`
- `D` `src/episodic/config.py`
- `D` `src/episodic/drivers/sqlite_episode_store.py`
- `D` `src/episodic/ingest/differ.py`
- `D` `src/episodic/ingest/fingerprint.py`
- `D` `src/episodic/ingest/graphify_adapter.py`
- `M` `src/episodic/ingest/markdown_node.py`
- `D` `src/episodic/ingest/save_pipeline.py`
- `D` `src/episodic/init_service.py`
- `D` `src/episodic/models/episode.py`
- `D` `src/episodic/models/operations.py`
- `D` `src/episodic/models/subgraph.py`
- `D` `tests/conftest.py`
- `D` `tests/e2e/test_cli_smoke.py`
- `M` `tests/integration/test_graph_creation.py`
- `M` `tests/integration/test_markdown_node.py`
- `D` `tests/integration/test_save_pipeline.py`
- `D` `tests/unit/test_differ.py`
- `M` `uv.lock`

## Diffstat

```text
config.example.yaml                          |  13 -
 pyproject.toml                               |   1 -
 src/episodic/__init__.py                     |  14 +-
 src/episodic/cli/main.py                     | 199 +--------------
 src/episodic/config.py                       | 164 -------------
 src/episodic/drivers/sqlite_episode_store.py | 347 ---------------------------
 src/episodic/ingest/differ.py                | 229 ------------------
 src/episodic/ingest/fingerprint.py           | 110 ---------
 src/episodic/ingest/graphify_adapter.py      |  92 -------
 src/episodic/ingest/markdown_node.py         |  56 ++---
 src/episodic/ingest/save_pipeline.py         | 256 --------------------
 src/episodic/init_service.py                 |  57 -----
 src/episodic/models/episode.py               |  73 ------
 src/episodic/models/operations.py            | 103 --------
 src/episodic/models/subgraph.py              |  33 ---
 tests/conftest.py                            |  32 ---
 tests/e2e/test_cli_smoke.py                  |  27 ---
 tests/integration/test_graph_creation.py     | 101 +-------
 tests/integration/test_markdown_node.py      |  53 ++--
 tests/integration/test_save_pipeline.py      |  79 ------
 tests/unit/test_differ.py                    |  44 ----
 uv.lock                                      | 186 +-------------
 22 files changed, 50 insertions(+), 2219 deletions(-)
```
