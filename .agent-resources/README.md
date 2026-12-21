# Episodic Engine — Agent Resources

Planning, design, specifications, PRDs, and changelog history for **Episodic**: a **context compiler and retrieval engine** for agent harnesses. It sits on [graphify](https://github.com/safishamsi/graphify), turns static `graph.json` outputs into **versioned, mergeable memory**, and compiles bounded, evidence-first context for MCP tool loops.

---

## Directory Layout

| Folder | Contents | Entry Point |
|--------|----------|-------------|
| [`general-planning/`](./general-planning/) | North-star grand plan, system architecture (`00`–`09`), capability map, and module specs (`SPEC-*`) | [episodic-grand-plan.md](./general-planning/episodic-grand-plan.md) |
| [`plans-and-prds/`](./plans-and-prds/) | Implementation [`plans/`](./plans-and-prds/plans/), thin-slice [`prds/`](./plans-and-prds/prds/), and preserved [`teamwork/`](./plans-and-prds/teamwork/ORIGINAL_REQUEST.md) artifacts | [2026-10-27-graph-model.md](./plans-and-prds/plans/2026-10-27-graph-model.md) |
| [`CHANGELOG.md`](./CHANGELOG.md) | Auto-updated chronological commit log (updated on push to `master`) | [CHANGELOG.md](./CHANGELOG.md) |

---

## How the Docs Fit Together

| Layer | What it answers | Start here |
|-------|-----------------|------------|
| **Grand Plan** | Why, product outcomes, phases 0–5, MVP vertical slice, benchmarks | [episodic-grand-plan.md](./general-planning/episodic-grand-plan.md) |
| **Glossary** | Product terms: context graph, working subgraph, context search, context package | [GLOSSARY.md](../GLOSSARY.md) |
| **Architecture (00–09)** | How — supergraph, episodes, resolution, routing, storage, graphify bridge | [00](./general-planning/00-system-overview.md) → [09](./general-planning/09-hybrid-architecture.md) |
| **Implementation track** | What to build in order — hybrid-local Phase 1–3, feature backlog | [07](./general-planning/07-feature-backlog-and-phasing.md), [phase1 plan](./plans-and-prds/plans/2026-07-06-phase1-hybrid-local.md) |
| **Initial graph specs** | Graph contract, corpus ingest, bounded search | [capability map](./general-planning/capability-map-initial-graph.md) |
| **Plans & PRDs** | Thin slices and implementation plans | [graph model PRD](./plans-and-prds/prds/2026-10-27-graph-model.md), [single subgraph save PRD](./plans-and-prds/prds/2026-07-06-single-subgraph-save.md) |
| **Changelog** | Chronological commit history (auto-updated on push) | [CHANGELOG.md](./CHANGELOG.md) |

The **Grand Plan** and the **July 2026 architecture set** describe the same system at different altitudes. The grand plan emphasizes experiment-driven retrieval, harness MCP, and token budgets; docs 00–09 specify supergraph synthesis, temporal episodes, and hybrid storage. Neither replaces the other — [07](./general-planning/07-feature-backlog-and-phasing.md) maps grand-plan phases onto concrete features and build order.

---

## Document Index

### General Planning ([`general-planning/`](./general-planning/))

| # | Document | Purpose |
|---|----------|---------|
| — | **[Grand Plan](./general-planning/episodic-grand-plan.md)** | **North star** (revised 2026-12-21) — outcomes (context search, working subgraphs, customer profiles), latency bar, retrieval comparison |
| 00 | [System Overview](./general-planning/00-system-overview.md) | Executive summary, glossary, design principles |
| 01 | [Architecture Overview](./general-planning/01-architecture-overview.md) | Components, data flow, graphify bridge |
| 02 | [Temporal Schema Design](./general-planning/02-temporal-schema-design.md) | Episodic versioning without graph bloat |
| 03 | [Entity Resolution](./general-planning/03-entity-resolution.md) | Cross-subgraph deduplication and merge logic |
| 04 | [Query Routing Engine](./general-planning/04-query-routing-engine.md) | NL query → scope; evolves into unified retrieval core |
| 05 | [Storage & Database Decision](./general-planning/05-storage-and-database-decision.md) | Neo4j vs alternatives, recommended stack |
| 06 | [Time-Travel Queries](./general-planning/06-time-travel-queries.md) | Point-in-time graph retrieval examples |
| 07 | [Feature Backlog & Phasing](./general-planning/07-feature-backlog-and-phasing.md) | **Implementation track** mapped to Grand Plan phases |
| 08 | [Graphify Integration](./general-planning/08-graphify-integration.md) | Leveraging existing graphify capabilities |
| 09 | [Hybrid Architecture](./general-planning/09-hybrid-architecture.md) | **Approved profile** — hot/warm/cold tiers, pluggable backends |
| — | [Initial graph capability map](./general-planning/capability-map-initial-graph.md) | Draft modules: `graph-model`, `corpus-ingestion`, `graph-search` |
| — | [SPEC-graph-model](./general-planning/SPEC-graph-model.md) | Traversal-oriented node and edge contract |
| — | [SPEC-corpus-ingestion](./general-planning/SPEC-corpus-ingestion.md) | Folder → graph; coding repo benchmark |
| — | [SPEC-graph-search](./general-planning/SPEC-graph-search.md) | Algorithmic walk with 10k / 100k / 1M milestones (control for context search) |
| — | [SPEC-context-search](./general-planning/SPEC-context-search.md) | Context search method: subtree root, algorithmic walk, System One hop choice |
| — | [SPEC-harness-graph-creation](./general-planning/SPEC-harness-graph-creation.md) | **Implemented** (auto-parsing superseded by `ADR-002`) — hardened MCP graph-creation schemas, refresh idempotency, and compact summaries |
| — | [mcp-sonar Integration Pipeline](./general-planning/mcp-sonar-integration-pipeline.md) | Cross-repo stdio contract CI pipeline (`.github/workflows/episodic-ci.yml`) |

### Plans & PRDs ([`plans-and-prds/`](./plans-and-prds/))

| Type | Document | Purpose |
|------|----------|---------|
| Plan | [Phase 1 — Hybrid Local](./plans-and-prds/plans/2026-07-06-phase1-hybrid-local.md) | Hybrid-local core loop implementation plan |
| Plan | [Graph Model](./plans-and-prds/plans/2026-10-27-graph-model.md) | Tasks 1–4 for `SPEC-graph-model` |
| PRD | [Single Subgraph Save](./plans-and-prds/prds/2026-07-06-single-subgraph-save.md) | Earlier slice — init + save, cold+warm only |
| PRD | [Graph Model](./plans-and-prds/prds/2026-10-27-graph-model.md) | Hot graph contract only |

### Decisions, Teamwork & Changelog

| Document | Purpose |
|----------|---------|
| [ADR-001](../docs/decisions/ADR-001-stdio-mcp-context-graph.md) | **Accepted** — stdio MCP creates a Python + Markdown context graph (auto-extraction superseded by `ADR-002`) |
| [ADR-002](../docs/decisions/ADR-002-initialize-only-context-graph.md) | **Accepted** — initialize folder graphs as skeletons without parsing contents |
| [GLOSSARY.md](../GLOSSARY.md) | Canonical product terminology (`context graph`, `working subgraph`, `context search`, `context package`) |
| [PERF.md](../PERF.md) | `load_graph(..., load_payloads=False)` microbenchmark notes |
| [Context graph idea](../docs/ideas/context-graph-from-folder.md) | One-pager for that first harness slice |
| [Preserved Teamwork](./plans-and-prds/teamwork/ORIGINAL_REQUEST.md) | Original request, briefings, progress log, and handoffs for the MCP HTTP & locking slice |
| [Changelog](./CHANGELOG.md) | Chronological commit log, auto-updated on pushes to `master` |

---

## Recommended Reading Order

1. **[Grand Plan](./general-planning/episodic-grand-plan.md)** + **[GLOSSARY.md](../GLOSSARY.md)** + **00** — product outcomes, canonical terms, and supergraph mental model
2. **09** + **01** + **05** — approved hybrid deployment and storage
3. **02** + **03** — versioning and merging (Grand Plan Phase 3 foundations)
4. **04** + **06** — query scope, time-travel, context packaging (Grand Plan Phase 2)
5. **07** + **08** + **phase1 plan** — what to build next and what graphify already provides
