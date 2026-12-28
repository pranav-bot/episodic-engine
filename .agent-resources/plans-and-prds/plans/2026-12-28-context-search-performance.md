# Implementation Plan: context search performance

**Spec:** [SPEC-context-search.md](../../general-planning/SPEC-context-search.md)

**Tasks:** GitHub issue [#106](https://github.com/pranav-bot/episodic-engine/issues/106) only. `tasks/plan.md` and `tasks/todo.md` stay the graph-model checklist.

## Overview

Context search is already inside the latency bar on the sizes that were measured. The algorithmic walk over 10,000 nodes returns in tens of milliseconds. One warm Laya call is about 0.2 seconds. The live question fails because Vega's stop score is higher than every edge, so the package stays at the root. No walk change is justified.

## Measurements

Same machine, 2026-12-28. Algorithmic walk via `context_search`, five runs except the wide graph (three). Live router `http://192.168.1.233:8100`, warm calls after one cold call.

| Case | Result |
|---|---|
| 10,000-node `contains` chain | package 6 nodes, p50 **4.6 ms**, max 5.1 ms, `on_target` |
| Fanout 5, depth 5 (3,907 nodes) | package hits the 2,000 cap, p50 **13.0 ms**, max 19.5 ms |
| Root plus 10,000 children | package 2,000 nodes, p50 **20.8 ms**, max 21.7 ms |
| Live question, four walks | **124–263 ms**, 1 model call, `on_target`, nodes = `src` only |
| Live scores, stable | auth.py **0.511**, billing.py 0.337, README.md 0.153, stop **0.635** |
| Eight sequential live POSTs | first **9.6 s**, then 170–300 ms. Sum **11.1 s**. Last server `latency_ms` **274** |

An inside edge is taken only when its score is greater than stop. 0.511 is not greater than 0.635, so hop 2 never runs. `test_live_laya_router_smoke` fails on `model_call_count == 1`.

## Review

Reviewed `origin/dev` `src/episodic/search/context.py` (issues 80–85 and 107) and the live adapter on this branch.

- The walk matches the spec: subtree, caps, order, stop rule, one strategy per call, latency class after the clock returns.
- `queue.pop(0)` and ten `neighbors` lookups per node are visible in the code and absent from the profile. The 10,000-node walks are 5–21 ms.
- Issue 85 checks the clock twice, at the start and after the walk. That is the accepted test, not a mid-call abort.
- On `dev`, an unknown root is rejected after the interpreter runs. `test_pre_walk_validations_run_before_interpreter_and_root_check_runs_after` locks that order. A missing root is not the slow path.
- This branch does not contain the issue 107 parameters. They are already on `origin/dev`. Do not reimplement them here.

## Rejected changes

| Idea | Baseline → result | Verdict | Why |
|---|---|---|---|
| Replace `list.pop(0)` with a deque | 10k walk already 5–21 ms | rejected | Under 2% of one warm model call |
| Batch the ten `neighbors` lookups | same | rejected | Not in the measured time |
| Parallel beam calls | one live hop, then stop | rejected | No second hop to overlap. Revisit only if #106 shows sequential hops pushing p95 over 1 s |
| Lower the call budget below 8 | warm call ~0.2 s; 8 warm calls would be ~1.6–2.4 s | rejected | Cuts recall before a relevance run exists. Four warm calls sit on the 1 s line |
| Take the top edge even when stop is higher | would visit auth.py on this question | rejected | Breaks the spec rule that made the score comparable |

## Task

### Task 1: Record the 10k comparison

**Description:** Build the harness in [#106](https://github.com/pranav-bot/episodic-engine/issues/106). It runs `algorithmic_walk` and `system_one_hop_choice` on the same graph, root, and questions, and writes p50, p95, latency class, model-call count, and relevant versus irrelevant nodes. The ordinary pytest run stays offline.

**Acceptance criteria:**

- [ ] A deterministic 10,000-node run records algorithmic p50 and p95 without a live router
- [ ] The same questions record System One against a fake adapter, including model-call count
- [ ] Live Laya stays opt-in and is not part of the default test run

**Verification:**

- [ ] Tests pass: `uv run --extra dev pytest -q`
- [ ] Manual check: the written record shows the algorithmic 10k time near the 5–21 ms baseline above, and any live p95 is labeled with the router URL and sample count

**Dependencies:** None. Blocked by nothing in this plan.

**Files likely touched:** the benchmark runner and its fixture, as #106 specifies. Not `src/episodic/search/context.py` unless a run shows the walk itself over 1 second.

**Estimated scope:** Medium, owned by issue 106.

### Checkpoint: After the recorded run

- [ ] If algorithmic p95 is still tens of milliseconds, leave the walk code as it is
- [ ] If live p95 is over 1 second because of hop count, then consider fewer sequential calls. Measure that change alone against the same record
- [ ] If live packages stop at the root while the relevant node loses to stop, that is a relevance miss, not a speed patch

## Risks

| Risk | Impact | Mitigation |
|---|---|---|
| One cold Laya call took 9.6 s | A search that hits it fails. The adapter timeout is 4 s, so the product error is a timeout, not `missed_target` | Treat 9.6 s as one sample. #106 needs enough calls to separate cold start from warm p95 |
| Call budget 8 times ~0.25 s | A full budget lands in `missed_target` and can threaten the 1 s default | Do not shrink the budget until the relevance record says the extra hops are useful |

## Open questions

None. The next measurement is issue 106.
