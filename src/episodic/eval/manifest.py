"""Versioned eval manifests and citation-to-node resolution."""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from episodic.eval.registry import ENTRAG_API_NAMES, DynamicSource, dynamic_source_id, dynamic_source_name

_DYNAMIC_SOURCES = frozenset(ENTRAG_API_NAMES)
_PREPROCESSORS = frozenset({"none", "docling_v1"})
_PAGE_HEADING = re.compile(r"^Page (?P<start>\d+)(?:-(?P<end>\d+))?$")


@dataclass(frozen=True)
class EvalSource:
    filename: str
    pages: tuple[int, ...] = ()


@dataclass(frozen=True)
class EvalTask:
    id: str
    sources: tuple[EvalSource, ...]
    question: str | None = None
    root_id: str | None = None
    relevant_ids: tuple[str, ...] = ()
    distractor_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ResolvedSource:
    filename: str
    node_ids: tuple[str, ...]
    resolution: str
    registry_id: str | None = None


@dataclass(frozen=True)
class ResolvedEvalTask:
    id: str
    sources: tuple[ResolvedSource, ...]
    question: str | None = None
    root_id: str | None = None
    relevant_ids: tuple[str, ...] = ()
    distractor_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class EvalManifest:
    version: int
    tasks: tuple[EvalTask, ...]
    preprocessor: str = "none"


def load_manifest(source: Path | dict[str, Any]) -> EvalManifest:
    """Load a version-1 eval manifest from a JSON file or a dictionary."""
    if isinstance(source, Path):
        loaded = json.loads(source.read_text(encoding="utf-8"))
    else:
        loaded = source
    if not isinstance(loaded, dict) or loaded.get("version") != 1:
        raise ValueError("eval manifest version must be 1")
    preprocessor = loaded.get("preprocessor", "none")
    if preprocessor not in _PREPROCESSORS:
        raise ValueError("eval manifest preprocessor must be none or docling_v1")
    raw_tasks = loaded.get("tasks")
    if not isinstance(raw_tasks, list):
        raise ValueError("eval manifest tasks must be a list")
    return EvalManifest(version=1, tasks=tuple(_task(item) for item in raw_tasks), preprocessor=str(preprocessor))


def resolve_manifest(
    graph: Any,
    corpus_root: Path,
    manifest: EvalManifest,
    registry: tuple[DynamicSource, ...] = (),
) -> tuple[ResolvedEvalTask, ...]:
    """Map each cited filename to hot node ids, or fail when a static file is missing."""
    root = corpus_root.resolve()
    documents = _documents_by_relative_path(graph, root)
    spans = _sidecar_spans(root) if manifest.preprocessor == "docling_v1" else {}
    known = {item.name: item for item in registry}
    resolved = []
    for task in manifest.tasks:
        sources = tuple(
            _resolve_source(source, root, documents, graph, manifest.preprocessor, spans, known)
            for source in task.sources
        )
        resolved.append(
            ResolvedEvalTask(
                id=task.id,
                sources=sources,
                question=task.question,
                root_id=task.root_id,
                relevant_ids=task.relevant_ids,
                distractor_ids=task.distractor_ids,
            )
        )
    return tuple(resolved)


def _task(raw: object) -> EvalTask:
    if not isinstance(raw, dict) or not isinstance(raw.get("id"), str) or not raw["id"]:
        raise ValueError("eval task id is required")
    raw_sources = raw.get("sources")
    if not isinstance(raw_sources, list) or not raw_sources:
        raise ValueError(f"eval task {raw['id']} needs sources")
    return EvalTask(
        id=raw["id"],
        sources=tuple(_source(item, raw["id"]) for item in raw_sources),
        question=raw.get("question"),
        root_id=raw.get("root_id"),
        relevant_ids=_strings(raw.get("relevant_ids"), "relevant_ids"),
        distractor_ids=_strings(raw.get("distractor_ids"), "distractor_ids"),
    )


def _source(raw: object, task_id: str) -> EvalSource:
    if not isinstance(raw, dict) or not isinstance(raw.get("filename"), str) or not raw["filename"].strip():
        raise ValueError(f"eval task {task_id} source needs a filename")
    if "pages" not in raw:
        page_numbers: tuple[int, ...] = ()
    else:
        pages = raw["pages"]
        if not isinstance(pages, list):
            raise ValueError(f"eval task {task_id} pages must be a list")
        if any(isinstance(page, bool) or not isinstance(page, int) for page in pages):
            raise ValueError(f"eval task {task_id} pages must be integers")
        page_numbers = tuple(pages)
    return EvalSource(filename=_normalize(raw["filename"]), pages=page_numbers)


def _strings(raw: object, field: str) -> tuple[str, ...]:
    if raw is None:
        return ()
    if isinstance(raw, str) or not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
        raise ValueError(f"eval task {field} must be a list of strings")
    return tuple(raw)


def _normalize(filename: str) -> str:
    return Path(filename.replace("\\", "/")).as_posix().removeprefix("./")


def _documents_by_relative_path(graph: Any, root: Path) -> dict[str, tuple[str, ...]]:
    found: dict[str, list[str]] = {}
    for node in graph.nodes.values():
        if node.type != "document":
            continue
        relative = _relative_to_root(node.provenance_ref.source_path, root)
        if relative is None:
            continue
        found.setdefault(relative, []).append(node.id)
    return {path: tuple(sorted(ids)) for path, ids in found.items()}


def _relative_to_root(source_path: str, root: Path) -> str | None:
    path = Path(source_path)
    if not path.is_absolute():
        path = root / path
    try:
        return path.resolve().relative_to(root).as_posix()
    except ValueError:
        return None


def _resolve_source(
    source: EvalSource,
    root: Path,
    documents: dict[str, tuple[str, ...]],
    graph: Any,
    preprocessor: str,
    spans: dict[tuple[str, str], tuple[int, int]],
    known: dict[str, DynamicSource],
) -> ResolvedSource:
    dynamic = dynamic_source_name(source.filename, known)
    if dynamic is not None:
        entry = known.get(dynamic)
        registry_id = entry.id if entry is not None else dynamic_source_id(dynamic)
        return ResolvedSource(source.filename, (), "external_api", registry_id)
    if not (root / source.filename).is_file():
        raise ValueError(f"missing eval source: {source.filename}")
    node_ids = documents.get(source.filename, ())
    if not node_ids:
        return ResolvedSource(source.filename, (), "unresolved")
    if preprocessor == "docling_v1" and source.pages:
        matched = _chunks_for_pages(graph, root, source, node_ids, spans)
        if matched:
            return ResolvedSource(source.filename, matched, "chunk_by_page")
    return ResolvedSource(source.filename, node_ids, "document_only")


def _chunks_for_pages(
    graph: Any,
    root: Path,
    source: EvalSource,
    document_ids: tuple[str, ...],
    spans: dict[tuple[str, str], tuple[int, int]],
) -> tuple[str, ...]:
    text = (root / source.filename).read_text(encoding="utf-8")
    document_span = _front_matter_span(text)
    matched: list[str] = []
    for document_id in document_ids:
        chunks = [
            graph.nodes[node_id]
            for node_id in graph.neighbors(document_id)
            if graph.nodes[node_id].type == "chunk"
        ]
        for chunk in chunks:
            locator = chunk.provenance_ref.locator or ""
            span = spans.get((source.filename, locator)) or _page_heading_span(locator)
            if span is None and document_span is not None and len(chunks) == 1:
                span = document_span
            if span is not None and any(span[0] <= page <= span[1] for page in source.pages):
                matched.append(chunk.id)
    return tuple(sorted(set(matched)))


def _page_heading_span(locator: str) -> tuple[int, int] | None:
    match = _PAGE_HEADING.match(locator)
    if match is None:
        return None
    start = int(match.group("start"))
    end = int(match.group("end") or start)
    if end < start:
        return None
    return start, end


def _front_matter_span(text: str) -> tuple[int, int] | None:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    values: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        values[key.strip()] = value.strip()
    if "page_start" not in values:
        return None
    try:
        start = int(values["page_start"])
        end = int(values.get("page_end", values["page_start"]))
    except ValueError:
        return None
    if end < start:
        return None
    return start, end


def _sidecar_spans(root: Path) -> dict[tuple[str, str], tuple[int, int]]:
    path = root / "spans.csv"
    if not path.is_file():
        return {}
    spans: dict[tuple[str, str], tuple[int, int]] = {}
    with path.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            if row is None:
                continue
            filename = _normalize(str(row.get("filename") or ""))
            locator = str(row.get("locator") or "")
            try:
                start = int(row.get("page_start") or "")
                end = int(row.get("page_end") or "")
            except ValueError:
                continue
            if not filename or not locator or end < start:
                continue
            spans[(filename, locator)] = (start, end)
    return spans
