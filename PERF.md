# Performance Notes

## Skip cold-payload decoding during graph traversal

`load_graph(..., load_payloads=False)` avoids base64-decoding payloads for
read-only node and neighbor queries. This benchmark isolates `load_graph`, the
shared loading step used by those queries; it does not include MCP transport or
CLI process startup.

### Measurement

Each run used a temporary `graph.json` containing 128 nodes, 127 edges, and
128 base64 payloads of 128 KiB each (16 MiB raw, about 21.3 MiB encoded).
After two warm-up loads, seven loads were timed with `time.perf_counter`.
The same graph structure and payload fixture were used before and after; the
file was OS-cache warm during timed samples.

| Version | Samples (ms) | Median | Range |
|---|---|---:|---:|
| Before, default payload loading | 27.36, 26.62, 25.80, 24.30, 24.39, 24.01, 24.12 | 24.39 ms | 24.01–27.36 ms |
| After, `load_payloads=False` | 13.16, 12.42, 12.68, 12.43, 12.24, 12.65, 12.41 | 12.43 ms | 12.24–13.16 ms |

Median load time fell by 49.0% (11.96 ms). The before and after sample ranges
do not overlap. These measurements are local microbenchmark results, not a CI
latency budget.

`json.loads` still read and parsed the full JSON document, including the
encoded payload strings. That change avoided only payload decoding and insertion
into the in-memory graph.

## Hot and cold storage split

Payload bodies are written to `payloads/<node id>.json` beside `graph.json`.
The hot file keeps `"payloads": {}` on save.

The same fixture was used: 128 nodes, 127 edges, 128 payloads of 128 KiB each
(16 MiB raw in the side store; hot `graph.json` about 65 KiB). Warm cache, two
warm-up loads, seven timed `load_graph(..., load_payloads=False)` samples.

| Version | Samples (ms) | Median | Range |
|---|---|---:|---:|
| Inline payloads, `load_payloads=False` | 13.16, 12.42, 12.68, 12.43, 12.24, 12.65, 12.41 | 12.43 ms | 12.24–13.16 ms |
| Side store, `load_payloads=False` | 0.43, 0.42, 0.43, 0.42, 0.42, 0.41, 0.43 | 0.42 ms | 0.41–0.43 ms |

Median hot load fell below the 12.24 ms gate, so the split stays.
These measurements are local microbenchmark results, not a CI latency budget.

## Eval corpus ingest

`ensure_eval_corpus` writes `ingest_cost.json` beside each corpus version. The
CI gate is the three-file fixture in `tests/integration/test_eval_corpus.py`
(Alpha, Beta, Gamma). It reads that file.

Hard cap: `model_calls` is 0. A model call during this compile fails the test.

Soft cap: `seconds` stays under 1.0. The first measured compile is far under
that. Leave the cap there until a new sample row shows a tighter number still
clears a slow machine. Do not lower it from one local median.

### Baseline

Seven fresh compiles, one process, warm disk. Timing is the `seconds` field
written by `ensure_eval_corpus` (compile and manifest resolve, not pytest
startup).

| Samples (ms) | Median | Range |
|---|---:|---:|
| 0.807, 0.742, 0.805, 0.782, 0.708, 0.772, 0.774 | 0.774 ms | 0.708–0.807 ms |

A second seven-compile run under pytest reached 1.304 ms. Both sit far under the 1.0 s cap.

Refresh the samples before changing the cap:

```bash
uv run --extra dev pytest tests/integration/test_eval_corpus.py -m ingest_cost -s -q
```

The command prints milliseconds. Replace the sample row when you change the cap.
Keep a change that beats this baseline by more than run-to-run noise. Revert a
change that does not.

### Ledger

| Idea | Baseline → Result | Verdict | Why |
|---|---|---|---|
| Count tokens inside the compile to fill this record | not run | rejected | This record is time and model calls. A word estimate is not a measurement, and harness counts already live in `ingest_tokens.json`. |
