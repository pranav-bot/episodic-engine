"""Fixed-task human usefulness benchmark scored against context search.

This script lives outside the shipped ``episodic`` package and is not imported by
the MCP server, CLI, or context search. It reads the committed fixture under
``tests/fixtures/human_usefulness/`` and never downloads datasets. By default it
uses ``algorithmic_walk`` and makes no model calls; passing a ``SystemOneAdapter``
runs System One hop choice instead.
"""

from __future__ import annotations

import json
import math
import re
import shutil
import string
import tempfile
import time
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from episodic.eval import ensure_eval_corpus
from episodic.graph import benchmark_runner_run_root, path_lock
from episodic.model.types import Provenance
from episodic.search.context import (
    ALGORITHMIC_WALK,
    SYSTEM_ONE_HOP_CHOICE,
    SystemOneAdapter,
    context_search,
)

DEFAULT_FIXTURE_DIR = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "human_usefulness"
_RUN_SUBDIR = "human_usefulness"
_DATASET_FIELDS = ("name", "url", "revision", "license", "corpus")
_BASELINE_DOCUMENT_CAP = 20
BM25_K1 = 1.5
BM25_B = 0.75
BASELINE_BM25_FULL_TEXT = "bm25_full_text"
BASELINE_HOT_LABEL_KEYWORD = "hot_label_keyword"
BASELINE_NAMES = (BASELINE_BM25_FULL_TEXT, BASELINE_HOT_LABEL_KEYWORD)


@dataclass(frozen=True)
class FixedTask:
    id: str
    dataset: str
    question: str
    relevant_doc_ids: tuple[str, ...]


@dataclass(frozen=True)
class TaskScore:
    id: str
    dataset: str
    question: str
    relevant_doc_ids: tuple[str, ...]
    ranked_doc_ids: tuple[str, ...]
    relevance: float
    completeness: float
    evidence_quality: float
    answerability: float
    unnecessary_context: int
    recall_at_1: bool
    recall_at_5: bool
    recall_at_20: bool
    passed: bool
    model_call_count: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "dataset": self.dataset,
            "question": self.question,
            "relevant_doc_ids": list(self.relevant_doc_ids),
            "ranked_doc_ids": list(self.ranked_doc_ids),
            "relevance": self.relevance,
            "completeness": self.completeness,
            "evidence_quality": self.evidence_quality,
            "answerability": self.answerability,
            "unnecessary_context": self.unnecessary_context,
            "recall_at_1": self.recall_at_1,
            "recall_at_5": self.recall_at_5,
            "recall_at_20": self.recall_at_20,
            "passed": self.passed,
            "model_call_count": self.model_call_count,
        }


@dataclass(frozen=True)
class BaselineScore:
    id: str
    dataset: str
    relevant_doc_ids: tuple[str, ...]
    ranked_doc_ids: tuple[str, ...]
    relevance: float
    completeness: float
    recall_at_1: bool
    recall_at_5: bool
    recall_at_20: bool
    unnecessary_context: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "dataset": self.dataset,
            "relevant_doc_ids": list(self.relevant_doc_ids),
            "ranked_doc_ids": list(self.ranked_doc_ids),
            "relevance": self.relevance,
            "completeness": self.completeness,
            "recall_at_1": self.recall_at_1,
            "recall_at_5": self.recall_at_5,
            "recall_at_20": self.recall_at_20,
            "unnecessary_context": self.unnecessary_context,
        }


@dataclass(frozen=True)
class _Fixture:
    root: Path
    datasets: dict[str, dict[str, str]]
    tasks: tuple[FixedTask, ...]


@dataclass(frozen=True)
class _RankMetrics:
    matched: int
    relevance: float
    completeness: float
    recall_at_1: bool
    recall_at_5: bool
    recall_at_20: bool
    unnecessary_context: int


@dataclass(frozen=True)
class _Bm25Index:
    """Tokenized documents, built once per corpus so each question scores only."""

    counts: dict[str, Counter[str]]
    lengths: dict[str, int]
    document_frequency: dict[str, int]
    average_length: float

    def rank(self, question: str, *, limit: int = _BASELINE_DOCUMENT_CAP) -> list[str]:
        terms = _bm25_question_terms(question)
        if not terms or limit <= 0 or not self.counts or self.average_length <= 0.0:
            return []
        doc_count = len(self.counts)
        idf = {}
        for term in terms:
            count = self.document_frequency.get(term, 0)
            if count:
                idf[term] = math.log(1.0 + (doc_count - count + 0.5) / (count + 0.5))
        scored: list[tuple[float, str]] = []
        for doc_id, counts in self.counts.items():
            length = self.lengths[doc_id]
            if length == 0:
                continue
            score = 0.0
            for term, term_idf in idf.items():
                frequency = counts.get(term, 0)
                if frequency == 0:
                    continue
                denominator = frequency + BM25_K1 * (
                    1.0 - BM25_B + BM25_B * length / self.average_length
                )
                score += term_idf * (frequency * (BM25_K1 + 1.0)) / denominator
            if score > 0.0:
                scored.append((score, doc_id))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return [doc_id for _score, doc_id in scored[:limit]]


def _bm25_index(documents: Mapping[str, str]) -> _Bm25Index:
    counts: dict[str, Counter[str]] = {}
    lengths: dict[str, int] = {}
    document_frequency: dict[str, int] = {}
    for doc_id, text in documents.items():
        tokens = re.findall(r"\w+", text.casefold())
        counts[doc_id] = Counter(tokens)
        lengths[doc_id] = len(tokens)
        for token in counts[doc_id]:
            document_frequency[token] = document_frequency.get(token, 0) + 1
    average_length = (
        sum(lengths.values()) / len(lengths) if lengths else 0.0
    )
    return _Bm25Index(
        counts=counts,
        lengths=lengths,
        document_frequency=document_frequency,
        average_length=average_length,
    )


def bm25_full_text(
    documents: Mapping[str, str],
    question: str,
    *,
    limit: int = _BASELINE_DOCUMENT_CAP,
) -> list[str]:
    """Rank document ids with BM25 (k1=1.5, b=0.75) over full Markdown text.

    Document tokens are ``re.findall(r"\\w+", text.casefold())``; question tokens
    are ``re.findall(r"\\w+", question.casefold())``, deduplicated in order and
    dropping tokens shorter than two characters. Ties sort by ascending document
    id.
    """
    if not documents:
        return []
    return _bm25_index(documents).rank(question, limit=limit)


def hot_label_keyword(
    labels: Mapping[str, str | Iterable[str]],
    question: str,
    *,
    limit: int = _BASELINE_DOCUMENT_CAP,
) -> list[str]:
    """Rank document ids by word-boundary matching over hot label text only.

    ``labels`` maps each document id to its hot label/locator text (or an
    iterable of them). The score is the number of distinct question terms that
    match, using the same term rule as ``episodic.search.context``; ties sort
    by ascending document id and the result is capped at ``limit``.
    """
    terms = _question_terms(question)
    if not terms or limit <= 0:
        return []
    patterns = tuple(re.compile(rf"(?<!\w){re.escape(term)}(?!\w)") for term in terms)
    scored: list[tuple[int, str]] = []
    for doc_id, raw_labels in labels.items():
        texts = (raw_labels,) if isinstance(raw_labels, str) else tuple(raw_labels)
        folded = tuple(str(text).casefold() for text in texts)
        score = sum(1 for pattern in patterns if any(pattern.search(text) for text in folded))
        if score > 0:
            scored.append((score, doc_id))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [doc_id for _score, doc_id in scored[:limit]]


def _question_terms(question: str) -> tuple[str, ...]:
    # Mirrors episodic.search.context._question_terms so the hot-label baseline
    # uses the product's term rule.
    stripped = (term.strip(string.punctuation) for term in question.casefold().split())
    return tuple(term for term in dict.fromkeys(stripped) if len(term) >= 2)


def _bm25_question_terms(question: str) -> tuple[str, ...]:
    # Mirrors the document tokenizer so hyphen/slash compounds like
    # "openai-compatible" or "flip/rollback" become matchable tokens.
    tokens = re.findall(r"\w+", question.casefold())
    return tuple(token for token in dict.fromkeys(tokens) if len(token) >= 2)


def _document_hot_texts(graph: Any, document_id: str) -> tuple[str, ...]:
    node = graph.nodes[document_id]
    texts = [node.label]
    if node.provenance_ref.locator is not None:
        texts.append(node.provenance_ref.locator)
    for chunk_id in graph.neighbors(document_id, edge_type="contains", direction="out"):
        chunk = graph.nodes[chunk_id]
        if chunk.type != "chunk":
            continue
        texts.append(chunk.label)
        if chunk.provenance_ref.locator is not None:
            texts.append(chunk.provenance_ref.locator)
    return tuple(text for text in texts if text)


def load_fixed_tasks(fixture_dir: Path = DEFAULT_FIXTURE_DIR) -> tuple[FixedTask, ...]:
    """Load the fixed tasks from ``fixture_dir/tasks.json``."""
    return _load_fixture(fixture_dir).tasks


def run_human_usefulness_benchmark(
    fixture_dir: Path = DEFAULT_FIXTURE_DIR,
    *,
    work_dir: Path | None = None,
    adapter: SystemOneAdapter | None = None,
) -> dict[str, Any]:
    """Run every fixed task through context search and score the rubric.

    Without an ``adapter`` the search uses the algorithmic walk and makes no
    model calls. With a ``SystemOneAdapter`` every task uses System One hop
    choice with that adapter, and the report records the strategy used.

    When ``work_dir`` is omitted, the run uses the fixed root
    ``<tempdir>/episodic-human-usefulness`` under a cross-process
    ``episodic.graph.path_lock`` and removes ``human_usefulness`` under that
    root afterwards. Document and chunk node ids fingerprint the rendered
    Markdown path, and ranking breaks equal-score ties by node id, so a fixed
    default root keeps node ids, tie-breaks, and recall reproducible on one
    machine. When ``work_dir`` is provided, the caller owns the artifacts there
    and the ``human_usefulness`` subdirectory is still replaced on each run;
    runs on the same ``work_dir`` are serialized by the same lock.
    """
    fixture = _load_fixture(fixture_dir)
    if work_dir is None:
        work_root = Path(tempfile.gettempdir()) / "episodic-human-usefulness"
    else:
        work_root = Path(work_dir)
    run_root = _runner_run_root(work_root)
    with path_lock(work_root):
        try:
            return _run_benchmark(fixture, work_root=work_root, adapter=adapter)
        finally:
            if work_dir is None:
                shutil.rmtree(run_root, ignore_errors=True)


def _load_fixture(fixture_dir: Path) -> _Fixture:
    root = Path(fixture_dir).resolve()
    tasks_path = root / "tasks.json"
    if not tasks_path.is_file():
        raise FileNotFoundError(f"human usefulness tasks file not found: {tasks_path}")
    try:
        text = tasks_path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"human usefulness tasks.json is not valid UTF-8: {tasks_path}") from exc
    if not text.strip():
        raise ValueError(f"human usefulness tasks.json is empty: {tasks_path}")
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"human usefulness tasks.json is not valid JSON: {tasks_path}") from exc
    if not isinstance(raw, dict) or raw.get("version") != 1:
        raise ValueError("human usefulness tasks.json version must be 1")
    datasets = _parse_datasets(raw.get("datasets"))
    raw_tasks = raw.get("tasks")
    if not isinstance(raw_tasks, list) or not raw_tasks:
        raise ValueError("human usefulness tasks.json tasks must be a non-empty list")
    tasks: list[FixedTask] = []
    seen_ids: set[str] = set()
    for item in raw_tasks:
        task = _parse_task(item, datasets)
        if task.id in seen_ids:
            raise ValueError(f"human usefulness tasks repeat task id: {task.id}")
        seen_ids.add(task.id)
        tasks.append(task)
    return _Fixture(root=root, datasets=datasets, tasks=tuple(tasks))


def _parse_datasets(raw: Any) -> dict[str, dict[str, str]]:
    if not isinstance(raw, dict) or not raw:
        raise ValueError("human usefulness tasks.json needs a datasets object")
    datasets: dict[str, dict[str, str]] = {}
    for dataset, metadata in raw.items():
        if not isinstance(dataset, str) or not dataset.strip():
            raise ValueError("human usefulness dataset id must be a non-empty string")
        if not isinstance(metadata, dict):
            raise ValueError(f"human usefulness dataset metadata must be an object: {dataset}")
        parsed: dict[str, str] = {}
        for field in _DATASET_FIELDS:
            value = metadata.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"human usefulness dataset {dataset} needs a {field} string")
            parsed[field] = value
        corpus = parsed["corpus"]
        if (
            "/" in corpus
            or "\\" in corpus
            or corpus in {".", ".."}
            or Path(corpus).name != corpus
        ):
            raise ValueError(f"human usefulness dataset {dataset} corpus must be one directory name")
        datasets[dataset] = parsed
    return datasets


def _parse_task(raw: Any, datasets: Mapping[str, dict[str, str]]) -> FixedTask:
    if not isinstance(raw, dict):
        raise ValueError("human usefulness task must be an object")
    task_id = raw.get("id")
    if not isinstance(task_id, str) or not task_id.strip():
        raise ValueError("human usefulness task id must be a non-empty string")
    dataset = raw.get("dataset")
    if not isinstance(dataset, str) or dataset not in datasets:
        raise ValueError(f"human usefulness task {task_id} names an unknown dataset: {dataset!r}")
    question = raw.get("question")
    if not isinstance(question, str) or not question.strip():
        raise ValueError(f"human usefulness task {task_id} needs a question string")
    relevant = raw.get("relevant_doc_ids")
    if not isinstance(relevant, list) or not relevant:
        raise ValueError(f"human usefulness task {task_id} needs relevant_doc_ids")
    doc_ids: list[str] = []
    for item in relevant:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"human usefulness task {task_id} relevant_doc_ids must be strings")
        if item in doc_ids:
            raise ValueError(f"human usefulness task {task_id} repeats relevant doc id: {item}")
        doc_ids.append(item)
    source_relevant = raw.get("source_relevant_ids")
    if not isinstance(source_relevant, list) or not source_relevant:
        raise ValueError(f"human usefulness task {task_id} needs source_relevant_ids")
    for item in source_relevant:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(
                f"human usefulness task {task_id} source_relevant_ids must be non-empty strings"
            )
    return FixedTask(
        id=task_id,
        dataset=dataset,
        question=question,
        relevant_doc_ids=tuple(doc_ids),
    )


def _runner_run_root(work_root: Path) -> Path:
    return benchmark_runner_run_root(work_root, _RUN_SUBDIR, label="human usefulness")


def _run_benchmark(
    fixture: _Fixture,
    *,
    work_root: Path,
    adapter: SystemOneAdapter | None,
) -> dict[str, Any]:
    run_root = _runner_run_root(work_root)
    if (
        run_root == fixture.root
        or fixture.root.is_relative_to(run_root)
        or run_root.is_relative_to(fixture.root)
    ):
        raise ValueError("Human usefulness work_dir must not overlap the fixture directory")
    if run_root.exists():
        shutil.rmtree(run_root)
    strategy = SYSTEM_ONE_HOP_CHOICE if adapter is not None else ALGORITHMIC_WALK

    dataset_order = list(dict.fromkeys(task.dataset for task in fixture.tasks))
    results: list[TaskScore] = []
    aggregates: dict[str, dict[str, Any]] = {}
    baseline_scores: dict[str, list[BaselineScore]] = {name: [] for name in BASELINE_NAMES}
    baseline_aggregates: dict[str, dict[str, dict[str, Any]]] = {
        name: {} for name in BASELINE_NAMES
    }
    documents_total = 0
    for dataset in dataset_order:
        metadata = fixture.datasets[dataset]
        slug = metadata["corpus"]
        fixture_corpus_dir = (fixture.root / "corpus" / slug).resolve()
        if not fixture_corpus_dir.is_dir():
            raise FileNotFoundError(f"human usefulness corpus directory not found: {fixture_corpus_dir}")
        fixture_files = sorted(fixture_corpus_dir.glob("*.md"))
        if not fixture_files:
            raise ValueError(f"human usefulness corpus has no documents: {fixture_corpus_dir}")
        doc_ids = [path.stem for path in fixture_files]
        if len(set(doc_ids)) != len(doc_ids):
            raise ValueError(f"human usefulness corpus repeats a document id: {fixture_corpus_dir}")
        dataset_tasks = [task for task in fixture.tasks if task.dataset == dataset]
        known_docs = set(doc_ids)
        for task in dataset_tasks:
            for doc_id in task.relevant_doc_ids:
                if doc_id not in known_docs:
                    raise ValueError(
                        f"human usefulness task {task.id} names a missing document: {doc_id}"
                    )

        dataset_run_dir = run_root / slug
        run_corpus_dir = (dataset_run_dir / "corpus").resolve()
        run_corpus_dir.mkdir(parents=True, exist_ok=True)
        for source in fixture_files:
            shutil.copy2(source, run_corpus_dir / source.name)
        manifest = {
            "version": 1,
            "tasks": [
                {"id": path.stem, "sources": [{"filename": path.name}]}
                for path in fixture_files
            ],
        }
        corpus = ensure_eval_corpus(
            run_corpus_dir,
            manifest,
            versions_dir=dataset_run_dir / "versions",
        )
        node_to_doc_id: dict[str, str] = {}
        doc_to_node_id: dict[str, str] = {}
        doc_filenames: dict[str, str] = {}
        for resolved_task in corpus.tasks:
            for source in resolved_task.sources:
                doc_filenames[resolved_task.id] = source.filename
                for node_id in source.node_ids:
                    node_to_doc_id[node_id] = resolved_task.id
                    doc_to_node_id.setdefault(resolved_task.id, node_id)
        for doc_id in doc_ids:
            if doc_id not in doc_filenames or doc_id not in doc_to_node_id:
                raise ValueError(f"human usefulness document did not resolve: {doc_id}")

        doc_texts = {
            path.stem: path.read_text(encoding="utf-8") for path in fixture_files
        }
        doc_hot_texts = {
            doc_id: _document_hot_texts(corpus.graph, doc_to_node_id[doc_id])
            for doc_id in doc_ids
        }

        latencies: list[float] = []
        dataset_scores: list[TaskScore] = []
        bm25 = _bm25_index(doc_texts)
        baseline_rankers = {
            BASELINE_BM25_FULL_TEXT: lambda task: bm25.rank(task.question),
            BASELINE_HOT_LABEL_KEYWORD: lambda task: hot_label_keyword(doc_hot_texts, task.question),
        }
        dataset_baseline_scores: dict[str, list[BaselineScore]] = {
            name: [] for name in BASELINE_NAMES
        }
        dataset_baseline_latencies: dict[str, list[float]] = {
            name: [] for name in BASELINE_NAMES
        }
        for task in dataset_tasks:
            started = time.perf_counter()
            package = context_search(
                corpus.graph,
                corpus.root_id,
                task.question,
                strategy=strategy,
                adapter=adapter,
            )
            latency_ms = (time.perf_counter() - started) * 1000.0
            latencies.append(latency_ms)
            score = _score_task(
                task,
                package,
                node_to_doc_id=node_to_doc_id,
                doc_filenames=doc_filenames,
                run_corpus_dir=run_corpus_dir,
                fixture_corpus_dir=fixture_corpus_dir,
            )
            dataset_scores.append(score)
            results.append(score)
            for name in BASELINE_NAMES:
                baseline_started = time.perf_counter()
                ranked = baseline_rankers[name](task)
                baseline_latency_ms = (time.perf_counter() - baseline_started) * 1000.0
                baseline_score = _score_baseline(task, ranked)
                dataset_baseline_scores[name].append(baseline_score)
                dataset_baseline_latencies[name].append(baseline_latency_ms)
                baseline_scores[name].append(baseline_score)
        documents_total += len(fixture_files)
        aggregates[dataset] = _aggregate(dataset_scores, documents=len(fixture_files), latencies=latencies)
        for name in BASELINE_NAMES:
            baseline_aggregates[name][dataset] = _aggregate_baseline(
                dataset_baseline_scores[name],
                latencies=dataset_baseline_latencies[name],
            )

    return {
        "version": 1,
        "strategy": strategy,
        "passed": bool(results) and all(score.passed for score in results),
        "tasks": len(results),
        "documents": documents_total,
        "model_call_count": sum(score.model_call_count for score in results),
        "datasets": {
            dataset: dict(fixture.datasets[dataset]) for dataset in dataset_order
        },
        "aggregates": aggregates,
        "results": [score.as_dict() for score in results],
        "baselines": {
            name: {
                "aggregates": baseline_aggregates[name],
                "results": [score.as_dict() for score in baseline_scores[name]],
            }
            for name in BASELINE_NAMES
        },
    }


def _score_task(
    task: FixedTask,
    package: Any,
    *,
    node_to_doc_id: Mapping[str, str],
    doc_filenames: Mapping[str, str],
    run_corpus_dir: Path,
    fixture_corpus_dir: Path,
) -> TaskScore:
    ranked_doc_ids: list[str] = []
    ranked_provenance: dict[str, Provenance] = {}
    for ranked in package.ranked_documents:
        doc_id = node_to_doc_id.get(ranked.id)
        if doc_id is None:
            raise ValueError(f"ranked document is not a fixture document: {ranked.id}")
        ranked_doc_ids.append(doc_id)
        ranked_provenance[doc_id] = ranked.provenance

    expected = task.relevant_doc_ids
    metrics = _rank_metrics(expected, ranked_doc_ids)

    resolved_ranked = sum(
        1
        for doc_id in ranked_doc_ids
        if _provenance_resolves(
            ranked_provenance[doc_id],
            doc_id,
            doc_filenames,
            run_corpus_dir,
            fixture_corpus_dir,
        )
    )
    evidence_quality = resolved_ranked / len(ranked_doc_ids) if ranked_doc_ids else 0.0

    reachable: dict[str, Provenance] = {}
    for node in package.nodes:
        doc_id = node_to_doc_id.get(node.id)
        if doc_id is not None:
            reachable[doc_id] = node.provenance_ref
    for doc_id, provenance in ranked_provenance.items():
        reachable.setdefault(doc_id, provenance)
    answerable = sum(
        1
        for doc_id in expected
        if doc_id in reachable
        and _provenance_resolves(
            reachable[doc_id],
            doc_id,
            doc_filenames,
            run_corpus_dir,
            fixture_corpus_dir,
        )
    )
    answerability = answerable / len(expected)

    passed = answerability == 1.0 and metrics.completeness == 1.0 and evidence_quality == 1.0
    return TaskScore(
        id=task.id,
        dataset=task.dataset,
        question=task.question,
        relevant_doc_ids=expected,
        ranked_doc_ids=tuple(ranked_doc_ids),
        relevance=metrics.relevance,
        completeness=metrics.completeness,
        evidence_quality=evidence_quality,
        answerability=answerability,
        unnecessary_context=metrics.unnecessary_context,
        recall_at_1=metrics.recall_at_1,
        recall_at_5=metrics.recall_at_5,
        recall_at_20=metrics.recall_at_20,
        passed=passed,
        model_call_count=package.model_call_count,
    )


def _rank_metrics(expected_doc_ids: Iterable[str], ranked_doc_ids: list[str]) -> _RankMetrics:
    expected_set = set(expected_doc_ids)
    ranked_set = set(ranked_doc_ids)
    matched = len(ranked_set & expected_set)
    return _RankMetrics(
        matched=matched,
        relevance=matched / len(ranked_doc_ids) if ranked_doc_ids else 0.0,
        completeness=matched / len(expected_set),
        recall_at_1=any(doc_id in expected_set for doc_id in ranked_doc_ids[:1]),
        recall_at_5=any(doc_id in expected_set for doc_id in ranked_doc_ids[:5]),
        recall_at_20=any(doc_id in expected_set for doc_id in ranked_doc_ids[:20]),
        unnecessary_context=len(ranked_doc_ids) - matched,
    )


def _provenance_resolves(
    provenance: Provenance,
    doc_id: str,
    doc_filenames: Mapping[str, str],
    run_corpus_dir: Path,
    fixture_corpus_dir: Path,
) -> bool:
    source_path = provenance.source_path
    if not isinstance(source_path, str) or not source_path.strip():
        return False
    filename = doc_filenames.get(doc_id)
    if not filename:
        return False
    try:
        resolved = Path(source_path).resolve()
    except (OSError, RuntimeError):
        return False
    if not resolved.is_file():
        return False
    if not resolved.is_relative_to(run_corpus_dir):
        return False
    if resolved.name != filename:
        return False
    return (fixture_corpus_dir / filename).is_file()


def _score_baseline(task: FixedTask, ranked_doc_ids: list[str]) -> BaselineScore:
    expected = task.relevant_doc_ids
    metrics = _rank_metrics(expected, ranked_doc_ids)
    return BaselineScore(
        id=task.id,
        dataset=task.dataset,
        relevant_doc_ids=expected,
        ranked_doc_ids=tuple(ranked_doc_ids),
        relevance=metrics.relevance,
        completeness=metrics.completeness,
        recall_at_1=metrics.recall_at_1,
        recall_at_5=metrics.recall_at_5,
        recall_at_20=metrics.recall_at_20,
        unnecessary_context=metrics.unnecessary_context,
    )


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _ranking_aggregates(scores: list[TaskScore] | list[BaselineScore]) -> dict[str, Any]:
    return {
        "relevance": _mean([score.relevance for score in scores]),
        "completeness": _mean([score.completeness for score in scores]),
        "recall_at_1": _mean([1.0 if score.recall_at_1 else 0.0 for score in scores]),
        "recall_at_5": _mean([1.0 if score.recall_at_5 else 0.0 for score in scores]),
        "recall_at_20": _mean([1.0 if score.recall_at_20 else 0.0 for score in scores]),
        "unnecessary_context": _mean([float(score.unnecessary_context) for score in scores]),
    }


def _latency_summary(latencies: list[float]) -> dict[str, float]:
    return {
        "p50": _percentile(latencies, 50),
        "p95": _percentile(latencies, 95),
    }


def _aggregate_baseline(
    scores: list[BaselineScore],
    *,
    latencies: list[float],
) -> dict[str, Any]:
    return {
        "tasks": len(scores),
        **_ranking_aggregates(scores),
        "latency_ms": _latency_summary(latencies),
    }


def _aggregate(
    scores: list[TaskScore],
    *,
    documents: int,
    latencies: list[float],
) -> dict[str, Any]:
    return {
        "documents": documents,
        "tasks": len(scores),
        **_ranking_aggregates(scores),
        "evidence_quality": _mean([score.evidence_quality for score in scores]),
        "answerability": _mean([score.answerability for score in scores]),
        "passed": bool(scores) and all(score.passed for score in scores),
        "model_call_count": sum(score.model_call_count for score in scores),
        "latency_ms": _latency_summary(latencies),
    }


def _percentile(samples: list[float], percent: int) -> float:
    if not samples:
        return 0.0
    ordered = sorted(samples)
    index = min(len(ordered) - 1, max(0, math.ceil(percent / 100 * len(ordered)) - 1))
    return ordered[index]
