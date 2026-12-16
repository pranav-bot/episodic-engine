# ADR-002: Initialize folder graphs without parsing file contents

## Status

Accepted

## Date

2026-12-16

## Context

`create_context_graph` originally parsed Python AST symbols/imports/calls and converted Markdown files into documents and heading chunks. This made initialization language-specific, read file contents before the harness could inspect them, and mixed folder discovery with semantic enrichment.

## Decision

`create_context_graph` initializes a folder graph with only directory and file inventory nodes, connected by `contains` edges. It skips standard generated/dependency directories, reads no file bodies, and returns a compact summary. It does not create Python symbol, import, or call nodes/edges and does not parse Markdown.

Harnesses browse the skeleton with `list_nodes` and `neighbors`, then add context through `ingest_file`, Markdown documents through `ingest_node`, and verified typed relationships through `link`. `ingest_file` enriches a matching file node without removing its directory containment. `ingest_node` attaches a Markdown document under a known parent directory and replaces an unenriched file stub.

Refreshing synchronizes the directory/file skeleton and preserves enriched document/chunk relationships and manual links. Stale unenriched skeleton nodes are pruned; stale nodes with non-skeleton relationships are retained. Overwrite intentionally rebuilds the graph.

## Consequences

- Folder initialization supports any file format uniformly and does not create cold payloads.
- Semantic interpretation and document chunking are explicit harness-driven operations.
- AST and Markdown extraction in `create_context_graph`, as decided in [ADR-001](ADR-001-stdio-mcp-context-graph.md), is superseded. ADR-001's stdio MCP decision and other unrelated context remain in effect.
- The locked edge vocabulary, deterministic IDs, hot/cold model, graph persistence, locking, and CLI behavior remain unchanged.
