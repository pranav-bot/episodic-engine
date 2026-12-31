"""Reference Open RAG Bench driver: score context search recall from ranked documents.

This script lives outside the shipped ``episodic`` package and is not imported by
the MCP server, CLI, or context search. It consumes a local Open RAG Bench slice
(``queries.json``, ``qrels.json``, ``corpus/``) and never downloads the dataset.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import string
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from episodic.eval import ensure_eval_corpus
from episodic.graph import benchmark_runner_run_root, path_lock
from episodic.model.document import load_graph
from episodic.search.context import (
    ALGORITHMIC_WALK,
    SYSTEM_ONE_HOP_CHOICE,
    SystemOneAdapter,
    context_search,
)

DATASET_NAME = "vectara/open_ragbench"
OPEN_RAG_BENCH_DIR_ENV = "EPISODIC_OPEN_RAG_BENCH_DIR"
OPEN_RAG_BENCH_REVISION_ENV = "EPISODIC_OPEN_RAG_BENCH_REVISION"
OPEN_RAG_BENCH_LIMIT_ENV = "EPISODIC_OPEN_RAG_BENCH_LIMIT"
_SLICE_SUBDIR = ("pdf", "arxiv")
_LIMIT_ERROR = "Open RAG Bench limit must be a positive integer"
_QUESTION_COUNT_ERROR = "Open RAG Bench question count must be a positive integer"
_EXTRA_DOCUMENT_COUNT_ERROR = "Open RAG Bench extra document count must be a positive integer"
_RECALL_CUTOFFS = (1, 5, 20)


@dataclass(frozen=True)
class OpenRagBenchEnv:
    dataset_dir: Path | None
    revision: str | None
    limit: int | None


def resolve_open_rag_bench_env() -> OpenRagBenchEnv:
    """Resolve the opt-in local dataset directory, revision, and limit from the environment."""
    raw_dir = (os.environ.get(OPEN_RAG_BENCH_DIR_ENV) or "").strip()
    raw_revision = (os.environ.get(OPEN_RAG_BENCH_REVISION_ENV) or "").strip()
    raw_limit = (os.environ.get(OPEN_RAG_BENCH_LIMIT_ENV) or "").strip()
    dataset_dir = Path(raw_dir).expanduser() if raw_dir else None
    revision = raw_revision or None
    limit: int | None = None
    if raw_limit:
        try:
            limit = int(raw_limit)
        except ValueError as exc:
            raise ValueError(_LIMIT_ERROR) from exc
        if limit <= 0:
            raise ValueError(_LIMIT_ERROR)
    return OpenRagBenchEnv(dataset_dir=dataset_dir, revision=revision, limit=limit)


@dataclass(frozen=True)
class OpenRagSection:
    text: str
    tables: tuple[str, ...] = ()


@dataclass(frozen=True)
class OpenRagDocument:
    id: str
    title: str
    sections: tuple[OpenRagSection, ...]


@dataclass(frozen=True)
class OpenRagQuestion:
    id: str
    question: str
    relevant_doc_ids: tuple[str, ...]


@dataclass(frozen=True)
class OpenRagSlice:
    questions: tuple[OpenRagQuestion, ...]
    documents: tuple[OpenRagDocument, ...]


def load_open_rag_slice(dataset_dir: Path) -> OpenRagSlice:
    """Load a local Open RAG Bench slice or a dataset root holding ``pdf/arxiv/``."""
    root = _resolve_slice_root(Path(dataset_dir))
    queries_path = root / "queries.json"
    qrels_path = root / "qrels.json"
    queries_raw = _read_json(queries_path, "queries.json")
    qrels_raw = _read_json(qrels_path, "qrels.json")
    corpus_dir = _require_corpus_dir(root)
    qrels = _normalize_qrels(qrels_raw)
    _validate_queries_document_ids(queries_raw, corpus_dir=corpus_dir)
    _validate_qrels_document_paths(corpus_dir, qrels)
    questions = _parse_questions(queries_raw, qrels)
    documents = _parse_corpus(corpus_dir)
    return OpenRagSlice(questions=questions, documents=documents)


def render_document_markdown(document: OpenRagDocument) -> str:
    """Render one corpus document to Markdown on disk; images are never decoded."""
    parts = [f"# {document.title}"]
    for section in document.sections:
        text = section.text.strip()
        if text:
            parts.append(text)
        for table in section.tables:
            table_text = table.strip()
            if table_text:
                parts.append(table_text)
    return "\n\n".join(parts) + "\n"


def run_open_rag_bench(
    dataset_dir: Path,
    *,
    revision: str | None = None,
    work_dir: Path | None = None,
    limit: int | None = None,
    adapter: SystemOneAdapter | None = None,
) -> dict[str, Any]:
    """Build a context graph from a slice, score context search recall, return a report.

    Without an ``adapter`` the search uses the algorithmic walk and makes no
    model calls. With a ``SystemOneAdapter`` every search uses System One hop
    choice.
    """
    if revision is not None and not isinstance(revision, str):
        raise ValueError("Open RAG Bench revision must be a string")
    if limit is not None and (
        isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0
    ):
        raise ValueError(_LIMIT_ERROR)
    resolved_revision = revision
    if resolved_revision is None:
        resolved_revision = resolve_open_rag_bench_env().revision or "unknown"
    temporary: tempfile.TemporaryDirectory[str] | None = None
    if work_dir is None:
        temporary = tempfile.TemporaryDirectory(prefix="episodic-open-rag-bench-")
        resolved_work_dir = Path(temporary.name)
    else:
        resolved_work_dir = Path(work_dir)
    try:
        return _run_benchmark(
            Path(dataset_dir),
            revision=resolved_revision,
            work_dir=resolved_work_dir,
            limit=limit,
            adapter=adapter,
        )
    finally:
        if temporary is not None:
            temporary.cleanup()


def measure_open_rag_bench_recall(
    dataset_dir: Path,
    *,
    revision: str | None = None,
    work_dir: Path | None = None,
    question_count: int = 50,
    extra_document_count: int = 50,
    adapter: SystemOneAdapter | None = None,
) -> dict[str, Any]:
    """Measure product and cold-text recall plus search latency on an Open RAG Bench slice.

    Without an ``adapter`` the search uses the algorithmic walk and makes no
    model calls. With a ``SystemOneAdapter`` every search uses System One hop
    choice.
    """
    if revision is not None and not isinstance(revision, str):
        raise ValueError("Open RAG Bench revision must be a string")
    _require_positive_int(question_count, _QUESTION_COUNT_ERROR)
    _require_positive_int(extra_document_count, _EXTRA_DOCUMENT_COUNT_ERROR)
    resolved_revision = revision
    if resolved_revision is None:
        resolved_revision = resolve_open_rag_bench_env().revision or "unknown"
    # Document and chunk node ids fingerprint the rendered Markdown path, and
    # ranking breaks equal-score ties by node id. A fixed default work directory
    # keeps those ids (and therefore recall) stable across runs on the same machine.
    if work_dir is None:
        resolved_work_dir = Path(tempfile.gettempdir()) / "episodic-open-rag-bench-recall"
        owns_work_dir = True
    else:
        resolved_work_dir = Path(work_dir)
        owns_work_dir = False
    run_root = _runner_run_root(resolved_work_dir)
    with path_lock(resolved_work_dir):
        try:
            return _measure_recall(
                Path(dataset_dir),
                revision=resolved_revision,
                work_dir=resolved_work_dir,
                question_count=question_count,
                extra_document_count=extra_document_count,
                adapter=adapter,
            )
        finally:
            if owns_work_dir:
                shutil.rmtree(run_root, ignore_errors=True)


def _search_strategy(adapter: SystemOneAdapter | None) -> str:
    return SYSTEM_ONE_HOP_CHOICE if adapter is not None else ALGORITHMIC_WALK


def _require_positive_int(value: Any, message: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(message)


def _run_benchmark(
    dataset_dir: Path,
    *,
    revision: str,
    work_dir: Path,
    limit: int | None,
    adapter: SystemOneAdapter | None,
) -> dict[str, Any]:
    slice_ = load_open_rag_slice(dataset_dir)
    questions = slice_.questions[:limit] if limit is not None else slice_.questions
    slice_root = _resolve_slice_root(dataset_dir)
    run_root = _prepare_run_root(work_dir, slice_root)
    corpus, node_to_doc_id = _build_eval_corpus(run_root, slice_.documents)
    strategy = _search_strategy(adapter)

    results: list[dict[str, Any]] = []
    for question in questions:
        package = context_search(
            corpus.graph,
            corpus.root_id,
            question.question,
            strategy=strategy,
            adapter=adapter,
        )
        ranked_doc_ids = _ranked_doc_ids(package, node_to_doc_id)
        ranked_set = set(ranked_doc_ids)
        matched = sum(doc_id in ranked_set for doc_id in question.relevant_doc_ids)
        recall = matched / len(question.relevant_doc_ids)
        results.append(
            {
                "question_id": question.id,
                "question": question.question,
                "recall": recall,
                "relevant_doc_ids": list(question.relevant_doc_ids),
                "ranked_doc_ids": ranked_doc_ids,
            }
        )

    mean_recall = (
        sum(result["recall"] for result in results) / len(results) if results else 0.0
    )
    return {
        "dataset": DATASET_NAME,
        "revision": revision,
        "strategy": strategy,
        "mean_recall": mean_recall,
        "results": results,
    }


def _measure_recall(
    dataset_dir: Path,
    *,
    revision: str,
    work_dir: Path,
    question_count: int,
    extra_document_count: int,
    adapter: SystemOneAdapter | None,
) -> dict[str, Any]:
    slice_root = _resolve_slice_root(dataset_dir)
    queries_raw = _read_json(slice_root / "queries.json", "queries.json")
    qrels_raw = _read_json(slice_root / "qrels.json", "qrels.json")
    pdf_urls_raw = _read_json(slice_root / "pdf_urls.json", "pdf_urls.json")
    corpus_dir = _require_corpus_dir(slice_root)
    qrels = _normalize_qrels(qrels_raw)
    _validate_queries_document_ids(queries_raw, corpus_dir=corpus_dir)
    _validate_qrels_document_paths(corpus_dir, qrels)
    _validate_pdf_urls_document_ids(pdf_urls_raw, corpus_dir=corpus_dir)
    questions = _select_questions(queries_raw, qrels, question_count)
    gold_ids = list(dict.fromkeys(doc_id for question in questions for doc_id in question.relevant_doc_ids))
    extra_ids = _select_extra_document_ids(pdf_urls_raw, gold_ids, extra_document_count)
    document_ids = gold_ids + extra_ids
    documents = _load_selected_documents(slice_root, document_ids)

    run_root = _prepare_run_root(work_dir, slice_root)
    corpus, node_to_doc_id = _build_eval_corpus(run_root, documents)
    strategy = _search_strategy(adapter)

    for question in questions:
        context_search(
            corpus.graph,
            corpus.root_id,
            question.question,
            strategy=strategy,
            adapter=adapter,
        )

    product_flags: dict[str, dict[str, bool]] = {}
    latency_samples: list[float] = []
    for question in questions:
        started = time.perf_counter()
        package = context_search(
            corpus.graph,
            corpus.root_id,
            question.question,
            strategy=strategy,
            adapter=adapter,
        )
        latency_samples.append((time.perf_counter() - started) * 1000.0)
        ranked_doc_ids = _ranked_doc_ids(package, node_to_doc_id)
        product_flags[question.id] = _hit_flags(question.relevant_doc_ids, ranked_doc_ids)

    cold_bodies = _cold_text_bodies(run_root, corpus.fingerprint, node_to_doc_id)
    cold_rankings = _cold_text_rankings(questions, cold_bodies)
    results = [
        {
            "question_id": question.id,
            "relevant_doc_ids": list(question.relevant_doc_ids),
            "product": product_flags[question.id],
            "cold_text": _hit_flags(question.relevant_doc_ids, ranked_doc_ids),
        }
        for question, ranked_doc_ids in cold_rankings
    ]
    return {
        "dataset": DATASET_NAME,
        "revision": revision,
        "strategy": strategy,
        "questions": len(questions),
        "documents": len(documents),
        "product": _aggregate_recall(results, "product"),
        "cold_text": _aggregate_recall(results, "cold_text"),
        "latency_ms": {
            "p50": _percentile(latency_samples, 50),
            "p95": _percentile(latency_samples, 95),
        },
        "results": results,
    }


def _ranked_doc_ids(package: Any, node_to_doc_id: dict[str, str]) -> list[str]:
    ranked_doc_ids: list[str] = []
    for ranked in package.ranked_documents:
        doc_id = node_to_doc_id.get(ranked.id)
        if doc_id is None:
            raise ValueError(f"ranked document is not a dataset document: {ranked.id}")
        ranked_doc_ids.append(doc_id)
    return ranked_doc_ids


def _hit_flags(
    relevant_doc_ids: tuple[str, ...],
    ranked_doc_ids: list[str],
) -> dict[str, bool]:
    return {
        f"at_{cutoff}": any(
            gold_id in ranked_doc_ids[:cutoff] for gold_id in relevant_doc_ids
        )
        for cutoff in _RECALL_CUTOFFS
    }


def _aggregate_recall(results: list[dict[str, Any]], field: str) -> dict[str, float]:
    return {
        f"recall_at_{cutoff}": (
            sum(1 for result in results if result[field][f"at_{cutoff}"]) / len(results)
            if results
            else 0.0
        )
        for cutoff in _RECALL_CUTOFFS
    }


def _cold_text_bodies(
    run_root: Path,
    corpus_fingerprint: str,
    node_to_doc_id: dict[str, str],
) -> dict[str, str]:
    graph_path = run_root / "versions" / corpus_fingerprint / "graph.json"
    _, loaded = load_graph(graph_path)
    bodies: dict[str, str] = {}
    for doc_node_id, doc_id in node_to_doc_id.items():
        chunk_ids = sorted(
            node_id
            for node_id in loaded.neighbors(doc_node_id)
            if loaded.nodes[node_id].type == "chunk"
        )
        bodies[doc_id] = "\n".join(
            loaded.get_payload(node_id).decode("utf-8")
            for node_id in chunk_ids
            if node_id in loaded.payloads
        ).casefold()
    return bodies


def _question_terms(question: str) -> tuple[str, ...]:
    stripped = (term.strip(string.punctuation) for term in question.casefold().split())
    return tuple(term for term in dict.fromkeys(stripped) if len(term) >= 2)


def _cold_text_rankings(
    questions: tuple[OpenRagQuestion, ...],
    cold_bodies: dict[str, str],
) -> list[tuple[OpenRagQuestion, list[str]]]:
    rankings: list[tuple[OpenRagQuestion, list[str]]] = []
    for question in questions:
        terms = _question_terms(question.question)
        patterns = tuple(
            re.compile(rf"(?<!\w){re.escape(term)}(?!\w)") for term in terms
        )
        scored: list[tuple[int, str]] = []
        for doc_id, body in cold_bodies.items():
            score = sum(1 for pattern in patterns if pattern.search(body))
            if score > 0:
                scored.append((score, doc_id))
        scored.sort(key=lambda item: (-item[0], item[1]))
        rankings.append((question, [doc_id for _score, doc_id in scored[:20]]))
    return rankings


def _select_questions(
    queries_raw: Any,
    qrels: dict[str, tuple[str, ...]],
    question_count: int,
) -> tuple[OpenRagQuestion, ...]:
    if not isinstance(queries_raw, dict) or not queries_raw:
        raise ValueError("Open RAG Bench queries.json must be a non-empty JSON object")
    text_ids = sorted(
        question_id
        for question_id, record in queries_raw.items()
        if isinstance(record, dict) and record.get("source") == "text"
    )
    if len(text_ids) < question_count:
        raise ValueError(
            f"Open RAG Bench needs {question_count} text questions, found {len(text_ids)}"
        )
    return tuple(
        _question_from_record(question_id, queries_raw[question_id], qrels)
        for question_id in text_ids[:question_count]
    )


def _select_extra_document_ids(
    pdf_urls_raw: Any,
    gold_ids: list[str],
    extra_document_count: int,
) -> list[str]:
    if not isinstance(pdf_urls_raw, dict):
        raise ValueError("Open RAG Bench pdf_urls.json must be a JSON object")
    _validate_pdf_urls_document_ids(pdf_urls_raw)
    gold_set = set(gold_ids)
    extra = [doc_id for doc_id in pdf_urls_raw if doc_id not in gold_set][:extra_document_count]
    if len(extra) < extra_document_count:
        raise ValueError(
            f"Open RAG Bench needs {extra_document_count} non-gold papers in pdf_urls.json, "
            f"found {len(extra)}"
        )
    return extra


def _load_selected_documents(
    slice_root: Path,
    document_ids: list[str],
) -> tuple[OpenRagDocument, ...]:
    corpus_dir = _require_corpus_dir(slice_root)
    documents: list[OpenRagDocument] = []
    for doc_id in document_ids:
        path = _corpus_document_path(corpus_dir, doc_id, label="corpus")
        document = _load_document_file(path)
        if document.id != doc_id:
            raise ValueError(
                f"Open RAG Bench corpus document id does not match file name: {doc_id}"
            )
        documents.append(document)
    return tuple(documents)


def _require_corpus_dir(slice_root: Path) -> Path:
    resolved_slice_root = slice_root.resolve()
    corpus_dir = resolved_slice_root / "corpus"
    if not corpus_dir.is_dir():
        raise FileNotFoundError(f"Open RAG Bench corpus directory not found: {corpus_dir}")
    if not corpus_dir.resolve().is_relative_to(resolved_slice_root):
        raise ValueError(
            f"Open RAG Bench corpus directory resolves outside dataset directory: {corpus_dir}"
        )
    return corpus_dir


def _validate_document_id(doc_id: Any, *, label: str) -> str:
    if not isinstance(doc_id, str) or not doc_id.strip():
        raise ValueError(f"Open RAG Bench {label} document id must be a non-empty string")
    if (
        "/" in doc_id
        or "\\" in doc_id
        or "\x00" in doc_id
        or doc_id in {".", ".."}
    ):
        raise ValueError(
            f"Open RAG Bench {label} document id contains a path separator or traversal: {doc_id!r}"
        )
    return doc_id


def _corpus_document_path(corpus_dir: Path, doc_id: Any, *, label: str) -> Path:
    valid_id = _validate_document_id(doc_id, label=label)
    corpus_root = corpus_dir.resolve()
    resolved = (corpus_root / f"{valid_id}.json").resolve()
    if not resolved.is_relative_to(corpus_root):
        raise ValueError(
            f"Open RAG Bench document id resolves outside corpus directory: {valid_id!r}"
        )
    return resolved


def _validate_qrels_document_paths(
    corpus_dir: Path,
    qrels: dict[str, tuple[str, ...]],
) -> None:
    for doc_ids in qrels.values():
        for doc_id in doc_ids:
            _corpus_document_path(corpus_dir, doc_id, label="qrels.json")


def _validate_queries_document_ids(
    queries_raw: Any,
    *,
    corpus_dir: Path | None = None,
) -> None:
    if not isinstance(queries_raw, dict):
        return
    for question_id, record in queries_raw.items():
        if not isinstance(record, dict):
            continue
        label = f"queries.json query {question_id}"
        for key in ("doc_id", "document_id"):
            if key not in record:
                continue
            doc_id = _validate_document_id(record[key], label=label)
            if corpus_dir is not None:
                _corpus_document_path(corpus_dir, doc_id, label=label)
        for key in ("doc_ids", "document_ids"):
            if key not in record:
                continue
            values = record[key]
            if not isinstance(values, list):
                raise ValueError(f"Open RAG Bench {label} {key} must be a list")
            for value in values:
                doc_id = _validate_document_id(value, label=label)
                if corpus_dir is not None:
                    _corpus_document_path(corpus_dir, doc_id, label=label)


def _validate_pdf_urls_document_ids(
    pdf_urls_raw: Any,
    *,
    corpus_dir: Path | None = None,
) -> None:
    if not isinstance(pdf_urls_raw, dict):
        raise ValueError("Open RAG Bench pdf_urls.json must be a JSON object")
    for doc_id in pdf_urls_raw:
        valid_id = _validate_document_id(doc_id, label="pdf_urls.json")
        if corpus_dir is not None:
            _corpus_document_path(corpus_dir, valid_id, label="pdf_urls.json")


def _load_document_file(path: Path) -> OpenRagDocument:
    raw = _read_json(path, f"corpus/{path.name}")
    return _parse_document(raw, path)


def _runner_run_root(work_dir: Path) -> Path:
    return benchmark_runner_run_root(work_dir, "open_rag_bench", label="Open RAG Bench")


def _prepare_run_root(work_dir: Path, slice_root: Path) -> Path:
    run_root = _runner_run_root(work_dir)
    if (
        run_root == slice_root
        or slice_root.is_relative_to(run_root)
        or run_root.is_relative_to(slice_root)
    ):
        raise ValueError("Open RAG Bench work_dir must not overlap the dataset directory")
    if run_root.exists():
        shutil.rmtree(run_root)
    (run_root / "corpus").mkdir(parents=True, exist_ok=True)
    return run_root


def _build_eval_corpus(
    run_root: Path,
    documents: tuple[OpenRagDocument, ...],
) -> tuple[Any, dict[str, str]]:
    corpus_dir = run_root / "corpus"
    versions_dir = run_root / "versions"
    tasks: list[dict[str, object]] = []
    for document in documents:
        filename = _markdown_filename(document.id)
        path = (corpus_dir / filename).resolve()
        path.write_text(render_document_markdown(document), encoding="utf-8")
        tasks.append({"id": document.id, "sources": [{"filename": filename}]})

    manifest = {"version": 1, "tasks": tasks}
    corpus = ensure_eval_corpus(corpus_dir, manifest, versions_dir=versions_dir)
    node_to_doc_id = {
        node_id: task.id
        for task in corpus.tasks
        for source in task.sources
        for node_id in source.node_ids
    }
    return corpus, node_to_doc_id


def _percentile(samples: list[float], percent: int) -> float:
    if not samples:
        return 0.0
    ordered = sorted(samples)
    index = min(len(ordered) - 1, max(0, math.ceil(percent / 100 * len(ordered)) - 1))
    return ordered[index]


def _resolve_slice_root(dataset_dir: Path) -> Path:
    resolved = dataset_dir.resolve()
    if not resolved.is_dir():
        raise FileNotFoundError(f"Open RAG Bench dataset directory not found: {resolved}")
    nested = resolved.joinpath(*_SLICE_SUBDIR)
    return nested if nested.is_dir() else resolved


def _read_json(path: Path, label: str) -> Any:
    if not path.is_file():
        raise FileNotFoundError(f"Open RAG Bench {label} not found: {path}")
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"Open RAG Bench {label} is not valid UTF-8: {path}") from exc
    if not text.strip():
        raise ValueError(f"Open RAG Bench {label} is empty: {path}")
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Open RAG Bench {label} is not valid JSON: {path}") from exc


def _normalize_qrels(raw: Any) -> dict[str, tuple[str, ...]]:
    if not isinstance(raw, dict):
        raise ValueError("Open RAG Bench qrels.json must be a JSON object")
    normalized: dict[str, tuple[str, ...]] = {}
    for question_id, value in raw.items():
        if not isinstance(question_id, str) or not question_id:
            raise ValueError("Open RAG Bench qrels.json question id must be a non-empty string")
        items = value if isinstance(value, list) else [value]
        if not items:
            raise ValueError(f"Open RAG Bench qrels for {question_id} has no doc_id")
        doc_ids: list[str] = []
        for item in items:
            if not isinstance(item, dict):
                raise ValueError(f"Open RAG Bench qrel for {question_id} must be an object")
            doc_id = item.get("doc_id")
            if not isinstance(doc_id, str) or not doc_id.strip():
                raise ValueError(f"Open RAG Bench qrel for {question_id} needs a doc_id")
            _validate_document_id(doc_id, label="qrels.json")
            if doc_id not in doc_ids:
                doc_ids.append(doc_id)
        normalized[question_id] = tuple(doc_ids)
    return normalized


def _parse_questions(raw: Any, qrels: dict[str, tuple[str, ...]]) -> tuple[OpenRagQuestion, ...]:
    if not isinstance(raw, dict) or not raw:
        raise ValueError("Open RAG Bench queries.json must be a non-empty JSON object")
    return tuple(
        _question_from_record(question_id, record, qrels)
        for question_id, record in raw.items()
    )


def _question_from_record(
    question_id: Any,
    record: Any,
    qrels: dict[str, tuple[str, ...]],
) -> OpenRagQuestion:
    if not isinstance(question_id, str) or not question_id:
        raise ValueError("Open RAG Bench query id must be a non-empty string")
    if not isinstance(record, dict):
        raise ValueError(f"Open RAG Bench query {question_id} must be an object")
    text = record.get("query")
    if not isinstance(text, str) or not text.strip():
        raise ValueError(f"Open RAG Bench query {question_id} needs a query string")
    relevant = qrels.get(question_id)
    if not relevant:
        raise ValueError(f"Open RAG Bench qrels missing for query: {question_id}")
    return OpenRagQuestion(id=question_id, question=text, relevant_doc_ids=relevant)


def _parse_corpus(corpus_dir: Path) -> tuple[OpenRagDocument, ...]:
    corpus_root = corpus_dir.resolve()
    paths = sorted(corpus_dir.glob("*.json"))
    if not paths:
        raise ValueError(f"Open RAG Bench corpus has no documents: {corpus_dir}")
    documents: list[OpenRagDocument] = []
    seen_ids: set[str] = set()
    seen_filenames: set[str] = set()
    for path in paths:
        if not path.resolve().is_relative_to(corpus_root):
            raise ValueError(
                f"Open RAG Bench corpus document path resolves outside corpus directory: {path.name}"
            )
        document = _load_document_file(path)
        if document.id in seen_ids:
            raise ValueError(f"Open RAG Bench corpus repeats document id: {document.id}")
        filename = _markdown_filename(document.id)
        if filename in seen_filenames:
            raise ValueError(f"Open RAG Bench corpus document id collides on disk: {document.id}")
        seen_ids.add(document.id)
        seen_filenames.add(filename)
        documents.append(document)
    return tuple(documents)


def _parse_document(raw: Any, path: Path) -> OpenRagDocument:
    if not isinstance(raw, dict):
        raise ValueError(f"Open RAG Bench corpus document must be an object: {path}")
    doc_id = raw.get("id")
    if not isinstance(doc_id, str) or not doc_id.strip():
        raise ValueError(f"Open RAG Bench corpus document needs an id: {path}")
    _validate_document_id(doc_id, label="corpus")
    title = raw.get("title")
    if not isinstance(title, str) or not title.strip():
        raise ValueError(f"Open RAG Bench corpus document {doc_id} needs a title")
    raw_sections = raw.get("sections", [])
    if not isinstance(raw_sections, list):
        raise ValueError(f"Open RAG Bench corpus document {doc_id} sections must be a list")
    sections: list[OpenRagSection] = []
    for index, section in enumerate(raw_sections):
        if not isinstance(section, dict):
            raise ValueError(f"Open RAG Bench corpus document {doc_id} section {index} must be an object")
        text = section.get("text", "")
        if not isinstance(text, str):
            raise ValueError(f"Open RAG Bench corpus document {doc_id} section {index} text must be a string")
        tables_raw = section.get("tables", {})
        if tables_raw is None:
            tables_raw = {}
        if not isinstance(tables_raw, dict):
            raise ValueError(f"Open RAG Bench corpus document {doc_id} section {index} tables must be an object")
        tables: list[str] = []
        for value in tables_raw.values():
            if not isinstance(value, str):
                raise ValueError(
                    f"Open RAG Bench corpus document {doc_id} section {index} table must be a string"
                )
            tables.append(value)
        sections.append(OpenRagSection(text=text, tables=tuple(tables)))
    return OpenRagDocument(
        id=doc_id,
        title=" ".join(title.split()),
        sections=tuple(sections),
    )


def _markdown_filename(doc_id: str) -> str:
    name = doc_id.replace("/", "_").replace("\\", "_").strip()
    if not name or name in {".", ".."}:
        raise ValueError(f"Open RAG Bench corpus document id is not a safe filename: {doc_id!r}")
    return f"{name}.md"
