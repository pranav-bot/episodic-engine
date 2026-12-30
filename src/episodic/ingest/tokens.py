"""Harness-reported token counts for an ingested graph."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping

from episodic.graph import path_lock, write_text_atomic
from episodic.model.document import load_graph


@dataclass(frozen=True)
class IngestTokens:
    graph_tokens: int
    nodes: Mapping[str, int]


def load_ingest_tokens(graph_path: Path) -> IngestTokens:
    """Read the token ledger stored beside ``graph.json``."""
    data = _read(_ledger_path(graph_path))
    return IngestTokens(sum(data.values()), dict(data))


def record_ingest_tokens(graph_path: Path, nodes: Mapping[str, int]) -> IngestTokens:
    """Store harness-reported tokens for these nodes and return the graph total."""
    cleaned = _clean(nodes)
    path = graph_path.resolve()
    ledger = _ledger_path(path)
    with path_lock(path):
        _require_known_nodes(path, cleaned)
        current = _read(ledger)
        current.update(cleaned)
        return _write(ledger, current)


def drop_ingest_tokens(graph_path: Path, node_ids: Iterable[str]) -> IngestTokens:
    """Remove harness token counts for nodes that have left the graph."""
    path = graph_path.resolve()
    ledger = _ledger_path(path)
    with path_lock(path):
        return _remove_from_ledger(ledger, _read(ledger), node_ids)


def prune_ingest_tokens(graph_path: Path, known_node_ids: Iterable[str]) -> IngestTokens:
    """Remove harness token counts for ledger nodes no longer in the graph."""
    known = set(known_node_ids)
    path = graph_path.resolve()
    ledger = _ledger_path(path)
    with path_lock(path):
        current = _read(ledger)
        stale = [
            ledger_node_id for ledger_node_id in current if ledger_node_id not in known
        ]
        if not stale:
            return IngestTokens(sum(current.values()), dict(current))
        return _remove_from_ledger(ledger, current, stale)


def _remove_from_ledger(
    ledger: Path,
    current: dict[str, int],
    node_ids: Iterable[str],
) -> IngestTokens:
    for ledger_node_id in node_ids:
        current.pop(ledger_node_id, None)
    if not current and ledger.is_file():
        ledger.unlink()
        return IngestTokens(0, {})
    return _write(ledger, current) if current else IngestTokens(0, {})


def _ledger_path(graph_path: Path) -> Path:
    return graph_path.resolve().parent / "ingest_tokens.json"


def _clean(nodes: Mapping[str, int]) -> dict[str, int]:
    cleaned: dict[str, int] = {}
    for node_id, count in nodes.items():
        if not isinstance(node_id, str) or not node_id:
            raise ValueError("ingest token node id is required")
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError("ingest token counts must be non-negative integers")
        cleaned[node_id] = count
    return cleaned


def _require_known_nodes(graph_path: Path, nodes: Mapping[str, int]) -> None:
    if not nodes or not graph_path.is_file():
        return
    _name, graph = load_graph(graph_path, load_payloads=False, load_edges=False)
    unknown = [node_id for node_id in nodes if node_id not in graph.nodes]
    if unknown:
        raise ValueError(f"ingest token node is unknown: {unknown[0]}")


def _write(path: Path, nodes: dict[str, int]) -> IngestTokens:
    write_text_atomic(path, json.dumps({"graph": sum(nodes.values()), "nodes": nodes}, indent=2) + "\n")
    return IngestTokens(sum(nodes.values()), dict(nodes))


def _read(path: Path) -> dict[str, int]:
    if not path.is_file():
        return {}
    loaded = json.loads(path.read_text(encoding="utf-8"))
    raw = loaded.get("nodes") if isinstance(loaded, dict) else None
    if not isinstance(raw, dict):
        return {}
    return _clean({str(node_id): count for node_id, count in raw.items()})
