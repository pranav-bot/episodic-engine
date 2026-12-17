import json

import pytest

from episodic.graph import (
    create_graph,
    delete_graph,
    list_registered_graphs,
    register_graph,
)


def test_create_graph_writes_empty_graph(tmp_path):
    path = create_graph(tmp_path / "knowledge", "Knowledge")

    assert json.loads(path.read_text(encoding="utf-8")) == {
        "name": "Knowledge",
        "nodes": [],
        "edges": [],
        "payloads": {},
        "conflicts": [],
        "extra_provenance": {},
    }


def test_create_graph_does_not_overwrite_existing_graph(tmp_path):
    create_graph(tmp_path, "Knowledge")

    with pytest.raises(FileExistsError):
        create_graph(tmp_path, "Other")


def test_registered_graphs_are_read_from_central_registry(tmp_path):
    graph = create_graph(tmp_path / "elsewhere", "Elsewhere")
    registry = tmp_path / "home" / ".episodic" / "graphs.json"
    register_graph(graph, registry)

    listed = list_registered_graphs(registry)
    assert listed[0][:3] == ("Elsewhere", graph.resolve(), 0)
    assert listed[0][3]


def test_list_registered_graphs_returns_empty_when_registry_is_directory(tmp_path):
    registry = tmp_path / "registry"
    registry.mkdir()

    assert list_registered_graphs(registry) == []


def test_delete_graph_removes_folder_and_registry_entry(tmp_path):
    graph = create_graph(tmp_path / "knowledge", "Knowledge")
    registry = tmp_path / "home" / ".episodic" / "graphs.json"
    register_graph(graph, registry)

    delete_graph("Knowledge", registry)

    assert not graph.parent.exists()
    assert list_registered_graphs(registry) == []


def test_delete_graph_keeps_a_directory_that_holds_other_files(tmp_path):
    graph = create_graph(tmp_path / "knowledge", "Knowledge")
    extra = graph.parent / "notes.txt"
    extra.write_text("keep\n", encoding="utf-8")
    registry = tmp_path / "graphs.json"
    register_graph(graph, registry)

    delete_graph("Knowledge", registry)

    assert extra.is_file()
    assert not graph.exists()
    assert graph.parent.is_dir()
    assert list_registered_graphs(registry) == []


def test_missing_graph_file_is_listed_by_folder_name(tmp_path):
    graph = create_graph(tmp_path / "knowledge", "Knowledge")
    registry = tmp_path / "graphs.json"
    register_graph(graph, registry)
    graph.unlink()

    listed = list_registered_graphs(registry)

    assert listed[0][0] == "knowledge"
    assert listed[0][2] is None


def test_register_graph_leaves_no_temporary_file(tmp_path):
    graph = create_graph(tmp_path / "knowledge", "Knowledge")
    registry = tmp_path / "graphs.json"

    register_graph(graph, registry)

    assert list(tmp_path.glob(".graphs.json.*.tmp")) == []
    assert json.loads(registry.read_text(encoding="utf-8")) == [str(graph.resolve())]


def test_concurrent_write_text_atomic_and_register_graph(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from episodic.graph import write_text_atomic

    target = tmp_path / "target.txt"
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda i: write_text_atomic(target, f"payload-{i}\n"), range(40)))

    assert target.read_text(encoding="utf-8").startswith("payload-")
    assert list(tmp_path.glob(".target.txt.*.tmp")) == []

    registry = tmp_path / "graphs.json"
    graphs = [create_graph(tmp_path / f"g{i}", f"Graph {i}") for i in range(12)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda g: register_graph(g, registry), graphs))

    assert len(json.loads(registry.read_text(encoding="utf-8"))) == 12
    assert list(tmp_path.glob(".graphs.json.*.tmp")) == []


def test_register_graph_rejects_duplicate_graph_name_without_corrupting_registry(tmp_path):
    first = create_graph(tmp_path / "one", "Duplicate")
    second = create_graph(tmp_path / "two", "Duplicate")
    registry = tmp_path / "graphs.json"

    register_graph(first, registry)
    with pytest.raises(ValueError, match="already registered"):
        register_graph(second, registry)

    assert json.loads(registry.read_text(encoding="utf-8")) == [str(first.resolve())]
    # Re-registering the exact same graph path remains idempotent.
    register_graph(first, registry)
    assert json.loads(registry.read_text(encoding="utf-8")) == [str(first.resolve())]


@pytest.mark.parametrize("bad_name", [".", "..", "../../outside", "/tmp/outside", "a/../../outside"])
def test_managed_graph_directory_rejects_escapes(tmp_path, bad_name):
    from episodic.graph import managed_graph_directory

    registry = tmp_path / "home" / "graphs.json"
    with pytest.raises(ValueError, match="graphs directory"):
        managed_graph_directory(bad_name, registry)


def test_managed_graph_directory_resolves_valid_name(tmp_path):
    from episodic.graph import managed_graph_directory

    registry = tmp_path / "home" / "graphs.json"
    assert managed_graph_directory("Project", registry) == (tmp_path / "home" / "graphs" / "Project").resolve()


def test_register_and_resolve_normalize_whitespace_in_graph_names(tmp_path):
    from episodic.graph import resolve_registered_graph

    first_dir = tmp_path / "one"
    first_dir.mkdir()
    first = first_dir / "graph.json"
    first.write_text('{"name": "  Trimmed  ", "nodes": [], "edges": [], "payloads": {}}\n', encoding="utf-8")
    second = create_graph(tmp_path / "two", "Trimmed")
    registry = tmp_path / "graphs.json"

    register_graph(first, registry)
    assert resolve_registered_graph("Trimmed", registry) == first
    assert list_registered_graphs(registry)[0][0] == "Trimmed"
    with pytest.raises(ValueError, match="already registered"):
        register_graph(second, registry)

