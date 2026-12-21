# Context Search Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship one context-search operation that walks a `contains` subtree and returns one context package.

**Architecture:** `context_search` in `src/episodic/search/context.py` takes a `MemoryGraph`, a subtree root id, a question, and an optional strategy. The algorithmic walk and System One hop choice are private. Callers and tests import `context_search` only. A named working subgraph is not built here.

**Tech Stack:** Python 3.11+, the existing `MemoryGraph` and hot records, pytest. No new dependency.

**Spec:** [SPEC-context-search.md](../../general-planning/SPEC-context-search.md)

**Tasks:** GitHub issues, in order. `tasks/plan.md` and `tasks/todo.md` are an older graph-model checklist and are not this plan.

1. [Context search rejects a bad call and returns a one-node package](https://github.com/pranav-bot/episodic-engine/issues/80)
2. [Context search walks a contains subtree and names boundary edges](https://github.com/pranav-bot/episodic-engine/issues/81) — blocked by 80
3. [Context search keeps the algorithmic walk bounded and repeatable](https://github.com/pranav-bot/episodic-engine/issues/82) — blocked by 81
4. [Context search rejects a contains cycle](https://github.com/pranav-bot/episodic-engine/issues/83) — blocked by 82
5. [Context search runs System One hop choice behind the same package](https://github.com/pranav-bot/episodic-engine/issues/84) — blocked by 83
6. [Context search classifies latency and fails after 5 seconds](https://github.com/pranav-bot/episodic-engine/issues/85) — blocked by 84

## Global Constraints

- One operation returns one context package, or fails with no package.
- The subtree is the root plus every node reached by `contains` downward.
- Both strategies start at that root and step only to nodes inside the subtree.
- A boundary edge is recorded only from a visited node, then not followed: `contains` up to a parent outside the subtree, or `calls`, `imports`, `references`, or `describes` whose other end is outside.
- The algorithmic walk makes zero model calls. The question is stored and does not choose nodes.
- Internal caps for the algorithmic walk: depth 5, 2,000 nodes. The caller does not pass them.
- Node order is `(depth, node_id)`. Interior edges are ordered by destination depth, then source id, then edge type, then destination id. Boundary edges are ordered by inside node id, then edge type, then outside node id.
- System One hop choice caps: beam width 3, depth 5, call budget 8. Each hop is one non-generative call returning a distribution plus a stop score.
- An inside edge is taken only when its probability is greater than the stop score. Ties break by edge id. At most 3 branches stay live.
- A failed model call does not run the algorithmic walk in that same call.
- Latency class `on_target` is under 1 second. `missed_target` is from 1 second through 5 seconds. Over 5 seconds raises and returns no package.
- File bodies stay off the package.
- Tests call `context_search` only.
- Work lands on `dev`.

---

### Task 1: Reject a bad call and return a one-node package

**Files:**
- Create: `src/episodic/search/__init__.py`
- Create: `src/episodic/search/context.py`
- Test: `tests/unit/test_context_search.py`

**Interfaces:**
- Consumes: `MemoryGraph`, `HotNode`, `Provenance`, `node_id` from `episodic.model`
- Produces: `context_search(graph, root_id, question, *, strategy=None, adapter=None, clock=None) -> ContextPackage`, `ContextSearchError`, `ContextPackage`

**Acceptance:**
- [ ] A missing graph, unknown root, empty question, or unknown strategy raises `ContextSearchError` and the graph is unchanged
- [ ] A root with no children returns that one hot node, the question, strategy `algorithmic_walk`, model-call count 0, and no file body

- [ ] **Step 1: Write the failing test**

```python
import pytest

from episodic.model import HotNode, MemoryGraph, Provenance, node_id
from episodic.search.context import ContextSearchError, context_search


def node(name: str) -> HotNode:
    return HotNode(node_id("symbol", "src/app.py", name), "symbol", name, Provenance("src/app.py", name))


def test_bad_calls_fail_before_a_walk():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    graph.put_payload(root.id, b"secret")

    with pytest.raises(ContextSearchError):
        context_search(None, root.id, "goal")
    with pytest.raises(ContextSearchError):
        context_search(graph, "missing", "goal")
    with pytest.raises(ContextSearchError):
        context_search(graph, root.id, "  ")
    with pytest.raises(ContextSearchError):
        context_search(graph, root.id, "goal", strategy="page_rank")
    assert graph.get_payload(root.id) == b"secret"


def test_one_node_subtree_returns_the_root():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))

    package = context_search(graph, root.id, "where is the root")

    assert [item.id for item in package.nodes] == [root.id]
    assert package.interior_edges == ()
    assert package.boundary_edges == ()
    assert package.question == "where is the root"
    assert package.strategy == "algorithmic_walk"
    assert package.model_call_count == 0
    assert package.latency_class == "on_target"
    assert not hasattr(package, "body")
```

- [ ] **Step 2: Run the test and confirm it fails**

Run: `uv run --extra dev pytest tests/unit/test_context_search.py -q`

Expected: FAIL because `episodic.search.context` does not exist.

- [ ] **Step 3: Write the minimal implementation**

`src/episodic/search/__init__.py`

```python
"""Context search."""

from episodic.search.context import ContextPackage, ContextSearchError, context_search

__all__ = ["ContextPackage", "ContextSearchError", "context_search"]
```

`src/episodic/search/context.py`

```python
"""Context search over one contains subtree."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from episodic.model.adjacency import MemoryGraph
from episodic.model.types import HotNode

ALGORITHMIC_WALK = "algorithmic_walk"
SYSTEM_ONE_HOP_CHOICE = "system_one_hop_choice"


class ContextSearchError(ValueError):
    """The search failed and produced no package."""


@dataclass(frozen=True)
class BoundaryEdge:
    type: str
    inside_id: str
    outside_id: str


@dataclass(frozen=True)
class InteriorEdge:
    type: str
    source_id: str
    target_id: str
    destination_depth: int


@dataclass(frozen=True)
class ContextPackage:
    nodes: tuple[HotNode, ...]
    interior_edges: tuple[InteriorEdge, ...]
    boundary_edges: tuple[BoundaryEdge, ...]
    question: str
    strategy: str
    model_call_count: int
    latency_class: str


def context_search(
    graph: MemoryGraph | None,
    root_id: str,
    question: str,
    *,
    strategy: str | None = None,
    adapter: object | None = None,
    clock: Callable[[], float] | None = None,
) -> ContextPackage:
    if graph is None:
        raise ContextSearchError("context graph is missing")
    if root_id not in graph.nodes:
        raise ContextSearchError("subtree root is unknown")
    if question.strip() == "":
        raise ContextSearchError("question is empty")
    if strategy not in (None, ALGORITHMIC_WALK, SYSTEM_ONE_HOP_CHOICE):
        raise ContextSearchError("strategy is unknown")
    started = (clock or time.perf_counter)()
    package = ContextPackage(
        nodes=(graph.nodes[root_id],),
        interior_edges=(),
        boundary_edges=(),
        question=question,
        strategy=ALGORITHMIC_WALK,
        model_call_count=0,
        latency_class="on_target",
    )
    _latency_class((clock or time.perf_counter)() - started)
    return package


def _latency_class(elapsed: float) -> str:
    if elapsed > 5:
        raise ContextSearchError("search exceeded 5 seconds")
    if elapsed >= 1:
        return "missed_target"
    return "on_target"
```

- [ ] **Step 4: Run the test and confirm it passes**

Run: `uv run --extra dev pytest tests/unit/test_context_search.py -q`

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/episodic/search/__init__.py src/episodic/search/context.py tests/unit/test_context_search.py
git commit -m "$(cat <<'EOF'
feat: reject a bad context search and return a one-node package

EOF
)"
```

---

### Task 2: Walk the subtree and name boundary edges

**Files:**
- Modify: `src/episodic/search/context.py`
- Test: `tests/unit/test_context_search.py`

**Interfaces:**
- Consumes: `context_search`, `MemoryGraph.neighbors`, `EDGE_TYPES`, `Edge`, `edge_id`
- Produces: the same `context_search` signature, now walking `contains` downward

**Acceptance:**
- [ ] The package contains the root and the `contains` child, and names a `calls` edge that leaves the subtree
- [ ] A `contains` edge from a parent outside the subtree is a boundary edge and that parent is absent
- [ ] The payload bytes are not on the package

**Dependencies:** Task 1

- [ ] **Step 1: Write the failing test**

```python
from episodic.model import EDGE_TYPES, Edge, edge_id


def link(graph, source, target, kind):
    graph.add_edge(Edge(edge_id(source.id, target.id, kind), kind, source.id, target.id))


def test_walk_stays_inside_the_subtree_and_names_the_exit():
    graph = MemoryGraph()
    parent = graph.add_node(node("parent"))
    root = graph.add_node(node("root"))
    child = graph.add_node(node("child"))
    outside = graph.add_node(node("outside"))
    link(graph, parent, root, "contains")
    link(graph, root, child, "contains")
    link(graph, root, outside, "calls")
    graph.put_payload(child.id, b"body")

    package = context_search(graph, root.id, "goal")

    assert [item.label for item in package.nodes] == ["root", "child"]
    assert [(edge.type, edge.target_id) for edge in package.interior_edges] == [("contains", child.id)]
    assert {(edge.type, edge.outside_id) for edge in package.boundary_edges} == {
        ("contains", parent.id),
        ("calls", outside.id),
    }
    assert b"body" not in repr(package)
    assert EDGE_TYPES
```

- [ ] **Step 2: Run the test and confirm it fails**

Run: `uv run --extra dev pytest tests/unit/test_context_search.py::test_walk_stays_inside_the_subtree_and_names_the_exit -q`

Expected: FAIL because the child is absent.

- [ ] **Step 3: Replace the one-node return with a subtree walk**

Add these constants and helpers, and use them from `context_search` before building the package. Keep the validation from Task 1. `strategy` and `adapter` stay unused until Task 5. `clock` still wraps the walk.

```python
from episodic.model.types import EDGE_TYPES
from episodic.model.identity import edge_id

DEPTH_CAP = 5
NODE_CAP = 2000


def _subtree(graph: MemoryGraph, root_id: str) -> set[str]:
    members = {root_id}
    stack = [root_id]
    while stack:
        current = stack.pop()
        for child_id in graph.neighbors(current, edge_type="contains", direction="out"):
            if child_id in members:
                raise ContextSearchError("contains edges revisit a node")
            members.add(child_id)
            stack.append(child_id)
    return members


def _incident(graph: MemoryGraph, node_id: str, members: set[str]) -> list[tuple[str, str, str, bool]]:
    """Return (edge_type, other_id, direction, inside) sorted for a stable walk."""
    found = []
    for kind in sorted(EDGE_TYPES):
        for direction in ("out", "in"):
            for other_id in graph.neighbors(node_id, edge_type=kind, direction=direction):
                found.append((kind, other_id, direction, other_id in members))
    return found


def _algorithmic_walk(graph: MemoryGraph, root_id: str, members: set[str]):
    nodes = [graph.nodes[root_id]]
    depth_of = {root_id: 0}
    interior: list[InteriorEdge] = []
    boundary: list[BoundaryEdge] = []
    queue = [root_id]
    while queue:
        current = queue.pop(0)
        depth = depth_of[current]
        for kind, other_id, direction, inside in _incident(graph, current, members):
            source_id, target_id = (current, other_id) if direction == "out" else (other_id, current)
            if not inside:
                boundary.append(BoundaryEdge(kind, current, other_id))
                continue
            if other_id in depth_of or depth + 1 > DEPTH_CAP or len(nodes) >= NODE_CAP:
                continue
            depth_of[other_id] = depth + 1
            nodes.append(graph.nodes[other_id])
            interior.append(InteriorEdge(kind, source_id, target_id, depth + 1))
            queue.append(other_id)
    nodes.sort(key=lambda item: (depth_of[item.id], item.id))
    interior.sort(key=lambda edge: (edge.destination_depth, edge.source_id, edge.type, edge.target_id))
    boundary.sort(key=lambda edge: (edge.inside_id, edge.type, edge.outside_id))
    return tuple(nodes), tuple(interior), tuple(boundary)
```

`context_search` calls `_subtree`, then `_algorithmic_walk`, and puts those tuples on the package. Delete the hard-coded one-node package.

- [ ] **Step 4: Run the test file**

Run: `uv run --extra dev pytest tests/unit/test_context_search.py -q`

Expected: PASS, including the Task 1 tests.

- [ ] **Step 5: Commit**

```bash
git add src/episodic/search/context.py tests/unit/test_context_search.py
git commit -m "$(cat <<'EOF'
feat: walk a contains subtree and name edges that leave it

EOF
)"
```

---

### Task 3: Keep the algorithmic walk bounded and repeatable

**Files:**
- Modify: `tests/unit/test_context_search.py`
- Modify: `src/episodic/search/context.py` only if a Task 3 assertion fails

**Interfaces:**
- Consumes: `context_search`, `DEPTH_CAP`
- Produces: no new public name

**Acceptance:**
- [ ] A `contains` chain longer than depth 5 omits the node at depth 6
- [ ] Two calls with the same graph and root return the same node ids, including when the question text differs
- [ ] Node order is `(depth, node_id)` when two children are inserted out of id order

**Dependencies:** Task 2

- [ ] **Step 1: Write the failing tests**

```python
def test_depth_cap_omits_the_sixth_step():
    graph = MemoryGraph()
    current = graph.add_node(node("n0"))
    root = current
    last = current
    for index in range(1, 7):
        nxt = graph.add_node(node(f"n{index}"))
        link(graph, current, nxt, "contains")
        current = nxt
        last = nxt

    package = context_search(graph, root.id, "goal")

    assert last.id not in {item.id for item in package.nodes}
    assert max(edge.destination_depth for edge in package.interior_edges) == 5


def test_question_does_not_change_the_algorithmic_nodes():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    child = graph.add_node(node("child"))
    link(graph, root, child, "contains")

    first = context_search(graph, root.id, "alpha")
    second = context_search(graph, root.id, "beta")

    assert [item.id for item in first.nodes] == [item.id for item in second.nodes]
    assert first.question == "alpha"
    assert second.question == "beta"
    assert first.model_call_count == 0


def test_nodes_are_ordered_by_depth_then_id():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    later = graph.add_node(node("zzz"))
    earlier = graph.add_node(node("aaa"))
    link(graph, root, later, "contains")
    link(graph, root, earlier, "contains")

    package = context_search(graph, root.id, "goal")

    assert [item.label for item in package.nodes] == ["root", "aaa", "zzz"]
```

`node()` uses the symbol as the id seed, so `aaa` sorts before `zzz`. If a label sort would pass while an id sort would fail, compare `item.id` against `sorted` of the child ids instead of labels. The assertion above holds because `node_id` is a hash: do not assert label order. Assert:

```python
    child_ids = [item.id for item in package.nodes if item.id != root.id]
    assert child_ids == sorted(child_ids)
    assert package.nodes[0].id == root.id
```

- [ ] **Step 2: Run the new tests**

Run: `uv run --extra dev pytest tests/unit/test_context_search.py -q`

Expected: the depth test PASSes if Task 2 already caps depth. The order test PASSes if Task 2 sorts by `(depth, node_id)`. Fix `context.py` only where an assertion fails. Do not remove the cap to make a larger walk.

- [ ] **Step 3: Commit**

```bash
git add tests/unit/test_context_search.py src/episodic/search/context.py
git commit -m "$(cat <<'EOF'
test: lock depth, order, and question behavior of the algorithmic walk

EOF
)"
```

---

### Checkpoint: After Tasks 1-3

- [ ] `uv run --extra dev pytest tests/unit/test_context_search.py tests/unit/test_graph_model.py -q` passes
- [ ] A no-model search of a branching subtree stays inside `contains` and names one leaving edge
- [ ] Review with a human before System One hop choice

---

### Task 4: Reject a contains cycle

**Files:**
- Test: `tests/unit/test_context_search.py`
- Modify: `src/episodic/search/context.py` only if the cycle test fails

**Interfaces:**
- Consumes: `_subtree`
- Produces: no new public name

**Acceptance:**
- [ ] A `contains` edge that returns to a node already in the subtree raises `ContextSearchError`
- [ ] The graph still has its payload after the failure

**Dependencies:** Task 2

- [ ] **Step 1: Write the failing test**

```python
def test_contains_cycle_fails_with_no_package():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    child = graph.add_node(node("child"))
    link(graph, root, child, "contains")
    link(graph, child, root, "contains")
    graph.put_payload(root.id, b"keep")

    with pytest.raises(ContextSearchError):
        context_search(graph, root.id, "goal")
    assert graph.get_payload(root.id) == b"keep"
```

- [ ] **Step 2: Run it**

Run: `uv run --extra dev pytest tests/unit/test_context_search.py::test_contains_cycle_fails_with_no_package -q`

Expected: PASS if `_subtree` already raises when `child_id in members`. The child-to-root edge hits the root, which is already a member. If it does not raise, the check in `_subtree` is missing and must be added before `members.add`.

- [ ] **Step 3: Commit**

```bash
git add tests/unit/test_context_search.py src/episodic/search/context.py
git commit -m "$(cat <<'EOF'
test: fail context search when contains revisits a node

EOF
)"
```

---

### Task 5: Run System One hop choice behind the same package

**Files:**
- Modify: `src/episodic/search/context.py`
- Test: `tests/unit/test_context_search.py`

**Interfaces:**
- Consumes: `context_search(..., adapter=...)`
- Produces: `IncidentChoice`, `HopDecision`, `SystemOneAdapter` protocol. `choose(node_id, question, choices) -> HopDecision`

**Acceptance:**
- [ ] With an adapter and no strategy name, the strategy is `system_one_hop_choice` and each expanded node costs one call
- [ ] An inside edge whose probability is greater than the stop score is followed. A boundary edge is named and not followed
- [ ] Naming `system_one_hop_choice` with no adapter raises `ContextSearchError`
- [ ] An adapter that raises ends the search with no package, and the algorithmic walk is not used as a substitute
- [ ] Naming `algorithmic_walk` does not call the adapter
- [ ] At most 3 branches stay live, depth stays at 5, and model-call count stays at or below 8

**Dependencies:** Task 4

- [ ] **Step 1: Write the failing tests**

```python
class FakeAdapter:
    def __init__(self, decisions, fail=False):
        self.decisions = decisions
        self.fail = fail
        self.calls = []

    def choose(self, node_id, question, choices):
        self.calls.append((node_id, question, choices))
        if self.fail:
            raise RuntimeError("adapter down")
        return self.decisions.get(node_id, HopDecision(probabilities={}, stop_score=1.0))


def test_system_one_follows_an_inside_edge_and_names_the_exit():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    child = graph.add_node(node("child"))
    outside = graph.add_node(node("outside"))
    link(graph, root, child, "contains")
    link(graph, root, outside, "calls")
    contains_edge = edge_id(root.id, child.id, "contains")
    adapter = FakeAdapter({
        root.id: HopDecision(probabilities={contains_edge: 0.9}, stop_score=0.2),
    })

    package = context_search(graph, root.id, "find the child", adapter=adapter)

    assert package.strategy == "system_one_hop_choice"
    assert {item.id for item in package.nodes} == {root.id, child.id}
    assert ("calls", outside.id) in {(edge.type, edge.outside_id) for edge in package.boundary_edges}
    assert package.model_call_count == len(adapter.calls)
    assert adapter.calls[0][1] == "find the child"
    assert all(choice.other_id != "invented" for choice in adapter.calls[0][2])


def test_system_one_without_an_adapter_fails():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    with pytest.raises(ContextSearchError):
        context_search(graph, root.id, "goal", strategy="system_one_hop_choice")


def test_adapter_failure_does_not_fall_back():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    child = graph.add_node(node("child"))
    link(graph, root, child, "contains")
    adapter = FakeAdapter({}, fail=True)
    with pytest.raises(ContextSearchError):
        context_search(graph, root.id, "goal", adapter=adapter)


def test_named_algorithmic_walk_skips_the_adapter():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    adapter = FakeAdapter({})
    package = context_search(graph, root.id, "goal", strategy="algorithmic_walk", adapter=adapter)
    assert package.strategy == "algorithmic_walk"
    assert package.model_call_count == 0
    assert adapter.calls == []
```

Add `HopDecision` to the import in the test. Also add this beam test. `node()` and `link()` are the helpers from Task 1 and Task 2.

```python
def test_beam_keeps_three_children_and_the_call_budget():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    children = [graph.add_node(node(f"child-{index}")) for index in range(4)]
    for child in children:
        link(graph, root, child, "contains")
    edge_ids = sorted(edge_id(root.id, child.id, "contains") for child in children)
    kept = set(edge_ids[:3])

    class WideAdapter:
        def __init__(self):
            self.calls = 0

        def choose(self, node_id, question, choices):
            self.calls += 1
            probabilities = {
                choice.edge_id: 0.9 for choice in choices if choice.inside
            }
            return HopDecision(probabilities=probabilities, stop_score=0.1)

    adapter = WideAdapter()
    package = context_search(graph, root.id, "goal", adapter=adapter)
    child_ids = {item.id for item in package.nodes if item.id != root.id}
    expected = {child.id for child in children if edge_id(root.id, child.id, "contains") in kept}

    assert child_ids == expected
    assert adapter.calls <= 8
    assert package.model_call_count <= 8
```

```python
def test_system_one_depth_cap_omits_depth_six():
    graph = MemoryGraph()
    current = graph.add_node(node("hop-0"))
    root = current
    last = current
    for index in range(1, 7):
        nxt = graph.add_node(node(f"hop-{index}"))
        link(graph, current, nxt, "contains")
        current = nxt
        last = nxt

    class ChainAdapter:
        def __init__(self):
            self.calls = 0

        def choose(self, node_id, question, choices):
            self.calls += 1
            probabilities = {
                choice.edge_id: 0.9
                for choice in choices
                if choice.inside and choice.direction == "out" and choice.edge_type == "contains"
            }
            return HopDecision(probabilities=probabilities, stop_score=0.1)

    adapter = ChainAdapter()
    package = context_search(graph, root.id, "goal", adapter=adapter)

    assert last.id not in {item.id for item in package.nodes}
    assert adapter.calls <= 8
```

- [ ] **Step 2: Run the new tests and confirm they fail**

Run: `uv run --extra dev pytest tests/unit/test_context_search.py -q`

Expected: FAIL on `HopDecision` or on the strategy still being `algorithmic_walk`.

- [ ] **Step 3: Add the adapter types and the hop loop**

```python
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class IncidentChoice:
    edge_id: str
    edge_type: str
    direction: str
    other_id: str
    inside: bool


@dataclass(frozen=True)
class HopDecision:
    probabilities: Mapping[str, float]
    stop_score: float


class SystemOneAdapter(Protocol):
    def choose(self, node_id: str, question: str, choices: tuple[IncidentChoice, ...]) -> HopDecision:
        """One non-generative call. Probabilities are keyed by edge id."""


BEAM_WIDTH = 3
CALL_BUDGET = 8
```

Selection rule inside `_system_one_walk`:

```python
def _taken(decision: HopDecision, choices: tuple[IncidentChoice, ...]) -> list[IncidentChoice]:
    viable = [
        choice
        for choice in choices
        if choice.inside and decision.probabilities.get(choice.edge_id, 0.0) > decision.stop_score
    ]
    viable.sort(key=lambda choice: (-decision.probabilities[choice.edge_id], choice.edge_id))
    return viable
```

The walk keeps branches as `(node_id, depth, score)` with the root at score 0. Expanding a branch costs one `adapter.choose` call. Stop when the next call would make `model_call_count` 9, or when no branch has `depth < 5`. Record every boundary `IncidentChoice` on an expanded node. Append a followed node only when it is new and `len(nodes) < NODE_CAP`. A branch's new score is the old score plus the taken edge's probability. After the round, sort branches by `(-score, node_id)` and keep `BEAM_WIDTH`. Catch any exception from `choose` and raise `ContextSearchError`.

When `strategy` is omitted, an adapter selects `system_one_hop_choice`. When `strategy` is `system_one_hop_choice` and `adapter` is `None`, raise `ContextSearchError` before the subtree walk. When `strategy` is `algorithmic_walk`, ignore the adapter.

Export `HopDecision` and `IncidentChoice` from `src/episodic/search/__init__.py`.

- [ ] **Step 4: Run the test file**

Run: `uv run --extra dev pytest tests/unit/test_context_search.py -q`

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/episodic/search/__init__.py src/episodic/search/context.py tests/unit/test_context_search.py
git commit -m "$(cat <<'EOF'
feat: run System One hop choice inside the same context package

EOF
)"
```

---

### Task 6: Classify latency and fail after 5 seconds

**Files:**
- Modify: `src/episodic/search/context.py`
- Test: `tests/unit/test_context_search.py`

**Interfaces:**
- Consumes: `context_search(..., clock=...)`
- Produces: no new public name. `clock` is called twice, before the walk and after it.

**Acceptance:**
- [ ] Elapsed 1.5 seconds returns the package with `latency_class == "missed_target"`
- [ ] Elapsed over 5 seconds raises `ContextSearchError` and no package is returned
- [ ] The ordinary tests still report `on_target` when the clock is the default

**Dependencies:** Task 5

- [ ] **Step 1: Write the failing tests**

The clock is called exactly twice. Use an iterator:

```python
def clock_at(*samples: float):
    pending = iter(samples)
    return lambda: next(pending)


def test_between_one_and_five_seconds_is_a_missed_target():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    package = context_search(graph, root.id, "goal", clock=clock_at(0.0, 1.5))
    assert package.latency_class == "missed_target"
    assert package.nodes[0].id == root.id


def test_over_five_seconds_fails_with_no_package():
    graph = MemoryGraph()
    root = graph.add_node(node("root"))
    with pytest.raises(ContextSearchError):
        context_search(graph, root.id, "goal", clock=clock_at(0.0, 5.01))
```

- [ ] **Step 2: Run the tests and confirm the 1.5 second case fails**

Run: `uv run --extra dev pytest tests/unit/test_context_search.py::test_between_one_and_five_seconds_is_a_missed_target tests/unit/test_context_search.py::test_over_five_seconds_fails_with_no_package -q`

Expected: FAIL because the package is hard-coded to `on_target`, or the over-5 call still returns a package.

- [ ] **Step 3: Apply the clock to the returned package**

```python
    started = (clock or time.perf_counter)()
    nodes, interior, boundary, strategy_name, calls = _run(...)
    elapsed = (clock or time.perf_counter)() - started
    return ContextPackage(
        nodes=nodes,
        interior_edges=interior,
        boundary_edges=boundary,
        question=question,
        strategy=strategy_name,
        model_call_count=calls,
        latency_class=_latency_class(elapsed),
    )
```

`_latency_class` raises `ContextSearchError` when `elapsed > 5`, returns `missed_target` when `elapsed >= 1`, and returns `on_target` otherwise. Call it only after the walk so a validation error still happens before any clock failure.

- [ ] **Step 4: Run the unit file and the hot-graph tests**

Run: `uv run --extra dev pytest tests/unit/test_context_search.py tests/unit/test_graph_model.py -q`

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/episodic/search/context.py tests/unit/test_context_search.py
git commit -m "$(cat <<'EOF'
feat: fail context search after five seconds and mark a missed target

EOF
)"
```

---

### Checkpoint: Complete

- [ ] `uv run --extra dev pytest -q` passes
- [ ] The spec success criteria are covered by `tests/unit/test_context_search.py`
- [ ] No harness tool and no working-subgraph registry were added
- [ ] Review with a human before the structure spec

## Spec coverage

| Spec rule | Task |
|---|---|
| Bad graph, root, question, strategy | 1 |
| One-node subtree | 1 |
| Subtree, interior `contains`, boundary `calls` and parent `contains` | 2 |
| Payload stays off the package | 2 |
| Depth 5, stable order, question does not choose nodes | 3 |
| `contains` cycle | 4 |
| System One default, stop score, no fallback, beam, budget | 5 |
| Latency classes and the 5 second failure | 6 |
| 10,000-node and 10,000-document experiments | Out of this plan. The spec says they are recorded experiments, not the ordinary test run |
| Harness seam, working subgraph names, label-picking experiment | Out of this plan |
