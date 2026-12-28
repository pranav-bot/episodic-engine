# Triage Labels

The skills speak in terms of five canonical triage roles. This file maps those roles to the actual label strings used in this repo's issue tracker.

| Label in mattpocock/skills | Label in our tracker | Meaning                                  |
| -------------------------- | -------------------- | ---------------------------------------- |
| `needs-triage`             | `needs-triage`       | Maintainer needs to evaluate this issue  |
| `needs-info`               | `needs-info`         | Waiting on reporter for more information |
| `ready-for-agent`          | `ready-for-agent`    | Fully specified, unblocked, and parallel-safe for AFK agents (see below) |
| `ready-for-human`          | `ready-for-human`    | Requires human implementation            |
| `wontfix`                  | `wontfix`            | Will not be actioned                     |

When a skill mentions a role (e.g. "apply the AFK-ready triage label"), use the corresponding label string from this table.

## `ready-for-agent` gate

Apply **`ready-for-agent` only when all of the following are true**:

1. **Unblocked** — no open GitHub **blocked by** dependency (and no open issue named in a `Blocked by:` body line).
2. **Parallel-safe** — picking this issue does not race another `ready-for-agent` issue on the same linear implementation chain (parent/sub-issue sequence, or explicit ordered slices on one plan). At most one ready issue per chain; other tickets in that chain stay specified but unlabeled until the frontier advances.
3. **Fully specified** — acceptance criteria and scope are clear enough for an AFK agent without maintainer questions.

When a blocker closes, add `ready-for-agent` to the **next** issue in that chain only. Remove `ready-for-agent` from issues that are blocked or mid-chain. Use native `blocked_by` edges so the GitHub UI and `gh issue view --json blockedBy` match the gate.

**Frontier query:** open issues with `ready-for-agent` (each should be independent of the others).

Edit the "Label in our tracker" column to match whatever vocabulary you actually use.
