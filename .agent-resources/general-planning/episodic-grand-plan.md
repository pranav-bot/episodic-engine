# Episodic Context Engine Grand Plan

**Status:** North-star product direction (revised 2026-12-21)  
**Terms:** [GLOSSARY.md](../../GLOSSARY.md)  
**Implementation detail:** [00](./00-system-overview.md)–[09](./09-hybrid-architecture.md)  
**Build order & feature list:** [07-feature-backlog-and-phasing.md](./07-feature-backlog-and-phasing.md)  
**In repo today:** [Single Subgraph Save PRD](../plans-and-prds/prds/2026-07-06-single-subgraph-save.md)

This plan subsumes the earlier standalone notes on the context compiler and scoped-graph MCP (merged here). The July 2026 architecture set remains the engineering specification for supergraph synthesis, hybrid storage, and graphify integration.

---

## Problem Statement

How might we evolve Episodic beyond context version control into an
experiment-driven context engine that ingests unstructured data, builds and
merges large graphs, selects bounded subgraphs, searches them quickly, and
delivers evidence-grounded context to agent harnesses with fewer irrelevant
tokens?

## Product Thesis

Episodic is a **context compiler and retrieval engine**. It transforms
unstructured organizational data into a versioned, provenance-preserving,
multi-resolution graph. It then compiles user queries into a bounded context
package containing the smallest useful set of nodes, relationships, summaries,
and source evidence.

Agent harnesses consume that retrieval layer through a read-only MCP server.
A context graph or working subgraph is an enforced context boundary, not a prompt
instruction. The harness can search and traverse only within the scope it was
given.

The project is research-led: representation, ingestion, merging, working-subgraph
selection, and retrieval strategies must be compared on the same corpus,
queries, scope, output contract, and context budget.

## Outcomes

Priority order. All three stay in the product. Context search is specified first.
Working subgraphs and customer profiles are specified after that route is decided.

1. **Context search.** An ordinary-language question over a corpus of at least
   10,000 documents returns a context package. The target is a p95 under 1
   second. A result from 1 second onward missed the target and still finished.
   Over 10 seconds the search warns and still returns the package. The first checkpoint is
   10,000 nodes, because one document becomes many nodes. The promise is kept
   only after a 10,000-document corpus has been measured. Interpreting the
   question may cost at most one non-generative call. The walk makes no
   generative call.
2. **Working subgraphs.** A person or a harness selects a named subset of one
   context graph for a session, so the harness receives only that scope.
3. **Customer profiles.** A working subgraph for one customer, plus the
   context package a sales agent loads for that customer. Formal and informal
   material both live there.

The algorithmic walk is always available, spends zero model calls, and is the
control. System One hop choice is the starting default when a model is switched
on. It keeps that default only when the run stays inside the latency bar and
beats the algorithmic walk on relevance and irrelevant context. Embeddings
join the same context package and the same latency bar after that comparison
exists. They are not part of working subgraphs or customer profiles.

Free-text generation of paths, queries, or prose is outside context search.
The search method is specified in [SPEC-context-search.md](./SPEC-context-search.md).
The structure spec and the harness seam come after it.

Older notes say “named graph” and “saved subgraph.” Those mean context graph
and working subgraph.

## Recommended Direction

Build one end-to-end vertical slice before building independent subsystems:

1. Ingest a small unstructured corpus.
2. Compile it into a multi-resolution context graph with provenance.
3. Search that graph through one context-search contract.
4. Expose that contract through MCP to an agent harness.
5. Compare the algorithmic walk and System One hop choice on fixed tasks.

The algorithmic walk is the control. Every strategy returns the same context
package from the same compiled representation.

The latency bar is a p95 under 1 second. Over 10 seconds the search warns and still returns the package. The
first scale checkpoint is 10,000 nodes, then a corpus of at least 10,000
documents. Larger milestones follow only after the previous one is measured,
using graph growth, edge density, ingestion time, storage size, and query
distribution. “Exponential-scale graphs” is a research ambition, not a useful
benchmark until these distributions are explicit.

## Grand Plan

Phases 0–5 are **product/research phases**. The **implementation track** (Slice 0, Impl Phases 1–3) is mapped in [07](./07-feature-backlog-and-phasing.md).

### Phase 0 — Measurement Contract

Define before optimizing:

- Fixed representative organizational tasks and queries.
- Human usefulness rubric: relevance, completeness, evidence quality,
  answerability, and unnecessary context.
- Retrieval metrics: p50/p95 latency, token count, irrelevant-result count,
  source coverage, and failure rate.
- Ingestion metrics: throughput, extraction quality, graph growth, storage
  size, and provenance coverage.
- Scope and budget rules for context graphs and working subgraphs.
- A common result schema for all retrieval strategies and MCP tools.

### Phase 1 — Representation and Ingestion

**Architecture:** [08-graphify-integration.md](./08-graphify-integration.md) (today’s compiler), [02-temporal-schema-design.md](./02-temporal-schema-design.md) (episodes), [01-architecture-overview.md](./01-architecture-overview.md) (snapshots → supergraph). **Current code:** graphify run → blob + SQLite via `episodic save`.

Compile unstructured sources into linked layers:

- source files and source spans
- documents and chunks
- entities
- claims and facts
- relationships and events
- summaries at multiple resolutions
- provenance and version references

Run representation experiments using the same source corpus. Compare flat
chunks, typed graphs, claim graphs, hierarchical summaries, and hybrid
representations. Preserve enough source evidence to audit every returned
claim.

### Phase 2 — Unified Retrieval Core

**Architecture:** [04-query-routing-engine.md](./04-query-routing-engine.md) (scope, packaging), [06-time-travel-queries.md](./06-time-travel-queries.md) (`as_of`). Question interpretation costs at most one non-generative call. The walk makes no generative call.

Create one retrieval interface with pluggable strategies:

- **Algorithmic walk:** the zero-call control. A bounded traversal from a
  start node with a fixed depth, a fixed size, and an optional edge-type
  allow-list. The structural slice is [SPEC-graph-search.md](./SPEC-graph-search.md).
- **System One hop choice:** a distribution over the real edges at the current
  node, plus a stop score. Starting default when a model is on. It keeps that
  default only inside the latency bar, and only when it beats the algorithmic
  walk on relevance and irrelevant context.
- **Embeddings:** the same context package and latency bar, after the
  comparison above exists.

All strategies must support:

- context graph or working subgraph scope
- bounded traversal
- result and token budgets
- evidence-first output
- relationship paths
- source references
- reproducible experiment records

### Phase 3 — Graph and Subgraph Management

**Architecture:** [03-entity-resolution.md](./03-entity-resolution.md) (merge without silent overwrite), subgraph registry in [01](./01-architecture-overview.md), hybrid tiers in [09](./09-hybrid-architecture.md).

Add graph operations in this order:

1. Context graph identity and registry.
2. Working subgraph selection from node IDs, queries, types, or relationships.
   A customer profile is one working subgraph for one customer, specified
   after context search and after working subgraphs.
3. Immutable subgraph snapshots for reproducible harness runs.
4. Partial graph export and import.
5. Graph merging with source lineage, conflict representation, and freshness.

Merging must never silently overwrite conflicting claims. Every merged result
needs provenance showing which source graphs contributed it.

### Phase 4 — Harness Integration

**Architecture:** Extend graphify MCP ([08](./08-graphify-integration.md)); context pack shape in [04](./04-query-routing-engine.md). Implementation target: Impl Phase 2 in [07](./07-feature-backlog-and-phasing.md).

Expose the retrieval core through a read-only MCP-style server:

- `search_context`
- `get_node`
- `get_neighbors`

The server resolves a context graph or working subgraph, enforces that scope for
every operation, applies the context budget, and returns:

- matching nodes
- relevant content
- provenance
- relationship paths
- scope identity
- budget usage
- retrieval strategy and experiment metadata

MCP is the shared adapter boundary for Claude Code, Copilot, OpenCode,
Antigravity, and other compatible harnesses. Avoid separate harness-specific
retrieval implementations.

### Phase 5 — Scale and Search Research

**Architecture:** [05-storage-and-database-decision.md](./05-storage-and-database-decision.md), team mode in [09](./09-hybrid-architecture.md), Impl Phase 3 in [07](./07-feature-backlog-and-phasing.md).

Scale the same benchmark across controlled graph sizes and densities:

- 10,000 nodes (first checkpoint)
- a corpus of at least 10,000 documents (the promise)
- 100,000 nodes
- 1,000,000 nodes
- larger sizes only when the previous milestone is understood

Experiment with:

- indexing strategies
- graph partitioning
- multi-resolution routing
- approximate nearest-neighbor search
- embedding models, after the algorithmic walk and System One hop choice have a comparison
- traversal policies
- System One hop choice
- caching and precomputed summaries
- query-specific context budgets

Report quality and cost together. A faster search that returns worse context
or consumes more tokens is not an improvement.

## Key Assumptions to Validate

- [ ] Multi-resolution representations improve usefulness over flat chunks or
      a single-resolution graph.
- [ ] Unstructured ingestion can produce useful entities, claims, and
      relationships without unacceptable provenance loss.
- [ ] The same compiled representation can support the algorithmic walk,
      System One hop choice, and later embedding retrieval fairly.
- [ ] Bounded graph and subgraph scopes reduce irrelevant context without
      causing unacceptable missing context.
- [ ] Evidence-first results improve answer quality and auditability.
- [ ] A context budget reduces tokens without materially harming usefulness.
- [ ] Graph merging can preserve conflicting claims, lineage, and freshness.
- [ ] MCP configuration is reliable across target harnesses.
- [ ] Context search can meet a p95 under 1 second at 10,000 nodes, and again
      on a corpus of at least 10,000 documents. Over 10 seconds the search warns and still returns the package.
- [ ] Human reviewers can consistently score fixed retrieval tasks.

## MVP Scope

The first delivery is one vertical slice (decomposed on the implementation track in [07](./07-feature-backlog-and-phasing.md)):


- Ingest a bounded set of unstructured documents.
- Compile a provenance-preserving context graph.
- Run context search behind one interface: the algorithmic walk as the
  control, System One hop choice when a model is on.
- Return one context package to a harness.
- Expose that search through the read-only MCP seam.
- Benchmark fixed tasks with human usefulness scores, irrelevant-result
  counts, and p95 latency.
- Meet a p95 under 1 second at 10,000 nodes. Over 10 seconds the search warns and still returns the package.
- Repeat that measurement on a corpus of at least 10,000 documents.

Working subgraphs, then customer profiles, follow that slice. Embeddings
follow the algorithmic-walk comparison.

## Not Doing Yet

- **Context version control as the product endpoint** — versioning is
  infrastructure for reproducibility, not the primary user value.
- **Unrestricted graph walks** — they undermine latency and context budgets.
- **Silent graph merge conflicts** — correctness and provenance come first.
- **MCP mutations** — keep the harness interface read-only initially.
- **Dynamic scope expansion** — validate bounded scopes before allowing agents
  to request more context.
- **Harness-specific search implementations** — use the shared MCP contract.
- **Autonomous agent loops** — Episodic supplies context; the harness reasons.
- **Optimizing only for latency** — relevance and irrelevant context decide
  whether System One hop choice keeps the default.
- **Embeddings before the comparison** — they wait until the algorithmic walk
  and System One hop choice have a recorded result.
- **Production-scale infrastructure before benchmarks** — prove the
  representation and retrieval behavior first.

## Risks and Guardrails

| Risk | Guardrail |
|---|---|
| System One hop choice hides weak representation quality | Keep the algorithmic walk as the control and compare identical inputs |
| Scope is too narrow and causes missing context | Measure recall and source coverage, not only noise |
| Scope is too broad and recreates token waste | Enforce budgets and report irrelevant-result counts |
| Merging destroys trust | Preserve source lineage and represent conflicts explicitly |
| MCP becomes a thin wrapper around poor search | Benchmark retrieval independently before harness evaluation |
| “Exponential graph” remains vague | Use explicit node, edge, density, and query-distribution milestones |
| Ingestion quality is anecdotal | Maintain fixed source corpora and human-reviewed extraction samples |

## Open Questions

- Which resolution levels produce the best quality-to-cost tradeoff?
- What should be a node, edge, claim, event, or first-class evidence object?
- How should stale, duplicated, and contradictory information be represented?
- How are working subgraphs named, versioned, invalidated, and shared?
- Should subgraphs be immutable during a harness run?
- How should token budgets be estimated across model families?
- After the algorithmic walk and System One hop choice have a comparison,
  which embedding setup meets the same latency bar?
- What query distribution represents real organizational context use?
- What is the acceptable ingestion cost for each graph-scale milestone?

## Success Definition

The project is succeeding when, on fixed organizational tasks, Episodic can:

1. ingest and compile unstructured data with auditable provenance;
2. answer a context search with a p95 under 1 second, and never over 5
   seconds;
3. return context that human reviewers judge useful and close to the query;
4. reduce irrelevant context and model tokens against a flat or unrestricted
   baseline; and
5. deliver the same controlled retrieval capability to agent harnesses through
   MCP.
