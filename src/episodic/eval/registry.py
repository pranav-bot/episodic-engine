"""Editable registry of dynamic eval API sources. No HTTP client lives here."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from episodic.model import node_id

# EntRAG filenames already are the registry names. Keep the table so a later
# alias can map a dataset filename onto one of these without a second lookup.
ENTRAG_API_NAMES = {
    "search_api": "search_api",
    "gpg_statistics_api": "gpg_statistics_api",
    "finance_api": "finance_api",
    "filings_type_api": "filings_type_api",
    "filings_search_api": "filings_search_api",
}


@dataclass(frozen=True)
class DynamicSource:
    name: str
    kind: str
    base_url: str
    paths: tuple[tuple[str, str], ...] = ()

    @property
    def id(self) -> str:
        return dynamic_source_id(self.name)


def dynamic_source_id(name: str) -> str:
    return node_id("external_api", name, name)


def dynamic_source_name(filename: str, known: Mapping[str, DynamicSource] | None = None) -> str | None:
    normalized = filename.replace("\\", "/").removeprefix("./")
    base = Path(normalized).name
    if normalized in ENTRAG_API_NAMES:
        return ENTRAG_API_NAMES[normalized]
    if base in ENTRAG_API_NAMES:
        return ENTRAG_API_NAMES[base]
    if known is None:
        return None
    if normalized in known:
        return normalized
    if base in known:
        return base
    return None


def load_dynamic_sources(source: Path | dict[str, Any]) -> tuple[DynamicSource, ...]:
    """Load a version-1 registry from a JSON file or a dictionary."""
    if isinstance(source, Path):
        if not source.is_file():
            raise FileNotFoundError(f"dynamic source registry not found: {source}")
        loaded = json.loads(source.read_text(encoding="utf-8"))
    else:
        loaded = source
    if not isinstance(loaded, dict) or loaded.get("version") != 1:
        raise ValueError("dynamic source registry version must be 1")
    raw_sources = loaded.get("sources")
    if not isinstance(raw_sources, list):
        raise ValueError("dynamic source registry sources must be a list")
    entries = tuple(_source(item) for item in raw_sources)
    names = [item.name for item in entries]
    if len(names) != len(set(names)):
        raise ValueError("dynamic source name is duplicated")
    return entries


def registry_covering(filenames: tuple[str, ...], entries: tuple[DynamicSource, ...]) -> tuple[DynamicSource, ...]:
    """Known APIs cited by the manifest, with file entries winning on the same name."""
    by_name = {item.name: item for item in entries}
    needed = dict(by_name)
    for filename in filenames:
        name = dynamic_source_name(filename, by_name)
        if name is None or name in needed:
            continue
        needed[name] = DynamicSource(name, "mock_http", "")
    return tuple(sorted(needed.values(), key=lambda item: item.name))


def registry_record(sources: tuple[DynamicSource, ...]) -> dict[str, object]:
    rows: list[dict[str, object]] = []
    for source in sources:
        row: dict[str, object] = {"name": source.name, "kind": source.kind, "base_url": source.base_url}
        if source.paths:
            row["paths"] = dict(source.paths)
        rows.append(row)
    return {"version": 1, "sources": rows}


def registry_text(sources: tuple[DynamicSource, ...]) -> str:
    return json.dumps(registry_record(sources), indent=2) + "\n"


def _source(raw: object) -> DynamicSource:
    if not isinstance(raw, dict):
        raise ValueError("dynamic source must be an object")
    name = raw.get("name")
    if not isinstance(name, str) or not name:
        raise ValueError("dynamic source name is required")
    if raw.get("kind") != "mock_http":
        raise ValueError("dynamic source kind must be mock_http")
    base_url = raw.get("base_url", "")
    if not isinstance(base_url, str):
        raise ValueError("dynamic source base_url must be a string")
    paths = raw.get("paths") or {}
    if not isinstance(paths, dict) or any(
        not isinstance(key, str) or not isinstance(value, str) for key, value in paths.items()
    ):
        raise ValueError("dynamic source paths must be strings")
    return DynamicSource(name, "mock_http", base_url, tuple(sorted(paths.items())))
