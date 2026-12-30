# Episodic

Episodic compiles source material into context graphs and hands a harness a bounded context package for the question it asked.

## Graphs

**Context graph**:
One named body of compiled material that can be searched and scoped.
_Avoid_: knowledge base, corpus

**Working subgraph**:
A named subset of one context graph, selected for a session by a person or a harness.
_Avoid_: saved subgraph, workspace

**Customer profile**:
A working subgraph for one customer, together with the context package a sales agent loads for that customer.
_Avoid_: persona, personality profile

## Retrieval

**Context package**:
The bounded set of real nodes, walked edges, and provenance returned for one question.
_Avoid_: search result, prompt

**Context search**:
An ordinary-language question that returns one context package.
_Avoid_: natural-language routing, query

**Ranked documents**:
Every document in the searched subtree whose hot label or locator matches the question, ordered by score, carried on the context package.
_Avoid_: search results, hit list

**System One hop choice**:
A choice among the real edges at the current node, returned as a distribution plus a stop score.
_Avoid_: Jev, type-one model

**Algorithmic walk**:
A bounded traversal of real edges from a start node, with a fixed depth, a fixed size, and an optional edge-type allow-list.
_Avoid_: BFS, logical search

**Cooperative walk**:
A bounded algorithmic walk that asks System One hop choice, within a small call budget, to pick which branches get the node budget first. It makes no model call when a node has one unvisited choice, and keeps the structural package when System One stops.
_Avoid_: hybrid search, ensemble
