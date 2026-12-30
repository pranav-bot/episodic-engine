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

## Selective hot load for inline payload graphs

`load_graph(..., load_payloads=False)` now uses a selective JSON reader that
skips the cold payload strings instead of turning them into Python strings. The
reader still validates JSON structure, escapes, UTF-8, and control bytes.
Current side-store files have an empty `"payloads": {}` and keep the existing
`json.loads` fast path.

The fixture is 128 nodes, 127 edges, and 128 base64 payloads of 128 KiB each
(16 MiB raw, about 21.4 MiB encoded inline). Two warm-up loads, then seven timed
loads with `time.perf_counter`; same graph and OS-cache-warm file before and
after.

| Version | Samples (ms) | Median | Range |
|---|---|---:|---:|
| Before, full `json.loads` of inline graph | 15.19, 15.25, 16.25, 15.26, 15.81, 15.33, 15.12 | 15.26 ms | 15.12–16.25 ms |
| After, selective hot load | 13.23, 12.48, 12.68, 14.35, 13.34, 13.34, 14.10 | 13.34 ms | 12.48–14.35 ms |

Median hot load fell by 12.6% (1.92 ms) and the ranges do not overlap, so the
change stays.

The same fixture saved to the side store has a 65 KiB `graph.json` and keeps
the existing fast path:

| Version | Samples (ms) | Median | Range |
|---|---|---:|---:|
| Before, `load_payloads=False` | 0.33, 0.33, 0.32, 0.32, 0.32, 0.34, 0.32 | 0.32 ms | 0.32–0.34 ms |
| After, `load_payloads=False` | 0.35, 0.35, 0.35, 0.34, 0.34, 0.35, 0.34 | 0.35 ms | 0.34–0.35 ms |

The side-store hot load is already under 1 ms, so no second hot file is added.
These measurements are local microbenchmark results, not a CI latency budget.

## Strategy comparison: algorithmic walk, System One hop choice, cooperative walk

`run_context_search_benchmark` compares all three strategies on the same
benchmark graph, root, and fixed questions. `cooperative_walk` runs the
zero-call algorithmic walk first. If the walk fits under the depth and node
caps, it returns that package with zero model calls. If a cap truncates the
walk, System One is asked only at ambiguous nodes (at most 3 calls) to choose
which branches get the node budget first, then the algorithmic walk runs again
with those branches first. It calls no model when a node has one unvisited
choice, and when System One returns a stop score the algorithmic package still
fills the bounded context without more calls.

Measured with the deterministic `follow_inside` adapter on the synthetic
benchmark graph (`documents=12`, 3 fixed tasks, 5 iterations, warm process):

| Strategy | Mean recall | Total model calls | p50 (ms) | p95 (ms) |
|---|---:|---:|---:|---:|
| `algorithmic_walk` | 1.000 | 0 | 0.144 | 0.152 |
| `system_one_hop_choice` | 0.000 | 65 | 0.076 | 0.086 |
| `cooperative_walk` | 1.000 | 0 | 0.145 | 0.222 |

The cooperative walk saved all 65 model calls (100.0%) against System One hop
choice on this fixture and matched the algorithmic walk's recall (1.000),
because this fixture fits under the caps and needs no model guidance. When a
cap binds, `cooperative_walk` spends up to 3 System One calls to prioritize
branches and may return a different bounded slice than the plain algorithmic
walk (covered by the node-cap unit test). The adapter is in-process and does no
network work, so model-call time is near zero in this table; with a real router
each avoided call also avoids that call's latency.

Run the comparison assertions:

```bash
uv run --extra dev pytest tests/unit/test_context_search_benchmark.py -q
```

Run the 10k scale gate (it carries the `benchmark` marker):

```bash
uv run --extra dev pytest tests/unit/test_context_search_benchmark.py -q -m benchmark -o addopts=''
```

Print fresh samples with the public runner (counts and recall are
deterministic; timings vary run to run):

```bash
uv run python - <<'PY'
import tempfile
from pathlib import Path
from episodic.search.benchmark import run_context_search_benchmark

work = Path(tempfile.mkdtemp(prefix="episodic-strategy-compare-"))
report = run_context_search_benchmark(work, documents=12, iterations=5)
print(report["strategies"]["algorithmic_walk"])
print(report["strategies"]["system_one_hop_choice"])
print(report["strategies"]["cooperative_walk"])
print(report["comparison"])
PY
```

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

## Open RAG Bench recall

Measure current `context_search` recall on a local copy of
`vectara/open_ragbench` (revision `63f6b052ff83508b08e242db42263ee708815c26`,
`pdf/arxiv` slice). The dataset stays outside the repo and the default test run
never downloads it.

### Method

- Select the first 50 questions with `source == "text"` in ascending id order
  (entries in `queries.json`). Gold papers are their `qrels` `doc_id`s (48
  unique documents); add the first 50 `pdf_urls.json` paper ids not already
  gold. The slice has 50 questions and 98 documents.
- Build one Markdown document per paper: the title is the document heading and
  each section's text is a heading plus a cold body. Base64 images are dropped;
  no PDFs are parsed.
- Search from the corpus root with `context_search` and the algorithmic walk.
  One warm-up pass over the 50 questions precedes the timed pass. Recall@k is
  the fraction of questions whose gold `doc_id` appears in the top k of
  `package.ranked_documents`. The report records the per-question hit flags at
  1, 5, and 20.
- The cold-text diagnostic is measurement-only (the product is unchanged): the
  same question terms are scored against the cold section bodies stored in the
  compiled graph (headings excluded), using the same term extraction,
  word-boundary matching, score ordering, and 20-document cap, but ties break by
  dataset document id (product ties break by node id).
- Latency is the 50 timed `context_search` calls in milliseconds, with p50/p95
  using the nearest-rank rule.
- The measurement renders under a fixed work directory in the system temp dir
  by default, so document/chunk node ids and node-id tie breaks stay stable and
  recall is reproducible across runs. Latency still varies slightly between
  runs.

### Measurement

| Metric | @1 | @5 | @20 |
|---|---:|---:|---:|
| Product `ranked_documents` recall | 0.38 (19/50) | 0.60 (30/50) | 0.72 (36/50) |
| Cold-text diagnostic recall | 0.64 (32/50) | 0.84 (42/50) | 1.00 (50/50) |

Cold section text hits 13, 12, and 14 more questions than the hot-label product
rank at 1, 5, and 20 respectively.

Search latency over 50 questions: p50 28.216 ms, p95 37.556 ms. These are local
measurement results, not a CI latency budget.

Reproduce against a local copy of the dataset:

```bash
EPISODIC_OPEN_RAG_BENCH_DIR=/path/to/open_ragbench \
EPISODIC_OPEN_RAG_BENCH_REVISION=63f6b052ff83508b08e242db42263ee708815c26 \
uv run --extra dev pytest tests/unit/test_open_rag_bench.py \
  -m open_rag_bench -o addopts='' -s -k recall
```
