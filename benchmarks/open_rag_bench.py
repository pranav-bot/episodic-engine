"""Reference Open RAG Bench driver: score context search recall from ranked documents.

This script lives outside the shipped ``episodic`` package and is not imported by
the MCP server, CLI, or context search. It consumes a local Open RAG Bench slice
(``queries.json``, ``qrels.json``, ``corpus/``) and never downloads the dataset.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from episodic.eval import ensure_eval_corpus
from episodic.model import node_id
from episodic.search.context import context_search

DATASET_NAME = "vectara/open_ragbench"
OPEN_RAG_BENCH_DIR_ENV = "EPISODIC_OPEN_RAG_BENCH_DIR"
OPEN_RAG_BENCH_REVISION_ENV = "EPISODIC_OPEN_RAG_BENCH_REVISION"
_SLICE_SUBDIR = ("pdf", "arxiv")


@dataclass(frozen=True)
class OpenRagBenchEnv:
    dataset_dir: Path | None
    revision: str | None


def resolve_open_rag_bench_env(env: Mapping[str, str] | None = None) -> OpenRagBenchEnv:
    """Resolve the opt-in local dataset directory and revision from the environment."""
    source = os.environ if env is None else env
    raw_dir = (source.get(OPEN_RAG_BENCH_DIR_ENV) or "").strip()
    raw_revision = (source.get(OPEN_RAG_BENCH_REVISION_ENV) or "").strip()
    dataset_dir = Path(raw_dir).expanduser() if raw_dir else None
    revision = raw_revision or None
    return OpenRagBenchEnv(dataset_dir=dataset_dir, revision=revision)


@dataclass(frozen=True)
class OpenRagSection:
    section_id: int
    text: str
    tables: tuple[str, ...] = ()


@dataclass(frozen=True)
class OpenRagDocument:
    id: str
    title: str
    abstract: str
    sections: tuple[OpenRagSection, ...]


@dataclass(frozen=True)
class OpenRagQuestion:
    id: str
    query: str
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
    corpus_dir = root / "corpus"
    queries_raw = _read_json(queries_path, "queries.json")
    qrels_raw = _read_json(qrels_path, "qrels.json")
    if not corpus_dir.is_dir():
        raise FileNotFoundError(f"Open RAG Bench corpus directory not found: {corpus_dir}")
    qrels = _normalize_qrels(qrels_raw)
    questions = _parse_questions(queries_raw, qrels)
    documents = _parse_corpus(corpus_dir)
    return OpenRagSlice(questions=questions, documents=documents)


def render_document_markdown(document: OpenRagDocument) -> str:
    """Render one corpus document to Markdown on disk; images are never decoded."""
    parts = [f"# {document.title}"]
    abstract = document.abstract.strip()
    if abstract:
        parts.append(abstract)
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
    chunking: str = "heading",
    max_tokens: int | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Build a context graph from a slice, score context search recall, return a report."""
    if revision is not None and not isinstance(revision, str):
        raise ValueError("Open RAG Bench revision must be a string")
    if limit is not None and (
        isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0
    ):
        raise ValueError("Open RAG Bench limit must be a positive integer")
    resolved_revision = revision
    if resolved_revision is None:
        resolved_revision = resolve_open_rag_bench_env().revision or "unknown"
    if work_dir is None:
        with tempfile.TemporaryDirectory(prefix="episodic-open-rag-bench-") as temporary:
            return _run(
                Path(dataset_dir),
                revision=resolved_revision,
                work_root=Path(temporary),
                chunking=chunking,
                max_tokens=max_tokens,
                limit=limit,
            )
    return _run(
        Path(dataset_dir),
        revision=resolved_revision,
        work_root=Path(work_dir),
        chunking=chunking,
        max_tokens=max_tokens,
        limit=limit,
    )


def _run(
    dataset_dir: Path,
    *,
    revision: str,
    work_root: Path,
    chunking: str,
    max_tokens: int | None,
    limit: int | None,
) -> dict[str, Any]:
    slice_ = load_open_rag_slice(dataset_dir)
    questions = slice_.questions[:limit] if limit is not None else slice_.questions
    root = work_root.resolve()
    corpus_dir = root / "corpus"
    versions_dir = root / "versions"
    if corpus_dir.exists():
        shutil.rmtree(corpus_dir)
    corpus_dir.mkdir(parents=True, exist_ok=True)

    node_to_doc_id: dict[str, str] = {}
    tasks: list[dict[str, object]] = []
    for document in slice_.documents:
        filename = _markdown_filename(document.id)
        path = (corpus_dir / filename).resolve()
        path.write_text(render_document_markdown(document), encoding="utf-8")
        node_to_doc_id[node_id("document", str(path), path.name)] = document.id
        tasks.append({"id": document.id, "sources": [{"filename": filename}]})

    manifest = {"version": 1, "tasks": tasks}
    corpus = ensure_eval_corpus(
        corpus_dir,
        manifest,
        versions_dir=versions_dir,
        chunking=chunking,
        max_tokens=max_tokens,
    )

    results: list[dict[str, Any]] = []
    for question in questions:
        package = context_search(corpus.graph, corpus.root_id, question.query)
        ranked_doc_ids = []
        for ranked in package.ranked_documents:
            doc_id = node_to_doc_id.get(ranked.id)
            if doc_id is None:
                raise ValueError(f"ranked document is not a dataset document: {ranked.id}")
            ranked_doc_ids.append(doc_id)
        ranked_set = set(ranked_doc_ids)
        matched = sum(doc_id in ranked_set for doc_id in question.relevant_doc_ids)
        recall = matched / len(question.relevant_doc_ids)
        results.append(
            {
                "question_id": question.id,
                "question": question.query,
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
        "mean_recall": mean_recall,
        "results": results,
    }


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
            if doc_id not in doc_ids:
                doc_ids.append(doc_id)
        normalized[question_id] = tuple(doc_ids)
    return normalized


def _parse_questions(raw: Any, qrels: dict[str, tuple[str, ...]]) -> tuple[OpenRagQuestion, ...]:
    if not isinstance(raw, dict) or not raw:
        raise ValueError("Open RAG Bench queries.json must be a non-empty JSON object")
    questions: list[OpenRagQuestion] = []
    for question_id, record in raw.items():
        if not isinstance(question_id, str) or not question_id:
            raise ValueError("Open RAG Bench query id must be a non-empty string")
        if not isinstance(record, dict):
            raise ValueError(f"Open RAG Bench query {question_id} must be an object")
        query = record.get("query")
        if not isinstance(query, str) or not query.strip():
            raise ValueError(f"Open RAG Bench query {question_id} needs a query string")
        relevant = qrels.get(question_id)
        if not relevant:
            raise ValueError(f"Open RAG Bench qrels missing for query: {question_id}")
        questions.append(OpenRagQuestion(id=question_id, query=query, relevant_doc_ids=relevant))
    return tuple(questions)


def _parse_corpus(corpus_dir: Path) -> tuple[OpenRagDocument, ...]:
    paths = sorted(corpus_dir.glob("*.json"))
    if not paths:
        raise ValueError(f"Open RAG Bench corpus has no documents: {corpus_dir}")
    documents: list[OpenRagDocument] = []
    seen_ids: set[str] = set()
    seen_filenames: set[str] = set()
    for path in paths:
        raw = _read_json(path, f"corpus/{path.name}")
        document = _parse_document(raw, path)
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
    title = raw.get("title")
    if not isinstance(title, str) or not title.strip():
        raise ValueError(f"Open RAG Bench corpus document {doc_id} needs a title")
    abstract = raw.get("abstract", "")
    if abstract is None:
        abstract = ""
    if not isinstance(abstract, str):
        raise ValueError(f"Open RAG Bench corpus document {doc_id} abstract must be a string")
    raw_sections = raw.get("sections", [])
    if not isinstance(raw_sections, list):
        raise ValueError(f"Open RAG Bench corpus document {doc_id} sections must be a list")
    sections: list[OpenRagSection] = []
    for index, section in enumerate(raw_sections):
        if not isinstance(section, dict):
            raise ValueError(f"Open RAG Bench corpus document {doc_id} section {index} must be an object")
        section_id = section.get("section_id", index)
        if isinstance(section_id, bool) or not isinstance(section_id, int):
            raise ValueError(f"Open RAG Bench corpus document {doc_id} section {index} needs an integer id")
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
        sections.append(OpenRagSection(section_id=section_id, text=text, tables=tuple(tables)))
    return OpenRagDocument(
        id=doc_id,
        title=title.strip(),
        abstract=abstract,
        sections=tuple(sections),
    )


def _markdown_filename(doc_id: str) -> str:
    name = doc_id.replace("/", "_").replace("\\", "_").strip()
    if not name or name in {".", ".."}:
        raise ValueError(f"Open RAG Bench corpus document id is not a safe filename: {doc_id!r}")
    return f"{name}.md"
