import hashlib
import json
from pathlib import Path

import pytest

from episodic.graph import registry_path
from episodic.model import Edge, HotNode, Provenance, edge_id, node_id
from episodic.model.document import load_graph
from episodic.search import benchmark_graph
from episodic.search.benchmark_graph import BenchmarkQuestion, ensure_benchmark_graph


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
    assert version.questions[2].root_id == node_id("directory", "benchmark/d000", "d000")
    assert version.questions[2].relevant_ids == (target,)


@pytest.mark.parametrize("documents", [0, -3])
def test_non_positive_document_count_writes_nothing(tmp_path: Path, documents: int):
    directory = tmp_path / "bench"

    with pytest.raises(ValueError, match="documents must be a positive count"):
        ensure_benchmark_graph(directory, documents=documents)

    assert not directory.exists()


def _symbol(number: int) -> str:
    label = f"doc-{number:03d}"
    return node_id("symbol", f"benchmark/d000/{label}.md", label)


def _file(number: int) -> str:
    label = f"doc-{number:03d}.md"
    return node_id("file", f"benchmark/d000/{label}", label)


def test_new_document_count_keeps_the_previous_version(tmp_path: Path):
    directory = tmp_path / "bench"
    root = node_id("directory", "benchmark", "benchmark")
    folder = node_id("directory", "benchmark/d000", "d000")
    first = ensure_benchmark_graph(directory, documents=3)
    original = (directory / first.fingerprint / "graph.json").read_bytes()

    second = ensure_benchmark_graph(directory, documents=4)

    assert first.fingerprint != second.fingerprint
    assert (directory / first.fingerprint / "graph.json").read_bytes() == original
    reloaded = ensure_benchmark_graph(directory, fingerprint=first.fingerprint)
    assert reloaded.root_id == first.root_id
    assert len(reloaded.graph.nodes) == len(first.graph.nodes)
    assert (directory / "latest").read_text().strip() == second.fingerprint
    catalog = json.loads((directory / "catalog.json").read_text())
    assert [row["fingerprint"] for row in catalog] == [first.fingerprint, second.fingerprint]
    assert [(row["documents"], row["nodes"], row["edges"]) for row in catalog] == [
        (3, len(first.graph.nodes), len(first.graph.edges)),
        (4, len(second.graph.nodes), len(second.graph.edges)),
    ]
    assert first.questions == (
        BenchmarkQuestion("where is doc-001", root, (_symbol(1),), (_file(3),)),
        BenchmarkQuestion("where is doc-001 in this directory", folder, (_symbol(1),), (_file(3),)),
        BenchmarkQuestion("where is doc-002", folder, (_symbol(2),), (_file(3),)),
    )
    assert second.questions[0] == BenchmarkQuestion("where is doc-001", root, (_symbol(1),), (_file(4),))
    for version in (first, second, reloaded):
        ids = set(version.graph.nodes)
        assert len(version.questions) == 3
        for question in version.questions:
            assert set(question.relevant_ids) <= ids
            assert set(question.distractor_ids) <= ids
            for distractor in question.distractor_ids:
                assert version.graph.nodes[distractor].type == "file"
    ensure_benchmark_graph(directory, documents=4)
    assert [row["fingerprint"] for row in json.loads((directory / "catalog.json").read_text())] == [
        first.fingerprint,
        second.fingerprint,
    ]
    ensure_benchmark_graph(directory, documents=3)
    assert (directory / "latest").read_text().strip() == second.fingerprint
    latest = ensure_benchmark_graph(directory)
    assert latest.fingerprint == second.fingerprint


def test_repeat_ensure_keeps_the_stored_graph_bytes(tmp_path: Path):
    directory = tmp_path / "bench"
    first = ensure_benchmark_graph(directory, documents=3)
    graph_file = directory / first.fingerprint / "graph.json"
    original = graph_file.read_bytes()
    original_mtime = graph_file.stat().st_mtime_ns

    again = ensure_benchmark_graph(directory, documents=3)

    assert again.fingerprint == first.fingerprint
    assert graph_file.read_bytes() == original
    assert graph_file.stat().st_mtime_ns == original_mtime


def test_changed_compiler_stores_a_new_whole_graph_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    directory = tmp_path / "bench"
    first = ensure_benchmark_graph(directory, documents=3)
    original = (directory / first.fingerprint / "graph.json").read_bytes()
    real_compile = benchmark_graph._compile

    def changed(documents: int):
        graph, root_id, file_ids, symbol_ids = real_compile(documents)
        extra_id = node_id("file", "benchmark/extra.md", "extra.md")
        graph.add_node(HotNode(extra_id, "file", "extra.md", Provenance("benchmark/extra.md", None)))
        return graph, root_id, file_ids, symbol_ids

    monkeypatch.setattr(benchmark_graph, "_compile", changed)
    second = ensure_benchmark_graph(directory, documents=3)

    assert second.fingerprint != first.fingerprint
    assert len(second.graph.nodes) == len(first.graph.nodes) + 1
    assert (directory / first.fingerprint / "graph.json").read_bytes() == original
    assert ensure_benchmark_graph(directory, fingerprint=first.fingerprint).root_id == first.root_id
    assert (directory / "latest").read_text().strip() == second.fingerprint


def test_missing_fingerprint_writes_nothing(tmp_path: Path):
    directory = tmp_path / "bench"

    with pytest.raises(ValueError, match="benchmark version is not on disk"):
        ensure_benchmark_graph(directory, fingerprint="missing")

    assert not directory.exists()


def test_directories_hold_at_most_one_hundred_files(tmp_path: Path):
    version = ensure_benchmark_graph(tmp_path / "bench", documents=101)
    first = node_id("directory", "benchmark/d000", "d000")
    second = node_id("directory", "benchmark/d001", "d001")

    assert len(version.graph.neighbors(first, edge_type="contains", direction="out")) == 100
    assert len(version.graph.neighbors(second, edge_type="contains", direction="out")) == 1
    outside = node_id("file", "benchmark/d001/doc-101.md", "doc-101.md")
    assert version.questions[0].distractor_ids == (outside,)
    assert version.questions[1].distractor_ids == (outside,)
    assert version.questions[2].root_id == second
    assert version.questions[2].relevant_ids == (
        node_id("symbol", "benchmark/d000/doc-009.md", "doc-009"),
    )


def test_tampered_benchmark_version_fails_fingerprint_check(tmp_path: Path):
    directory = tmp_path / "bench"
    version = ensure_benchmark_graph(directory, documents=3)
    graph_file = directory / version.fingerprint / "graph.json"
    record = json.loads(graph_file.read_text(encoding="utf-8"))
    record["nodes"][0]["label"] = "tampered"
    graph_file.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")

    with pytest.raises(ValueError, match="fingerprint"):
        ensure_benchmark_graph(directory, fingerprint=version.fingerprint)
    with pytest.raises(ValueError, match="fingerprint"):
        ensure_benchmark_graph(directory, documents=3)


def test_missing_questions_file_is_rewritten_without_touching_the_graph(tmp_path: Path):
    directory = tmp_path / "bench"
    version = ensure_benchmark_graph(directory, documents=3)
    graph_file = directory / version.fingerprint / "graph.json"
    questions_file = directory / version.fingerprint / "questions.json"
    original = graph_file.read_bytes()
    original_mtime = graph_file.stat().st_mtime_ns
    questions_file.unlink()

    with pytest.raises(ValueError, match="benchmark version is not on disk"):
        ensure_benchmark_graph(directory, fingerprint=version.fingerprint)

    restored = ensure_benchmark_graph(directory, documents=3)

    assert restored.questions == version.questions
    assert graph_file.read_bytes() == original
    assert graph_file.stat().st_mtime_ns == original_mtime
    assert questions_file.is_file()
