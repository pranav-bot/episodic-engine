# Episodic Engine

**Episodic Engine** is a Python 3.11+ context compiler and knowledge-graph layer for AI coding harnesses (Claude Code, Cursor, OpenCode, Antigravity, etc.). It turns codebases and Markdown notes into named, mergeable graphs where **hot graph structure** stays separate from **cold file payloads**, allowing agents to traverse architecture and call flow without loading raw file bytes into every prompt.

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

Run the unit and integration test suites:

```bash
uv run --extra dev pytest -q
```

## Cross-repository graph-creation CI

The `.github/workflows/episodic-ci.yml` workflow is the sole CI pipeline for testing Episodic Engine through mcp-sonar. Its first job runs the full Episodic test suite and CLI help checks. After it passes, a second job installs both projects in separate locked environments, runs mcp-sonar's full test suite, then checks creation-profile schemas, graph creation, Markdown and file ingestion, refresh/link preservation, neighbor lookup, and expected error codes over stdio. The Sonar JSON report is uploaded as a workflow artifact, including when the integration fails.

Pushes and pull requests use mcp-sonar's `main` branch. To test a coordinated mcp-sonar branch, run this workflow with `workflow_dispatch` and set `mcp_sonar_ref` to that branch, tag, or commit. See the [mcp-sonar README](https://github.com/pranav-bot/mcp-sonar#test-episodic-engine-graph-creation) for the local suite command and target configuration.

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

The `--tool-profile creation` profile keeps the 8-tool graph-creation and discovery contract (excluding `engine_version`, `get_payload`, `merge_graphs`, `delete_graph`, `delete_node`, and `clean_graphs`). Destructive CLI commands (`delete-graph`, `delete-node`, `clean-graphs`) prompt for confirmation unless `--yes` is passed.

### Exposed MCP Tools (14)

| Tool | Read-Only / Destructive | Description |
|---|---|---|
| `create_context_graph(name, folder, on_exists="error")` | Write | Walk a folder and initialize a skeleton of `directory` and `file` inventory nodes connected by `contains` edges (no Python AST parsing, no file-byte loading into `payloads`, and no automatic Markdown chunking), save `graph.json`, and return a compact summary (`name`, `path`, `root_id`, `node_count`, `edge_count`, `top_level_nodes`). Supports `on_exists` (`error`, `refresh` to preserve enrichments and manual links, `overwrite`). |
| `list_graphs()` | Read-only | List registered graphs, paths, node counts, and timestamps |
| `create_graph(name, directory=None)` | Write | Create and register an empty graph (defaults to `~/.episodic/graphs/<name>` when `directory` is omitted) |
| `ingest_node(name, source, edge_type="contains")` | Write | Ingest or update an existing `.md` file, pruning stale heading chunks on re-ingest |
| `ingest_file(name, source, markdown, links=None)` | Write | Ingest any file using harness-authored Markdown saved under `<graph_dir>/context/<file>-<hash>.md`, linking `document --describes--> file` and requested `links`, pruning stale chunks on re-ingest |
| `list_nodes(name, node_type=None, query=None, limit=100, offset=0)` | Read-only | Page nodes (`limit` bounded to `1..2000`, `offset >= 0`) by type or case-insensitive label substring, returning `total` and `truncated` |
| `link(name, source, target, edge_type)` | Write | Add a typed edge between two existing nodes |
| `neighbors(name, node, edge_type=None, direction="out")` | Read-only | Traverse one hop without reading cold payloads |
| `engine_version()` | Read-only | Return the installed `episodic-engine` package version (`all` profile only) |
| `get_payload(name, node)` | Read-only | Return node provenance and stored cold payload (UTF-8 text, base64, or `null` if stored on disk) |
| `merge_graphs(into, source)` | Write | Merge `source` into `into`, preserving destination values on conflict and returning new `conflicts` |
| `delete_graph(name)` | Destructive | Delete and unregister a named graph |
| `delete_node(name, node, cascade=True)` | Destructive | Delete a node and its edges/payload; cascade to unreferenced child chunks and remove owned context Markdown |
| `clean_graphs(dry_run=False)` | Destructive | Prune stale registry entries and unregistered direct-child folders under the managed graph root |

### How Harness-Driven Enrichment Works

`create_context_graph` creates only the folder's structural skeleton (`directory` and `file` inventory nodes connected by `contains` edges)—it does not parse Python AST, load file bytes into cold `payloads`, or automatically chunk Markdown files. `MCPServer` sends instructions guiding the harness to enrich an initialized folder graph (or an empty graph from `create_graph`) incrementally:
1. Explore the hot inventory with `list_nodes` and `neighbors` to discover paths and existing node IDs without loading cold payloads.
2. Read the target source file directly.
3. Add semantic context using the appropriate ingestion tool:
   * **Existing Markdown files (`.md`):** Call `ingest_node(name, source, edge_type="contains")` to parse the file into a `document` node and heading `chunk` nodes, attaching it under its known parent directory (when present in the graph).
   * **Code and other artifacts (`.py`, `.ts`, `.rs`, `.pdf`, images, configs, etc.):** Author detailed, self-contained, heading-structured entrypoint Markdown covering purpose, concepts/entities/APIs, structure/relationships, constraints/decisions, edge cases/caveats, and source references (headings become chunks and can end with `{describes}`, `{references}`, `{calls}`, or `{imports}`), and call `ingest_file(name, source, markdown, links=None)` — Episodic stores the generated `.md` context file inside `<graph_dir>/context/` (keeping the source repository untouched) and links `document --describes--> file` plus any verified `links`.
4. Add or refine typed relationships (`contains`, `imports`, `calls`, `references`, `describes`) between existing nodes with `link(name, source, target, edge_type)`.

---

## Repository Layout

```text
episodic-engine/
├── AGENTS.md                        # Agent instructions, conventions, and .agent-resources pointers
├── GLOSSARY.md                      # Canonical product terms (context graph, working subgraph, context search)
├── PERF.md                          # Traversal load_graph(..., load_payloads=False) benchmark notes
├── pyproject.toml                   # Package metadata, dependencies (mcp, typer), scripts
├── src/episodic/
│   ├── graph.py                     # Registry (~/.episodic/graphs.json), path_lock, atomic writes
│   ├── mcp_server.py                # Stdio / Streamable HTTP / SSE MCP server (14 tools; 8 in creation profile)
│   ├── cli/main.py                  # Typer CLI commands
│   ├── ingest/
│   │   ├── markdown_node.py         # Single .md ingest & harness context ingest_file_context
│   │   └── folder.py                # Initialize directory/file context-graph skeletons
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

Planned modules, outcomes, and canonical terminology live in [`.agent-resources/general-planning/`](.agent-resources/general-planning/episodic-grand-plan.md) and [`GLOSSARY.md`](GLOSSARY.md):

1. **Bounded Algorithmic Walk ([`SPEC-graph-search.md`](.agent-resources/general-planning/SPEC-graph-search.md)):** Zero-model-call `walk` (`depth <= 5`, `limit <= 2000`), case-insensitive label prefix search, `episodic search` CLI commands, and 10k / 100k / 1M iteration-1 latency gates (control strategy for context search).
2. **Context Search, Working Subgraphs & Customer Profiles ([`episodic-grand-plan.md`](.agent-resources/general-planning/episodic-grand-plan.md)):** Ordinary-language context search returning a bounded context package (`p95 < 1s`, `<= 5s` failure bar across 10k+ nodes / 10k+ documents), comparing the algorithmic walk control against System One hop choice (and later embeddings), followed by named working subgraphs and customer profiles.
3. **Full Corpus Ingestion & Temporal Episodes ([`SPEC-corpus-ingestion.md`](.agent-resources/general-planning/SPEC-corpus-ingestion.md)):** `episodic ingest-corpus` CLI (`--code-only`, `--skip-assets`), pluggable `model-context` / `file-provenance` organizers for PDFs and images, relative provenance paths, and git-like delta episodes with `as_of` queries.
