# Implementation Plan: Episodic Engine CI with mcp-sonar

## Overview

Use mcp-sonar to test Episodic Engine's MCP graph-creation flow, while keeping project ownership clear: mcp-sonar owns reusable testing features and the graph-test suite; Episodic Engine owns the cross-repository CI workflow that runs that suite against Episodic. There is one integration pipeline, located in the Episodic Engine repository.

## Findings

- Both repositories use `uv` and `pytest`; neither currently has a `.github/workflows/` directory.
- Episodic Engine exposes a stdio MCP server (`episodic-mcp`) and graph tools including `create_graph`, `list_graphs`, `ingest_node`, and `neighbors`.
- mcp-sonar supports stdio targets, ordered YAML scenarios, functional checks, and can launch a target as a subprocess.
- The projects have separate Python dependency locks. Install and test each repository independently; connect them only over MCP.
- Stateful graph tests need a job-local `HOME` and one measured iteration (`--warmup 0 --iterations 1`).

## Ownership and Architecture Decisions

- **mcp-sonar repository:** Own generic test-runner features (`json_path_equals`, `json_path_contains`, scenario output references), the Episodic graph-creation suite/fixture, and local usage documentation. Do not put the cross-repository CI workflow here.
- **Episodic Engine repository:** Own the single CI workflow. It checks out and tests both repositories, launches the checked-out Episodic MCP server through the mcp-sonar suite, and retains the report artifact.
- Keep each project installed in its own locked `uv` environment; do not combine dependencies or import one project's Python package into the other.
- Run the deterministic graph suite offline over stdio, without LLM providers, API keys, public endpoints, or third-party test servers.
- CI uses an isolated temporary home so graph registry/files cannot affect the runner or either checkout.
- Default CI pairs the current Episodic revision with mcp-sonar's default branch. Manual dispatch may select a mcp-sonar ref for coordinated unmerged work; no cross-repository PAT or dispatch secret is needed.

## Task List

### Phase 1: mcp-sonar testing features

These are tracked and implemented in the mcp-sonar repository; they are not Episodic CI workflow tasks.

- [ ] **pranav-bot/mcp-sonar#2:** Add value-aware JSON path equality and array-membership checks.
- [ ] **pranav-bot/mcp-sonar#3:** Resolve arguments from earlier scenario JSON outputs, with clear failures for invalid references/results.
- [ ] **pranav-bot/mcp-sonar#1:** Provide the Episodic graph-creation suite, target example, fixture, and local usage instructions.

### Phase 2: Episodic-owned CI pipeline

#### Task 1: Add the paired CI workflow to Episodic Engine

**Description:** Add the only cross-repository pipeline under Episodic Engine's `.github/workflows/`. It tests each project in its own locked environment and uses mcp-sonar to verify graph creation through Episodic's stdio MCP server.

**Acceptance criteria:**
- [ ] Pull requests and pushes to Episodic Engine run `uv sync --locked --extra dev` and its complete pytest suite.
- [ ] The same Episodic workflow checks out mcp-sonar, runs `uv sync --locked --group dev` and its complete pytest suite, then runs the `episodic-engine-graph` Sonar suite against the checked-out Episodic executable.
- [ ] The integration uses stdio, an isolated temporary `HOME`, and `--warmup 0 --iterations 1`; failures in functional checks fail the workflow.
- [ ] Upload a Sonar JSON or Markdown report as an artifact even when the integration step fails.
- [ ] Manual dispatch allows selecting the mcp-sonar ref; default pull-request runs use mcp-sonar's default branch.
- [ ] No mcp-sonar workflow is added to orchestrate this cross-repository pipeline.

**Verification:**
- [ ] Run both repositories' full pytest suites from their own locked environments.
- [ ] Run the graph-creation suite against the checked-out Episodic MCP server.
- [ ] Confirm a failing functional check fails the job and the report artifact is still uploaded.
- [ ] Confirm graph state is confined to the temporary home.
- [ ] Dispatch with a non-default mcp-sonar ref and confirm the selected revision is used.

**Dependencies:** pranav-bot/mcp-sonar#1, pranav-bot/mcp-sonar#2, and pranav-bot/mcp-sonar#3

**Files likely touched:**
- `episodic-engine/.github/workflows/episodic-ci.yml`
- `episodic-engine/README.md`

**Estimated scope:** Medium

### Phase 3: Contributor workflow

#### Task 2: Document the Episodic-side CI workflow

**Description:** Document that CI orchestration belongs to Episodic Engine, how it checks out mcp-sonar, how to pair unmerged refs, and how to inspect artifacts. Keep mcp-sonar's README focused on the reusable suite and local test command.

**Acceptance criteria:**
- [ ] Episodic Engine documentation links to the workflow and explains its triggers, selected refs, and report artifacts.
- [ ] mcp-sonar documentation describes only its suite/features and local execution; it does not imply that mcp-sonar owns cross-repository CI.
- [ ] Instructions use isolated graph state and require no secrets for the offline stdio test.

**Verification:**
- [ ] Follow the documented local suite command from sibling checkouts.
- [ ] Confirm paths, suite ID, and workflow filename match the implementation.

**Dependencies:** Task 1

**Files likely touched:**
- `episodic-engine/README.md`
- `mcp-sonar/README.md`

**Estimated scope:** Small

### Checkpoint: Complete

- [ ] mcp-sonar feature issues remain independently scoped to the mcp-sonar repository.
- [ ] The sole cross-repository CI workflow lives in Episodic Engine.
- [ ] Both repositories' full tests pass and the graph-creation Sonar suite passes against Episodic stdio.
- [ ] Functional failures fail CI, and reports are retained.
- [ ] Contributors can run the local suite and manually pair unmerged mcp-sonar refs.

## Risks and Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| MCP SDK constraints differ | A shared environment may be unsatisfiable or hide packaging issues | Install and test each project from its own lockfile; invoke Episodic as a subprocess |
| Stateful scenarios repeat | Duplicate graph creation or order-dependent results | Run the suite with zero warmups and one iteration |
| CI touches a persistent graph registry | Test contamination or data loss | Set a job-local temporary `HOME` |
| Coordinated PRs need each other's unmerged changes | Default-branch pairing misses the combined change | Add a manual mcp-sonar ref input to the Episodic workflow |
| Pipeline ownership becomes duplicated | Conflicting triggers and unclear responsibility | Keep the cross-repository workflow only in Episodic Engine; keep Sonar changes to reusable test capabilities |

## Open Questions

None block implementation. The pipeline is stdio-only and deterministic; HTTP deployment tests and LLM-evaluated suites are out of scope.
