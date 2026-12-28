# Implementation Plan: versioned benchmark context graph

## Overview

Give issue [#106](https://github.com/pranav-bot/episodic-engine/issues/106) one benchmark context graph that is compiled, fingerprinted, and kept. The same compiled form loads again. A compiled form that differs is written as a new version. The previous version stays loadable. The runner in #106 records the fingerprint and does not build a second graph.

## Architecture Decisions

- One operation compiles the graph, writes an immutable version, and loads it. Tests and the #106 runner call that operation.
- The version is the SHA-256 fingerprint of the canonical hot nodes and edges. Timestamps, payloads, and the version directory path are not part of it.
- A fingerprint that is already on disk is not rewritten. A different fingerprint is a new directory. `latest` moves. The catalog only appends.
- The graph is not registered in the user graph registry.
- The builder is deterministic and does not call a model. Search-only changes do not create a version. A change that alters hot nodes or edges does, the next time the operation runs.
- Default pytest builds a handful of documents. The 10,000-document count is a parameter #106 passes. It is not a default test.
- `tasks/plan.md` and `tasks/todo.md` remain the graph-model checklist. Tasks are GitHub issues.

## Task List

Spec: [#110](https://github.com/pranav-bot/episodic-engine/issues/110), a sub-issue of [#106](https://github.com/pranav-bot/episodic-engine/issues/106).

### Phase 1: Immutable version

- [ ] [#111](https://github.com/pranav-bot/episodic-engine/issues/111) Benchmark graph reuses an immutable compiled version

### Checkpoint: One version

- [ ] The same call twice returns one fingerprint and the same graph file bytes
- [ ] `uv run --extra dev pytest tests/unit/test_benchmark_graph.py -q` passes

### Phase 2: History

- [ ] [#112](https://github.com/pranav-bot/episodic-engine/issues/112) Benchmark graph keeps the previous version when compilation changes. Blocked by #111.

### Checkpoint: Complete

- [ ] An unknown fingerprint fails and adds no directory
- [ ] Both versions still load
- [ ] `uv run --extra dev pytest -q` passes
- [ ] Review with a human before #106's runner starts depending on this

## Risks and Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| Hashing `graph.json` bytes instead of canonical hot records | A formatting change looks like a new graph | Fingerprint the sorted hot records only |
| 10,000-document build in default pytest | CI time grows | Tests use a small document count |
| Versions registered beside real context graphs | Benchmark graphs mix with a person's registry | Write only under the directory the caller passes |

## Open Questions

None.
