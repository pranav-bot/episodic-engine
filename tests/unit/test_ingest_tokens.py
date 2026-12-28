import pytest

from episodic.ingest.markdown_node import ingest_markdown_node
from episodic.ingest.tokens import load_ingest_tokens, record_ingest_tokens


def _graph(tmp_path):
    path = tmp_path / "graph.json"
    path.write_text('{"name": "notes", "nodes": [], "edges": [], "payloads": {}}\n', encoding="utf-8")
    note = tmp_path / "note.md"
    note.write_text("# Hello\n\none two\n", encoding="utf-8")
    return path, note


def test_harness_tokens_accumulate_by_node_and_sum_to_the_graph(tmp_path):
    graph, note = _graph(tmp_path)
    other = tmp_path / "other.md"
    other.write_text("# Other\n\nthree\n", encoding="utf-8")

    first = ingest_markdown_node(note, graph, tokens=9)
    second = ingest_markdown_node(other, graph, tokens=4)
    stored = load_ingest_tokens(graph)

    assert first["tokens"] == {"graph": 9, "nodes": {first["id"]: 9}}
    assert second["tokens"]["graph"] == 13
    assert second["tokens"]["nodes"][first["id"]] == 9
    assert second["tokens"]["nodes"][second["id"]] == 4
    assert stored.graph_tokens == 13
    assert stored.nodes == second["tokens"]["nodes"]


def test_reingest_replaces_that_nodes_harness_tokens(tmp_path):
    graph, note = _graph(tmp_path)
    first = ingest_markdown_node(note, graph, tokens=9)
    second = ingest_markdown_node(note, graph, tokens=2)

    assert second["tokens"] == {"graph": 2, "nodes": {first["id"]: 2}}


def test_omitted_harness_tokens_do_not_invent_a_count(tmp_path):
    graph, note = _graph(tmp_path)

    recorded = ingest_markdown_node(note, graph)

    assert recorded["tokens"] == {"graph": 0, "nodes": {}}


def test_negative_harness_tokens_are_rejected(tmp_path):
    graph, note = _graph(tmp_path)

    with pytest.raises(ValueError):
        ingest_markdown_node(note, graph, tokens=-1)
    assert load_ingest_tokens(graph).graph_tokens == 0


def test_record_ingest_tokens_rejects_a_boolean(tmp_path):
    graph, _note = _graph(tmp_path)

    with pytest.raises(ValueError):
        record_ingest_tokens(graph, {"node": True})  # type: ignore[dict-item]


def test_record_ingest_tokens_rejects_an_unknown_node(tmp_path):
    graph, _note = _graph(tmp_path)

    with pytest.raises(ValueError, match="unknown"):
        record_ingest_tokens(graph, {"missing": 5})
    assert load_ingest_tokens(graph).graph_tokens == 0


def test_delete_node_drops_that_nodes_harness_tokens(tmp_path):
    from episodic.graph import create_graph, delete_node, register_graph

    registry = tmp_path / "graphs.json"
    graph_path = create_graph(tmp_path / "graphs" / "Notes", "Notes")
    register_graph(graph_path, registry)
    note = tmp_path / "note.md"
    note.write_text("# Hello\n\none\n", encoding="utf-8")
    ingested = ingest_markdown_node(note, graph_path, tokens=9)

    delete_node("Notes", ingested["id"], path=registry)

    assert load_ingest_tokens(graph_path).graph_tokens == 0
    assert ingested["id"] not in load_ingest_tokens(graph_path).nodes
