"""Versioned eval manifests and citation-to-node resolution."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_DYNAMIC_SOURCES = frozenset({"search_api", "gpg_statistics_api", "finance_api"})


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


def load_manifest(source: Path | dict[str, Any]) -> EvalManifest:
    """Load a version-1 eval manifest from a JSON file or a dictionary."""
    if isinstance(source, Path):
        loaded = json.loads(source.read_text(encoding="utf-8"))
    else:
        loaded = source
    if not isinstance(loaded, dict) or loaded.get("version") != 1:
        raise ValueError("eval manifest version must be 1")
    raw_tasks = loaded.get("tasks")
    if not isinstance(raw_tasks, list):
        raise ValueError("eval manifest tasks must be a list")
    return EvalManifest(version=1, tasks=tuple(_task(item) for item in raw_tasks))


def resolve_manifest(
    graph: Any,
    corpus_root: Path,
    manifest: EvalManifest,
) -> tuple[ResolvedEvalTask, ...]:
    """Map each cited filename to hot node ids, or fail when a static file is missing."""
    root = corpus_root.resolve()
    documents = _documents_by_relative_path(graph, root)
    resolved = []
    for task in manifest.tasks:
        sources = tuple(_resolve_source(source, root, documents) for source in task.sources)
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
    pages = raw.get("pages") or ()
    if isinstance(pages, int):
        raise ValueError(f"eval task {task_id} pages must be a list")
    try:
        page_numbers = tuple(int(page) for page in pages)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"eval task {task_id} pages must be integers") from exc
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
) -> ResolvedSource:
    name = Path(source.filename).name
    if source.filename in _DYNAMIC_SOURCES or name in _DYNAMIC_SOURCES:
        return ResolvedSource(source.filename, (), "external_api")
    if not (root / source.filename).is_file():
        raise ValueError(f"missing eval source: {source.filename}")
    node_ids = documents.get(source.filename, ())
    if not node_ids:
        return ResolvedSource(source.filename, (), "unresolved")
    # shortcut: chunks have no page spans yet, so cited pages stay on the document (issue 121)
    return ResolvedSource(source.filename, node_ids, "document_only")
