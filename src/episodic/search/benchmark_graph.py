"""Immutable compiled versions of the benchmark context graph."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from episodic.graph import path_lock, write_text_atomic
from episodic.model import Edge, HotNode, MemoryGraph, Provenance, edge_id, node_id
from episodic.model.document import load_graph, save_graph

_GRAPH_NAME = "benchmark"
_ROOT_LABEL = "benchmark"
_HEX = frozenset("0123456789abcdef")


@dataclass(frozen=True)
class BenchmarkQuestion:
    question: str
    root_id: str
    relevant_ids: tuple[str, ...]
    distractor_ids: tuple[str, ...]


@dataclass(frozen=True)
class BenchmarkGraph:
    graph: MemoryGraph
    root_id: str
    fingerprint: str
    questions: tuple[BenchmarkQuestion, ...]


def ensure_benchmark_graph(
    directory: Path,
    *,
    documents: int | None = None,
    fingerprint: str | None = None,
) -> BenchmarkGraph:
    """Compile ``documents`` into a version directory, or load a stored fingerprint."""
    directory = Path(directory)
    if fingerprint is not None:
        return _load_version(directory, fingerprint)
    if documents is None:
        latest_path = directory / "latest"
        if not latest_path.is_file():
            raise ValueError("benchmark version is not on disk")
        return _load_version(directory, latest_path.read_text(encoding="utf-8").strip())
    if documents < 1:
        raise ValueError("documents must be a positive count")
    stored = _stored_fingerprint(directory, documents)
    if stored is not None:
        return _load_version(directory, stored)
    graph, root_id, file_ids, symbol_ids = _compile(documents)
    digest = _fingerprint(graph)
    questions = _labeled_questions(root_id, file_ids, symbol_ids, graph)
    version_dir = directory / digest
    graph_path = version_dir / "graph.json"
    questions_path = version_dir / "questions.json"
    catalog_path = directory / "catalog.json"
    latest_path = directory / "latest"
    wrote_new_version = False
    with path_lock(graph_path, catalog_path, latest_path):
        if graph_path.is_file():
            _, loaded = load_graph(graph_path)
            if questions_path.is_file():
                stored_questions = _read_questions(questions_path)
            else:
                _write_questions(questions_path, digest, documents, graph, root_id, questions)
                stored_questions = questions
        else:
            version_dir.mkdir(parents=True, exist_ok=True)
            save_graph(graph_path, _GRAPH_NAME, graph)
            _write_questions(questions_path, digest, documents, graph, root_id, questions)
            loaded = graph
            stored_questions = questions
            wrote_new_version = True
        _append_catalog(catalog_path, digest, documents, len(loaded.nodes), len(loaded.edges))
        if wrote_new_version:
            write_text_atomic(latest_path, digest + "\n")
    return BenchmarkGraph(loaded, root_id, digest, stored_questions)


def _compile(documents: int) -> tuple[MemoryGraph, str, list[str], list[str]]:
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
    return graph, root.id, file_ids, symbol_ids


def _load_version(directory: Path, fingerprint: str) -> BenchmarkGraph:
    if len(fingerprint) != 64 or any(character not in _HEX for character in fingerprint):
        raise ValueError("benchmark version is not on disk")
    graph_path = directory / fingerprint / "graph.json"
    questions_path = graph_path.parent / "questions.json"
    if not graph_path.is_file() or not questions_path.is_file():
        raise ValueError("benchmark version is not on disk")
    record = json.loads(questions_path.read_text(encoding="utf-8"))
    _, graph = load_graph(graph_path)
    return BenchmarkGraph(graph, str(record["root_id"]), fingerprint, _questions_from(record))


def _labeled_questions(
    root_id: str,
    file_ids: list[str],
    symbol_ids: list[str],
    graph: MemoryGraph,
) -> tuple[BenchmarkQuestion, ...]:
    def directory_of(number: int) -> str:
        label = f"d{(number - 1) // 100:03d}"
        return node_id("directory", f"{_ROOT_LABEL}/{label}", label)

    def file_outside(number: int) -> str | None:
        home = directory_of(number)
        for index, file_id in enumerate(file_ids, start=1):
            if directory_of(index) != home:
                return file_id
        return None

    outside = file_outside(1)
    first_symbol = symbol_ids[0]
    questions = [
        BenchmarkQuestion(
            f"where is {graph.nodes[first_symbol].label}",
            root_id,
            (first_symbol,),
            (outside if outside is not None else file_ids[-1],),
        ),
        BenchmarkQuestion(
            f"where is {graph.nodes[first_symbol].label} in this directory",
            directory_of(1),
            (first_symbol,),
            (outside if outside is not None else file_ids[-1],),
        ),
    ]
    referenced = _first_referenced_symbol(graph, file_ids)
    if referenced is None:
        relevant = symbol_ids[1] if len(symbol_ids) > 1 else first_symbol
        relevant_file = file_ids[symbol_ids.index(relevant)]
        distractor = file_ids[0] if file_ids[-1] == relevant_file else file_ids[-1]
        questions.append(
            BenchmarkQuestion(
                f"where is {graph.nodes[relevant].label}",
                directory_of(1),
                (relevant,),
                (distractor,),
            )
        )
        return tuple(questions)
    _, target_symbol = referenced
    owner = directory_of(symbol_ids.index(target_symbol) + 1)
    question_root = owner
    for number in range(1, len(file_ids) + 1):
        candidate = directory_of(number)
        if candidate != owner:
            question_root = candidate
            break
    distractor = next(
        file_id
        for index, file_id in enumerate(file_ids, start=1)
        if symbol_ids[index - 1] != target_symbol
    )
    questions.append(
        BenchmarkQuestion(
            f"where is {graph.nodes[target_symbol].label}",
            question_root,
            (target_symbol,),
            (distractor,),
        )
    )
    return tuple(questions)


def _first_referenced_symbol(
    graph: MemoryGraph,
    file_ids: list[str],
) -> tuple[int, str] | None:
    targets = {edge.source: edge.target for edge in graph.edges.values() if edge.type == "references"}
    for index, file_id in enumerate(file_ids, start=1):
        if file_id in targets:
            return index, targets[file_id]
    return None


def _write_questions(
    path: Path,
    fingerprint: str,
    documents: int,
    graph: MemoryGraph,
    root_id: str,
    questions: tuple[BenchmarkQuestion, ...],
) -> None:
    record = {
        "fingerprint": fingerprint,
        "documents": documents,
        "nodes": len(graph.nodes),
        "edges": len(graph.edges),
        "root_id": root_id,
        "questions": [
            {
                "question": item.question,
                "root_id": item.root_id,
                "relevant_ids": list(item.relevant_ids),
                "distractor_ids": list(item.distractor_ids),
            }
            for item in questions
        ],
    }
    write_text_atomic(path, json.dumps(record, indent=2) + "\n")


def _read_questions(path: Path) -> tuple[BenchmarkQuestion, ...]:
    return _questions_from(json.loads(path.read_text(encoding="utf-8")))


def _questions_from(record: dict[str, object]) -> tuple[BenchmarkQuestion, ...]:
    raw_questions = record["questions"]
    if not isinstance(raw_questions, list):
        raise ValueError("benchmark version is not on disk")
    questions = []
    for item in raw_questions:
        if not isinstance(item, dict):
            raise ValueError("benchmark version is not on disk")
        questions.append(
            BenchmarkQuestion(
                str(item["question"]),
                str(item["root_id"]),
                tuple(str(node) for node in item["relevant_ids"]),
                tuple(str(node) for node in item["distractor_ids"]),
            )
        )
    return tuple(questions)


def _stored_fingerprint(directory: Path, documents: int) -> str | None:
    catalog_path = directory / "catalog.json"
    if not catalog_path.is_file():
        return None
    loaded = json.loads(catalog_path.read_text(encoding="utf-8"))
    if not isinstance(loaded, list):
        return None
    for row in loaded:
        if not isinstance(row, dict) or row.get("documents") != documents:
            continue
        fingerprint = row.get("fingerprint")
        if not isinstance(fingerprint, str):
            continue
        version_dir = directory / fingerprint
        if (version_dir / "graph.json").is_file() and (version_dir / "questions.json").is_file():
            return fingerprint
    return None


def _append_catalog(path: Path, fingerprint: str, documents: int, nodes: int, edges: int) -> None:
    rows: list[dict[str, object]] = []
    if path.is_file():
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(loaded, list):
            rows = [row for row in loaded if isinstance(row, dict)]
    if any(row.get("fingerprint") == fingerprint for row in rows):
        return
    rows.append({"fingerprint": fingerprint, "documents": documents, "nodes": nodes, "edges": edges})
    write_text_atomic(path, json.dumps(rows, indent=2) + "\n")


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
