# Commit 04: `84e8add` — chore: added comments across code

- **Full Hash:** `84e8add596f1817c48258898241296d0001ed0ab`
- **Date:** 2026-10-24
- **Author:** pranav

## Context / Commit Message

_No extended commit body._

## Files Changed

- `A` `graphify-out/cache/stat-index.json`
- `M` `src/episodic/__init__.py`
- `M` `src/episodic/cli/main.py`
- `M` `src/episodic/config.py`
- `M` `src/episodic/drivers/local_blob_store.py`
- `M` `src/episodic/drivers/sqlite_episode_store.py`
- `M` `src/episodic/ingest/differ.py`
- `M` `src/episodic/ingest/fingerprint.py`
- `M` `src/episodic/ingest/graphify_adapter.py`
- `M` `src/episodic/ingest/save_pipeline.py`
- `M` `src/episodic/init_service.py`
- `M` `src/episodic/models/episode.py`
- `M` `src/episodic/models/operations.py`
- `M` `src/episodic/models/subgraph.py`

## Diffstat

```text
graphify-out/cache/stat-index.json           |   1 +
 src/episodic/__init__.py                     |  15 +++-
 src/episodic/cli/main.py                     |  22 +++++-
 src/episodic/config.py                       |  73 +++++++++++++++++-
 src/episodic/drivers/local_blob_store.py     |  58 ++++++++++++++
 src/episodic/drivers/sqlite_episode_store.py | 111 +++++++++++++++++++++++++++
 src/episodic/ingest/differ.py                |  70 +++++++++++++++++
 src/episodic/ingest/fingerprint.py           |  72 ++++++++++++++---
 src/episodic/ingest/graphify_adapter.py      |  34 +++++++-
 src/episodic/ingest/save_pipeline.py         |  93 +++++++++++++++++++++-
 src/episodic/init_service.py                 |  38 +++++++++
 src/episodic/models/episode.py               |  54 +++++++++----
 src/episodic/models/operations.py            |  95 +++++++++++++++--------
 src/episodic/models/subgraph.py              |  35 ++++++---
 14 files changed, 698 insertions(+), 73 deletions(-)
```
