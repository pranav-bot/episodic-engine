# mcp-sonar Integration Pipeline

## Purpose and ownership

Provide a deterministic, offline, zero-LLM-token CI contract for Episodic Engine's MCP graph-creation surface. mcp-sonar owns reusable checks, the suite, fixtures, and its local execution instructions. Episodic Engine owns the only cross-repository workflow: `.github/workflows/episodic-ci.yml`.

The projects have independent Python dependency locks. CI installs each in its own `uv` environment and communicates only through the Episodic stdio MCP server. The integration uses no LLM provider, API key, external MCP service, or credential.

## Workflow contract

Triggers:

- Pushes to `master`
- Pull requests
- Manual `workflow_dispatch`, with optional `mcp_sonar_ref` (defaults to `main`)

### Job 1: `episodic-tests`

1. `uv sync --locked --extra dev`
2. `uv run pytest -q`
3. `uv run episodic --help`
4. `uv run episodic-mcp --help`

### Job 2: `mcp-sonar-stdio-contract`

Runs only after `episodic-tests` succeeds. Checks out Episodic Engine and the selected mcp-sonar ref into sibling directories and installs each independently:

1. Episodic Engine: `uv sync --locked --extra dev`
2. mcp-sonar: `uv sync --locked --group dev`
3. mcp-sonar tests: `uv run pytest -q`
4. Run `episodic-engine-graph` against `episodic-engine/.venv/bin/episodic-mcp --tool-profile creation`, with `HOME` set to `${{ runner.temp }}/episodic-ci-home`, `--warmup 0`, and `--iterations 1`.
5. Upload the Sonar JSON report with `if: always()` and record both tested commit SHAs in the workflow summary.

The Sonar process and the target server inherit the isolated `HOME`; graph state therefore remains within the runner's temporary directory. A failed suite check must fail the workflow, while the report upload still runs.

## Graph suite contract

The mcp-sonar `episodic-engine-graph` suite must verify:

- Creation tool profile names, `on_exists` options, `EdgeType` values, and `ingest_file` `LinkSpec` requirements and edge values using the `__list_tool_definitions__` suite pseudo-tool.
- `create_graph` -> `ingest_node` -> `list_graphs`.
- `create_context_graph` -> `list_nodes` -> `ingest_file` with a generated-symbol link -> `create_context_graph(on_exists="refresh")` -> `neighbors`. The context node and its edge to the generated symbol must remain after refresh.
- Exact error prefixes: `NOT_FOUND:`, `ALREADY_EXISTS:`, `PATH_ESCAPE:`, `PARSE_ERROR:`, and `VALIDATION_ERROR:`.

Stateful scenarios run once without warmup. The fixture set is deterministic and contains no generated graph data or credentials.

## Local execution

From sibling `episodic-engine` and `mcp-sonar` checkouts:

```bash
cd ../episodic-engine && uv sync --locked --extra dev
cd ../mcp-sonar && uv sync --locked --group dev
HOME="$(mktemp -d)" uv run sonar run \
  --config config/targets.episodic.example.yaml \
  --target episodic-engine \
  --suite episodic-engine-graph \
  --warmup 0 --iterations 1 \
  --out /tmp/episodic-engine-graph-report.json --format json
```

## Related issues

- `pranav-bot/mcp-sonar#1`: graph-creation suite and fixtures
- `pranav-bot/mcp-sonar#2`: JSON path assertions
- `pranav-bot/mcp-sonar#3`: prior-scenario output references
- `pranav-bot/mcp-sonar#5`: tool-definition discovery for schemas
- `pranav-bot/mcp-sonar#6`: machine-readable error-prefix checks
- `pranav-bot/episodic-engine#2`: Episodic-owned CI pipeline
