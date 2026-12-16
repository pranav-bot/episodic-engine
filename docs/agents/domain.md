# Domain Docs

How engineering skills should consume this repo's domain documentation.

## Before exploring

- Read root `GLOSSARY.md` when it exists and is relevant to the task.
- Read relevant ADRs in `docs/decisions/`; the repo uses this directory for architecture decision records.
- If these files do not exist, proceed without treating their absence as a blocker. Create domain terminology or decisions only when a task actually resolves them.

## Layout

This is a single-context repository. The intended layout is one root `GLOSSARY.md` and repository-wide ADRs in `docs/decisions/`. There is no `GLOSSARY-MAP.md` or context-scoped ADR directory.

## Use the glossary vocabulary

Use domain terms as defined in `GLOSSARY.md`. If a needed concept is absent, avoid inventing a synonym; note the terminology gap when it matters.

## Flag ADR conflicts

If a proposal conflicts with an existing ADR, identify the ADR and explain why it may need to be reconsidered rather than silently overriding it.
