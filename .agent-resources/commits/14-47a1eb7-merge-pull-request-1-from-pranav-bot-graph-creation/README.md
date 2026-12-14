# Commit 14: `47a1eb7` — Merge pull request #1 from pranav-bot/graph-creation

- **Full Hash:** `47a1eb7d49706eec7408c2f042130de55098d462`
- **Date:** 2026-10-26
- **Author:** Pranav Advani

## Context / Commit Message

Basic graph init and management(CRUD)

## Files Changed

_None_

## Diffstat

```text
config.example.yaml                          |  16 --
 pyproject.toml                               |   1 -
 src/episodic/__init__.py                     |  15 +-
 src/episodic/cli/main.py                     | 217 +++++++-----------
 src/episodic/config.py                       | 180 ---------------
 src/episodic/drivers/local_blob_store.py     |  95 --------
 src/episodic/drivers/sqlite_episode_store.py | 328 ---------------------------
 src/episodic/graph.py                        |  59 ++++-
 src/episodic/ingest/differ.py                | 229 -------------------
 src/episodic/ingest/fingerprint.py           | 110 ---------
 src/episodic/ingest/graphify_adapter.py      |  92 --------
 src/episodic/ingest/markdown_node.py         | 117 ++++------
 src/episodic/ingest/save_pipeline.py         | 283 -----------------------
 src/episodic/init_service.py                 |  63 -----
 src/episodic/models/episode.py               |  73 ------
 src/episodic/models/operations.py            | 103 ---------
 src/episodic/models/subgraph.py              |  33 ---
 tests/conftest.py                            |  37 ---
 tests/e2e/test_cli_smoke.py                  |  29 ---
 tests/integration/test_cli_help.py           |  33 +++
 tests/integration/test_graph_creation.py     |  17 +-
 tests/integration/test_markdown_node.py      | 114 ++++++----
 tests/integration/test_save_pipeline.py      | 108 ---------
 tests/unit/test_differ.py                    |  44 ----
 uv.lock                                      | 186 +--------------
 25 files changed, 305 insertions(+), 2277 deletions(-)
```
