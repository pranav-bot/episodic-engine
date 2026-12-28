import hashlib
import json
from pathlib import Path

import pytest

from episodic.graph import registry_path
from episodic.model import Edge, edge_id, node_id
from episodic.model.document import load_graph
from episodic.search.benchmark_graph import ensure_benchmark_graph


def _record(node_type: str, source_path: str, symbol: str, label: str, locator: str | None) -> dict[str, object]:
    return {
        "id": node_id(node_type, source_path, symbol),
        "type": node_type,
        "label": label,
        "source_path": source_path,
        "locator": locator,
    }


def _expected_hot() -> tuple[list[dict[str, object]], list[dict[str, object]], str]:
    root = _record("directory", "benchmark", "benchmark", "benchmark", None)
    directory = _record("directory", "benchmark/d000", "d000", "d000", None)
    nodes = [root, directory]
    edges = [
        {
            "id": edge_id(str(root["id"]), str(directory["id"]), "contains"),
            "type": "contains",
            "source": root["id"],
            "target": directory["id"],
        }
    ]
    for number in range(1, 4):
        file_label = f"doc-{number:03d}.md"
        file_path = f"benchmark/d000/{file_label}"
        file_node = _record("file", file_path, file_label, file_label, None)
        symbol = _record("symbol", file_path, f"doc-{number:03d}", f"doc-{number:03d}", f"doc-{number:03d}")
        nodes.extend([file_node, symbol])
        edges.append(
            {
                "id": edge_id(str(directory["id"]), str(file_node["id"]), "contains"),
                "type": "contains",
                "source": directory["id"],
                "target": file_node["id"],
            }
        )
        edges.append(
            {
                "id": edge_id(str(file_node["id"]), str(symbol["id"]), "contains"),
                "type": "contains",
                "source": file_node["id"],
                "target": symbol["id"],
            }
        )
    return nodes, edges, str(root["id"])


def _fingerprint(nodes: list[dict[str, object]], edges: list[dict[str, object]]) -> str:
    body = json.dumps(
        {"edges": sorted(edges, key=lambda item: str(item["id"])), "nodes": sorted(nodes, key=lambda item: str(item["id"]))},
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return hashlib.sha256(body.encode()).hexdigest()


def test_three_documents_compile_once_and_reload_without_rewrite(tmp_path: Path):
    nodes, edges, root_id = _expected_hot()
    fingerprint = _fingerprint(nodes, edges)
    registry = registry_path()
    before = registry.read_bytes() if registry.is_file() else None
    directory = tmp_path / "bench"

    first = ensure_benchmark_graph(directory, documents=3)

    graph_file = directory / fingerprint / "graph.json"
    assert first.fingerprint == fingerprint
    assert first.root_id == root_id
    directory_id = node_id("directory", "benchmark/d000", "d000")
    assert first.graph.neighbors(root_id, edge_type="contains", direction="out") == (directory_id,)
    file_ids = first.graph.neighbors(directory_id, edge_type="contains", direction="out")
    assert len(file_ids) == 3
    assert {first.graph.nodes[file_id].type for file_id in file_ids} == {"file"}
    for file_id in file_ids:
        children = first.graph.neighbors(file_id, edge_type="contains", direction="out")
        assert len(children) == 1
        assert first.graph.nodes[children[0]].type == "symbol"
    assert [edge.type for edge in first.graph.edges.values()].count("references") == 0
    assert first.graph.payloads == {}
    stored_name, stored = load_graph(graph_file)
    assert stored_name == "benchmark"
    assert stored.payloads == {}
    assert list((graph_file.parent / "payloads").glob("*.json")) == []
    original = graph_file.read_bytes()
    original_mtime = graph_file.stat().st_mtime_ns

    second = ensure_benchmark_graph(directory, documents=3)

    assert second.fingerprint == fingerprint
    assert second.root_id == root_id
    assert graph_file.read_bytes() == original
    assert graph_file.stat().st_mtime_ns == original_mtime
    assert (registry.read_bytes() if registry.is_file() else None) == before


def test_every_tenth_document_references_the_previous_symbol(tmp_path: Path):
    version = ensure_benchmark_graph(tmp_path / "bench", documents=10)
    source = node_id("file", "benchmark/d000/doc-010.md", "doc-010.md")
    target = node_id("symbol", "benchmark/d000/doc-009.md", "doc-009")
    references = [edge for edge in version.graph.edges.values() if edge.type == "references"]

    assert references == [Edge(edge_id(source, target, "references"), "references", source, target)]


@pytest.mark.parametrize("documents", [0, -3])
def test_non_positive_document_count_writes_nothing(tmp_path: Path, documents: int):
    directory = tmp_path / "bench"

    with pytest.raises(ValueError, match="documents must be a positive count"):
        ensure_benchmark_graph(directory, documents=documents)

    assert not directory.exists()


def test_directories_hold_at_most_one_hundred_files(tmp_path: Path):
    version = ensure_benchmark_graph(tmp_path / "bench", documents=101)
    first = node_id("directory", "benchmark/d000", "d000")
    second = node_id("directory", "benchmark/d001", "d001")

    assert len(version.graph.neighbors(first, edge_type="contains", direction="out")) == 100
    assert len(version.graph.neighbors(second, edge_type="contains", direction="out")) == 1
