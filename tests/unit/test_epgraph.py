import json
import zipfile
from datetime import datetime, timezone

import pytest

from episodic.epgraph import load_epgraph, read_manifest, save_epgraph
from episodic.model import Edge, HotNode, MemoryGraph, Provenance, edge_id, node_id
from episodic.model.document import load_graph, read_payload


def _graph(label="Note", body=b"cold body", extra_nodes=()):
    graph = MemoryGraph()
    root = graph.add_node(
        HotNode(
            node_id("directory", "docs", "docs"),
            "directory",
            "docs",
            Provenance("docs", None),
        )
    )
    document = graph.add_node(
        HotNode(
            node_id("document", "docs/note.md", label),
            "document",
            label,
            Provenance("docs/note.md", label),
        )
    )
    chunk = graph.add_node(
        HotNode(
            node_id("chunk", "docs/note.md", "Section"),
            "chunk",
            "Section",
            Provenance("docs/note.md", "Section"),
        )
    )
    for parent, child in ((root, document), (document, chunk)):
        graph.add_edge(
            Edge(
                edge_id(parent.id, child.id, "contains"),
                "contains",
                parent.id,
                child.id,
            )
        )
    graph.add_edge(
        Edge(
            edge_id(root.id, document.id, "references"),
            "references",
            root.id,
            document.id,
        )
    )
    graph.put_payload(document.id, body)
    for node in extra_nodes:
        graph.add_node(node)
    return graph, document


def test_first_save_round_trips_hot_graph_and_cold_body(tmp_path):
    graph, document = _graph()
    bundle = tmp_path / "notes.epgraph"

    info = save_epgraph(bundle, "Code", graph)

    manifest = read_manifest(bundle)
    assert manifest["version"] == 1
    assert manifest["episodes"] == [
        {"fingerprint": info.fingerprint, "saved_at": info.saved_at}
    ]
    assert len(info.fingerprint) == 64
    assert info.saved_at.endswith("Z")
    assert datetime.fromisoformat(info.saved_at.replace("Z", "+00:00")).tzinfo == timezone.utc
    with zipfile.ZipFile(bundle) as archive:
        for entry in archive.namelist():
            assert entry.endswith(".json")
            json.loads(archive.read(entry).decode("utf-8"))

    destination = tmp_path / "loaded"
    loaded_info = load_epgraph(bundle, destination)

    assert loaded_info == info
    name, loaded = load_graph(destination / "graph.json")
    assert name == "Code"
    assert loaded.nodes == graph.nodes
    assert loaded.edges == graph.edges
    assert loaded.nodes[document.id].provenance_ref == document.provenance_ref
    assert read_payload(destination / "graph.json", document.id) == b"cold body"

    from episodic.search import context_search

    _hot_name, loaded_hot = load_graph(destination / "graph.json", load_payloads=False)
    package = context_search(loaded_hot, document.id, "Note", strategy="algorithmic_walk")
    assert [(hit.id, hit.rank) for hit in package.ranked_documents] == [(document.id, 1)]


def test_conflict_change_appends_a_new_episode(tmp_path):
    from episodic.model import MergeConflict

    graph, document = _graph()
    bundle = tmp_path / "conflicts.epgraph"
    first = save_epgraph(bundle, graph)

    graph.conflicts.append(
        MergeConflict(document.id, "label", "Note", "Other")
    )
    second = save_epgraph(bundle, graph)

    assert second.fingerprint != first.fingerprint
    assert len(read_manifest(bundle)["episodes"]) == 2


@pytest.mark.parametrize(
    "manifest",
    [
        {"version": True, "episodes": []},
        {"version": 1, "episodes": [{"fingerprint": "a" * 64, "saved_at": "2026-01-01T00:00:00+00:00"}]},
    ],
)
def test_manifest_requires_version_one_and_utc_z_timestamp(tmp_path, manifest):
    bundle = tmp_path / "bad.epgraph"
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))

    with pytest.raises(ValueError):
        read_manifest(bundle)


def test_saving_the_same_graph_again_leaves_one_episode_and_file_unchanged(tmp_path):
    graph, _document = _graph()
    bundle = tmp_path / "notes.epgraph"

    first = save_epgraph(bundle, graph, name="Notes")
    before = bundle.read_bytes()
    second = save_epgraph(bundle, graph, name="Notes")

    assert second == first
    assert bundle.read_bytes() == before
    assert len(read_manifest(bundle)["episodes"]) == 1


def test_second_save_appends_and_keeps_earlier_episode_loadable(tmp_path):
    graph = MemoryGraph()
    root = graph.add_node(HotNode("root", "directory", "root", Provenance("root", None)))
    first_doc = graph.add_node(
        HotNode("first", "document", "First", Provenance("first.md", None))
    )
    graph.add_edge(Edge(edge_id("root", "first", "contains"), "contains", "root", "first"))
    graph.put_payload("first", b"first body")
    bundle = tmp_path / "history.epgraph"

    first = save_epgraph(
        bundle,
        graph,
        saved_at=datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc),
    )
    with zipfile.ZipFile(bundle) as archive:
        earlier_entries = {
            name: archive.read(name)
            for name in archive.namelist()
            if name != "manifest.json"
        }

    graph.put_payload("first", b"second body")
    second_node = graph.add_node(
        HotNode("second", "document", "Second", Provenance("second.md", None))
    )
    graph.add_edge(Edge(edge_id("root", "second", "contains"), "contains", "root", "second"))
    graph.put_payload("second", b"second node body")
    second = save_epgraph(
        bundle,
        graph,
        saved_at=datetime(2026, 1, 1, 11, 0, tzinfo=timezone.utc),
    )

    assert first.fingerprint != second.fingerprint
    episodes = read_manifest(bundle)["episodes"]
    assert [item["fingerprint"] for item in episodes] == [
        first.fingerprint,
        second.fingerprint,
    ]
    with zipfile.ZipFile(bundle) as archive:
        for name, data in earlier_entries.items():
            assert archive.read(name) == data

    latest_dir = tmp_path / "latest"
    assert load_epgraph(bundle, latest_dir) == second
    _name, latest = load_graph(latest_dir / "graph.json")
    assert set(latest.nodes) == {"root", "first", "second"}
    assert read_payload(latest_dir / "graph.json", "first") == b"second body"

    first_dir = tmp_path / "first"
    assert load_epgraph(bundle, first_dir, fingerprint=first.fingerprint) == first
    _name, earlier = load_graph(first_dir / "graph.json")
    assert set(earlier.nodes) == {"root", "first"}
    assert read_payload(first_dir / "graph.json", "first") == b"first body"

    between_dir = tmp_path / "between"
    assert (
        load_epgraph(
            bundle,
            between_dir,
            at="2026-01-01T10:30:00Z",
        )
        == first
    )
    assert set(load_graph(between_dir / "graph.json")[1].nodes) == {"root", "first"}


def test_hostile_payload_node_id_is_rejected_without_writing_anything(tmp_path):
    graph, _document = _graph(
        extra_nodes=[
            HotNode("../../outside", "document", "escape", Provenance("x", None))
        ]
    )
    graph.put_payload("../../outside", b"evil")
    bundle = tmp_path / "bundle.epgraph"

    with pytest.raises(ValueError, match="escapes episode"):
        save_epgraph(bundle, graph)

    assert not bundle.exists()
    assert list(tmp_path.iterdir()) == []
    assert not (tmp_path.parent / "outside.json").exists()


def test_tampered_episode_fails_fingerprint_check_without_writing_destination(tmp_path):
    graph, document = _graph()
    bundle = tmp_path / "valid.epgraph"
    info = save_epgraph(bundle, graph, name="Notes")
    tampered = tmp_path / "tampered.epgraph"
    payload_suffix = "/payloads/" + document.id + ".json"
    with zipfile.ZipFile(bundle) as source, zipfile.ZipFile(tampered, "w") as target:
        for item in source.infolist():
            data = source.read(item)
            if item.filename.endswith(payload_suffix):
                data = json.dumps({"text": "tampered body"}).encode("utf-8")
            target.writestr(item.filename, data)

    assert read_manifest(tampered)["episodes"][0]["fingerprint"] == info.fingerprint
    destination = tmp_path / "out"
    with pytest.raises(ValueError, match="fingerprint"):
        load_epgraph(tampered, destination, fingerprint=info.fingerprint)

    assert not destination.exists()


def test_load_rejects_a_hostile_payload_entry_without_writing_destination(tmp_path):
    graph, _document = _graph()
    bundle = tmp_path / "valid.epgraph"
    save_epgraph(bundle, graph)
    crafted = tmp_path / "crafted.epgraph"
    with zipfile.ZipFile(bundle) as source, zipfile.ZipFile(crafted, "w") as target:
        for item in source.infolist():
            if item.filename.endswith("/payloads/" + _document.id + ".json"):
                target.writestr("episodes/000000/payloads/../../outside.json", source.read(item))
            else:
                target.writestr(item, source.read(item))

    destination = tmp_path / "out"
    with pytest.raises(ValueError, match="escapes episode"):
        load_epgraph(crafted, destination)

    assert not destination.exists()
    assert not (tmp_path.parent / "outside.json").exists()


def test_save_epgraph_accepts_a_current_graph_json_path(tmp_path):
    from episodic.model.document import save_graph

    graph, document = _graph()
    source = tmp_path / "graph.json"
    save_graph(source, "Code", graph)
    bundle = tmp_path / "from-source.epgraph"

    info = save_epgraph(bundle, "Named", source)

    destination = tmp_path / "loaded-from-source"
    assert load_epgraph(bundle, destination) == info
    name, loaded = load_graph(destination / "graph.json")
    assert name == "Named"
    assert loaded.nodes == graph.nodes
    assert read_payload(destination / "graph.json", document.id) == b"cold body"


def test_load_rejects_missing_fingerprint_and_early_time_without_writing(tmp_path):
    graph, _document = _graph()
    bundle = tmp_path / "history.epgraph"
    info = save_epgraph(
        bundle,
        graph,
        saved_at=datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc),
    )

    missing_dir = tmp_path / "missing-fingerprint"
    with pytest.raises(ValueError, match="episode fingerprint not found"):
        load_epgraph(bundle, missing_dir, fingerprint="0" * 64)
    assert not missing_dir.exists()

    early_dir = tmp_path / "early"
    with pytest.raises(ValueError, match="no episode at or before"):
        load_epgraph(bundle, early_dir, at="2026-01-01T09:59:59Z")
    assert not early_dir.exists()

    both_dir = tmp_path / "both"
    with pytest.raises(ValueError, match="pass only one of fingerprint or at/time"):
        load_epgraph(
            bundle,
            both_dir,
            fingerprint=info.fingerprint,
            at="2026-01-01T10:00:00Z",
        )
    assert not both_dir.exists()

    exact_dir = tmp_path / "exact"
    assert load_epgraph(bundle, exact_dir, at="2026-01-01T10:00:00Z") == info
    assert (exact_dir / "graph.json").is_file()


def test_neighbor_read_on_a_loaded_graph_does_not_need_the_cold_body(tmp_path, monkeypatch):
    graph = MemoryGraph()
    root = graph.add_node(HotNode("root", "directory", "root", Provenance("root", None)))
    document = graph.add_node(
        HotNode("doc", "document", "Note", Provenance("note.md", None))
    )
    graph.add_edge(Edge(edge_id("root", "doc", "contains"), "contains", "root", "doc"))
    graph.put_payload("doc", b"cold body that neighbors must not read")
    bundle = tmp_path / "notes.epgraph"
    save_epgraph(bundle, graph)
    destination = tmp_path / "loaded"
    load_epgraph(bundle, destination)

    def refuse(self, node_id):
        raise AssertionError("neighbor read touched a cold payload")

    def refuse_payload_store(*args, **kwargs):
        raise AssertionError("hot load read the payload store")

    monkeypatch.setattr(MemoryGraph, "get_payload", refuse)
    monkeypatch.setattr("episodic.model.document._load_payload_store", refuse_payload_store)
    _name, hot = load_graph(destination / "graph.json", load_payloads=False)

    assert hot.neighbors(root.id, edge_type="contains") == (document.id,)
    assert hot.payloads == {}


def test_corrupt_epgraph_is_a_value_error_without_writing(tmp_path):
    broken = tmp_path / "broken.epgraph"
    broken.write_text("not a zip", encoding="utf-8")
    destination = tmp_path / "out"

    with pytest.raises(ValueError, match="invalid epgraph"):
        read_manifest(broken)
    with pytest.raises(ValueError, match="invalid epgraph"):
        load_epgraph(broken, destination)
    with pytest.raises(ValueError, match="invalid epgraph"):
        save_epgraph(broken, _graph()[0])

    assert not destination.exists()
