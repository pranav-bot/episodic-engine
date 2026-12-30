"""EntRAG HF rows to eval manifests and corpus layout helpers."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from episodic.eval.manifest import (
    EvalManifest,
    EvalSource,
    EvalTask,
    _DYNAMIC_SOURCES,
    _PREPROCESSORS,
    _normalize,
)


@dataclass(frozen=True)
class EntragDomainCoverage:
    domain: str
    static_tasks: int
    dynamic_tasks: int


def entrag_manifest_from_records(
    records: list[dict[str, object]],
    *,
    preprocessor: str = "docling_v1",
) -> EvalManifest:
    """Build an eval manifest from EntRAG train split rows."""
    if preprocessor not in _PREPROCESSORS:
        raise ValueError("eval manifest preprocessor must be none or docling_v1")
    tasks = tuple(_task(record) for record in records)
    return EvalManifest(version=1, tasks=tasks, preprocessor=preprocessor)


def entrag_domain_coverage(records: list[dict[str, object]]) -> tuple[EntragDomainCoverage, ...]:
    """Count static and dynamic tasks per EntRAG domain."""
    counts: dict[str, dict[str, int]] = {}
    for record in records:
        domain = str(record.get("domain") or "")
        if not domain:
            raise ValueError("entrag record domain is required")
        bucket = counts.setdefault(domain, {"static": 0, "dynamic": 0})
        key = "dynamic" if str(record.get("dynamism")) == "dynamic" else "static"
        bucket[key] += 1
    return tuple(
        EntragDomainCoverage(domain=name, static_tasks=values["static"], dynamic_tasks=values["dynamic"])
        for name, values in sorted(counts.items())
    )


def entrag_corpus_relative_path(domain: str, source_filename: str) -> str:
    """Map an EntRAG PDF or API filename to the processed markdown layout."""
    name = _normalize(source_filename)
    base = Path(name).name
    if base in _DYNAMIC_SOURCES:
        return base
    stem = Path(name).stem
    return f"{entrag_domain_slug(domain)}/{stem}.md"


def entrag_domain_slug(domain: str) -> str:
    return domain.replace(" & ", "_and_").replace(" ", "_")


def load_entrag_fixture(path: Path) -> list[dict[str, object]]:
    loaded = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, list):
        raise ValueError("entrag fixture must be a JSON list")
    return loaded


def _task(record: dict[str, object]) -> EvalTask:
    raw_id = record.get("id")
    domain = record.get("domain")
    if raw_id is None or domain is None:
        raise ValueError("entrag record needs id and domain")
    task_id = entrag_domain_slug(str(domain)) + f"-{raw_id}"
    task_id = f"entrag-{task_id}"
    raw_sources = record.get("sources")
    if not isinstance(raw_sources, list) or not raw_sources:
        raise ValueError(f"entrag task {task_id} needs sources")
    question = record.get("question")
    return EvalTask(
        id=task_id,
        sources=tuple(_source(item, domain, task_id) for item in raw_sources),
        question=str(question) if question is not None else None,
    )


def _source(raw: object, domain: object, task_id: str) -> EvalSource:
    if not isinstance(raw, dict) or not isinstance(raw.get("filename"), str):
        raise ValueError(f"entrag task {task_id} source needs a filename")
    filename = entrag_corpus_relative_path(str(domain), raw["filename"])
    if "pages" not in raw:
        page_numbers: tuple[int, ...] = ()
    else:
        pages = raw["pages"]
        if not isinstance(pages, list):
            raise ValueError(f"entrag task {task_id} pages must be a list")
        if any(isinstance(page, bool) or not isinstance(page, int) for page in pages):
            raise ValueError(f"entrag task {task_id} pages must be integers")
        page_numbers = tuple(pages)
    return EvalSource(filename=filename, pages=page_numbers)
