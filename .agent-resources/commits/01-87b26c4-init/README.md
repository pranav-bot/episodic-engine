# Commit 01: `87b26c4` — init

- **Full Hash:** `87b26c431e1156cf86f5cf822ed9a7891b931338`
- **Date:** 2026-07-06
- **Author:** Pranav Advani

## Context / Commit Message

_No extended commit body._

## Files Changed

- `A` `.cursor/settings.json`
- `A` `.gitignore`
- `A` `config.example.yaml`
- `A` `pyproject.toml`
- `A` `scripts/setup.sh`
- `A` `src/episodic/__init__.py`
- `A` `src/episodic/cli/__init__.py`
- `A` `src/episodic/cli/main.py`
- `A` `src/episodic/config.py`
- `A` `src/episodic/drivers/__init__.py`
- `A` `src/episodic/drivers/local_blob_store.py`
- `A` `src/episodic/drivers/sqlite_episode_store.py`
- `A` `src/episodic/ingest/__init__.py`
- `A` `src/episodic/ingest/differ.py`
- `A` `src/episodic/ingest/fingerprint.py`
- `A` `src/episodic/ingest/graphify_adapter.py`
- `A` `src/episodic/ingest/save_pipeline.py`
- `A` `src/episodic/init_service.py`
- `A` `src/episodic/models/__init__.py`
- `A` `src/episodic/models/episode.py`
- `A` `src/episodic/models/operations.py`
- `A` `src/episodic/models/subgraph.py`
- `A` `tests/conftest.py`
- `A` `tests/e2e/test_cli_smoke.py`
- `A` `tests/fixtures/graph_v1.json`
- `A` `tests/fixtures/graph_v2.json`
- `A` `tests/integration/test_save_pipeline.py`
- `A` `tests/unit/test_differ.py`

## Diffstat

```text
.cursor/settings.json                        |   7 +
 .gitignore                                   |  10 ++
 config.example.yaml                          |  16 ++
 pyproject.toml                               |  27 ++++
 scripts/setup.sh                             |  26 ++++
 src/episodic/__init__.py                     |   3 +
 src/episodic/cli/__init__.py                 |   0
 src/episodic/cli/main.py                     | 103 +++++++++++++
 src/episodic/config.py                       | 111 ++++++++++++++
 src/episodic/drivers/__init__.py             |   0
 src/episodic/drivers/local_blob_store.py     |  37 +++++
 src/episodic/drivers/sqlite_episode_store.py | 217 +++++++++++++++++++++++++++
 src/episodic/ingest/__init__.py              |   0
 src/episodic/ingest/differ.py                | 159 ++++++++++++++++++++
 src/episodic/ingest/fingerprint.py           |  60 ++++++++
 src/episodic/ingest/graphify_adapter.py      |  60 ++++++++
 src/episodic/ingest/save_pipeline.py         | 192 ++++++++++++++++++++++++
 src/episodic/init_service.py                 |  25 +++
 src/episodic/models/__init__.py              |   0
 src/episodic/models/episode.py               |  49 ++++++
 src/episodic/models/operations.py            |  68 +++++++++
 src/episodic/models/subgraph.py              |  20 +++
 tests/conftest.py                            |  37 +++++
 tests/e2e/test_cli_smoke.py                  |  29 ++++
 tests/fixtures/graph_v1.json                 |  30 ++++
 tests/fixtures/graph_v2.json                 |  30 ++++
 tests/integration/test_save_pipeline.py      | 108 +++++++++++++
 tests/unit/test_differ.py                    |  44 ++++++
 28 files changed, 1468 insertions(+)
```
