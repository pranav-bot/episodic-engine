# Spec: context search method

**Module id:** `context-search`  
**Status:** Draft for review (2026-12-22)  
**Tracker:** [Spec: context search method](https://github.com/pranav-bot/episodic-engine/issues/69)  
**Depends on:** the hot graph contract and the algorithmic-walk caps already drafted for structural search  
**Blocks:** the traversal-structure spec, then the harness-seam spec  
**Plan:** [2026-12-22-context-search.md](../plans-and-prds/plans/2026-12-22-context-search.md)  
**Terms:** [GLOSSARY.md](../../GLOSSARY.md)

## Objective

A caller asks a question about one subtree of a context graph and receives one context package. The walk starts at the subtree root. It stays inside the subtree. The question is the goal.

**User:** the context-search operation. A harness calls it later, through the harness seam. This spec does not add that seam.

**Why:** a harness needs a bounded package of real nodes and edges. The caller chooses the focus by passing the subtree root. The search does not choose a different start.

## Operation

Context search takes:

- a context graph
- a subtree root id
- a question
- an optional strategy

It returns one context package, or it fails with no package.

Callers and tests use this operation only. The algorithmic walk and System One hop choice sit behind it.

The subtree is the root plus every node reached by following `contains` downward. A named working subgraph is a later name for this same root. This spec does not create or store that name.

## Strategies

One call runs one strategy.

| Caller input | What runs |
|---|---|
| Strategy omitted, no model configured | Algorithmic walk |
| Strategy omitted, a model configured | System One hop choice |
| Strategy named `algorithmic_walk` | Algorithmic walk |
| Strategy named `system_one_hop_choice`, model configured | System One hop choice |

A model is configured when a System One adapter is supplied to the operation. Tests supply a fake adapter. A live model service is not required.

System One hop choice stays the model-on default only while a recorded experiment keeps a p95 under 1 second and beats the algorithmic walk on reviewer-scored relevance and irrelevant context. That comparison is outside a single call. One call does not run both strategies and does not change the default.

The experiment that spends one System One call to pick a start label inside the subtree is off this path.

## Walk rules

Both strategies start at the subtree root and step only to nodes inside the subtree.

A boundary edge is recorded only when it is incident to a visited node. The package names it, and the walk does not follow it:

- `contains` from a visited node up to its parent, when that parent is outside the subtree
- `calls`, `imports`, `references`, or `describes` whose other end is outside the subtree

An edge whose other end is inside the subtree may be followed. A `contains` edge downward stays inside by definition.

### Algorithmic walk

- Zero model calls.
- The question is stored on the package as the goal. It does not choose nodes.
- Internal caps: depth 5, and 2,000 nodes in the package. The caller does not pass depth or size.
- The walk stops at a cap or at the subtree boundary, whichever comes first.
- Node order in the package is `(depth, node_id)`.
- Interior edges are ordered by destination depth, then source id, then edge type, then destination id.
- The same context graph version and the same root return the same package.

### System One hop choice

- Starts at the same root. The question is the goal text for the stop score.
- At each node the choices are the real incident edges. An edge that stays inside continues the branch. A boundary edge ends that branch and is recorded.
- Each hop is one non-generative call. It returns a distribution over those edges plus a stop score.
- Internal caps: beam width 3, depth 5, call budget 8.
- The walk does not ask a model to write a path, a query, or prose.
- Nodes in the package are unique. Depth is the hop count from the root. Order is `(depth, node_id)`.
- Boundary edges are ordered by inside node id, then edge type, then outside node id.

## Context package

The package contains:

- the hot nodes that were visited: id, type, label, and provenance
- the edges walked inside the subtree
- the boundary edges, each with its type, the inside node id, and the outside node id
- the question
- the strategy that ran
- the model-call count
- the latency class: `on_target` under 1 second, or `missed_target` from 1 second onward

File bodies stay off the package. Both strategies use this shape.

## Latency

A search always returns its package. From 1 second onward the latency class is `missed_target`. Over 10 seconds the search warns and still returns the package. The p95-under-1-second bar is the experiment gate for the model-on default. The first checkpoint is 10,000 nodes. The promise is kept only after a corpus of at least 10,000 documents is measured. Those runs are recorded experiments. They are not part of the ordinary test run.

## Errors

Context search fails before any walk, and returns no package, when:

- the context graph is missing
- the subtree root is unknown
- the question is empty
- the strategy name is unknown
- the caller names `system_one_hop_choice` and no model is configured
- `contains` edges reachable from the root revisit a node

A model call that fails ends that search with no package. The same call does not run the algorithmic walk instead.

A root with no children is a successful one-node subtree.

## Testing

Tests call context search only. A good test uses a tiny context graph: one root, one `contains` child, and one `calls` edge that leaves the subtree.

Assert:

- the package contains the root and the child, names the leaving edge, and has no file body
- the same root and graph version return nodes in the same order
- an unknown root, an empty question, a missing graph, an unknown strategy, and a `contains` cycle each fail with no package
- with no model, the model-call count is 0
- with a model, the fake adapter is handed only the real incident edges and returns a distribution plus a stop score
- a fake adapter that fails ends the search with no package
- a test that forces the clock past 10 seconds gets a warning and still gets the package

Prior art is the existing neighbor-lookup tests for hot-only, bounded results, and the drafted acceptance stories for the algorithmic walk.

## Out of scope

- Implementing context search
- Building or naming a working subgraph
- The label-picking start experiment
- Embeddings and customer profiles
- The harness operation
- Changing which hot fields a hop may read, beyond the package shape above
- Generative models, time-travel, merge, and a supergraph
- New edge types

## Success criteria

- [ ] The operation, the subtree rule, both strategies, the package, the errors, and the latency classes are specified as written above
- [ ] A reviewer can trace one no-model call and one model-on call without a second result shape
- [ ] The structure spec and the harness spec can cite this document without inventing a start rule
