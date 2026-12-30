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


def test_delete_graph_refuses_symlinked_graph_directory_without_changes(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    graph = create_graph(target, "Knowledge")
    victim = target / "victim.txt"
    victim.write_text("keep\n", encoding="utf-8")
    linked_directory = tmp_path / "linked-graph"
    linked_directory.symlink_to(target, target_is_directory=True)
    registry = tmp_path / "home" / ".episodic" / "graphs.json"
    registry.parent.mkdir(parents=True)
    registry.write_text(
        json.dumps({"Knowledge": str(linked_directory / "graph.json")}),
        encoding="utf-8",
    )
    registry_before = registry.read_text(encoding="utf-8")

    with pytest.raises(ValueError, match="symlink"):
        delete_graph("Knowledge", registry)

    assert registry.read_text(encoding="utf-8") == registry_before
    assert graph.is_file()
    assert victim.read_text(encoding="utf-8") == "keep\n"
    assert linked_directory.is_symlink()


def test_delete_graph_refuses_graph_file_resolving_outside_registered_directory(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    outside_graph = create_graph(target, "Knowledge")
    victim = target / "victim.txt"
    victim.write_text("keep\n", encoding="utf-8")
    graph_dir = tmp_path / "project"
    graph_dir.mkdir()
    (graph_dir / "graph.json").symlink_to(outside_graph)
    registry = tmp_path / "home" / ".episodic" / "graphs.json"
    registry.parent.mkdir(parents=True)
    registry.write_text(
        json.dumps({"Knowledge": str(graph_dir / "graph.json")}),
        encoding="utf-8",
    )
    registry_before = registry.read_text(encoding="utf-8")

    with pytest.raises(ValueError, match="different directory"):
        delete_graph("Knowledge", registry)

    assert registry.read_text(encoding="utf-8") == registry_before
    assert outside_graph.is_file()
    assert victim.read_text(encoding="utf-8") == "keep\n"
    assert (graph_dir / "graph.json").is_symlink()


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


def test_delete_graph_removes_owned_payloads_from_custom_directory_but_keeps_unrelated_files(tmp_path):
    from episodic.ingest.markdown_node import ingest_markdown_node

    graph = create_graph(tmp_path / "knowledge", "Knowledge")
    registry = tmp_path / "home" / ".episodic" / "graphs.json"
    register_graph(graph, registry)
    source = tmp_path / "note.md"
    source.write_text("# Heading\n\nBody text.\n", encoding="utf-8")
    ingest_markdown_node(source, graph)
    payloads = graph.parent / "payloads"
    assert payloads.is_dir()
    assert list(payloads.iterdir())
    notes = graph.parent / "notes.txt"
    notes.write_text("keep me\n", encoding="utf-8")

    delete_graph("Knowledge", registry)

    assert not payloads.exists()
    assert not graph.exists()
    assert notes.read_text(encoding="utf-8") == "keep me\n"
    assert graph.parent.is_dir()
    assert list_registered_graphs(registry) == []
    assert json.loads(registry.read_text(encoding="utf-8")) == {}


def test_delete_graph_removes_managed_directory_with_payloads_context_and_token_ledger(tmp_path):
    from episodic.graph import managed_graph_directory

    registry = tmp_path / "home" / ".episodic" / "graphs.json"
    graph = create_graph(managed_graph_directory("Knowledge", registry), "Knowledge")
    payloads = graph.parent / "payloads"
    payloads.mkdir()
    (payloads / "body.json").write_text("{}\n", encoding="utf-8")
    context = graph.parent / "context"
    context.mkdir()
    (context / "note.md").write_text("# Note\n", encoding="utf-8")
    (graph.parent / "ingest_tokens.json").write_text(
        '{"graph": 0, "nodes": {}}\n', encoding="utf-8"
    )
    register_graph(graph, registry)

    delete_graph("Knowledge", registry)

    assert not graph.parent.exists()
    assert list_registered_graphs(registry) == []
    assert json.loads(registry.read_text(encoding="utf-8")) == {}


def test_delete_graph_leaves_symlinked_payloads_directory_in_place(tmp_path):
    graph = create_graph(tmp_path / "knowledge", "Knowledge")
    outside = tmp_path / "outside"
    outside.mkdir()
    target_file = outside / "keep.txt"
    target_file.write_text("keep\n", encoding="utf-8")
    link = graph.parent / "payloads"
    link.symlink_to(outside, target_is_directory=True)
    registry = tmp_path / "home" / ".episodic" / "graphs.json"
    register_graph(graph, registry)

    delete_graph("Knowledge", registry)

    assert not graph.exists()
    assert link.is_symlink()
    assert target_file.read_text(encoding="utf-8") == "keep\n"
    assert graph.parent.is_dir()
    assert list_registered_graphs(registry) == []
    assert json.loads(registry.read_text(encoding="utf-8")) == {}


def test_delete_graph_leaves_symlinked_context_directory_in_place(tmp_path):
    graph = create_graph(tmp_path / "knowledge", "Knowledge")
    outside = tmp_path / "outside"
    outside.mkdir()
    target_file = outside / "keep.txt"
    target_file.write_text("keep\n", encoding="utf-8")
    link = graph.parent / "context"
    link.symlink_to(outside, target_is_directory=True)
    registry = tmp_path / "home" / ".episodic" / "graphs.json"
    register_graph(graph, registry)

    delete_graph("Knowledge", registry)

    assert not graph.exists()
    assert link.is_symlink()
    assert target_file.read_text(encoding="utf-8") == "keep\n"
    assert graph.parent.is_dir()
    assert list_registered_graphs(registry) == []
    assert json.loads(registry.read_text(encoding="utf-8")) == {}


def test_delete_graph_leaves_managed_directory_with_unrelated_files_in_place(tmp_path):
    from episodic.graph import managed_graph_directory

    registry = tmp_path / "home" / ".episodic" / "graphs.json"
    graph = create_graph(managed_graph_directory("Knowledge", registry), "Knowledge")
    payloads = graph.parent / "payloads"
    payloads.mkdir()
    (payloads / "body.json").write_text("{}\n", encoding="utf-8")
    notes = graph.parent / "notes.txt"
    notes.write_text("keep me\n", encoding="utf-8")
    register_graph(graph, registry)

    delete_graph("Knowledge", registry)

    assert not graph.exists()
    assert payloads.is_dir()
    assert (payloads / "body.json").is_file()
    assert notes.read_text(encoding="utf-8") == "keep me\n"
    assert graph.parent.is_dir()
    assert list_registered_graphs(registry) == []
    assert json.loads(registry.read_text(encoding="utf-8")) == {}


def test_delete_graph_leaves_managed_directory_with_symlinked_token_ledger_in_place(tmp_path):
    from episodic.graph import managed_graph_directory

    registry = tmp_path / "home" / ".episodic" / "graphs.json"
    graph = create_graph(managed_graph_directory("Knowledge", registry), "Knowledge")
    outside_file = tmp_path / "outside-ledger.json"
    outside_file.write_text("keep\n", encoding="utf-8")
    ledger = graph.parent / "ingest_tokens.json"
    ledger.symlink_to(outside_file)
    register_graph(graph, registry)

    delete_graph("Knowledge", registry)

    assert not graph.exists()
    assert ledger.is_symlink()
    assert outside_file.read_text(encoding="utf-8") == "keep\n"
    assert graph.parent.is_dir()
    assert list_registered_graphs(registry) == []
    assert json.loads(registry.read_text(encoding="utf-8")) == {}


def test_delete_graph_leaves_regular_file_named_payloads_in_place(tmp_path):
    graph = create_graph(tmp_path / "knowledge", "Knowledge")
    payloads = graph.parent / "payloads"
    payloads.write_text("keep\n", encoding="utf-8")
    registry = tmp_path / "home" / ".episodic" / "graphs.json"
    register_graph(graph, registry)

    delete_graph("Knowledge", registry)

    assert not graph.exists()
    assert payloads.read_text(encoding="utf-8") == "keep\n"
    assert graph.parent.is_dir()
    assert list_registered_graphs(registry) == []
    assert json.loads(registry.read_text(encoding="utf-8")) == {}


def test_delete_graph_removes_registry_entry_when_owned_cleanup_fails(tmp_path, monkeypatch):
    import shutil

    def _boom(*args, **kwargs):
        raise OSError("boom")

    monkeypatch.setattr(shutil, "rmtree", _boom)
    graph = create_graph(tmp_path / "knowledge", "Knowledge")
    payloads = graph.parent / "payloads"
    payloads.mkdir()
    (payloads / "body.json").write_text("{}\n", encoding="utf-8")
    registry = tmp_path / "home" / ".episodic" / "graphs.json"
    register_graph(graph, registry)

    with pytest.raises(OSError, match="boom"):
        delete_graph("Knowledge", registry)

    assert payloads.is_dir()
    assert list_registered_graphs(registry) == []
    assert json.loads(registry.read_text(encoding="utf-8")) == {}


def test_delete_graph_keeps_registry_entry_when_directory_cannot_be_scanned(tmp_path, monkeypatch):
    def _boom(self):
        raise OSError("boom")

    graph = create_graph(tmp_path / "knowledge", "Knowledge")
    registry = tmp_path / "home" / ".episodic" / "graphs.json"
    register_graph(graph, registry)
    monkeypatch.setattr(Path, "iterdir", _boom)

    with pytest.raises(OSError, match="boom"):
        delete_graph("Knowledge", registry)

    assert graph.is_file()
    assert "Knowledge" in json.loads(registry.read_text(encoding="utf-8"))


def test_delete_graph_keeps_registry_entry_when_graph_file_cannot_be_unlinked(
    tmp_path, monkeypatch
):
    def _boom(self):
        raise OSError("boom")

    graph = create_graph(tmp_path / "knowledge", "Knowledge")
    registry = tmp_path / "home" / ".episodic" / "graphs.json"
    register_graph(graph, registry)
    monkeypatch.setattr(Path, "unlink", _boom)

    with pytest.raises(OSError, match="boom"):
        delete_graph("Knowledge", registry)

    assert graph.is_file()
    assert "Knowledge" in json.loads(registry.read_text(encoding="utf-8"))


def test_delete_graph_leaves_managed_directory_with_symlinked_payloads_in_place(tmp_path):
    from episodic.graph import managed_graph_directory

    registry = tmp_path / "home" / ".episodic" / "graphs.json"
    graph = create_graph(managed_graph_directory("Knowledge", registry), "Knowledge")
    outside = tmp_path / "outside"
    outside.mkdir()
    target_file = outside / "keep.txt"
    target_file.write_text("keep\n", encoding="utf-8")
    link = graph.parent / "payloads"
    link.symlink_to(outside, target_is_directory=True)
    register_graph(graph, registry)

    delete_graph("Knowledge", registry)

    assert not graph.exists()
    assert link.is_symlink()
    assert target_file.read_text(encoding="utf-8") == "keep\n"
    assert graph.parent.is_dir()
    assert list_registered_graphs(registry) == []
    assert json.loads(registry.read_text(encoding="utf-8")) == {}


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
    assert json.loads(registry.read_text(encoding="utf-8")) == {
        "external": str(external.resolve()),
        "valid": str(valid.resolve()),
    }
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


def test_list_registered_graphs_counts_legacy_inline_payloads_without_materializing(tmp_path):
    import tracemalloc
    from datetime import datetime

    from episodic.model import node_id

    legacy_dir = tmp_path / "legacy"
    legacy_dir.mkdir()
    legacy_graph = legacy_dir / "graph.json"
    binary_id = node_id("file", "diagram.bin", "diagram.bin")
    note_id = node_id("file", "note.txt", "note.txt")
    large_payload = "x" * (4 * 1024 * 1024)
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
                "payloads": {binary_id: {"text": large_payload}},
            }
        ),
        encoding="utf-8",
    )
    registry = tmp_path / "graphs.json"
    register_graph(legacy_graph, registry)
    expected_updated = datetime.fromtimestamp(legacy_graph.stat().st_mtime).strftime("%Y-%m-%d %H:%M")

    tracemalloc.start()
    try:
        listed = list_registered_graphs(registry)
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert listed == [("Legacy", legacy_graph.resolve(), 2, expected_updated)]
    assert peak < 1024 * 1024


def test_register_graph_leaves_no_temporary_file(tmp_path):
    graph = create_graph(tmp_path / "knowledge", "Knowledge")
    registry = tmp_path / "graphs.json"

    register_graph(graph, registry)

    assert list(tmp_path.glob(".graphs.json.*.tmp")) == []
    assert json.loads(registry.read_text(encoding="utf-8")) == {"Knowledge": str(graph.resolve())}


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

    assert json.loads(registry.read_text(encoding="utf-8")) == {
        f"Graph {i}": str(graph.resolve()) for i, graph in enumerate(graphs)
    }
    assert list(tmp_path.glob(".graphs.json.*.tmp")) == []


def test_register_graph_rejects_duplicate_graph_name_without_corrupting_registry(tmp_path):
    first = create_graph(tmp_path / "one", "Duplicate")
    second = create_graph(tmp_path / "two", "Duplicate")
    registry = tmp_path / "graphs.json"

    register_graph(first, registry)
    with pytest.raises(ValueError, match="already registered"):
        register_graph(second, registry)

    assert json.loads(registry.read_text(encoding="utf-8")) == {"Duplicate": str(first.resolve())}
    # Re-registering the exact same graph path remains idempotent.
    register_graph(first, registry)
    assert json.loads(registry.read_text(encoding="utf-8")) == {"Duplicate": str(first.resolve())}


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


def test_register_and_legacy_registry_trim_and_validate_folder_name_fallbacks(tmp_path):
    from episodic.graph import resolve_registered_graph

    alpha = create_graph(tmp_path / "one", "Alpha")
    registry = tmp_path / "graphs.json"
    register_graph(alpha, registry)

    padded_dir = tmp_path / " Alpha "
    padded_dir.mkdir()
    padded_graph = padded_dir / "graph.json"
    for content in [None, "{invalid json", '{"nodes": [], "edges": []}\n']:
        if content is None:
            padded_graph.unlink(missing_ok=True)
        else:
            padded_graph.write_text(content, encoding="utf-8")
        with pytest.raises(ValueError, match="already registered: Alpha"):
            register_graph(padded_graph, registry)
    assert json.loads(registry.read_text(encoding="utf-8")) == {"Alpha": str(alpha.resolve())}

    blank_dir = tmp_path / "   "
    blank_dir.mkdir()
    blank_graph = blank_dir / "graph.json"
    with pytest.raises(ValueError, match="cannot be empty"):
        register_graph(blank_graph, registry)
    blank_graph.write_text("{invalid json", encoding="utf-8")
    with pytest.raises(ValueError, match="cannot be empty"):
        register_graph(blank_graph, registry)

    legacy_collision = tmp_path / "legacy_collision.json"
    legacy_collision.write_text(json.dumps([str(padded_graph), str(alpha)]), encoding="utf-8")
    with pytest.raises(ValueError, match="multiple registered graphs have the name: Alpha"):
        resolve_registered_graph("Alpha", legacy_collision)

    legacy_blank = tmp_path / "legacy_blank.json"
    legacy_blank.write_text(json.dumps([str(blank_graph)]), encoding="utf-8")
    with pytest.raises(ValueError, match="invalid graph registry"):
        resolve_registered_graph("Alpha", legacy_blank)


def test_register_graph_checks_edited_or_missing_names_and_renames_cleanly(tmp_path):
    from episodic.graph import resolve_registered_graph

    alpha = create_graph(tmp_path / "one", "Alpha")
    beta = create_graph(tmp_path / "two", "Beta")
    registry = tmp_path / "graphs.json"
    register_graph(alpha, registry)
    register_graph(beta, registry)

    # (a) Registering a graph whose graph.json had "name" edited to collide.
    edited = create_graph(tmp_path / "three", "Gamma")
    edited.write_text('{"name": "Alpha", "nodes": [], "edges": [], "payloads": {}}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="already registered: Alpha"):
        register_graph(edited, registry)

    # (b) Re-registering an existing graph.json after editing its "name" to collide.
    alpha_data = json.loads(alpha.read_text(encoding="utf-8"))
    alpha_data["name"] = "Beta"
    alpha.write_text(json.dumps(alpha_data), encoding="utf-8")
    with pytest.raises(ValueError, match="already registered: Beta"):
        register_graph(alpha, registry)
    assert json.loads(registry.read_text(encoding="utf-8")) == {
        "Alpha": str(alpha.resolve()),
        "Beta": str(beta.resolve()),
    }

    # Re-registering an existing graph.json after renaming to a free name replaces the old key.
    alpha_data["name"] = "  Renamed  "
    alpha.write_text(json.dumps(alpha_data), encoding="utf-8")
    register_graph(alpha, registry)
    assert json.loads(registry.read_text(encoding="utf-8")) == {
        "Beta": str(beta.resolve()),
        "Renamed": str(alpha.resolve()),
    }
    assert resolve_registered_graph("Renamed", registry) == alpha.resolve()


def test_resolve_and_availability_do_not_read_unrelated_graph_files(monkeypatch, tmp_path):
    from episodic.graph import ensure_graph_name_available, resolve_registered_graph

    alpha = create_graph(tmp_path / "dir_a", "Alpha")
    beta = create_graph(tmp_path / "dir_b", "Beta")
    gamma = create_graph(tmp_path / "dir_c", "Gamma")
    registry = tmp_path / "graphs.json"
    register_graph(alpha, registry)
    register_graph(beta, registry)

    reads: list[Path] = []
    original_read_text = Path.read_text

    def spy_read_text(self: Path, *args, **kwargs):
        reads.append(self.resolve())
        if self.resolve() == beta.resolve():
            raise AssertionError("unrelated graph.json should not be read")
        return original_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", spy_read_text)

    assert resolve_registered_graph("Alpha", registry) == alpha.resolve()
    ensure_graph_name_available("Gamma", registry)
    with pytest.raises(ValueError, match="already registered"):
        ensure_graph_name_available("Alpha", registry)
    register_graph(gamma, registry)

    assert alpha.resolve() not in reads
    assert beta.resolve() not in reads
    assert gamma.resolve() in reads


def test_delete_graph_removes_stale_custom_directory_entry_by_registered_name(tmp_path):
    registry = tmp_path / "home" / ".episodic" / "graphs.json"

    keep_dir = tmp_path / "custom_dir_with_notes"
    stale_with_notes = create_graph(keep_dir, "My Project")
    notes = keep_dir / "notes.txt"
    notes.write_text("keep\n", encoding="utf-8")
    register_graph(stale_with_notes, registry)
    stale_with_notes.unlink()

    delete_graph("My Project", registry)

    assert notes.is_file()
    assert list_registered_graphs(registry) == []
    assert json.loads(registry.read_text(encoding="utf-8")) == {}

    empty_dir = tmp_path / "custom_empty_dir"
    stale_empty = create_graph(empty_dir, "Another Project")
    register_graph(stale_empty, registry)
    stale_empty.unlink()

    delete_graph("Another Project", registry)

    assert not empty_dir.exists()
    assert json.loads(registry.read_text(encoding="utf-8")) == {}


def test_resolve_registered_graph_rejects_invalid_dict_schemas(tmp_path):
    from episodic.graph import resolve_registered_graph

    alpha = create_graph(tmp_path / "a", "Alpha")
    beta = create_graph(tmp_path / "b", "Beta")
    registry = tmp_path / "graphs.json"

    for payload in [
        {"": str(alpha)},
        {"   ": str(alpha)},
        {"Alpha": ""},
        {"Alpha": "   "},
        {"Alpha": 123},
        {" Alpha ": str(alpha), "Alpha": str(beta)},
    ]:
        registry.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(ValueError, match="invalid graph registry"):
            resolve_registered_graph("Alpha", registry)

    registry.write_text(
        json.dumps({" Alpha ": str(alpha), "Alpha": str(alpha)}),
        encoding="utf-8",
    )
    assert resolve_registered_graph("Alpha", registry) == alpha.resolve()


def test_legacy_list_registry_resolves_lists_cleans_and_migrates_on_write(tmp_path):
    from episodic.graph import (
        clean_graphs,
        ensure_graph_name_available,
        resolve_registered_graph,
    )

    alpha = create_graph(tmp_path / "dir_a", "Alpha")
    beta = create_graph(tmp_path / "dir_b", "Beta")
    gamma = create_graph(tmp_path / "dir_c", "Gamma")
    stale = tmp_path / "stale_dir" / "graph.json"

    clean_registry = tmp_path / "clean_graphs.json"
    legacy_payload = json.dumps([str(alpha), str(beta), str(stale)])
    clean_registry.write_text(legacy_payload, encoding="utf-8")

    assert resolve_registered_graph("Alpha", clean_registry) == alpha.resolve()
    with pytest.raises(ValueError, match="already registered"):
        ensure_graph_name_available("Alpha", clean_registry)
    assert [row[0] for row in list_registered_graphs(clean_registry)] == [
        "Alpha",
        "Beta",
        "stale_dir",
    ]
    preview = clean_graphs(clean_registry, dry_run=True)
    assert preview["removed_registry_entries"] == [str(stale)]
    assert clean_registry.read_text(encoding="utf-8") == legacy_payload

    cleaned = clean_graphs(clean_registry)
    assert cleaned["removed_registry_entries"] == [str(stale)]
    assert json.loads(clean_registry.read_text(encoding="utf-8")) == {
        "Alpha": str(alpha.resolve()),
        "Beta": str(beta.resolve()),
    }

    reg_registry = tmp_path / "register_graphs.json"
    reg_registry.write_text(json.dumps([str(alpha), str(alpha)]), encoding="utf-8")
    register_graph(alpha, reg_registry)
    assert json.loads(reg_registry.read_text(encoding="utf-8")) == {"Alpha": str(alpha.resolve())}
    register_graph(gamma, reg_registry)
    assert json.loads(reg_registry.read_text(encoding="utf-8")) == {
        "Alpha": str(alpha.resolve()),
        "Gamma": str(gamma.resolve()),
    }

    del_registry = tmp_path / "delete_graphs.json"
    del_registry.write_text(json.dumps([str(alpha), str(beta)]), encoding="utf-8")
    delete_graph("Alpha", del_registry)
    assert json.loads(del_registry.read_text(encoding="utf-8")) == {"Beta": str(beta.resolve())}


def test_legacy_list_registry_rejects_duplicate_names_and_bad_items(tmp_path):
    from episodic.graph import resolve_registered_graph

    first = create_graph(tmp_path / "one", "Dup")
    second = create_graph(tmp_path / "two", "Dup")
    registry = tmp_path / "graphs.json"

    registry.write_text(json.dumps([str(first), str(second)]), encoding="utf-8")
    with pytest.raises(ValueError, match="multiple registered graphs have the name: Dup"):
        resolve_registered_graph("Dup", registry)

    for bad_list in [[123], [""], ["  "]]:
        registry.write_text(json.dumps(bad_list), encoding="utf-8")
        with pytest.raises(ValueError, match="invalid graph registry"):
            resolve_registered_graph("Dup", registry)


def test_create_registered_graph_registers_atomically_and_rejects_duplicates(tmp_path):
    from episodic.graph import create_registered_graph

    registry = tmp_path / "home" / ".episodic" / "graphs.json"
    first_dir = tmp_path / "first"
    second_dir = tmp_path / "second"
    empty_dir = tmp_path / "empty"

    created = create_registered_graph("  Shared  ", first_dir, registry)

    assert created == (first_dir / "graph.json").resolve()
    assert json.loads(created.read_text(encoding="utf-8"))["name"] == "Shared"
    assert json.loads(registry.read_text(encoding="utf-8")) == {"Shared": str(created)}

    with pytest.raises(ValueError, match="already registered"):
        create_registered_graph("Shared", second_dir, registry)
    assert not second_dir.exists()

    with pytest.raises(FileExistsError, match="already exists"):
        create_registered_graph("Other", first_dir, registry)

    with pytest.raises(ValueError, match="cannot be empty"):
        create_registered_graph("   ", empty_dir, registry)
    assert not empty_dir.exists()
    assert json.loads(registry.read_text(encoding="utf-8")) == {"Shared": str(created)}


def test_link_nodes_validates_type_adds_edge_and_preserves_sidecar_payloads(tmp_path):
    from episodic.graph import create_registered_graph, link_nodes
    from episodic.model.document import load_graph, read_payload, save_graph
    from episodic.model.identity import edge_id, node_id
    from episodic.model.types import HotNode, Provenance

    registry = tmp_path / "home" / ".episodic" / "graphs.json"
    graph_path = create_registered_graph("Knowledge", tmp_path / "knowledge", registry)
    source_id = node_id("file", "a.py", "a.py")
    target_id = node_id("file", "b.py", "b.py")
    graph_name, graph = load_graph(graph_path)
    graph.add_node(HotNode(source_id, "file", "a.py", Provenance("a.py", None)))
    graph.add_node(HotNode(target_id, "file", "b.py", Provenance("b.py", None)))
    graph.put_payload(source_id, b"source payload")
    graph.put_payload(target_id, b"\x00binary payload")
    save_graph(graph_path, graph_name, graph)

    edge = link_nodes("Knowledge", source_id, target_id, "calls", path=registry)

    assert edge.id == edge_id(source_id, target_id, "calls")
    assert edge.type == "calls"
    assert edge.source == source_id
    assert edge.target == target_id
    _, reloaded = load_graph(graph_path)
    assert reloaded.neighbors(source_id, edge_type="calls") == (target_id,)
    assert read_payload(graph_path, source_id) == b"source payload"
    assert read_payload(graph_path, target_id) == b"\x00binary payload"

    with pytest.raises(ValueError, match="unknown edge type: bogus"):
        link_nodes("Knowledge", source_id, target_id, "bogus", path=registry)

    with pytest.raises(KeyError, match="missing-node"):
        link_nodes("Knowledge", "missing-node", target_id, "calls", path=registry)


def test_concurrent_bidirectional_merge_graphs_completes_without_deadlock(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    import threading

    from episodic.graph import create_registered_graph, merge_graphs
    from episodic.model.document import load_graph, read_payload, save_graph
    from episodic.model.identity import edge_id, node_id
    from episodic.model.types import Edge, HotNode, Provenance

    registry = tmp_path / "home" / ".episodic" / "graphs.json"
    alpha_path = create_registered_graph("Alpha", tmp_path / "alpha", registry)
    beta_path = create_registered_graph("Beta", tmp_path / "beta", registry)

    a1 = node_id("file", "a1.py", "a1.py")
    a2 = node_id("file", "a2.py", "a2.py")
    b1 = node_id("file", "b1.py", "b1.py")
    b2 = node_id("file", "b2.py", "b2.py")

    alpha_name, alpha = load_graph(alpha_path)
    alpha.add_node(HotNode(a1, "file", "a1.py", Provenance("a1.py", None)))
    alpha.add_node(HotNode(a2, "file", "a2.py", Provenance("a2.py", None)))
    alpha.add_edge(Edge(edge_id(a1, a2, "calls"), "calls", a1, a2))
    alpha.put_payload(a1, b"alpha one")
    save_graph(alpha_path, alpha_name, alpha)

    beta_name, beta = load_graph(beta_path)
    beta.add_node(HotNode(b1, "file", "b1.py", Provenance("b1.py", None)))
    beta.add_node(HotNode(b2, "file", "b2.py", Provenance("b2.py", None)))
    beta.add_edge(Edge(edge_id(b1, b2, "references"), "references", b1, b2))
    beta.put_payload(b1, b"beta one")
    save_graph(beta_path, beta_name, beta)

    expected_nodes = {a1, a2, b1, b2}
    expected_edges = {edge_id(a1, a2, "calls"), edge_id(b1, b2, "references")}
    expected_payloads = {a1: b"alpha one", b1: b"beta one"}

    pool = ThreadPoolExecutor(max_workers=4)
    try:
        for iteration in range(6):
            a_new = node_id("file", f"a_iter_{iteration}.py", f"a_iter_{iteration}.py")
            b_new = node_id("file", f"b_iter_{iteration}.py", f"b_iter_{iteration}.py")
            expected_nodes.update({a_new, b_new})
            expected_payloads[a_new] = f"alpha iter {iteration}".encode("utf-8")
            expected_payloads[b_new] = f"beta iter {iteration}".encode("utf-8")

            an, ag = load_graph(alpha_path)
            ag.add_node(HotNode(a_new, "file", f"a_iter_{iteration}.py", Provenance(f"a_iter_{iteration}.py", None)))
            ag.put_payload(a_new, expected_payloads[a_new])
            save_graph(alpha_path, an, ag)

            bn, bg = load_graph(beta_path)
            bg.add_node(HotNode(b_new, "file", f"b_iter_{iteration}.py", Provenance(f"b_iter_{iteration}.py", None)))
            bg.put_payload(b_new, expected_payloads[b_new])
            save_graph(beta_path, bn, bg)

            barrier = threading.Barrier(4, timeout=5)

            def run_merge(into: str, source: str, gate: threading.Barrier = barrier):
                gate.wait()
                return merge_graphs(into, source, path=registry)

            directions = [("Alpha", "Beta"), ("Beta", "Alpha"), ("Alpha", "Beta"), ("Beta", "Alpha")]
            futures = [pool.submit(run_merge, into, src) for into, src in directions]
            for future in futures:
                assert future.result(timeout=10) == []
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    for graph_path in (alpha_path, beta_path):
        _, loaded = load_graph(graph_path)
        assert set(loaded.nodes) == expected_nodes
        assert set(loaded.edges) == expected_edges
        for nid, payload in expected_payloads.items():
            assert read_payload(graph_path, nid) == payload

    clash_path = create_registered_graph("Clash", tmp_path / "clash", registry)
    clash_name, clash_graph = load_graph(clash_path)
    clash_graph.add_node(HotNode(a1, "file", "a1-renamed.py", Provenance("docs/a1.md", None)))
    save_graph(clash_path, clash_name, clash_graph)
    conflicts = merge_graphs("Alpha", "Clash", path=registry)
    assert [(c.node_id, c.field, c.destination, c.source) for c in conflicts] == [
        (a1, "label", "a1.py", "a1-renamed.py")
    ]

