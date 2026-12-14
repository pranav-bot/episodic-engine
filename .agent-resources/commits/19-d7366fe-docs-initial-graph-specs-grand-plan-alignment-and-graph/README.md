# Commit 19: `d7366fe` — docs: initial graph specs, grand-plan alignment, and graph-model build plan

- **Full Hash:** `d7366fe4bcd2ba926d85a512dca50aef23eb8ff7`
- **Date:** 2026-10-27
- **Author:** Pranav Advani

## Context / Commit Message

Unify agent-resources with the north-star grand plan, add capability map and
module specs for graph-model, corpus-ingestion, and graph-search, and record
the approved graph-model PRD plus implementation tasks for the next slice.

Co-authored-by: Cursor <cursoragent@cursor.com>

## Files Changed

- `M` `.agent-resources/00-system-overview.md`
- `M` `.agent-resources/01-architecture-overview.md`
- `M` `.agent-resources/04-query-routing-engine.md`
- `M` `.agent-resources/07-feature-backlog-and-phasing.md`
- `M` `.agent-resources/08-graphify-integration.md`
- `M` `.agent-resources/README.md`
- `A` `.agent-resources/SPEC-corpus-ingestion.md`
- `A` `.agent-resources/SPEC-graph-model.md`
- `A` `.agent-resources/SPEC-graph-search.md`
- `A` `.agent-resources/capability-map-initial-graph.md`
- `M` `.agent-resources/episodic-grand-plan.md`
- `M` `.agent-resources/plans/2026-07-06-phase1-hybrid-local.md`
- `A` `.agent-resources/plans/2026-10-27-graph-model.md`
- `A` `.agent-resources/prds/2026-10-27-graph-model.md`
- `A` `tasks/plan.md`
- `A` `tasks/todo.md`

## Diffstat

```text
.agent-resources/00-system-overview.md             |  28 ++-
 .agent-resources/01-architecture-overview.md       |   2 +
 .agent-resources/04-query-routing-engine.md        |  15 +-
 .agent-resources/07-feature-backlog-and-phasing.md | 104 ++++++++---
 .agent-resources/08-graphify-integration.md        |   2 +
 .agent-resources/README.md                         |  54 ++++--
 .agent-resources/SPEC-corpus-ingestion.md          | 151 ++++++++++++++++
 .agent-resources/SPEC-graph-model.md               | 172 +++++++++++++++++++
 .agent-resources/SPEC-graph-search.md              | 160 +++++++++++++++++
 .agent-resources/capability-map-initial-graph.md   |  38 +++++
 .agent-resources/episodic-grand-plan.md            |  24 ++-
 .../plans/2026-07-06-phase1-hybrid-local.md        |   2 +-
 .agent-resources/plans/2026-10-27-graph-model.md   | 190 +++++++++++++++++++++
 .agent-resources/prds/2026-10-27-graph-model.md    |  69 ++++++++
 tasks/plan.md                                      |  52 ++++++
 tasks/todo.md                                      | 127 ++++++++++++++
 16 files changed, 1148 insertions(+), 42 deletions(-)
```
