import json
from pathlib import Path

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


def test_delete_graph_removes_managed_context_directory(tmp_path):
    from episodic.graph import managed_graph_directory

    registry = tmp_path / "home" / ".episodic" / "graphs.json"
    graph = create_graph(managed_graph_directory("Knowledge", registry), "Knowledge")
    context = graph.parent / "context"
    context.mkdir()
    (context / "source.md").write_text("# Private context\n", encoding="utf-8")
    register_graph(graph, registry)

    delete_graph("Knowledge", registry)

    assert not graph.parent.exists()
    assert list_registered_graphs(registry) == []


def test_delete_graph_refuses_to_remove_the_managed_graph_root(tmp_path):
    from episodic.graph import managed_graph_directory

    registry = tmp_path / "home" / ".episodic" / "graphs.json"
    root = managed_graph_directory("Knowledge", registry).parent
    graph = create_graph(root, "Knowledge")
    register_graph(graph, registry)

    with pytest.raises(ValueError, match="unsafe graph directory"):
        delete_graph("Knowledge", registry)

    assert graph.is_file()
    assert root.is_dir()


def test_delete_graph_refuses_to_remove_symlinked_home_directory(monkeypatch, tmp_path):
    real_home = tmp_path / "real-home"
    real_home.mkdir()
    home_link = tmp_path / "home-link"
    home_link.symlink_to(real_home, target_is_directory=True)
    monkeypatch.setenv("HOME", str(home_link))

    registry = tmp_path / "registry" / "graphs.json"
    graph = create_graph(Path.home(), "Knowledge")
    register_graph(graph, registry)

    with pytest.raises(ValueError, match="unsafe graph directory"):
        delete_graph("Knowledge", registry)

    assert graph.is_file()
    assert real_home.is_dir()
    assert home_link.is_symlink()


def test_delete_graph_refuses_to_remove_symlinked_working_directory(monkeypatch, tmp_path):
    real_cwd = tmp_path / "real-cwd"
    real_cwd.mkdir()
    cwd_link = tmp_path / "cwd-link"
    cwd_link.symlink_to(real_cwd, target_is_directory=True)
    monkeypatch.chdir(cwd_link)

    registry = tmp_path / "registry" / "graphs.json"
    graph = create_graph(Path("."), "Knowledge")
    register_graph(graph, registry)

    with pytest.raises(ValueError, match="unsafe graph directory"):
        delete_graph("Knowledge", registry)

    assert graph.is_file()
    assert real_cwd.is_dir()
    assert cwd_link.is_symlink()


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


def test_clean_graphs_dry_run_reports_exact_registry_and_managed_directory_candidates(tmp_path):
    from episodic.graph import clean_graphs, managed_graph_directory

    registry = tmp_path / "home" / ".episodic" / "graphs.json"
    valid = create_graph(managed_graph_directory("valid", registry), "valid")
    stale = managed_graph_directory("stale", registry) / "graph.json"
    orphan = managed_graph_directory("orphan", registry)
    orphan.mkdir(parents=True)
    (orphan / "context").mkdir()
    external = create_graph(tmp_path / "project" / "graph", "external")
    register_graph(valid, registry)
    register_graph(stale, registry)
    register_graph(external, registry)
    original_registry = registry.read_text(encoding="utf-8")

    result = clean_graphs(registry, dry_run=True)

    assert result == {
        "dry_run": True,
        "removed_registry_entries": [str(stale.resolve())],
        "removed_directories": [str(orphan.resolve())],
    }
    assert registry.read_text(encoding="utf-8") == original_registry
    assert orphan.is_dir()
    assert valid.is_file() and external.is_file()

    cleaned = clean_graphs(registry)

    assert cleaned == {**result, "dry_run": False}
    assert json.loads(registry.read_text(encoding="utf-8")) == sorted(
        [str(external.resolve()), str(valid.resolve())]
    )
    assert not orphan.exists()
    assert valid.is_file() and external.is_file()


def test_clean_graphs_never_follows_managed_directory_symlinks(tmp_path):
    from episodic.graph import clean_graphs, managed_graph_directory

    registry = tmp_path / "home" / ".episodic" / "graphs.json"
    orphan = managed_graph_directory("orphan", registry)
    orphan.mkdir(parents=True)
    external = tmp_path / "external"
    external.mkdir()
    (external / "keep.txt").write_text("keep\n", encoding="utf-8")
    link = managed_graph_directory("linked", registry)
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(external, target_is_directory=True)

    preview = clean_graphs(registry, dry_run=True)
    cleaned = clean_graphs(registry)

    assert preview["removed_directories"] == [str(orphan.resolve())]
    assert cleaned["removed_directories"] == preview["removed_directories"]
    assert not orphan.exists()
    assert link.is_symlink()
    assert (external / "keep.txt").is_file()


def test_delete_node_cascades_only_unshared_chunks_and_removes_owned_context(tmp_path):
    from episodic.graph import delete_node
    from episodic.ingest.markdown_node import ingest_file_context
    from episodic.model.document import load_graph, save_graph
    from episodic.model.identity import edge_id
    from episodic.model.types import Edge, HotNode, Provenance

    registry = tmp_path / "home" / ".episodic" / "graphs.json"
    graph_path = create_graph(tmp_path / "graphs" / "Knowledge", "Knowledge")
    register_graph(graph_path, registry)
    source = tmp_path / "repository" / "source.ts"
    source.parent.mkdir()
    source.write_text("export const value = 1;\n", encoding="utf-8")
    ingested = ingest_file_context(
        source,
        graph_path,
        "# Private context\n\nBody.\n\n# Shared\n\nUsed elsewhere.\n",
    )
    context_path = Path(ingested["context_path"])
    graph_name, graph = load_graph(graph_path)
    other_id = "other-document"
    other = HotNode(other_id, "document", "Other", Provenance(str(source), None))
    graph.add_node(other)
    shared_id = next(
        node_id for node_id in ingested["chunk_ids"] if graph.nodes[node_id].label == "Shared"
    )
    graph.add_edge(Edge(edge_id(other_id, shared_id, "references"), "references", other_id, shared_id))
    graph.extra_provenance[ingested["document_id"]] = [Provenance("merged.md", None)]
    save_graph(graph_path, graph_name, graph)

    result = delete_node("Knowledge", ingested["document_id"], path=registry)
    _name, saved = load_graph(graph_path)

    assert result == {
        "deleted": ingested["document_id"],
        "removed_nodes": sorted(
            [ingested["document_id"], next(
                node_id for node_id in ingested["chunk_ids"] if node_id != shared_id
            )]
        ),
        "removed_edges": 3,
        "removed_context_files": [str(context_path.resolve())],
    }
    assert ingested["document_id"] not in saved.nodes
    assert ingested["document_id"] not in saved.payloads
    assert ingested["document_id"] not in saved.extra_provenance
    assert shared_id in saved.nodes and shared_id in saved.payloads
    assert saved.neighbors(other_id) == (shared_id,)
    assert not context_path.exists()
    assert source.read_text(encoding="utf-8") == "export const value = 1;\n"


def test_delete_node_does_not_follow_context_directory_symlink(tmp_path):
    from episodic.graph import delete_node
    from episodic.model.document import load_graph, save_graph
    from episodic.model.types import HotNode, Provenance

    registry = tmp_path / "home" / ".episodic" / "graphs.json"
    graph_path = create_graph(tmp_path / "graphs" / "Knowledge", "Knowledge")
    register_graph(graph_path, registry)
    external = tmp_path / "external"
    external.mkdir()
    external_file = external / "source.md"
    external_file.write_text("# Keep me\n", encoding="utf-8")
    (graph_path.parent / "context").symlink_to(external, target_is_directory=True)
    graph_name, graph = load_graph(graph_path)
    document = HotNode(
        "external-context-document",
        "document",
        "External context",
        Provenance(str(graph_path.parent / "context" / "source.md")),
    )
    graph.add_node(document)
    save_graph(graph_path, graph_name, graph)

    result = delete_node("Knowledge", document.id, path=registry)

    assert result["removed_context_files"] == []
    assert external_file.read_text(encoding="utf-8") == "# Keep me\n"


def test_missing_graph_file_is_listed_by_folder_name(tmp_path):
    graph = create_graph(tmp_path / "knowledge", "Knowledge")
    registry = tmp_path / "graphs.json"
    register_graph(graph, registry)
    graph.unlink()

    listed = list_registered_graphs(registry)

    assert listed[0][0] == "knowledge"
    assert listed[0][2] is None


def test_list_registered_graphs_counts_legacy_inline_payloads_without_decoding(
    monkeypatch, tmp_path
):
    import base64

    import episodic.model.document as document
    from episodic.model import node_id

    legacy_dir = tmp_path / "legacy"
    legacy_dir.mkdir()
    legacy_graph = legacy_dir / "graph.json"
    binary_id = node_id("file", "diagram.bin", "diagram.bin")
    note_id = node_id("file", "note.txt", "note.txt")
    legacy_graph.write_text(
        json.dumps(
            {
                "name": "Legacy",
                "nodes": [
                    {
                        "id": binary_id,
                        "type": "file",
                        "label": "diagram.bin",
                        "provenance": {"source_path": "diagram.bin", "locator": None},
                    },
                    {
                        "id": note_id,
                        "type": "file",
                        "label": "note.txt",
                        "provenance": {"source_path": "note.txt", "locator": None},
                    },
                ],
                "edges": [],
                "payloads": {
                    binary_id: {
                        "base64": base64.b64encode(b"\x89PNG\r\n\x1a\n").decode("ascii")
                    },
                    note_id: {"text": '{"payloads": {"text": "brace }"}}'},
                },
            }
        ),
        encoding="utf-8",
    )
    registry = tmp_path / "graphs.json"
    register_graph(legacy_graph, registry)

    def fail_decode(_payload):
        raise AssertionError("payload decoded")

    monkeypatch.setattr(document, "_decode_payload", fail_decode)
    listed = list_registered_graphs(registry)

    assert listed[0][:3] == ("Legacy", legacy_graph.resolve(), 2)
    assert listed[0][3]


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

