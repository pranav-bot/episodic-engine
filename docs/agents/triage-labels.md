# Triage Labels

Issues in this repository use an orthogonal four-axis label taxonomy: **Area**, **Kind**, **Model Class**, and **Triage / Workflow**.

The skills speak in terms of five canonical triage roles. This file maps those roles to the actual label strings used in this repo's issue tracker, alongside the canonical Area, Kind, and Model Class labels.

| Label in mattpocock/skills | Label in our tracker | Meaning                                  |
| -------------------------- | -------------------- | ---------------------------------------- |
| `needs-triage`             | `needs-triage`       | Maintainer needs to evaluate this issue  |
| `needs-info`               | `needs-info`         | Waiting on reporter for more information |
| `ready-for-agent`          | `ready-for-agent`    | Fully specified, unblocked, and parallel-safe for AFK agents (see below) |
| `ready-for-human`          | `ready-for-human`    | Requires human implementation            |
| `wontfix`                  | `wontfix`            | Will not be actioned                     |

When a skill mentions a role (e.g. "apply the AFK-ready triage label"), use the corresponding label string from this table. Wayfinder workflows also use `wayfinder:map` and `wayfinder:task` (see [`issue-tracker.md`](./issue-tracker.md)).

## `ready-for-agent` gate

Apply **`ready-for-agent` only when all of the following are true**:

1. **Unblocked** — no open GitHub **blocked by** dependency (and no open issue named in a `Blocked by:` body line).
2. **Parallel-safe** — picking this issue does not race another `ready-for-agent` issue on the same linear implementation chain (parent/sub-issue sequence, or explicit ordered slices on one plan). At most one ready issue per chain; other tickets in that chain stay specified but unlabeled on the triage axis until the frontier advances.
3. **Fully specified** — acceptance criteria and scope are clear enough for an AFK agent without maintainer questions.

When a blocker closes, add `ready-for-agent` to the **next** issue in that chain only. Remove `ready-for-agent` from issues that are blocked or mid-chain. Use native `blocked_by` edges so the GitHub UI and `gh issue view --json blockedBy` match the gate.

**Frontier query:** open issues with `ready-for-agent` (each should be independent of the others).

## Area labels

Every issue carries at least one Area label identifying the subsystem(s) it affects. `docs` replaces GitHub's default `documentation` label so documentation issues stay under one canonical name.

| Label | Scope |
| --- | --- |
| `search` | Context search, traversal strategies, System One hop choice, and ranking |
| `ingestion` | Folder skeletons, Markdown/code/media/structured ingest, chunking, and manifests |
| `harness` | MCP server, tool schemas/profiles, HTTP/stdio transport, and mcp-sonar |
| `cli` | `episodic` CLI commands, flags, and terminal UX |
| `docs` | Documentation, README, `AGENTS.md`, `GLOSSARY.md`, and planning docs |
| `graph-model` | `MemoryGraph`, hot/cold layout, registry, locking, persistence, merge, and `.epgraph` |
| `eval` | Eval datasets, manifests, retrieval benchmarks, and profiler |
| `ui` | Local web visualizer UI, graph canvas, and step traversal inspector |
| `ci` | GitHub Actions workflows, packaging, cross-repo CI, and repo hygiene |

## Kind labels

Every non-Wayfinder issue carries at least one Kind label classifying the nature of the work (see [Assignment rules](#assignment-rules) for the Wayfinder exception).

| Label | Meaning |
| --- | --- |
| `spec` | Feature or architectural specification |
| `bug` | Something isn't working |
| `enhancement` | New feature or request |
| `perf` | Latency, memory, I/O, or traversal/compile efficiency |
| `security` | Path containment, symlink safety, workspace isolation, and secret redaction |
| `refactor` | Structural cleanup, deduplication, packaging, or dead-code removal |
| `deferred` | Intentionally held past Release 1 (not `wontfix`; never `ready-for-agent`) |

`deferred` marks work intentionally held past Release 1 ([#145](https://github.com/pranav-bot/episodic-engine/issues/145)): unlike `wontfix`, deferred items remain valid future scope, and unlike active backlog tickets, `deferred` issues must never carry `ready-for-agent`.

## Model class labels

Every issue carries **exactly one** `model:*` label indicating the capability tier recommended to implement or coordinate it. Model names below are representative equivalents; use any available model in the same capability tier.

| Label | When to use | Popular model examples |
| --- | --- | --- |
| `model:orchestrator` | Coordinate multi-ticket specs, Wayfinder maps, task-graph dispatch, merges, and cross-ticket review | **US:** Claude Opus 5.6 / Sonnet 5.6, GPT-6.3 Astra / GPT-6.2 Sol, Gemini 4 Neon · **CN:** Kimi K3.1-Pro, GLM-5.4, Qwen4-Max, DeepSeek-V4-Pro |
| `model:intelligent` | Solve high-ambiguity architecture, retrieval/ranking quality, System One hop-choice reasoning, concurrency, or security-boundary tickets without a step-by-step recipe | **US:** Claude Opus 5.6 / Fable 5.2, GPT-6.3 Astra, Gemini 4 Carbon / Neon · **CN:** DeepSeek-V4-Pro, GLM-5.4, Kimi K3.1-Pro, Qwen4-Max, MiniMax-M4 |
| `model:worker` | Implement well-specified single tickets with locked interfaces, specs, and tests (standard features, bugfixes, CLI, MCP, UI, and refactors) | **US:** Claude Sonnet 5.6, GPT-6.2 Sol / GPT-6.1 Terra, Gemini 4 Hydrogen · **CN:** DeepSeek-V4.1-Flash, Qwen3-Coder-Next / Qwen4-Max, GLM-5.3, MiniMax-M4 |
| `model:fast` | Execute small, mechanical, low-ambiguity edits (dependency pins, dead-code/file cleanup, single-file doc tweaks, tiny flags) | **US:** Claude Haiku 5.5, GPT-6 Luna, Gemini Helium / 3.5 Flash-Lite · **CN:** DeepSeek-V4.1-Flash, Qwen3.8-Flash-Next, GLM-5.3-Flash, Kimi K3.2-Flash, MiniMax-M4-Highspeed |
| `model:none` | Do **not** dispatch to an automated coding model; reserved for `deferred`, `wontfix`, or `ready-for-human` issues | None (human or policy hold) |

## Assignment rules

- **Required axes:** Every issue requires **at least one Area label**, **at least one Kind label** (with Wayfinder issues as the explicit exception: `wayfinder:map` + Area for maps; `wayfinder:task` + Area, plus `enhancement` where applicable, for child tasks), and **exactly one Model class label (`model:*`)**.
- **Model-class alignment:** Assign `model:none` to `deferred`, `wontfix`, and `ready-for-human` issues; assign `model:orchestrator` to multi-ticket specs and Wayfinder maps.
- **Triage optionality:** Triage labels are optional at creation; non-frontier chain tickets remain unlabeled on the triage axis until the frontier advances.
- **Cross-cutting work:** Apply multiple Area or Kind labels only when an issue modifies or verifies multiple boundaries.
- **Gate preservation:** Assigning Area, Kind, and Model class labels must never add `ready-for-agent` to blocked, mid-chain, parent, or `deferred` issues; existing `ready-for-agent`, `ready-for-human`, and Wayfinder labels remain governed strictly by the `ready-for-agent` gate above.
- **Secondary community labels:** GitHub's remaining default community labels (`duplicate`, `good first issue`, `help wanted`, `invalid`, `question`) remain intact as optional secondary labels while the four-axis set above is canonical.
