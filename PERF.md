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

### Live text-encoder router (`laya-router`)

`laya_router.configure_env()` now resolves an unset or blank
`LAYA_VEGA_DEFAULT` to `"0"`, so Laya's `Router` sends ordinary text decisions to
its text encoder checkpoints (`english` / `multilingual`) instead of Vega;
explicit nonblank values are preserved, `LAYA_HOST` still defaults to
`127.0.0.1`, and `vegaml` is required only when Vega is explicitly enabled.
The first encoder start may download checkpoints from Hugging Face
(`convaiinnovations/laya`, `convaiinnovations/laya-multilingual`).

Live check on the rebuilt router (`GET /health`):
`loaded: ["english","multilingual","typed-decisions"]`, `device: "mps"`.
`POST /v1/route` for text returned
`{"model":"english","repo":"convaiinnovations/laya","reason":"English Latin text"}`.
The previous Vega-first process reported `loaded: ["vega"]`, routed text to
`vega` (`vega_default is on, so vega reads all text; ...`), and answered direct
`/v1/systemone` calls in ~240–2,450 ms; the rebuilt text router answers warm
calls in ~133–193 ms.

Exact profiler command (router on `http://127.0.0.1:8100` with bearer auth;
set `EPISODIC_LAYA_API_KEY` to the router's key):

```bash
cd /Users/pranav/dev/episodic-engine
EPISODIC_LAYA_URL=http://127.0.0.1:8100 \
EPISODIC_LAYA_API_KEY="$LAYA_API_KEY" \
uv run python - <<'PY'
import json, tempfile
from pathlib import Path
from episodic.search.benchmark import profile_context_search_benchmark
from episodic.search.laya import LayaSystemOneAdapter

adapter = LayaSystemOneAdapter.from_env()
with tempfile.TemporaryDirectory() as tmp:
    for documents, iterations in ((3, 5), (12, 5), (10_000, 1)):
        report = profile_context_search_benchmark(
            Path(tmp) / f"p{documents}",
            documents=documents,
            iterations=iterations,
            adapter=adapter,
        )
        print(documents, json.dumps(report["strategies"], indent=2))
PY
```

Measured on 2026-12-31 (macOS arm64, CPython 3.13.15) with the merged Laya
hop-choice bounds and profiler trace changes (#192). Timings vary with machine
load; counts and recall are deterministic. "Before" ran the same profiler command
against a Vega-default router (`LAYA_VEGA_DEFAULT=1`, `/health`
`loaded: ["vega"]`, device `mps`); "After" ran against the rebuilt text-first
router (`loaded: ["english","multilingual","typed-decisions"]`, device `mps`).

| documents | iterations | Strategy | Before p50 / p95 ms | Before recall / calls | After p50 / p95 ms | After recall / calls |
|---:|---:|---|---|---:|---|---:|---|
| 3 | 5 | `algorithmic_walk` | 0.036 / 0.102 | 1.000 / 0 | 0.115 / 0.131 | 1.000 / 0 |
| 3 | 5 | `system_one_hop_choice` | 761.466 / 1,360.710 | 0.000 / 20 | 1,350.181 / 1,631.767 | 1.000 / 65 |
| 3 | 5 | `cooperative_walk` | 0.078 / 0.134 | 1.000 / 0 | 0.157 / 0.201 | 1.000 / 0 |
| 12 | 5 | `algorithmic_walk` | 0.109 / 0.113 | 1.000 / 0 | 0.253 / 0.280 | 1.000 / 0 |
| 12 | 5 | `system_one_hop_choice` | 1,568.484 / 2,142.098 | 0.000 / 20 | 1,074.878 / 1,266.256 | 0.667 / 40 |
| 12 | 5 | `cooperative_walk` | 0.104 / 0.128 | 1.000 / 0 | 0.099 / 0.133 | 1.000 / 0 |
| 10,000 | 1 | `algorithmic_walk` | 1.388 / 33.121 | 0.333 / 0 | 1.210 / 30.742 | 0.333 / 0 |
| 10,000 | 1 | `system_one_hop_choice` | 7,729.348 / 7,750.803 | 0.000 / 3 | 671.761 / 929.177 | 0.000 / 4 |
| 10,000 | 1 | `cooperative_walk` | 1.119 / 32.199 | 0.333 / 0 | 1.066 / 29.286 | 0.333 / 0 |

Per-question `system_one_hop_choice` trace summary after the router change:
- `documents=3`: q0 1,569.378/1,631.767 ms recall 1.000 (25 calls); q1 1,321.507/1,350.181 ms recall 1.000 (20 calls); q2 1,335.553/1,370.148 ms recall 1.000 (20 calls)
- `documents=12`: q0 1,219.418/1,266.256 ms recall 1.000 (15 calls); q1 1,144.999/1,244.713 ms recall 1.000 (15 calls); q2 837.090/863.467 ms recall 0.000 (10 calls)
- `documents=10_000`: q0 666.348 ms recall 0.000 (1 call); q1 929.177 ms recall 0.000 (2 calls); q2 671.761 ms recall 0.000 (1 call)

The text encoder speeds each individual hop (133–193 ms warm vs 240–2,450 ms for
Vega) and at 10,000 documents cuts the System One search p50 from 7,729 ms to
672 ms while keeping recall at 0.000 (3 calls before, 4 after, under the
64-choice adapter cap). On the 3-document graph the encoder does not stop early,
so it makes 65 calls (3–4 per search) and the aggregate p50 is higher than
Vega's 20-call run, while recall rises from 0.000 to 1.000; at 12 documents it
cuts p50 from 1,568 ms to 1,075 ms and raises recall from 0.000 to 0.667. The
cooperative walk stays at algorithmic-walk speed (0 calls) on all three graphs:
the 3- and 12-document walks fit under the caps, and the 10,000-document root
offers 100 choices, above the 16-choice cooperative guidance budget, so
guidance is skipped.

## Laya hop-choice bounds and profiler trace

`System One hop choice` and `cooperative_walk` now omit already-visited nodes and cap adapter choices at 64 (`COOPERATIVE_MAX_CHOICES` is 16, so cooperative guidance is skipped when an ambiguous node has more than 16 unvisited choices). `HopDecision` preserves Laya's `abstain`, `route`, `model`, `latency_ms`, request size, and criteria size; the profiler records the adapter name plus one trace per call. `cooperative_walk` falls back to the algorithmic package with a RuntimeWarning if optional model guidance fails and does not follow abstained/review answers.

Live profiler against the local laya-router on `127.0.0.1:8100` (the router still forces Vega; see the laya-router spec), deterministic benchmark graph, one iteration, timeout 30 s:

```bash
EPISODIC_LAYA_URL=http://127.0.0.1:8100 \
EPISODIC_LAYA_API_KEY=<local-router-key> \
uv run python - <<'PY'
import tempfile
from pathlib import Path
from episodic.search.benchmark import profile_context_search_benchmark
from episodic.search.laya import LayaSystemOneAdapter

adapter = LayaSystemOneAdapter.from_env(timeout=30)
try:
    for docs in (3, 12, 10_000):
        work = Path(tempfile.mkdtemp(prefix=f"episodic-laya-{docs}-"))
        report = profile_context_search_benchmark(work, documents=docs, iterations=1, adapter=adapter)
        print("docs", docs, "adapter_name", report["adapter_name"])
        for name, stats in report["strategies"].items():
            print(name, stats["p50_ms"], stats["p95_ms"], stats["mean_recall"], stats["total_model_calls"], stats["failed"])
            for question in stats["per_question"]:
                print(" ", question["question_index"], question["question"], question["calls"])
finally:
    adapter.close()
PY
```

Before (same live router, `documents=3` / `12` / `10_000`):

| Documents | algorithmic_walk | system_one_hop_choice | cooperative_walk |
|---:|---|---|---|
| 3 | recall 1.000, p50 0.03 ms, 0 calls | recall 0.000, p50 202.9 ms, p95 369.8 ms, 4 calls | recall 1.000, p50 0.03 ms, 0 calls |
| 12 | recall 1.000, p50 0.3 ms, 0 calls | recall 0.000, p50 470.3 ms, p95 649.9 ms, 4 calls | recall 1.000, p50 0.1 ms, 0 calls |
| 10,000 | recall 0.333, p50 1.0 ms, p95 25.5 ms | recall 0.000, p50 7,536.4 ms, p95 8,727.3 ms, 1 call per question | recall 0.333, p50 1.4 ms, p95 10,643.4 ms, 1 call, 10-second warning |

After (same live router, same command, new adapter/profiler):

| Documents | algorithmic_walk | system_one_hop_choice | cooperative_walk |
|---:|---|---|---|
| 3 | recall 1.000, p50 0.04 ms, p95 0.04 ms, 0 calls | recall 0.000, p50 1,976.5 ms, p95 2,758.8 ms, 4 calls | recall 1.000, p50 0.04 ms, p95 0.04 ms, 0 calls |
| 12 | recall 1.000, p50 0.10 ms, p95 0.11 ms, 0 calls | recall 0.000, p50 3,650.1 ms, p95 4,423.7 ms, 4 calls | recall 1.000, p50 0.23 ms, p95 0.27 ms, 0 calls |
| 10,000 | recall 0.333, p50 1.28 ms, p95 32.27 ms, 0 calls | recall 0.000, p50 17,347.6 ms, p95 17,406.0 ms, 3 calls, 64 options | recall 0.333, p50 1.05 ms, p95 28.66 ms, 0 calls |

Per-call trace summary from the after run (node ids abbreviated; edge ids mapped back to benchmark labels):

- `documents=3`:
  - Q0 "where is doc-001": root `benchmark` options 1, elapsed 1151.4 ms, router 1149.8 ms, top `d000` prob 1.000, stop 0.961, abstained false, route auto, model vega, request 564 chars, criteria 89 chars. At `d000`: options 3, elapsed 1607.0 ms, router 1604.9 ms, probabilities `{doc-001: 0.3535, doc-002: 0.3195, doc-003: 0.3270}`, top `doc-001` 0.3535, stop 0.949, abstained true, route review, model vega, request 742 chars, criteria 267 chars.
  - Q1 "where is doc-001 in this directory": `d000` options 3, elapsed 1976.2 ms, router 1974.1 ms, probabilities `{doc-001: 0.3537, doc-002: 0.3156, doc-003: 0.3307}`, top `doc-001` 0.3537, stop 0.958, abstained true, route review, model vega, request 760 chars, criteria 267 chars.
  - Q2 "where is doc-002": `d000` options 3, elapsed 1713.2 ms, router 1711.2 ms, probabilities `{doc-001: 0.3379, doc-002: 0.3316, doc-003: 0.3305}`, top `doc-001` 0.3379, stop 0.948, abstained true, route review, model vega, request 742 chars, criteria 267 chars.
- `documents=12`:
  - Q0 "where is doc-001": root `benchmark` options 1, elapsed 1024.3 ms, router 1023.0 ms, top `d000` prob 1.000, stop 0.961, abstained auto. At `d000`: options 12, elapsed 3399.2 ms, router 3397.8 ms, top `doc-007` prob 0.1009 (word probabilities 0.0695-0.1009), stop 0.949, abstained true, route review, model vega, request 1546 chars, criteria 1071 chars.
  - Q1 "where is doc-001 in this directory": `d000` options 12, elapsed 3649.8 ms, router 3647.8 ms, top `doc-007` prob 0.1027, stop 0.958, abstained true, route review, model vega.
  - Q2 "where is doc-009": `d000` options 12, elapsed 3411.2 ms, router 3409.1 ms, top `doc-007` prob 0.1005, stop 0.950, abstained true, route review, model vega.
- `documents=10_000`: System One made 3 calls (one per question), each with 64 options, elapsed 16,901-17,404 ms, router 16,897-17,399 ms, top probabilities 0.019-0.020, stop 0.920-0.961, abstained true, route review, model vega. Cooperative made 0 calls because the root offered 100 choices (>16), so it returned the algorithmic package in p95 28.66 ms without the 10-second warning.

The absolute live timings vary with machine load; this run overlapped other local work and was slower than an earlier run (System One 7-9 s per 10k call then). Counts and recall are deterministic. The trace still shows why System One cannot help this benchmark: the router uses `vega`, the model abstains/reviews with a near-uniform distribution, and its stop score (0.92-0.96) is far above every edge probability, so `probability > stop_score` selects no hop. The 101-option HTTP 413 error (`too many choice options for 'next_hop' (101 > 100)`) is prevented on the adapter side by the 64-option cap. The default suite stays offline: `uv run --extra dev pytest -q`.

### Where the router reports latency

The text-encoder router does not put inference time in the `/v1/systemone`
JSON body; it reports it in HTTP response headers instead. This was observed
on the text-first `laya.serve` router, which sets the headers below on its
`/v1/systemone` replies — a property of the external, unpinned `laya`
package rather than a guarantee of the adapter. A router that does not send
them simply leaves `HopDecision.latency_ms` as `None`:

- `X-Inference-Time-Ms: <milliseconds>` — the router's own inference time.
- `Server-Timing: inference;dur=<milliseconds>` — the same value in
  Server-Timing form (the header may carry other metrics such as
  `db;dur=...`; only the `inference` metric is the router's inference time).

`LayaSystemOneAdapter` prefers a finite non-negative body `latency_ms`
(Vega-first routers still send it), then `X-Inference-Time-Ms`, then the
`inference` metric of `Server-Timing`; malformed or negative values are
skipped, and `HopDecision.latency_ms` stays `None` when no source yields a
finite non-negative number. The profiler trace records that
value and the Markdown report prints it as `router_ms=` per call, so model
time is separable from Python overhead at each hop.

Text-encoder responses also omit `answers.next_hop.abstain` and
`answers.next_hop.route`. A missing `abstain` means "the router did not
abstain" (`HopDecision.abstained is False`), and a missing `route` means "no
route was reported" (`HopDecision.route is None`); neither is inferred from the
model's confidence.

## Context-graph bundle layout measurement

This compares the three layouts on one fixture without changing the live
`graph.json` layout or the hot-load parser. The live `save_graph`/`load_graph`
path stays the default.

Fixture: 128 `file` nodes, 127 `contains` edges, and 128 deterministic SHA-256
payloads of 131,072 bytes each (16 MiB raw total). The same graph is stored as
(a) the current `graph.json` plus `payloads/` side store, (b) a legacy inline
`graph.json` carrying base64 bodies, and (c) one `.epgraph` zip with one
episode. macOS arm64, CPython 3.13.15, OS-cache warm, two warm-up passes, then
seven timed samples with `time.perf_counter`.

| Layout | Size on disk | Hot load median (range) | Full load median (range) |
|---|---:|---:|---:|
| Current files: `graph.json` + `payloads/` | 22,438,267 B (66,555 B hot + 22,371,712 B payloads) | 0.573 ms (0.522–0.631) | 68.087 ms (66.685–72.716) |
| Inline hot document: base64 bodies inside `graph.json`, hot load leaves them out of the parse | 22,449,149 B | 21.721 ms (19.424–27.640) | 64.637 ms (57.468–66.532) |
| Packed episode: one `.epgraph` zip with one episode | 16,990,179 B | 1.342 ms (1.102–1.382) | 321.854 ms (304.323–390.065) |

Hot load is structure only (`load_graph(..., load_payloads=False)`); full load
reads every cold body. For the packed episode, hot load reads the episode's
`episodes/000000/graph.json` entry from the zip into a temporary file and calls
the same hot loader; full load is `load_epgraph` writing a destination
`graph.json` and `payloads/` through the existing save path.

The current files stay the fastest hot load and the default live layout. The
bundle is smaller than both other layouts (it stores decoded base64 bytes under
deflate) and is the shareable versioned format, but its full load is slower
because it decompresses and writes each payload file. No layout becomes the
default from this measurement.

The inline hot-load figure differs from the earlier 13.34 ms sample in this
file because that was a separate run with different machine load and different
payload bytes; both files are about 22.4 MB and the selective parser is
unchanged.

Reproduce with the committed helpers:

```bash
uv run python - <<'PY'
import hashlib, json, statistics, tempfile, time, zipfile
from pathlib import Path
from episodic.epgraph import load_epgraph, save_epgraph
from episodic.model import Edge, HotNode, MemoryGraph, Provenance, edge_id
from episodic.model.document import _document, _encode_payload, load_graph, save_graph

root = Path(tempfile.mkdtemp(prefix="episodic-layouts-"))
graph = MemoryGraph()
nodes = []
for i in range(128):
    node = graph.add_node(HotNode(f"{i:064x}", "file", f"file-{i}.md", Provenance(f"src/f{i}.md", None)))
    nodes.append(node)
    graph.put_payload(node.id, b"".join(
        hashlib.sha256(f"epgraph-fixture-{i}-{chunk}".encode()).digest()
        for chunk in range(4096)
    ))
for left, right in zip(nodes, nodes[1:]):
    graph.add_edge(Edge(edge_id(left.id, right.id, "contains"), "contains", left.id, right.id))
side = root / "side"
save_graph(side / "graph.json", "Big", graph)
inline = root / "inline" / "graph.json"
inline.parent.mkdir()
doc = _document("Big", graph)
doc["payloads"] = {node.id: _encode_payload(graph.get_payload(node.id)) for node in nodes}
inline.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
bundle = root / "big.epgraph"
info = save_epgraph(bundle, graph, name="Big")

def timed(fn):
    for _ in range(2):
        fn()
    samples = []
    for _ in range(7):
        started = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - started) * 1000)
    return round(statistics.median(samples), 3), (round(min(samples), 3), round(max(samples), 3))

def bundle_hot():
    with zipfile.ZipFile(bundle) as archive:
        raw = archive.read("episodes/000000/graph.json")
    hot = root / "episode-hot.json"
    hot.write_bytes(raw)
    load_graph(hot, load_payloads=False)

print("sizes", side.joinpath("graph.json").stat().st_size,
      sum(path.stat().st_size for path in (side / "payloads").glob("*.json")),
      inline.stat().st_size, bundle.stat().st_size)
print("side hot/full", timed(lambda: load_graph(side / "graph.json", load_payloads=False)),
      timed(lambda: load_graph(side / "graph.json")))
print("inline hot/full", timed(lambda: load_graph(inline, load_payloads=False)),
      timed(lambda: load_graph(inline)))
print("bundle hot", timed(bundle_hot))
print("bundle full", timed(lambda: load_epgraph(bundle, root / "loaded", fingerprint=info.fingerprint)))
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
