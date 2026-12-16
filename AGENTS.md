# AGENTS.md — Episodic Engine

**Episodic Engine** is a Python 3.11+ context compiler and knowledge-graph layer for AI coding harnesses. It turns repositories and notes into named, mergeable graphs where **hot structure** (`id`, `type`, `label`, `provenance_ref`, typed `edges`) stays separate from **cold payloads** (file bodies in `payloads` or on disk), so agents traverse relationships without loading raw file bytes.

---

## Quick Verification & Entry Points

- **Run full test suite:** `uv run pytest -q` (currently 77 tests across `tests/unit/` and `tests/integration/`).
- **CLI entry point:** `uv run episodic --help` (`create-graph`, `graphs`, `delete-graph`, `ingest-node`, `link`, `neighbors`, `merge-graphs`).
- **MCP server entry point:** `uv run episodic-mcp` (`--transport stdio|streamable-http|sse`, `--host`, `--port`, `--allow-remote`, `--token`, `--tool-profile creation|all`).

---

## Active Architecture & Code Map

| Area | Path | Responsibility |
|---|---|---|
| **Hot Graph Contract** | `src/episodic/model/` | Frozen dataclasses (`HotNode`, `Edge`, `Provenance`, `MergeConflict`), locked `EDGE_TYPES` (`contains`, `imports`, `calls`, `references`, `describes`), SHA-256 `v1` fingerprints (`node_id`, `edge_id`), and `graph.json` serialization (`load_graph`, `save_graph`). |
| **In-Memory Adjacency Engine** | `demo-graph/test-graph/adjacency.py` | `MemoryGraph` with bucketed `outgoing`/`incoming` maps (`neighbors` never scans all edges or reads `payloads`) and non-destructive `merge` (keeps destination label/type on conflict and records `MergeConflict` + `extra_provenance`). |
| **Registry & Locking** | `src/episodic/graph.py` | Central `~/.episodic/graphs.json` registry, `managed_graph_directory`, atomic writes (`write_text_atomic` via `NamedTemporaryFile` + `os.replace`), and reentrant in-process + cross-process locking (`path_lock` via `RLock` + `fcntl.flock`). |
| **Ingestion** | `src/episodic/ingest/` | `markdown_node.py` (`ingest_markdown_node`, `ingest_file_context` writing `<graph_dir>/context/*.md` and pruning stale chunks on re-ingest) and `folder.py` (`create_context_graph` initializing a directory/file skeleton with `contains` edges, without parsing file contents). |
| **CLI** | `src/episodic/cli/main.py` | Typer CLI commands operating on registered graphs under `path_lock`. |
| **MCP Server** | `src/episodic/mcp_server.py` | Exposes 11 tools (`create_context_graph`, `list_graphs`, `create_graph`, `ingest_node`, `ingest_file`, `list_nodes`, `link`, `neighbors`, `get_payload`, `merge_graphs`, `delete_graph`), `ToolError` wrapping, `StrictInt` bounds on `list_nodes`, and HTTP host/token/directory guards. |

---

## Non-Obvious Conventions & Gotchas

- **Single adjacency implementation:** Always load `MemoryGraph` via `episodic.model.document.memory_graph_class()` (uses `importlib` because `demo-graph/test-graph/` is hyphenated). Extend `demo-graph/test-graph/adjacency.py` instead of creating a second graph implementation.
- **Locked edge types:** Only `contains`, `imports`, `calls`, `references`, and `describes` are valid in `Edge`. Update [SPEC-graph-model.md](./.agent-resources/general-planning/SPEC-graph-model.md) before adding a new edge type.
- **Legacy placeholders to leave alone:** `src/episodic/models/` and `src/episodic/drivers/` are empty legacy packages; `temp-graph/graph.json` uses the superseded `"links"` schema; `scripts/setup.sh` references retired `episodic init` / `episodic save` commands. Put new model code in `src/episodic/model/`.
- **Concurrency & HTTP boundaries:** Wrap any new read-modify-write operation on `graph.json` or `graphs.json` in `path_lock(...)` and persist with `write_text_atomic`. When `_HTTP_TRANSPORT` is active, confine `create_graph` writes inside `~/.episodic/graphs/`.
- **POSIX locking:** `path_lock` relies on `fcntl.flock` (macOS/Linux). Keep lock files in `tempfile.gettempdir()` (`_lock_file_for`) so `delete_graph` sees clean graph directories.

---

## Agent Resources (`.agent-resources/`)

All project planning, architecture specs, PRDs, and commit-level context live in [`.agent-resources/`](./.agent-resources/README.md). Load only the branch relevant to your task:

### 1. Master Index
- **Start here for overall orientation:** read [`.agent-resources/README.md`](./.agent-resources/README.md) when mapping how architecture docs, specs, PRDs, and commit history relate.

### 2. General Planning ([`.agent-resources/general-planning/`](./.agent-resources/general-planning/))
Consult when designing features, checking module contracts, or verifying what is in vs. out of scope:
- **Product direction & evaluation rubric:** [`episodic-grand-plan.md`](./.agent-resources/general-planning/episodic-grand-plan.md) — phases 0–5, retrieval benchmark criteria, read-only MCP boundary.
- **Initial core module map:** [`capability-map-initial-graph.md`](./.agent-resources/general-planning/capability-map-initial-graph.md) — build order and boundaries across `graph-model`, `corpus-ingestion`, and `graph-search`.
- **Module specs (read before modifying that subsystem):**
  - [`SPEC-graph-model.md`](./.agent-resources/general-planning/SPEC-graph-model.md) — hot/cold split, fingerprint layout, adjacency & merge rules (implemented).
  - [`SPEC-corpus-ingestion.md`](./.agent-resources/general-planning/SPEC-corpus-ingestion.md) — full folder ingest (`ingest-corpus`, `--code-only`, `--skip-assets`, `model-context` seam, relative provenance paths; currently only `.py`/`.md` via `folder.py` and MCP `ingest_file` are implemented).
  - [`SPEC-graph-search.md`](./.agent-resources/general-planning/SPEC-graph-search.md) — bounded BFS `walk`, case-insensitive label search, and 10k/100k/1M latency gates (next unbuilt module).
  - [`SPEC-harness-graph-creation.md`](./.agent-resources/general-planning/SPEC-harness-graph-creation.md) — one-session MCP graph-creation hardening (`on_exists`, compact summaries, typed schemas, structured outputs/errors, shared chunk pruning).
- **System architecture (`00`–`09`):** [`00-system-overview.md`](./.agent-resources/general-planning/00-system-overview.md) through [`09-hybrid-architecture.md`](./.agent-resources/general-planning/09-hybrid-architecture.md) — read [`07-feature-backlog-and-phasing.md`](./.agent-resources/general-planning/07-feature-backlog-and-phasing.md) for implementation phasing, [`02-temporal-schema-design.md`](./.agent-resources/general-planning/02-temporal-schema-design.md) / [`06-time-travel-queries.md`](./.agent-resources/general-planning/06-time-travel-queries.md) for episode deltas & `as_of`, [`03-entity-resolution.md`](./.agent-resources/general-planning/03-entity-resolution.md) for multi-tier resolution, [`04-query-routing-engine.md`](./.agent-resources/general-planning/04-query-routing-engine.md) for context packaging, [`05-storage-and-database-decision.md`](./.agent-resources/general-planning/05-storage-and-database-decision.md) for Neo4j/SQLite/Postgres choices, and [`08-graphify-integration.md`](./.agent-resources/general-planning/08-graphify-integration.md) for graphify bridge rules.

### 3. Plans & PRDs ([`.agent-resources/plans-and-prds/`](./.agent-resources/plans-and-prds/))
Consult when checking locked slice decisions or task checklists:
- **Plans (`plans/`):** [`2026-07-06-phase1-hybrid-local.md`](./.agent-resources/plans-and-prds/plans/2026-07-06-phase1-hybrid-local.md) (hybrid-local Phase 1 blueprint) and [`2026-10-27-graph-model.md`](./.agent-resources/plans-and-prds/plans/2026-10-27-graph-model.md) (hot-graph tasks 1–4).
- **PRDs (`prds/`):** [`2026-07-06-single-subgraph-save.md`](./.agent-resources/plans-and-prds/prds/2026-07-06-single-subgraph-save.md) (earlier snapshot/SQLite slice) and [`2026-10-27-graph-model.md`](./.agent-resources/plans-and-prds/prds/2026-10-27-graph-model.md) (locked hot-graph decisions).

### 4. Commit Context Archive ([`.agent-resources/commits/`](./.agent-resources/commits/README.md))
Consult when investigating why code looks the way it does or reviewing historical agent handoffs:
- **Chronological index:** [`.agent-resources/commits/README.md`](./.agent-resources/commits/README.md) links all 31 commits (`01-87b26c4-init/` through `31-08edf76-feat-mcp-add-http-transport-and-file-ingest-tools/`), each containing commit messages, changed files, and diffstats.
- **Preserved multi-agent teamwork artifacts:** [`.agent-resources/commits/31-08edf76-feat-mcp-add-http-transport-and-file-ingest-tools/teamwork/`](./.agent-resources/commits/31-08edf76-feat-mcp-add-http-transport-and-file-ingest-tools/teamwork/ORIGINAL_REQUEST.md) holds the original request, briefings, progress log, and implementer/reviewer handoffs for the MCP HTTP & locking slice.

### 5. Decisions & Task Tracking (`docs/`, `tasks/`)
- **Accepted ADR & idea note:** Read [`docs/decisions/ADR-001-stdio-mcp-context-graph.md`](./docs/decisions/ADR-001-stdio-mcp-context-graph.md) and [`docs/ideas/context-graph-from-folder.md`](./docs/ideas/context-graph-from-folder.md) before changing Python AST call-graph extraction or MCP create behavior.
- **Working task mirror:** [`tasks/todo.md`](./tasks/todo.md) and [`tasks/plan.md`](./tasks/plan.md) mirror the `graph-model` implementation checklist.

---

## Agent skills

### Issue tracker

Issues are tracked in this repository's GitHub Issues; use the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Default five-label vocabulary (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context repo; consult root `GLOSSARY.md` when present and relevant decisions in `docs/decisions/`. See `docs/agents/domain.md`.
