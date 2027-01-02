# Human usefulness benchmark

The fixed-task human usefulness benchmark scores `context_search` (the
`algorithmic_walk` strategy by default, or `system_one_hop_choice` when a
`SystemOneAdapter` is supplied) against a committed slice of four public legal
and enterprise retrieval datasets. The default run makes no model calls, no
embedding calls, and no network access. The driver is [`benchmarks/human_usefulness.py`](https://github.com/pranav-bot/episodic-engine/blob/dev/benchmarks/human_usefulness.py);
the fixture lives under [`tests/fixtures/human_usefulness/`](https://github.com/pranav-bot/episodic-engine/tree/dev/tests/fixtures/human_usefulness).
It is outside the shipped `episodic` package and is not imported by the MCP
server, CLI, or context search.

This page records the fixed task set, the rubric, the run commands, the
measured fixture results (including zero-cost baselines), the full-slice
measurements, and the applications/demos enabled by the search.

## Fixed task set and fixture

The fixture is 54 Markdown documents and 11 fixed tasks. Dataset
metadata, revisions, and licenses are pinned in
[`tests/fixtures/human_usefulness/tasks.json`](https://github.com/pranav-bot/episodic-engine/blob/dev/tests/fixtures/human_usefulness/tasks.json),
and attribution and the excerpt license notice live in
[`tests/fixtures/human_usefulness/SOURCES.md`](https://github.com/pranav-bot/episodic-engine/blob/dev/tests/fixtures/human_usefulness/SOURCES.md).
The datasets are not downloaded by tests; the full datasets stay out of the
repository.

| Dataset | Corpus slug | Revision | License | Documents | Tasks |
|---|---|---|---|---|---|
| Legal RAG Bench (Isaacus) — `isaacus/legal-rag-bench` | `corpus/isaacus` | `ed079010242cc3e3279c291bde98e622da5deb2c` | CC BY-NC-SA 4.0 | 10 | 3 |
| HousingQA (RegLab) — `reglab/housing_qa` | `corpus/housing_qa` | `761550cc974fa1d9141ffd39014db89efa2a7230` | CC BY-SA 4.0 | 12 | 1 |
| Bar Exam QA (RegLab) — `reglab/barexam_qa` | `corpus/barexam_qa` | `b7c245a7e4739f6c785faa2489e283c8daa449d1` | CC BY-SA 4.0 | 16 | 2 |
| EnterpriseRAG-Bench (Onyx) — `onyx-dot-app/EnterpriseRAG-Bench` | `corpus/enterprise_rag` | GitHub `d36685e273713975ee20299bbf1ab64165575b3c` / HF `69916e31c68aa5963c00248fd7f0bc12d04fd235` | MIT | 16 | 5 |

Total: **54 documents, 11 tasks**.

Sources and attribution: Legal RAG Bench (Isaacus) excerpts derive from the
Judicial College of Victoria Criminal Charge Book (CC BY-NC-SA 4.0);
HousingQA and Bar Exam QA are Stanford RegLab datasets (CC BY-SA 4.0);
EnterpriseRAG-Bench is Onyx's synthetic "Redwood Inference" corpus (MIT). See
[`tests/fixtures/human_usefulness/SOURCES.md`](https://github.com/pranav-bot/episodic-engine/blob/dev/tests/fixtures/human_usefulness/SOURCES.md)
for the full attribution and license notice.

### Tasks

| Task | Dataset | Expected doc id(s) | Question |
|---|---|---|---|
| `isaacus-16` | `isaacus/legal-rag-bench` | `4-3-evidence-of-good-character` | Can the defence use good character evidence to argue the accused is innocent? |
| `isaacus-17` | `isaacus/legal-rag-bench` | `4-3-evidence-of-bad-character` | Can the prosecution freely use bad character evidence to argue the accused is guilty? |
| `isaacus-56` | `isaacus/legal-rag-bench` | `7-2-2-the-elements` | During an argument outside a bar in 2016, Taylor swings once at Jordan’s jaw; Jordan falls backwards, hits their head on the curb and dies from the head injury. For manslaughter by an unlawful and dangerous act, which element of the offence does Crimes Act 1958 s 4A(4) help the jury assess? |
| `housing-wy-inclement-weather` | `reglab/housing_qa` | `1074966` | Does inclement weather postpone the execution of a writ of eviction? |
| `barexam-mbe_2624` | `reglab/barexam_qa` | `mbe_2624` | On a foggy night, Vera was clubbed from behind by a man wielding a blackjack. Damon was arrested in the vicinity shortly thereafter. As they were booking Damon, the police took his photograph. They promptly showed that photograph, along with the photographs of seven people who have the same general features as Damon, to Vera. Vera identifled Damon as the culprit. At trial, Damon objects to the introduction into evidence of his out-of-court identification. His objection should be |
| `barexam-mbe_2653` | `reglab/barexam_qa` | `mbe_2653` | When Denton heard that his neighbor, Prout, intended to sell his home to a minority purchaser, Denton told Prout that Prout and his wife and children would meet with "accidents" if he did so. Prout then called the prospective purchaser and told him that he was taking the house off the market. If Prout asserts a claim against Denton for intentional infliction of emotional distress, Prout will |
| `enterprise-qst_0001` | `onyx-dot-app/EnterpriseRAG-Bench` | `dsid_ae068ee4aa9640159427cd941bef0238` | What are the default size limits for file uploads and total request size for the new multipart upload support on the OpenAI-compatible API endpoints? |
| `enterprise-qst_0301` | `onyx-dot-app/EnterpriseRAG-Bench` | `dsid_ca18eee975d34f4da7b1b880ea5ac271` | During the 2025-02-10 capacity incident, what two thresholds should trigger noisy-tenant detection in the runbook update, and how long were SLA targets breached? |
| `enterprise-qst_0341` | `onyx-dot-app/EnterpriseRAG-Bench` | `dsid_1980f45c3fb4455f943a2b030892ae90`, `dsid_49fa5cfd95624dbeb6eaa535f9959470` | For the Proxima Bank 429 spike after priority routing rollout, what caused the throttling and what temporary policy exception did we apply, and how do we verify it is not burning the enterprise route SLOs? |
| `enterprise-qst_0381` | `onyx-dot-app/EnterpriseRAG-Bench` | `dsid_d844cc30147b49c69ea5275b4993b571`, `dsid_865449ae95b044768f33773263bfeaad` | In the planned controlled failover game day on 2026-01-15 (Hosted API us-east → eu-west), what caused the routing automation to oscillate (flip/rollback), and what follow-up ticket and target ship date were created to fix the streaming disconnect/reconnect behavior clients saw during cross-region redirects? |
| `enterprise-qst_0431` | `onyx-dot-app/EnterpriseRAG-Bench` | `dsid_f6e3b7ad413142019dbb5a5fed07f548`, `dsid_840703a1cc37438a84e9beb68029d80b` | What is the procedure for an emergency rollback of a Serving Runtime release (Hosted and Dedicated)? |

## Rubric and pass bar

Each task is scored from the `ContextPackage` returned by `context_search`
with the `algorithmic_walk` strategy:

- **relevance** = `|ranked ∩ expected| / |ranked|` (0.0 when nothing is ranked).
- **completeness** = `|ranked ∩ expected| / |expected|`.
- **evidence_quality** = fraction of ranked documents whose provenance
  resolves to an existing file under the run's dataset corpus directory
  (0.0 when nothing is ranked).
- **answerability** = fraction of expected documents reachable in the package
  (present in `package.ranked_documents` or `package.nodes`) with resolving
  provenance.
- **unnecessary_context** = `len(ranked) - |ranked ∩ expected|`.
- **recall@1 / recall@5 / recall@20** = whether any expected document is in
  the top 1 / 5 / 20 of the ranked list.
- **passed** per task = `answerability == 1.0 and completeness == 1.0 and evidence_quality == 1.0`.
  Overall `passed` = every task passed.
- **model_call_count** must be 0.

Per-dataset aggregates are means over the dataset's tasks, plus the
nearest-rank latency p50/p95 of the `context_search` call.

### Zero-cost baselines

The same corpus and tasks are scored with two zero-cost baselines, reported
under `report["baselines"]`:

- **`bm25_full_text`**: BM25 (`k1=1.5`, `b=0.75`) over each document's full
  Markdown text (title + sections). Document tokens are
  `re.findall(r"\w+", text.casefold())`; question tokens use
  `re.findall(r'\w+', question.casefold())`, deduplicated, dropping tokens
  shorter than two characters. Top 20 by `(-score, doc_id)`. This baseline
  reads cold bodies.
- **`hot_label_keyword`**: word-boundary term matching over hot labels only
  (document label/locator plus `contains`-linked chunk labels/locators). Score
  is the number of distinct matching question terms; sort by
  `(-score, doc_id)`, cap 20. This mirrors the product's ranking rule without
  building a package.

For each baseline the report records per-dataset aggregates (`tasks`,
`relevance`, `completeness`, `recall_at_1`, `recall_at_5`, `recall_at_20`,
`unnecessary_context`, `latency_ms` p50/p95) and per-task `ranked_doc_ids`.
Baselines have no walked package, so evidence quality and answerability are
not scored for them. The BM25 index (document token counts and document
frequencies) is built once per dataset before timing; its `latency_ms` measures
the per-question ranking, like the product's per-question `context_search`
call after the graph is built.

## Run commands

Default suite (benchmark-marked heavy case is deselected by `addopts`):

```bash
uv run --extra dev pytest -q
```

Default human-usefulness tests (offline, includes the fixture baseline
comparison):

```bash
uv run --extra dev pytest tests/unit/test_human_usefulness_benchmark.py -q
```

Heavy `benchmark`-marked case (adds 1,500 no-term distractor documents per
dataset, 6,054 documents total; asserts the benchmark still passes and every
dataset's episodic latency p95 is under 1,000 ms):

```bash
uv run --extra dev pytest tests/unit/test_human_usefulness_benchmark.py -q -m benchmark -o addopts=''
```

System One hop choice uses the same driver with an optional `SystemOneAdapter`
(default remains `algorithmic_walk`):
- `run_human_usefulness_benchmark(..., adapter=adapter)`
- `run_open_rag_bench(..., adapter=adapter)`
- `measure_open_rag_bench_recall(..., adapter=adapter)`

Every benchmark driver calls the optional duck-typed `bind_graph(graph)` hook on
the adapter after compiling each corpus and before searching. `LayaSystemOneAdapter`
implements the hook, so live requests automatically carry readable criteria
(such as `file auth.py at src/auth.py (out contains)`) and a `current_node` with
`type`, `label`, and `source_path` instead of opaque node ids. Plain fake
adapters without the hook keep working unchanged, and `from_env(graph=...)` /
the constructor `graph=` remain valid for direct callers. The human-usefulness
driver rebinds the graph for each dataset so an adapter never retains another
dataset's graph.

The text-encoder router was observed to report its inference latency in the
`/v1/systemone` response headers (`X-Inference-Time-Ms`, and
`Server-Timing: inference;dur=<ms>`) rather than in the JSON body. The Laya
adapter reads those headers when the body has no `latency_ms`, so the profiler
trace shows the router's model time as `router_ms=` per call. A router that
sends neither valid header leaves `latency_ms` as `None`. See `PERF.md` for
details.

Live fixture run with the local text-encoder laya-router (set
`EPISODIC_LAYA_URL` and `EPISODIC_LAYA_API_KEY`):

```bash
EPISODIC_LAYA_URL=http://127.0.0.1:8100 \
EPISODIC_LAYA_API_KEY="$LAYA_API_KEY" \
uv run python - <<'PY'
from pathlib import Path
from benchmarks.human_usefulness import run_human_usefulness_benchmark
from benchmarks.open_rag_bench import run_open_rag_bench
from episodic.search.laya import LayaSystemOneAdapter

adapter = LayaSystemOneAdapter.from_env(timeout=30)
try:
    # The drivers bind each compiled dataset graph automatically.
    print(run_human_usefulness_benchmark(adapter=adapter))
    print(run_open_rag_bench(Path("tests/fixtures/open_rag_bench"), revision="fixture-v1", adapter=adapter))
finally:
    adapter.close()
PY
```

Measured effect of binding the compiled graph on the same text-first
laya-router (same machine, same fixtures):
- `documents=12`, `iterations=5`, `system_one_hop_choice`: unbound recall
  `0.667` → graph-bound recall `1.000`.
- `documents=3`, `iterations=5`: p50 `1,392.8 ms` → `615.5 ms`, timed calls
  `65` → `40`, recall `1.000` both.
- `documents=10_000`, `iterations=1`: recall `0.000` both (still blocked by
  the stop-score / choice-cap issues), p50 `699.4 ms` → `531.2 ms`, calls
  `4` both.

## Measured fixture results

Fresh run on the committed fixture (2026-12-30, macOS arm64, CPython 3.13.15).
The default run (no `work_dir`) uses the fixed work root
`<tempdir>/episodic-human-usefulness` under a cross-process lock, so rendered
paths, node ids, and tie-breaks are fixed: results and non-latency aggregates
are reproducible on one machine, while latency varies slightly between runs.
Episodic is the shipped `algorithmic_walk`; `evid.` is evidence quality;
`unnec.` is the mean unnecessary context.

### Episodic (`context_search`, `algorithmic_walk`)

| Dataset | Tasks | Docs | R@1 | R@5 | R@20 | Completeness | Evidence quality | Answerability | Unnec. | p50 ms | p95 ms |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `isaacus/legal-rag-bench` | 3 | 10 | 0.667 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 9.0 | 4.49 | 13.60 |
| `reglab/housing_qa` | 1 | 12 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 5.0 | 0.77 | 0.77 |
| `reglab/barexam_qa` | 2 | 16 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 12.5 | 2.48 | 3.03 |
| `onyx-dot-app/EnterpriseRAG-Bench` | 5 | 16 | 0.600 | 0.800 | 1.000 | 1.000 | 1.000 | 1.000 | 9.4 | 5.18 | 6.45 |

Overall: `passed = true`, `tasks = 11`, `documents = 54`, `model_call_count = 0`.
Every task has `answerability = 1.0`, `completeness = 1.0`,
`evidence_quality = 1.0`, and `recall_at_20 = true`.

### `bm25_full_text`

| Dataset | Tasks | R@1 | R@5 | R@20 | Completeness | Evidence quality | Relevance | Unnec. | p50 ms | p95 ms |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `isaacus/legal-rag-bench` | 3 | 1.000 | 1.000 | 1.000 | 1.000 | n/a (no package) | 0.100 | 9.0 | 0.07 | 0.11 |
| `reglab/housing_qa` | 1 | 1.000 | 1.000 | 1.000 | 1.000 | n/a (no package) | 0.083 | 11.0 | 0.03 | 0.03 |
| `reglab/barexam_qa` | 2 | 1.000 | 1.000 | 1.000 | 1.000 | n/a (no package) | 0.063 | 15.0 | 0.08 | 0.09 |
| `onyx-dot-app/EnterpriseRAG-Bench` | 5 | 1.000 | 1.000 | 1.000 | 1.000 | n/a (no package) | 0.100 | 14.4 | 0.11 | 0.16 |

### `hot_label_keyword`

| Dataset | Tasks | R@1 | R@5 | R@20 | Completeness | Evidence quality | Relevance | Unnec. | p50 ms | p95 ms |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `isaacus/legal-rag-bench` | 3 | 0.333 | 1.000 | 1.000 | 1.000 | n/a (no package) | 0.100 | 9.0 | 2.99 | 12.00 |
| `reglab/housing_qa` | 1 | 1.000 | 1.000 | 1.000 | 1.000 | n/a (no package) | 0.167 | 5.0 | 0.40 | 0.40 |
| `reglab/barexam_qa` | 2 | 1.000 | 1.000 | 1.000 | 1.000 | n/a (no package) | 0.074 | 12.5 | 1.71 | 2.03 |
| `onyx-dot-app/EnterpriseRAG-Bench` | 5 | 0.600 | 0.800 | 1.000 | 1.000 | n/a (no package) | 0.148 | 9.4 | 3.92 | 5.64 |

### What the fixture shows

- Both baselines find every expected document (`completeness = 1.0` on every
  dataset), because the fixture datasets have only 10–16 documents and the
  ranked cap is 20. Completeness on this tiny fixture is not evidence of good
  ranking.
- **BM25 full text orders better at rank 1**: per-dataset `recall_at_1` is
  `1.0/1.0/1.0/1.0` vs episodic's `0.667/1.0/1.0/0.6`. Episodic's hot-label
  ranking ties equal scores by path-fingerprinted node id; the fixed default
  work directory keeps that order reproducible on one machine, but rank-1
  values can vary across checkout paths while completeness does not.
- BM25 ranks more documents per dataset (unnecessary context
  9.0/11.0/15.0/14.4) than episodic (9.0/5.0/12.5/9.4).
- `hot_label_keyword` matches episodic's completeness, relevance, and
  unnecessary context on the fixture and ties by doc id rather than node id, so
  its Isaacus `recall_at_1` is `0.333` where episodic's is `0.667` (both have
  EnterpriseRAG `recall_at_1 = 0.6` and `recall_at_5 = 0.8`).
- Episodic's fixture latency p95 was at most 13.60 ms across the four datasets
  (13.60 / 0.77 / 3.03 / 6.45 ms), and the heavy case (6,054 documents total)
  asserts every dataset's episodic p95 stays under the 1,000 ms bar; in that
  run it stayed in the tens of milliseconds. Latency varies slightly between
  runs.

## System One hop choice runs

Run on 2026-12-31 (macOS arm64, CPython 3.13.15) against the local text-first
laya-router on `http://127.0.0.1:8100` (`/health`: `loaded:
["typed-decisions","multilingual","english"]`, `device: "mps"`). The adapter is
`LayaSystemOneAdapter.from_env(timeout=30)`; the run used the local router and no
live external service or model downloads. The ranking rule is shared with the
algorithmic walk, so completeness and recall@5/@20 match the algorithmic rows
above; equal-score tie breaks can shift rank-1 because this run used a separate
work directory. The walked package differs by strategy, which affects
answerability when an expected document is outside the ranked top 20.

| Dataset | Tasks | Docs | Model calls | p50 ms | p95 ms | R@1 | R@5 | R@20 | Passed |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `isaacus/legal-rag-bench` | 3 | 10 | 6 | 427.92 | 738.75 | 0.333 | 1.000 | 1.000 | true |
| `reglab/housing_qa` | 1 | 12 | 3 | 340.86 | 340.86 | 1.000 | 1.000 | 1.000 | true |
| `reglab/barexam_qa` | 2 | 16 | 8 | 588.97 | 1,406.63 | 1.000 | 1.000 | 1.000 | true |
| `onyx-dot-app/EnterpriseRAG-Bench` | 5 | 16 | 9 | 200.98 | 573.55 | 0.600 | 0.800 | 1.000 | true |

Overall: `strategy = "system_one_hop_choice"`, `passed = true`, `tasks = 11`,
`documents = 54`, `model_call_count = 26`, elapsed `5.24 s`. Every dataset has
`completeness = 1.0`, `evidence_quality = 1.0`, and `answerability = 1.0`.
The `model_call_count` is the sum of System One adapter calls across the four
fixed-task datasets; the local router’s per-call latency dominates this run.

Open RAG Bench committed fixture (`tests/fixtures/open_rag_bench`, 3 questions)
with the same adapter: `strategy = "system_one_hop_choice"`,
`mean_recall = 0.5`, 3 results, elapsed `1.25 s`. The fixture has only 3
documents, so the System One walk still resolves the same ranked document ids as
the algorithmic run.

Open RAG Bench recall measurement on the local full dataset copy (first 50
`source == "text"` questions and 50 extra papers, 98 documents total) with the
same adapter, run in a temporary work directory: `strategy =
"system_one_hop_choice"`, product recall@1/@5/@20 = `0.400 / 0.580 / 0.800`,
cold-text diagnostic = `0.640 / 0.840 / 1.000`, latency p50 `1,094.71 ms` and
p95 `1,597.58 ms`, elapsed `141.18 s`. The temporary work directory means node
ids (and equal-score tie breaks) can differ from the fixed-default Open RAG
Bench numbers above; the cold-text diagnostic is unchanged.

Full human-usefulness dataset copies (the same non-committed fixture directories
used for the full-slice algorithmic notes), with the live System One adapter:

| Full fixture | Tasks | Docs | Model calls | p50 ms | p95 ms | R@1 | R@5 | R@20 | Completeness | Answerability | Elapsed s | Passed |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `isaacus_full` | 100 | 2,761 | 110 | 754.11 | 1,369.80 | 0.010 | 0.070 | 0.120 | 0.120 | 0.120 | 122.92 | false |
| `housing_wyoming_full` | 99 | 15,777 | 115 | 1,660.72 | 3,771.23 | 0.020 | 0.051 | 0.061 | 0.061 | 0.061 | 291.43 | false |
| `enterprise_evidence_full` | 470 | 1,442 | 700 | 727.71 | 1,092.30 | 0.079 | 0.138 | 0.228 | 0.167 | 0.170 | 434.27 | false |

These are the same ranking rule and corpora as the full-slice algorithmic
measurements above: recall is essentially unchanged, while System One costs
model calls and latency. Answerability is lower than the algorithmic report on
these full copies because the System One walk follows fewer branches after the
model stops, so expected documents are often not in the walked package. The
85,677-document `barexam_full` copy was not run with System One in this pass
(its algorithmic p50 alone is 16.8 s per question over 117 tasks); the committed
barexam fixture run above covers the driver path.

## Full-slice measurements

The full datasets were measured locally and are not committed to the
repository. These are the observed ranked recall@1/5/20 figures from that run:

| Dataset (slice) | Episodic product | BM25 full text | BM25 title only | Other episodic notes |
|---|---:|---:|---:|---|
| Isaacus Legal RAG Bench — 4,876 passages, 100 questions | 0.03 / 0.04 / 0.07 | 0.20 / 0.32 / 0.43 | 0.03 / 0.08 / 0.15 | Questions are deliberately lexically dissimilar to the gold passage (dataset card). |
| HousingQA Wyoming — 15,777 statutes, 99 questions | 0.00 / 0.02 / 0.05 | 0.13 / 0.24 / 0.37 | — | Latency p50 713 ms, p95 1,754 ms on the full slice. |
| EnterpriseRAG-Bench — 262 docs (43 questions across 8 categories + 200 random noise docs) | 0.23 / 0.49 / 0.70 | 0.95 / 1.00 / 1.00 | 0.67 / 0.79 / 0.84 | All-expected@20 0.60; precision@5 0.130; p50 45 ms, p95 82 ms; expected docs in `package.nodes` 43/43. BM25 full text: all-expected@20 1.00, precision@5 0.288. |
| Bar Exam QA — 3,024 passages, 117 questions | 0.00 / 0.03 / 0.07 | — | — | — |

**Takeaway:** the current hot-label-only ranking rule has much lower lexical
recall than full-text BM25 on paraphrase-heavy legal and enterprise questions
(Isaacus 0.07 vs 0.43 @20, HousingQA Wyoming 0.05 vs 0.37 @20, EnterpriseRAG
0.70 vs 1.00 @20). At the same time, episodic costs zero model calls, reads
zero payloads during search, is deterministic, is scopeable by root id, and
returns typed graph edges plus provenance for each ranked document. The right
comparison is therefore not "BM25 replacement" but "cheap, scoped,
hot-structure context selection" versus flat full-text lexical retrieval.

## Applications and demos

Each demo below is tied to concrete fixture tasks and states what episodic
beats and where it loses.

### 1. EnterpriseRAG project-scoped cross-source evidence bundles

- **Fixture tasks:** `enterprise-qst_0001` (multipart upload limits, expected
  `dsid_ae068ee4aa9640159427cd941bef0238`), `enterprise-qst_0301` (capacity
  incident, expected `dsid_ca18eee975d34f4da7b1b880ea5ac271`), and the
  multi-document tasks `enterprise-qst_0341` (Proxima Bank 429 spike, expected
  `dsid_1980f45c3fb4455f943a2b030892ae90` +
  `dsid_49fa5cfd95624dbeb6eaa535f9959470`), `enterprise-qst_0381` (failover
  game day, expected `dsid_d844cc30147b49c69ea5275b4993b571` +
  `dsid_865449ae95b044768f33773263bfeaad`), and `enterprise-qst_0431` (emergency
  rollback, expected `dsid_f6e3b7ad413142019dbb5a5fed07f548` +
  `dsid_840703a1cc37438a84e9beb68029d80b`).
- **Demo:** ingest a project's Slack, Confluence, Jira, GitHub, and Drive
  documents into one graph, keep the project directory as the search root, and
  answer `project_related` / `constrained` / `completeness` questions. The
  `ContextPackage` returns ranked documents plus typed edges and provenance, so
  a harness can follow a ranked PR/description node to its linked runbook or
  ticket without loading every document body.
- **What it beats:** BM25 and hot-label keyword search return only flat ranked
  doc ids; on the fixture BM25 returns all 16 documents for every question
  (unnecessary context 14.4 vs episodic 9.4) and has no scoping, typed edges,
  or provenance. Episodic also costs zero model calls, zero payload reads, and
  is deterministic.
- **Where it loses:** on the full 262-document EnterpriseRAG slice BM25 full
  text is far better at recall@20 (1.00 vs 0.70), all-expected@20 (1.00 vs
  0.60), and precision@5 (0.288 vs 0.130). Hot labels miss details that appear
  only in the body, and paraphrase-heavy questions lose. This demo should use
  episodic for scoped, explainable candidate selection and an agent for final
  evidence judgement, not claim lexical-search dominance.

### 2. Victoria Criminal Charge Book section navigator (Isaacus)

- **Fixture tasks:** `isaacus-16` (good character evidence → `4-3-evidence-of-good-character`),
  `isaacus-17` (bad character evidence → `4-3-evidence-of-bad-character`),
  `isaacus-56` (manslaughter elements → `7-2-2-the-elements`).
- **Demo:** expose the Charge Book as a hot section graph (section → subsections
  → cross references). A judge/advocate asks a question, gets candidate section
  documents with provenance locators, and can walk `contains`/`references`
  edges to adjacent sections without reading full bodies up front.
- **What it beats:** exact section-title navigation is zero-cost,
  deterministic, and reads no payloads; on the fixture the expected document is
  found for all three tasks and evidence quality is 1.0.
- **Where it loses:** on the full 4,876-passage set episodic gets only 0.07
  recall@20 vs 0.43 for full-text BM25 (and 0.15 for title-only BM25).
  `isaacus-56` is a long fact pattern about a bar fight; its expected label is
  "7.2.2 The Elements", and the hot labels have little lexical overlap with
  "element" (singular), "manslaughter", or the case facts. The navigator is
  best at exact section lookup, not scenario matching.

### 3. State-scoped housing statute comparison (HousingQA)

- **Fixture task:** `housing-wy-inclement-weather` — "Does inclement weather
  postpone the execution of a writ of eviction?" expected doc `1074966`
  (WY Stat § 1-21-1013, Writ of Restitution; Execution and Return).
- **Demo:** scope the graph to one state's statutes, search a plain-language
  question, then compare the ranked statute with `contains`/`references`
  neighbours and cite the section locator from provenance. On the fixture
  episodic ranks the expected statute at rank 1 and returns 6 documents
  (unnecessary context 5) where BM25 returns 12 (unnecessary context 11).
- **What it beats:** root-id scoping to a state corpus and statute-level
  provenance/edges are product features the keyword baselines do not have; the
  expected statute is retrievable with zero model calls.
- **Where it loses:** on the full 15,777-statute Wyoming slice episodic reaches
  only 0.05 recall@20 vs 0.37 for BM25 full text, with p50 713 ms and p95
  1,754 ms. At full scale this is neither high-recall nor under the 1-second
  bar at p95; use it for scoped candidate generation or keep it for smaller
  state subsets.

### 4. Bar exam explainer (BarExamQA)

- **Fixture tasks:** `barexam-mbe_2624` (photo-lineup identification objection
  → `mbe_2624`), `barexam-mbe_2653` (IIED threat → `mbe_2653`).
- **Demo:** given an MBE-style question, find the supporting passage(s) in the
  hot graph, then hand the passage ids, provenance, and any linked concepts to
  an explainer that walks through the rule and answer choices. On the fixture
  episodic ranks the expected passage at rank 1 for both tasks with evidence
  quality 1.0 and zero model calls.
- **What it beats:** zero-cost, deterministic passage retrieval with file
  provenance, no embedding call, and no cold-body read during search.
- **Where it loses:** on the full 3,024-passage / 117-question set episodic
  reaches only 0.07 recall@20, so it is not a standalone bar-exam solver or
  reliable single-passage retriever. It is a cheap first-stage/explainer
  navigator whose candidates still need stronger retrieval (for example
  full-text BM25 or embeddings) and reasoning.
