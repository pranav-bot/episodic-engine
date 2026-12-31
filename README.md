# Episodic Engine

**Episodic Engine** is a Python 3.11+ context compiler and knowledge-graph layer for AI coding harnesses (Claude Code, Cursor, OpenCode, Antigravity, etc.). It turns codebases and Markdown notes into named, mergeable graphs where **hot graph structure** stays separate from **cold file payloads**, allowing agents to traverse architecture and call flow without loading raw file bytes into every prompt.

### Release 1 (this repo on `dev`)

**Release 1 is the local context graph:** hot structure, cold bodies, folder and Markdown ingest, library **context search**, eval corpus tooling, and an **MCP server** a harness uses to create and walk graphs—not a database driver, Neo4j projection, or episode replay.

| In release 1 | Later releases ([issue #145](https://github.com/pranav-bot/episodic-engine/issues/145)) |
|---|---|
| Hot graph + cold payload store, registry, merge | Neo4j or other database projection, supergraph synthesis |
| `create_context_graph`, `ingest_folder_markdown`, `ingest_node` / `ingest_file` | In-process PDF and image parsing (`ingest-corpus` organizers) |
| Library `context_search` + benchmarks + `ensure_eval_corpus` | Embeddings retrieval |
| MCP graph creation and traversal tools | Working subgraphs and customer profiles |
| | Episode replay and time-travel (`as_of`) as a product surface |

Historical architecture docs (Neo4j, episodes, hybrid-local phases) stay in [`.agent-resources/general-planning/`](.agent-resources/general-planning/) for research; see the banner on [`07-feature-backlog-and-phasing.md`](.agent-resources/general-planning/07-feature-backlog-and-phasing.md).

---

## Core Design

* **Hot Structure vs. Cold Payloads:** [`HotNode`](src/episodic/model/types.py) records hold only `id`, `type`, `label`, and `provenance_ref` (`source_path`, `locator`). Raw Markdown/file bodies live separately in `payloads` (or on disk) and are never read during neighbor traversal.
* **Deterministic Fingerprints:** [`node_id`](src/episodic/model/identity.py) and [`edge_id`](src/episodic/model/identity.py) compute SHA-256 hashes over a fixed `v1` tuple layout so re-ingesting unchanged files produces identical IDs without duplicate nodes.
* **Locked Edge Types:** Edges are strictly validated against five types: `contains`, `imports`, `calls`, `references`, and `describes`.
* **O(1) Adjacency Lookups:** [`MemoryGraph`](src/episodic/model/adjacency.py) indexes `outgoing` and `incoming` neighbors by `node_id` and `edge_type`—`neighbors()` never scans all edges.
* **Non-Destructive Graph Merging:** Merging graph `B` into graph `A` copies new nodes, edges, and missing payloads while leaving `B` unchanged. On a `label` or `type` clash for the same node ID, `A`'s value stays, `B`'s provenance is preserved in `extra_provenance`, and new `MergeConflict` entries are recorded without duplicating older clashes.
* **Atomic, Lock-Safe Persistence:** Graphs are registered in `~/.episodic/graphs.json` and written via `NamedTemporaryFile` + `os.replace` under a reentrant `threading.RLock` + `fcntl.flock` lock (`path_lock`).

---

## Installation & Verification

Requires **Python 3.11+**.

```bash
# Using uv (recommended)
uv venv .venv
uv pip install -e ".[dev]"

# Or using pip
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

Run the unit and integration test suites (370+ tests; one live-router test is deselected by default):

```bash
uv run --extra dev pytest -q
```

Context-search scale checks and profiler (offline, synthetic benchmark graph; the profiler records per-question and per-strategy p50/p95 with `driver=in-memory-adjacency`):

Default-suite benchmark and profiler tests:

```bash
uv run --extra dev pytest tests/unit/test_context_search_benchmark.py -q
```

Benchmark-marked profiler and 10k scale check (selects the benchmark marker and clears the default addopts skip):

```bash
uv run --extra dev pytest tests/unit/test_context_search_benchmark.py -q -m benchmark -o addopts=''
```

Open RAG Bench opt-in (uses a local copy of `vectara/open_ragbench`; never downloaded by the default suite; point the dir at the dataset root or its `pdf/arxiv/` directory). By default it runs every question in the local copy; set `EPISODIC_OPEN_RAG_BENCH_LIMIT` (e.g. `5`) to throttle a full run:

```bash
EPISODIC_OPEN_RAG_BENCH_DIR=/path/to/open_ragbench \
EPISODIC_OPEN_RAG_BENCH_REVISION=<revision> \
uv run --extra dev pytest tests/unit/test_open_rag_bench.py -q -m open_rag_bench -o addopts=''
# Optional: prepend EPISODIC_OPEN_RAG_BENCH_LIMIT=5 to throttle a full dataset run.
```

### Human usefulness benchmark

Fixed-task benchmark over committed legal/enterprise excerpts, comparing `context_search` with zero-cost BM25 full-text and hot-label keyword baselines. The default run is offline and includes the fixture comparison; the heavy distractor case is marked `benchmark`. Both this driver and the Open RAG Bench driver accept an optional `SystemOneAdapter` (`strategy="algorithmic_walk"` by default, `system_one_hop_choice` when supplied):

```bash
uv run --extra dev pytest tests/unit/test_human_usefulness_benchmark.py -q
uv run --extra dev pytest tests/unit/test_human_usefulness_benchmark.py -q -m benchmark -o addopts=''
```

Task set, rubric, measured results, full-slice findings, and demo ideas: [`docs/benchmarks/human-usefulness.md`](docs/benchmarks/human-usefulness.md).

## Cross-repository graph-creation CI

The `.github/workflows/episodic-ci.yml` workflow is the sole CI pipeline for testing Episodic Engine through mcp-sonar. Its first job runs the full Episodic test suite and CLI help checks. After it passes, a second job installs both projects in separate locked environments, runs mcp-sonar's full test suite, then checks creation-profile schemas, graph creation, Markdown and file ingestion, refresh/link preservation, neighbor lookup, and expected error codes over stdio. The Sonar JSON report is uploaded as a workflow artifact, including when the integration fails.

Pushes and pull requests use mcp-sonar's `main` branch. To test a coordinated mcp-sonar branch, run this workflow with `workflow_dispatch` and set `mcp_sonar_ref` to that branch, tag, or commit. See the [mcp-sonar README](https://github.com/pranav-bot/mcp-sonar#test-episodic-engine-graph-creation) for the local suite command and target configuration.

---

## Python library (context search & eval)

Beyond CLI/MCP, the package exposes library APIs for harnesses and benchmarks:

| API | Purpose |
|---|---|
| [`context_search`](src/episodic/search/context.py) | One ordinary-language question → one bounded [`ContextPackage`](src/episodic/search/context.py) (`algorithmic_walk`, `system_one_hop_choice`, or `cooperative_walk`; optional [`LayaSystemOneAdapter`](src/episodic/search/laya.py)) |
| [`ensure_benchmark_graph`](src/episodic/search/benchmark_graph.py) | Deterministic synthetic context graph versions + labeled questions for latency/search regression |
| [`run_context_search_benchmark`](src/episodic/search/benchmark.py) | Offline timing report over a benchmark graph version |
| [`profile_context_search_benchmark`](src/episodic/search/benchmark.py) | Per-question and per-strategy p50/p95 profile over the benchmark runner (`driver=in-memory-adjacency`), with adapter name and per-call trace |
| [`ensure_eval_corpus`](src/episodic/eval/corpus.py) | Procedural compile of a Markdown tree + eval manifest → versioned graph outside the user registry, with [`ingest_cost`](src/episodic/eval/corpus.py) metadata (`model_calls` must stay zero on the default path) |

Eval manifests and citation resolution live in [`episodic.eval.manifest`](src/episodic/eval/manifest.py). Markdown ingest supports optional page-span metadata and procedural token-bounded chunks for eval parity (see [`ingest/markdown_node.py`](src/episodic/ingest/markdown_node.py)). Track open eval-corpus work under GitHub issue [#118](https://github.com/pranav-bot/episodic-engine/issues/118); agent triage rules are in [`docs/agents/triage-labels.md`](docs/agents/triage-labels.md).

### Eval corpus media and domain coverage

The media/domain integration coverage in
[`tests/integration/test_eval_media_coverage.py`](tests/integration/test_eval_media_coverage.py)
drives every surface through `ensure_eval_corpus`. Focused unit tests also
exercise the lower-level helpers directly:

| Surface | Owner module | Default-suite tests |
|---|---|---|
| Markdown into documents, chunks, and cold payloads | [`ingest/markdown_node.py`](src/episodic/ingest/markdown_node.py) (`add_markdown_file`) | [`tests/integration/test_eval_corpus.py`](tests/integration/test_eval_corpus.py), [`tests/integration/test_eval_media_coverage.py`](tests/integration/test_eval_media_coverage.py) |
| Page spans from front matter, `Page N` headings, and `spans.csv` | [`eval/manifest.py`](src/episodic/eval/manifest.py) (`resolve_manifest`, `_chunks_for_pages`, `_sidecar_spans`) | [`tests/unit/test_eval_page_spans.py`](tests/unit/test_eval_page_spans.py), [`tests/integration/test_eval_media_coverage.py`](tests/integration/test_eval_media_coverage.py) |
| Token-bounded chunks (`chunking="token"`, `max_tokens`) | [`ingest/markdown_node.py`](src/episodic/ingest/markdown_node.py) (`_token_pieces`, `_add_token_chunks`) | [`tests/unit/test_eval_token_chunks.py`](tests/unit/test_eval_token_chunks.py), [`tests/integration/test_eval_media_coverage.py`](tests/integration/test_eval_media_coverage.py) |
| EntRAG row-to-manifest and domain layout | [`eval/entrag.py`](src/episodic/eval/entrag.py) (`entrag_manifest_from_records`) | [`tests/unit/test_entrag_adapter.py`](tests/unit/test_entrag_adapter.py), [`tests/integration/test_entrag_corpus.py`](tests/integration/test_entrag_corpus.py), [`tests/integration/test_eval_media_coverage.py`](tests/integration/test_eval_media_coverage.py) |
| Dynamic API registry and graph links | [`eval/registry.py`](src/episodic/eval/registry.py) (`load_dynamic_sources`, `registry_covering`) | [`tests/integration/test_eval_registry.py`](tests/integration/test_eval_registry.py), [`tests/integration/test_eval_media_coverage.py`](tests/integration/test_eval_media_coverage.py) |
| Versioned compile, load, fingerprint, and ingest cost | [`eval/corpus.py`](src/episodic/eval/corpus.py) (`ensure_eval_corpus`, `_fingerprint`) | [`tests/integration/test_eval_corpus.py`](tests/integration/test_eval_corpus.py), [`tests/integration/test_eval_media_coverage.py`](tests/integration/test_eval_media_coverage.py) |

Decision owners: chunk size comes from `max_tokens` passed to `ensure_eval_corpus`/`add_markdown_file` in [`ingest/markdown_node.py`](src/episodic/ingest/markdown_node.py). Walk limits, model-call budgets, and the 1-second/10-second latency classes live in [`search/context.py`](src/episodic/search/context.py) (`DEPTH_CAP`, `NODE_CAP`, `CALL_BUDGET`, `COOPERATIVE_CALL_BUDGET`, `_latency_class`). Eval version fingerprints live in [`eval/corpus.py`](src/episodic/eval/corpus.py) (`_fingerprint`).

Run the media/domain coverage suite (offline, no model calls):

```bash
uv run --extra dev pytest \
  tests/integration/test_eval_media_coverage.py \
  tests/unit/test_eval_page_spans.py \
  tests/unit/test_eval_token_chunks.py \
  tests/unit/test_entrag_adapter.py \
  tests/integration/test_entrag_corpus.py \
  tests/integration/test_eval_registry.py \
  tests/integration/test_eval_corpus.py -q
```

---

## CLI Usage (`episodic`)

Inspect all commands with `uv run episodic --help`.

| Command | Purpose |
|---|---|
| `episodic create-graph --name N --directory D` | Create an empty `D/graph.json` and register it under `N` |
| `episodic graphs` | List every registered graph with last-updated timestamp and node count |
| `episodic ingest-node --source F.md --name N [--type T]` | Parse a Markdown file into a `document` node + heading `chunk` nodes |
| `episodic link --name N --source A --target B --type T` | Add a typed edge (`contains`, `imports`, `calls`, `references`, `describes`) |
| `episodic neighbors --name N --node ID [--edge-type T] [--direction out\|in]` | Print one-hop neighbor IDs and labels without reading payloads |
| `episodic context-search --name N --root-id ID --question Q [--strategy S]` | Search one subtree and print ranked documents, then package counts (read-only; `algorithmic_walk` default; the CLI does not configure a System One adapter, so `system_one_hop_choice` and `cooperative_walk` return an error) |
| `episodic save-epgraph --graph G --file F.epgraph` | Save a graph path or registered graph name as one appended `.epgraph` episode |
| `episodic load-epgraph --file F.epgraph --directory D [--fingerprint H \| --at TIME]` | Load the latest, a named, or at/before UTC time episode into `D` as a normal `graph.json` + `payloads/` (`--destination` aliases `--directory`; `--time` aliases `--at`) |
| `episodic merge-graphs --into A --from B` | Merge graph `B` into `A` non-destructively and report clashes added by this merge |
| `episodic delete-node --name N --node ID [--no-cascade] [--yes]` | Confirm and delete a node, its edges/payload, and optionally unreferenced child chunks |
| `episodic clean-graphs [--dry-run] [--yes]` | Preview or confirm pruning stale registry entries and unregistered folders under `~/.episodic/graphs/` |
| `episodic delete-graph --name N [--yes]` | Confirm (or skip with `--yes`) and unregister a graph (managed folders also remove their owned `context/` directory) |

### Example CLI Workflow

```bash
# 1. Create and register a graph
uv run episodic create-graph --name "My project" --directory ./my-graph

# 2. Ingest a Markdown note (headings become chunks; {type} overrides the edge type)
cat <<'EOF' > note.md
# Authentication
Handles session verification.

## Tokens {describes}
JWT signing and rotation details.
EOF
uv run episodic ingest-node --source note.md --name "My project"

# 3. Inspect neighbors or link nodes manually
uv run episodic neighbors --name "My project" --node <document-id> --edge-type describes
uv run episodic link --name "My project" --source <id-a> --target <id-b> --type calls

# 4. List registered graphs or merge two graphs
uv run episodic graphs
uv run episodic merge-graphs --into "My project" --from "Other graph"
```

---

## MCP Server (`episodic-mcp`)

`episodic-mcp` exposes Episodic over **stdio**, **Streamable HTTP**, and **SSE** so any MCP-compatible AI harness can inspect, build, and link context graphs.

### Connecting a Harness

**Stdio (recommended for local harnesses):**

```json
{
  "mcpServers": {
    "episodic": {
      "command": "/path/to/episodic-engine/.venv/bin/episodic-mcp"
    }
  }
}
```

**HTTP (`streamable-http` or `sse`):**

```bash
# Streamable HTTP on http://127.0.0.1:8000/mcp, limited to a workspace
uv run episodic-mcp --transport streamable-http --host 127.0.0.1 --port 8000 --workspace /path/to/repo

# Remote access requires a workspace; bearer token auth is also recommended
uv run episodic-mcp --transport streamable-http --host 0.0.0.0 --port 8000 --allow-remote --workspace /path/to/repo --token "<secret>"

# Legacy SSE transport on /sse
uv run episodic-mcp --transport sse --host 127.0.0.1 --port 8000 --workspace /path/to/repo

# Restrict a harness to graph-creation and inspection tools only
uv run episodic-mcp --tool-profile creation
```

> Over HTTP transports, `create_graph` directory writes are confined to `~/.episodic/graphs/`. When `--workspace` is set, `create_context_graph`, `ingest_node`, and `ingest_file` reject paths resolving outside that directory. Loopback HTTP may omit `--workspace` unless `--allow-remote` is selected; every non-loopback bind requires it, including token-authenticated binds. Unauthenticated non-loopback binds also require `--allow-remote`.

The `--tool-profile creation` profile exposes **9** graph-creation and discovery tools (excluding `context_search`, `engine_version`, `get_payload`, `merge_graphs`, `delete_graph`, `delete_node`, and `clean_graphs`). Destructive CLI commands (`delete-graph`, `delete-node`, `clean-graphs`) prompt for confirmation unless `--yes` is passed.

### Exposed MCP Tools (16 in `all`, 9 in `creation`)

| Tool | Read-Only / Destructive | Description |
|---|---|---|
| `create_context_graph(name, folder, on_exists="error")` | Write | Walk a folder and initialize a skeleton of `directory` and `file` inventory nodes connected by `contains` edges (no Python AST parsing, no file-byte loading into `payloads`, and no automatic Markdown chunking), save `graph.json`, and return a compact summary (`name`, `path`, `root_id`, `node_count`, `edge_count`, `top_level_nodes`). Supports `on_exists` (`error`, `refresh` to preserve enrichments and manual links, `overwrite`). |
| `ingest_folder_markdown(name, folder, mode="markdown", on_exists="refresh")` | Write | Procedurally ingest every `.md` file under `folder` into the registered graph **without** sending file text in the tool call (low harness token cost). `mode` selects the folder-ingest rule set (`markdown` is the current default; unknown modes fail before parsing). Refreshes the folder skeleton when needed and returns document/chunk counts. |
| `list_graphs()` | Read-only | List registered graphs, node counts, and timestamps |
| `create_graph(name, directory=None)` | Write | Create and register an empty graph (defaults to `~/.episodic/graphs/<name>` when `directory` is omitted) |
| `ingest_node(name, source, edge_type="contains")` | Write | Ingest or update an existing `.md` file, pruning stale heading chunks on re-ingest |
| `ingest_file(name, source, markdown, links=None)` | Write | Ingest any file using harness-authored Markdown saved under `<graph_dir>/context/<file>-<hash>.md`, linking `document --describes--> file` and requested `links`, pruning stale chunks on re-ingest |
| `list_nodes(name, node_type=None, query=None, limit=100, offset=0)` | Read-only | Page nodes (`limit` bounded to `1..2000`, `offset >= 0`) by type or case-insensitive label substring, returning `total` and `truncated` |
| `link(name, source, target, edge_type)` | Write | Add a typed edge between two existing nodes |
| `neighbors(name, node, edge_type=None, direction="out")` | Read-only | Traverse one hop without reading cold payloads |
| `context_search(name, root_id, question, strategy=None)` | Read-only | Run context search on one subtree and return the hot package with ranked documents (no payload bodies; `algorithmic_walk` default) |
| `engine_version()` | Read-only | Return the installed `episodic-engine` package version (`all` profile only) |
| `get_payload(name, node)` | Read-only | Return node provenance and stored cold payload (UTF-8 text, base64, or `null` if stored on disk) |
| `merge_graphs(into, source)` | Write | Merge `source` into `into`, preserving destination values on conflict and returning new `conflicts` |
| `delete_graph(name)` | Destructive | Delete and unregister a named graph |
| `delete_node(name, node, cascade=True)` | Destructive | Delete a node and its edges/payload; cascade to unreferenced child chunks and remove owned context Markdown |
| `clean_graphs(dry_run=False)` | Destructive | Prune stale registry entries and unregistered direct-child folders under the managed graph root |

### How Harness-Driven Enrichment Works

`create_context_graph` creates only the folder's structural skeleton (`directory` and `file` inventory nodes connected by `contains` edges)—it does not parse Python AST, load file bytes into cold `payloads`, or automatically chunk Markdown files. Prefer **`ingest_folder_markdown`** when a tree of `.md` files already exists on disk (eval corpora, preprocessed RAG markdown, docs folders): one tool call, no pasted file bodies. For other enrichment, `MCPServer` instructions guide harnesses to:
1. Explore the hot inventory with `list_nodes` and `neighbors` to discover paths and existing node IDs without loading cold payloads.
2. Read the target source file directly when semantic notes are still needed.
3. Add context using the appropriate ingestion tool:
   * **Markdown on disk (folders):** `ingest_folder_markdown` or per-file `ingest_node(name, source, edge_type="contains")`.
   * **Code and other artifacts (`.py`, `.ts`, `.rs`, `.pdf`, images, configs, etc.):** Author heading-structured entrypoint Markdown (`{describes}`, `{references}`, `{calls}`, `{imports}` on headings as needed) and call `ingest_file(name, source, markdown, links=None)` — Episodic stores context under `<graph_dir>/context/` and links `document --describes--> file` plus verified `links`.
4. Add or refine typed relationships with `link(name, source, target, edge_type)`.

---

## Repository Layout

```text
episodic-engine/
├── AGENTS.md                        # Agent instructions, conventions, and .agent-resources pointers
├── GLOSSARY.md                      # Canonical product terms (context graph, working subgraph, context search)
├── PERF.md                          # Traversal load benchmarks and the eval ingest cost gate
├── pyproject.toml                   # Package metadata, dependencies (mcp, typer), scripts
├── src/episodic/
│   ├── graph.py                     # Registry (~/.episodic/graphs.json), path_lock, atomic writes
│   ├── mcp_server.py                # Stdio / Streamable HTTP / SSE MCP server (16 tools; 9 in creation profile)
│   ├── cli/main.py                  # Typer CLI commands
│   ├── search/                      # context_search, benchmark graph, offline search benchmark runner
│   ├── eval/                        # ensure_eval_corpus, manifests, ingest cost records
│   ├── ingest/
│   │   ├── markdown_node.py         # Single .md ingest, token-bounded chunks & harness context ingest_file_context
│   │   ├── folder.py                # Skeleton + folder ingest modes
│   │   └── tokens.py                # Harness-reported ingest token ledger (token counts store)
│   └── model/
│       ├── types.py                 # HotNode, Edge, Provenance, MergeConflict, locked EDGE_TYPES
│       ├── identity.py              # SHA-256 v1 node_id / edge_id fingerprints
│       ├── adjacency.py             # MemoryGraph outgoing/incoming maps
│       └── document.py              # graph.json load/save
├── tests/
│   ├── unit/                        # Hot-graph contract & adjacency tests
│   └── integration/                 # CLI, registry, Markdown/folder ingest, and MCP tests
├── docs/                            # Accepted ADRs (ADR-001, ADR-002), agent guides, and idea notes
├── tasks/                           # Task checklist mirrors (todo.md, plan.md)
└── .agent-resources/                # Organized planning, specs, PRDs, and changelog
    ├── README.md                    # Master index
    ├── CHANGELOG.md                 # Auto-updated chronological commit log (on push to master)
    ├── general-planning/            # Grand plan, architecture (00–09), capability map, module specs
    └── plans-and-prds/              # Implementation plans, PRDs, and preserved teamwork artifacts
```

---

## Roadmap & Next Steps

**Finish release 1:** expose **context search on MCP** ([#146](https://github.com/pranav-bot/episodic-engine/issues/146)) so the harness uses one server for create, walk, and search. Track performance in [`PERF.md`](PERF.md).

**Deferred past release 1** (do not implement while shipping release 1): [#145](https://github.com/pranav-bot/episodic-engine/issues/145).

Canonical terminology: [`GLOSSARY.md`](GLOSSARY.md). Agent orientation: [`AGENTS.md`](AGENTS.md).
