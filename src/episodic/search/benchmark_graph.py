"""Immutable compiled versions of the benchmark context graph."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from episodic.graph import path_lock
from episodic.model import Edge, HotNode, MemoryGraph, Provenance, edge_id, node_id
from episodic.model.document import load_graph, save_graph

_GRAPH_NAME = "benchmark"
_ROOT_LABEL = "benchmark"


@dataclass(frozen=True)
class BenchmarkGraph:
    graph: MemoryGraph
    root_id: str
    fingerprint: str


def ensure_benchmark_graph(directory: Path, *, documents: int) -> BenchmarkGraph:
    """Compile ``documents`` into a version directory, or load that version if it exists."""
    if documents < 1:
        raise ValueError("documents must be a positive count")
    graph, root_id = _compile(documents)
    fingerprint = _fingerprint(graph)
    path = Path(directory) / fingerprint / "graph.json"
    with path_lock(path):
        if path.is_file():
            _, loaded = load_graph(path)
            return BenchmarkGraph(loaded, root_id, fingerprint)
        path.parent.mkdir(parents=True, exist_ok=True)
        save_graph(path, _GRAPH_NAME, graph)
    return BenchmarkGraph(graph, root_id, fingerprint)


def _compile(documents: int) -> tuple[MemoryGraph, str]:
    graph = MemoryGraph()
    root = graph.add_node(
        HotNode(node_id("directory", _ROOT_LABEL, _ROOT_LABEL), "directory", _ROOT_LABEL, Provenance(_ROOT_LABEL, None))
    )
    file_ids: list[str] = []
    symbol_ids: list[str] = []
    for number in range(1, documents + 1):
        directory_label = f"d{(number - 1) // 100:03d}"
        directory_path = f"{_ROOT_LABEL}/{directory_label}"
        directory_id = node_id("directory", directory_path, directory_label)
        if directory_id not in graph.nodes:
            graph.add_node(
                HotNode(directory_id, "directory", directory_label, Provenance(directory_path, None))
            )
            _add_edge(graph, root.id, directory_id, "contains")
        file_label = f"doc-{number:03d}.md"
        file_path = f"{directory_path}/{file_label}"
        file_id = node_id("file", file_path, file_label)
        graph.add_node(HotNode(file_id, "file", file_label, Provenance(file_path, None)))
        _add_edge(graph, directory_id, file_id, "contains")
        symbol_label = f"doc-{number:03d}"
        symbol_id = node_id("symbol", file_path, symbol_label)
        graph.add_node(HotNode(symbol_id, "symbol", symbol_label, Provenance(file_path, symbol_label)))
        _add_edge(graph, file_id, symbol_id, "contains")
        file_ids.append(file_id)
        symbol_ids.append(symbol_id)
    for number in range(10, documents + 1, 10):
        _add_edge(graph, file_ids[number - 1], symbol_ids[number - 2], "references")
    return graph, root.id


def _add_edge(graph: MemoryGraph, source: str, target: str, kind: str) -> None:
    graph.add_edge(Edge(edge_id(source, target, kind), kind, source, target))


def _fingerprint(graph: MemoryGraph) -> str:
    nodes = [
        {
            "id": node.id,
            "type": node.type,
            "label": node.label,
            "source_path": node.provenance_ref.source_path,
            "locator": node.provenance_ref.locator,
        }
        for node in graph.nodes.values()
    ]
    edges = [
        {"id": edge.id, "type": edge.type, "source": edge.source, "target": edge.target}
        for edge in graph.edges.values()
    ]
    body = json.dumps(
        {
            "edges": sorted(edges, key=lambda item: item["id"]),
            "nodes": sorted(nodes, key=lambda item: item["id"]),
        },
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return hashlib.sha256(body.encode()).hexdigest()
