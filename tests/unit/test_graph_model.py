import json
from pathlib import Path

import pytest

from episodic.model import EDGE_TYPES, Edge, HotNode, MemoryGraph, Provenance, edge_id, node_id
from episodic.model.document import load_graph, read_payload, save_graph


def memory_graph():
    return MemoryGraph()


def hot_node(name: str, symbol: str) -> HotNode:
    return HotNode(
        node_id("symbol", "src/auth.py", symbol),
        "symbol",
        name,
        Provenance("src/auth.py", symbol),
    )


def test_node_id_is_stable_hex():
    first = node_id("symbol", "src/auth.py", "login")
    second = node_id("symbol", "src/auth.py", "login")

    assert first == second
    assert len(first) == 64
    assert first != node_id("symbol", "src/auth.py", "logout")


@pytest.mark.parametrize("edge_type", sorted(EDGE_TYPES))
def test_locked_edge_types_construct(edge_type):
    Edge(edge_id("a", "b", edge_type), edge_type, "a", "b")


def test_unknown_edge_type_is_rejected():
    with pytest.raises(ValueError):
        Edge(edge_id("a", "b", "mentions"), "mentions", "a", "b")


def test_neighbors_returns_only_the_requested_type():
    graph = memory_graph()
    caller = hot_node("login", "login")
    callee = hot_node("check", "check")
    other = hot_node("format", "format")
    graph.add_node(caller)
    graph.add_node(callee)
    graph.add_node(other)
    graph.add_edge(Edge(edge_id(caller.id, callee.id, "calls"), "calls", caller.id, callee.id))
    graph.add_edge(Edge(edge_id(caller.id, other.id, "imports"), "imports", caller.id, other.id))

    assert graph.neighbors(caller.id, edge_type="calls") == (callee.id,)
    assert graph.neighbors(callee.id, edge_type="calls", direction="in") == (caller.id,)


def test_removing_an_edge_updates_both_neighbor_indexes():
    graph = memory_graph()
    caller = graph.add_node(hot_node("login", "login"))
    callee = graph.add_node(hot_node("check", "check"))
    edge = Edge(edge_id(caller.id, callee.id, "calls"), "calls", caller.id, callee.id)
    graph.add_edge(edge)

    assert graph.remove_edge(edge.id) == edge
    assert graph.neighbors(caller.id, edge_type="calls") == ()
    assert graph.neighbors(callee.id, edge_type="calls", direction="in") == ()
    assert edge.id not in graph.edges
    assert graph.remove_edge(edge.id) is None


def test_incident_edges_are_deduplicated_and_ordered_without_scanning_edges():
    graph = memory_graph()
    before = graph.add_node(hot_node("before", "before"))
    center = graph.add_node(hot_node("center", "center"))
    after = graph.add_node(hot_node("after", "after"))
    outgoing = graph.add_edge(
        Edge(edge_id(center.id, after.id, "references"), "references", center.id, after.id)
    )
    self_loop = graph.add_edge(Edge(edge_id(center.id, center.id, "calls"), "calls", center.id, center.id))
    incoming = graph.add_edge(
        Edge(edge_id(before.id, center.id, "imports"), "imports", before.id, center.id)
    )

    class NoScan(dict):
        def __iter__(self):
            raise AssertionError("scanned all edges")

    graph.edges = NoScan(graph.edges)

    assert tuple(graph._incident_edges(center.id)) == tuple(
        sorted((outgoing, self_loop, incoming), key=lambda edge: edge.id)
    )


def test_removing_a_node_clears_incident_edges_indexes_and_payload():
    graph = memory_graph()
    incoming = graph.add_node(hot_node("incoming", "incoming"))
    removed = graph.add_node(hot_node("removed", "removed"))
    outgoing = graph.add_node(hot_node("outgoing", "outgoing"))
    incoming_edge = graph.add_edge(
        Edge(edge_id(incoming.id, removed.id, "calls"), "calls", incoming.id, removed.id)
    )
    outgoing_edge = graph.add_edge(
        Edge(edge_id(removed.id, outgoing.id, "references"), "references", removed.id, outgoing.id)
    )
    graph.put_payload(removed.id, b"removed payload")

    graph.remove_node(removed.id)

    assert removed.id not in graph.nodes
    assert removed.id not in graph.incoming
    assert removed.id not in graph.outgoing
    assert removed.id not in graph.payloads
    assert incoming_edge.id not in graph.edges
    assert outgoing_edge.id not in graph.edges
    assert graph.neighbors(incoming.id, direction="out") == ()
    assert graph.neighbors(outgoing.id, direction="in") == ()
    assert graph.incoming[incoming.id] == {}
    assert graph.outgoing[outgoing.id] == {}


def test_removing_a_node_clears_extra_provenance():
    into = memory_graph()
    source = memory_graph()
    removed = into.add_node(hot_node("removed", "removed"))
    kept = into.add_node(hot_node("kept", "kept"))
    source.add_node(HotNode(removed.id, "symbol", "other", Provenance("docs/removed.md", None)))
    source.add_node(HotNode(kept.id, "symbol", "other-kept", Provenance("docs/kept.md", None)))
    into.merge(source)
    assert removed.id in into.extra_provenance
    assert kept.id in into.extra_provenance

    into.remove_node(removed.id)

    assert removed.id not in into.nodes
    assert removed.id not in into.extra_provenance
    assert [ref.source_path for ref in into.extra_provenance[kept.id]] == ["docs/kept.md"]


def test_removing_a_node_drops_its_merge_conflicts(tmp_path):
    into = memory_graph()
    source = memory_graph()
    removed = into.add_node(hot_node("removed", "removed"))
    kept = into.add_node(hot_node("kept", "kept"))
    source.add_node(HotNode(removed.id, "file", "other", Provenance("docs/removed.md", None)))
    source.add_node(HotNode(kept.id, "symbol", "other-kept", Provenance("docs/kept.md", None)))
    into.merge(source)
    kept_conflicts = [item for item in into.conflicts if item.node_id == kept.id]
    assert {item.field for item in into.conflicts if item.node_id == removed.id} == {"label", "type"}
    assert [item.field for item in kept_conflicts] == ["label"]
    assert removed.id in into.extra_provenance

    into.remove_node(removed.id)

    assert into.conflicts == kept_conflicts
    assert removed.id not in into.extra_provenance
    assert [ref.source_path for ref in into.extra_provenance[kept.id]] == ["docs/kept.md"]
    path = tmp_path / "graph.json"
    save_graph(path, "Code", into)
    _, loaded = load_graph(path)
    assert loaded.conflicts == kept_conflicts
    assert removed.id not in loaded.extra_provenance


def test_same_pair_can_have_two_edge_types():
    graph = memory_graph()
    left = hot_node("left", "left")
    right = hot_node("right", "right")
    graph.add_node(left)
    graph.add_node(right)
    calls = graph.add_edge(Edge(edge_id(left.id, right.id, "calls"), "calls", left.id, right.id))
    refs = graph.add_edge(
        Edge(edge_id(left.id, right.id, "references"), "references", left.id, right.id)
    )

    assert calls.id != refs.id


def test_readding_the_same_fingerprint_keeps_one_node():
    graph = memory_graph()
    first = graph.add_node(hot_node("login", "login"))
    second = graph.add_node(hot_node("renamed", "login"))

    assert first.id == second.id
    assert len(graph.nodes) == 1
    assert graph.nodes[first.id].label == "login"


def test_neighbors_missing_node_raises():
    graph = memory_graph()
    with pytest.raises(KeyError):
        graph.neighbors("missing")


def test_typed_neighbors_do_not_scan_the_adjacency_map():
    graph = memory_graph()
    caller = graph.add_node(hot_node("login", "login"))
    callee = graph.add_node(hot_node("check", "check"))
    graph.add_edge(Edge(edge_id(caller.id, callee.id, "calls"), "calls", caller.id, callee.id))

    class NoScan(dict):
        def __iter__(self):
            raise AssertionError("scanned adjacency")

    graph.outgoing[caller.id] = NoScan(graph.outgoing[caller.id])

    assert graph.neighbors(caller.id, edge_type="calls") == (callee.id,)


def test_payload_change_does_not_change_neighbors():
    graph = memory_graph()
    caller = graph.add_node(hot_node("login", "login"))
    callee = graph.add_node(hot_node("check", "check"))
    graph.add_edge(Edge(edge_id(caller.id, callee.id, "calls"), "calls", caller.id, callee.id))
    before = graph.neighbors(caller.id, edge_type="calls")

    graph.put_payload(caller.id, b"source bytes")

    assert graph.neighbors(caller.id, edge_type="calls") == before
    assert set(HotNode.__dataclass_fields__) == {"id", "type", "label", "provenance_ref"}
    assert caller.provenance_ref.source_path == "src/auth.py"


def test_neighbors_does_not_read_payload():
    graph = memory_graph()
    caller = graph.add_node(hot_node("login", "login"))
    graph.put_payload(caller.id, b"source bytes")

    def fail(_node_id: str) -> bytes:
        raise AssertionError("payload read")

    graph.get_payload = fail
    assert graph.neighbors(caller.id, edge_type="calls") == ()


def test_merge_copies_nodes_and_edges_that_exist_only_on_source():
    into = memory_graph()
    source = memory_graph()
    login = into.add_node(hot_node("login", "login"))
    check = source.add_node(hot_node("check", "check"))
    source.add_node(hot_node("login", "login"))
    source.add_edge(Edge(edge_id(login.id, check.id, "calls"), "calls", login.id, check.id))
    source_labels = {node.label for node in source.nodes.values()}

    into.merge(source)

    assert check.id in into.nodes
    assert into.neighbors(login.id, edge_type="calls") == (check.id,)
    assert {node.label for node in source.nodes.values()} == source_labels


def test_merge_keeps_destination_label_and_records_the_clash():
    into = memory_graph()
    source = memory_graph()
    kept = into.add_node(hot_node("login", "login"))
    source.add_node(HotNode(kept.id, "file", "renamed", Provenance("docs/login.md", None)))

    into.merge(source)

    assert into.nodes[kept.id].label == "login"
    assert into.nodes[kept.id].type == "symbol"
    assert into.nodes[kept.id].provenance_ref.source_path == "src/auth.py"
    assert {item.field for item in into.conflicts} == {"label", "type"}
    assert into.extra_provenance[kept.id][0].source_path == "docs/login.md"
    assert source.nodes[kept.id].label == "renamed"

    into.merge(source)

    assert len(into.conflicts) == 2
    assert len(into.extra_provenance[kept.id]) == 1


def test_merge_records_distinct_label_clashes_from_three_sources(tmp_path):
    into = memory_graph()
    b = memory_graph()
    c = memory_graph()
    node = into.add_node(hot_node("login", "login"))
    b.add_node(HotNode(node.id, "symbol", "signin", Provenance("b.md", None)))
    c.add_node(HotNode(node.id, "file", "auth", Provenance("c.md", None)))

    into.merge(b)
    into.merge(c)

    label_clashes = [item for item in into.conflicts if item.field == "label"]
    type_clashes = [item for item in into.conflicts if item.field == "type"]
    assert into.nodes[node.id].label == "login"
    assert {item.source for item in label_clashes} == {"signin", "auth"}
    assert len(type_clashes) == 1
    assert {ref.source_path for ref in into.extra_provenance[node.id]} == {"b.md", "c.md"}

    path = tmp_path / "graph.json"
    save_graph(path, "Code", into)
    _, loaded = load_graph(path)
    assert loaded.conflicts == into.conflicts
    assert loaded.extra_provenance == into.extra_provenance

    assert into.merge(b) == []
    assert into.merge(c) == []


def test_merge_appends_provenance_for_same_conflicting_value(tmp_path):
    into = memory_graph()
    b = memory_graph()
    c = memory_graph()
    node = into.add_node(hot_node("login", "login"))
    b.add_node(HotNode(node.id, "symbol", "signin", Provenance("b.md", None)))
    c.add_node(HotNode(node.id, "symbol", "signin", Provenance("c.md", None)))

    into.merge(b)
    into.merge(c)

    label_clashes = [item for item in into.conflicts if item.field == "label"]
    assert len(label_clashes) == 1
    assert label_clashes[0].source == "signin"
    assert {ref.source_path for ref in into.extra_provenance[node.id]} == {"b.md", "c.md"}


def test_merge_handles_many_clashing_nodes_in_linear_time():
    into = memory_graph()
    source = memory_graph()
    for index in range(3000):
        symbol = f"node-{index}"
        into.add_node(hot_node("login", symbol))
        source.add_node(
            HotNode(
                node_id("symbol", "src/auth.py", symbol),
                "symbol",
                "clash",
                Provenance(f"docs/{symbol}.md", None),
            )
        )

    added = into.merge(source)

    assert len(added) == 3000
    assert len(into.conflicts) == 3000


def test_merge_copies_payload_for_a_source_only_node():
    into = memory_graph()
    source = memory_graph()
    check = source.add_node(hot_node("check", "check"))
    source.put_payload(check.id, b"pdf-bytes")

    into.merge(source)

    assert into.get_payload(check.id) == b"pdf-bytes"


def test_merge_copies_payload_onto_an_existing_node_that_has_none():
    into = memory_graph()
    source = memory_graph()
    login = into.add_node(hot_node("login", "login"))
    source.add_node(hot_node("login", "login"))
    source.put_payload(login.id, b"pdf-bytes")

    into.merge(source)

    assert into.nodes[login.id].label == "login"
    assert into.get_payload(login.id) == b"pdf-bytes"


def test_untyped_neighbors_lists_each_node_once():
    graph = memory_graph()
    caller = graph.add_node(hot_node("login", "login"))
    callee = graph.add_node(hot_node("check", "check"))
    graph.add_edge(Edge(edge_id(caller.id, callee.id, "calls"), "calls", caller.id, callee.id))
    graph.add_edge(
        Edge(edge_id(caller.id, callee.id, "references"), "references", caller.id, callee.id)
    )

    assert graph.neighbors(caller.id) == (callee.id,)


def test_unknown_direction_raises():
    graph = memory_graph()
    caller = graph.add_node(hot_node("login", "login"))

    with pytest.raises(ValueError):
        graph.neighbors(caller.id, direction="both")


def test_save_graph_writes_payloads_to_side_store(tmp_path):
    graph = memory_graph()
    caller = graph.add_node(hot_node("login", "login"))
    graph.put_payload(caller.id, b"source bytes")
    path = tmp_path / "graph.json"
    save_graph(path, "Code", graph)

    saved = json.loads(path.read_text(encoding="utf-8"))
    side = json.loads((path.parent / "payloads" / f"{caller.id}.json").read_text(encoding="utf-8"))
    assert saved["payloads"] == {}
    assert side == {"text": "source bytes"}


def test_save_graph_rewrites_inline_payloads_to_side_store(tmp_path):
    import base64

    graph = memory_graph()
    caller = graph.add_node(hot_node("login", "login"))
    callee = graph.add_node(hot_node("check", "check"))
    graph.add_edge(Edge(edge_id(caller.id, callee.id, "calls"), "calls", caller.id, callee.id))
    path = tmp_path / "graph.json"
    raw_binary = b"\xff\xfebinary"
    inline = {
        "name": "Code",
        "nodes": [
            {
                "id": caller.id,
                "type": caller.type,
                "label": caller.label,
                "provenance": {"source_path": "src/auth.py", "locator": None},
            },
            {
                "id": callee.id,
                "type": callee.type,
                "label": callee.label,
                "provenance": {"source_path": "src/auth.py", "locator": None},
            },
        ],
        "edges": [
            {
                "id": edge_id(caller.id, callee.id, "calls"),
                "type": "calls",
                "source": caller.id,
                "target": callee.id,
            }
        ],
        "payloads": {
            caller.id: {"text": "inline note"},
            callee.id: {"base64": base64.b64encode(raw_binary).decode("ascii")},
        },
        "conflicts": [
            {
                "node_id": caller.id,
                "field": "label",
                "destination": "login",
                "source": "other",
            }
        ],
        "extra_provenance": {
            caller.id: [{"source_path": "docs/extra.md", "locator": None}]
        },
    }
    path.write_text(json.dumps(inline), encoding="utf-8")

    assert read_payload(path, caller.id) == b"inline note"
    assert read_payload(path, callee.id) == raw_binary

    _name, hot_only = load_graph(path, load_payloads=False)
    assert hot_only.conflicts and hot_only.extra_provenance
    assert hot_only.neighbors(caller.id) == (callee.id,)
    save_graph(path, "Code", hot_only)

    saved = json.loads(path.read_text(encoding="utf-8"))

    assert saved["payloads"] == {}
    assert read_payload(path, caller.id) == b"inline note"
    assert read_payload(path, callee.id) == raw_binary
    assert saved["conflicts"] == inline["conflicts"]
    assert saved["extra_provenance"] == inline["extra_provenance"]
    assert {node["id"] for node in saved["nodes"]} == {caller.id, callee.id}


def test_read_payload_prefers_inline_over_stale_side_store(tmp_path):
    graph = memory_graph()
    caller = graph.add_node(hot_node("login", "login"))
    path = tmp_path / "graph.json"
    path.write_text(
        json.dumps(
            {
                "name": "Code",
                "nodes": [
                    {
                        "id": caller.id,
                        "type": caller.type,
                        "label": caller.label,
                        "provenance": {"source_path": "src/auth.py", "locator": None},
                    }
                ],
                "edges": [],
                "payloads": {caller.id: {"text": "canonical"}},
            }
        ),
        encoding="utf-8",
    )
    store = path.parent / "payloads"
    store.mkdir()
    (store / f"{caller.id}.json").write_text('{"text": "stale"}\n', encoding="utf-8")

    assert read_payload(path, caller.id) == b"canonical"


def test_save_graph_removes_stale_payload_files(tmp_path):
    graph = memory_graph()
    caller = graph.add_node(hot_node("login", "login"))
    graph.put_payload(caller.id, b"keep")
    path = tmp_path / "graph.json"
    save_graph(path, "Code", graph)
    stale = path.parent / "payloads" / "stale.json"
    stale.write_text('{"text": "old"}\n', encoding="utf-8")

    graph.remove_node(caller.id)
    save_graph(path, "Code", graph)

    assert not stale.exists()
    assert not (path.parent / "payloads" / f"{caller.id}.json").exists()


def test_save_graph_rejects_payload_id_climbing_out_of_store(tmp_path):
    graph_dir = tmp_path / "graph"
    graph_dir.mkdir()
    path = graph_dir / "graph.json"
    bad_id = "../../outside"
    path.write_text(
        json.dumps(
            {
                "name": "Code",
                "nodes": [
                    {
                        "id": bad_id,
                        "type": "document",
                        "label": "escape",
                        "provenance": {"source_path": "notes/escape.md", "locator": None},
                    }
                ],
                "edges": [],
                "payloads": {bad_id: {"text": "evil"}},
            }
        ),
        encoding="utf-8",
    )
    _name, graph = load_graph(path, load_payloads=False)

    with pytest.raises(ValueError) as excinfo:
        save_graph(path, "Code", graph)

    assert bad_id in str(excinfo.value)
    assert not (tmp_path / "outside.json").exists()
    assert not (graph_dir / "payloads").exists()


def test_read_payload_rejects_id_climbing_out_of_store(tmp_path):
    graph_dir = tmp_path / "graph"
    graph_dir.mkdir()
    path = graph_dir / "graph.json"
    path.write_text(
        json.dumps({"name": "Code", "nodes": [], "edges": [], "payloads": {}}),
        encoding="utf-8",
    )
    (tmp_path / "outside.json").write_text('{"text": "outside"}\n', encoding="utf-8")
    bad_id = "../../outside"

    with pytest.raises(ValueError) as excinfo:
        read_payload(path, bad_id)

    assert bad_id in str(excinfo.value)


def test_load_graph_rejects_payload_symlink_escaping_store(tmp_path):
    graph = memory_graph()
    caller = graph.add_node(hot_node("login", "login"))
    callee = graph.add_node(hot_node("check", "check"))
    graph.put_payload(caller.id, b"source bytes")
    graph.put_payload(callee.id, b"other bytes")
    path = tmp_path / "graph.json"
    save_graph(path, "Code", graph)
    original_graph = path.read_bytes()

    outside = tmp_path / "outside.json"
    outside.write_text("outside secret not json", encoding="utf-8")
    link = path.parent / "payloads" / f"{caller.id}.json"
    link.unlink()
    link.symlink_to(outside)

    with pytest.raises(ValueError, match="escapes"):
        load_graph(path, load_payloads=True)

    assert path.read_bytes() == original_graph
    assert link.is_symlink()
    assert outside.read_text(encoding="utf-8") == "outside secret not json"
    _name, hot = load_graph(path, load_payloads=False)
    assert hot.payloads == {}
    assert set(hot.nodes) == {caller.id, callee.id}


def test_read_payload_rejects_symlink_escaping_store(tmp_path):
    graph = memory_graph()
    caller = graph.add_node(hot_node("login", "login"))
    graph.put_payload(caller.id, b"source bytes")
    path = tmp_path / "graph.json"
    save_graph(path, "Code", graph)

    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"text": "outside secret"}), encoding="utf-8")
    link = path.parent / "payloads" / f"{caller.id}.json"
    link.unlink()
    link.symlink_to(outside)

    with pytest.raises(ValueError):
        read_payload(path, caller.id)


def test_save_graph_replaces_symlinked_payload_file_inside_store(tmp_path):
    graph = memory_graph()
    caller = graph.add_node(hot_node("login", "login"))
    callee = graph.add_node(hot_node("check", "check"))
    graph.put_payload(caller.id, b"source bytes")
    graph.put_payload(callee.id, b"other bytes")
    path = tmp_path / "graph.json"
    save_graph(path, "Code", graph)

    link = path.parent / "payloads" / f"{caller.id}.json"
    link.unlink()
    link.symlink_to(path.parent / "payloads" / f"{callee.id}.json")

    graph.put_payload(caller.id, b"new source bytes")
    save_graph(path, "Code", graph)

    assert not link.is_symlink()
    assert read_payload(path, caller.id) == b"new source bytes"
    assert read_payload(path, callee.id) == b"other bytes"


def test_ordinary_payload_round_trips_through_save_and_read(tmp_path):
    graph = memory_graph()
    note = graph.add_node(hot_node("ingested note", "note text"))
    graph.put_payload(note.id, b"an ordinary ingested note")
    path = tmp_path / "graph.json"

    save_graph(path, "Notes", graph)

    assert read_payload(path, note.id) == b"an ordinary ingested note"


def test_load_graph_can_skip_payloads_without_losing_graph_structure(tmp_path):
    graph = memory_graph()
    caller = graph.add_node(hot_node("login", "login"))
    callee = graph.add_node(hot_node("check", "check"))
    graph.add_edge(Edge(edge_id(caller.id, callee.id, "calls"), "calls", caller.id, callee.id))
    graph.put_payload(caller.id, b"source bytes")
    path = tmp_path / "graph.json"
    save_graph(path, "Code", graph)

    name, without_payloads = load_graph(path, load_payloads=False)
    _, with_payloads = load_graph(path)

    assert name == "Code"
    assert without_payloads.nodes == graph.nodes
    assert without_payloads.edges == graph.edges
    assert without_payloads.payloads == {}
    assert with_payloads.payloads == {caller.id: b"source bytes"}


def _write_inline_payload_graph(path, payload: str):
    caller = hot_node("login", "login")
    callee = hot_node("check", "check")
    edge = Edge(edge_id(caller.id, callee.id, "calls"), "calls", caller.id, callee.id)
    path.write_text(
        json.dumps(
            {
                "name": "Code",
                "nodes": [
                    {
                        "id": caller.id,
                        "type": caller.type,
                        "label": caller.label,
                        "provenance": {
                            "source_path": caller.provenance_ref.source_path,
                            "locator": caller.provenance_ref.locator,
                        },
                    },
                    {
                        "id": callee.id,
                        "type": callee.type,
                        "label": callee.label,
                        "provenance": {
                            "source_path": callee.provenance_ref.source_path,
                            "locator": callee.provenance_ref.locator,
                        },
                    },
                ],
                "edges": [
                    {
                        "id": edge.id,
                        "type": edge.type,
                        "source": edge.source,
                        "target": edge.target,
                    }
                ],
                "payloads": {caller.id: {"text": payload}},
                "conflicts": [],
                "extra_provenance": {},
            }
        ),
        encoding="utf-8",
    )
    return caller, callee, edge


def test_load_graph_hot_skips_a_multi_megabyte_inline_payload(tmp_path):
    payload = "cold payload text " * 150_000
    path = tmp_path / "graph.json"
    caller, callee, edge = _write_inline_payload_graph(path, payload)

    name, hot = load_graph(path, load_payloads=False)

    assert name == "Code"
    assert set(hot.nodes) == {caller.id, callee.id}
    assert hot.edges == {edge.id: edge}
    assert hot.neighbors(caller.id) == (callee.id,)
    assert hot.payloads == {}


def test_load_graph_full_load_returns_a_multi_megabyte_inline_payload(tmp_path):
    payload = "cold payload text " * 150_000
    path = tmp_path / "graph.json"
    caller, _callee, _edge = _write_inline_payload_graph(path, payload)

    _name, full = load_graph(path)

    assert full.get_payload(caller.id) == payload.encode("utf-8")


def test_load_graph_side_store_hot_load_has_the_same_nodes_and_edges_as_full(tmp_path):
    graph = memory_graph()
    caller = graph.add_node(hot_node("login", "login"))
    callee = graph.add_node(hot_node("check", "check"))
    graph.add_edge(Edge(edge_id(caller.id, callee.id, "calls"), "calls", caller.id, callee.id))
    graph.put_payload(caller.id, b"source bytes")
    path = tmp_path / "graph.json"
    save_graph(path, "Code", graph)

    _hot_name, hot = load_graph(path, load_payloads=False)
    _full_name, full = load_graph(path)

    assert set(hot.nodes) == set(full.nodes)
    assert hot.edges == full.edges
    assert hot.payloads == {}
    assert full.payloads == {caller.id: b"source bytes"}


def test_load_graph_hot_rejects_invalid_graph_json_like_full_load(tmp_path):
    path = tmp_path / "graph.json"
    path.write_text('{"name": "Code", "nodes": [}', encoding="utf-8")

    with pytest.raises(ValueError):
        load_graph(path, load_payloads=False)
    with pytest.raises(ValueError):
        load_graph(path)


def test_load_graph_hot_accepts_escaped_backslashes_in_a_large_skipped_payload(tmp_path):
    payload = "C:\\users\\new " * 200_000
    path = tmp_path / "graph.json"
    caller, _callee, _edge = _write_inline_payload_graph(path, payload)

    _name, hot = load_graph(path, load_payloads=False)
    _name, full = load_graph(path)

    assert len(hot.nodes) == 2
    assert full.get_payload(caller.id) == payload.encode("utf-8")


def test_load_graph_hot_rejects_invalid_json_inside_a_large_skipped_payload(tmp_path):
    payload = "unused" * 200_000
    path = tmp_path / "graph.json"
    _write_inline_payload_graph(path, payload)
    broken = path.read_text(encoding="utf-8").replace('"text": "unused', '"text": "unused\\q', 1)
    path.write_text(broken, encoding="utf-8")

    with pytest.raises(ValueError, match="invalid graph.json"):
        load_graph(path, load_payloads=False)


@pytest.mark.parametrize("payload_bytes", [b"bad\x01text", b"bad\xfftext"])
def test_load_graph_hot_rejects_invalid_strings_in_a_skipped_payload(tmp_path, payload_bytes):
    path = tmp_path / "graph.json"
    path.write_bytes(
        b'{"name": "Code", "nodes": [], "edges": [], "payloads": {"n": {"text": "'
        + payload_bytes
        + b'"}}}'
    )

    with pytest.raises(ValueError):
        load_graph(path, load_payloads=False)
    with pytest.raises(ValueError):
        load_graph(path)


def test_load_graph_hot_loads_a_large_side_store_graph(tmp_path):
    graph = memory_graph()
    note = graph.add_node(
        HotNode(
            node_id("document", "docs/big.md", "big"),
            "document",
            "big label " * 120_000,
            Provenance("docs/big.md", None),
        )
    )
    path = tmp_path / "graph.json"
    save_graph(path, "Big", graph)

    assert path.stat().st_size > 1024 * 1024
    _name, hot = load_graph(path, load_payloads=False)

    assert hot.nodes == graph.nodes
    assert hot.nodes[note.id].label == graph.nodes[note.id].label


def test_save_hot_loaded_graph_preserves_side_store_bodies(tmp_path):
    graph = memory_graph()
    caller = graph.add_node(hot_node("login", "login"))
    callee = graph.add_node(hot_node("check", "check"))
    graph.put_payload(caller.id, b"login body")
    graph.put_payload(callee.id, b"check body")
    path = tmp_path / "graph.json"
    save_graph(path, "Code", graph)

    _name, hot = load_graph(path, load_payloads=False)
    assert hot.payloads == {}
    hot.nodes[caller.id] = HotNode(
        caller.id, caller.type, "Login renamed", caller.provenance_ref
    )
    save_graph(path, "Code", hot)

    assert read_payload(path, caller.id) == b"login body"
    assert read_payload(path, callee.id) == b"check body"
    _, reloaded = load_graph(path)
    assert reloaded.nodes[caller.id].label == "Login renamed"
    assert reloaded.payloads == {caller.id: b"login body", callee.id: b"check body"}


def test_save_hot_loaded_graph_uses_caller_supplied_body(tmp_path):
    graph = memory_graph()
    caller = graph.add_node(hot_node("login", "login"))
    callee = graph.add_node(hot_node("check", "check"))
    graph.put_payload(caller.id, b"login body")
    graph.put_payload(callee.id, b"check body")
    path = tmp_path / "graph.json"
    save_graph(path, "Code", graph)

    _name, hot = load_graph(path, load_payloads=False)
    hot.put_payload(caller.id, b"new login body")
    save_graph(path, "Code", hot)

    assert read_payload(path, caller.id) == b"new login body"
    assert read_payload(path, callee.id) == b"check body"


def test_failed_save_keeps_old_graph_bodies_and_stale_body_with_no_temp_files(tmp_path):
    graph = memory_graph()
    keep = graph.add_node(hot_node("keep", "keep"))
    stale = graph.add_node(hot_node("stale", "stale"))
    graph.put_payload(keep.id, b"old keep body")
    graph.put_payload(stale.id, b"stale body")
    path = tmp_path / "graph.json"
    save_graph(path, "Code", graph)
    store = path.parent / "payloads"
    original_graph = path.read_bytes()
    original_keep = (store / f"{keep.id}.json").read_bytes()
    original_stale = (store / f"{stale.id}.json").read_bytes()

    _, hot = load_graph(path, load_payloads=False)
    hot.remove_node(stale.id)
    hot.put_payload(keep.id, b"new keep body")
    new_node = hot.add_node(hot_node("new", "new"))
    hot.put_payload(new_node.id, b"new node body")

    import episodic.graph as graph_module

    original_write = graph_module.write_text_atomic

    def failing_graph_write(target, text):
        if Path(target) == path:
            raise OSError("graph write failed")
        original_write(target, text)

    graph_module.write_text_atomic = failing_graph_write
    try:
        with pytest.raises(OSError, match="graph write failed"):
            save_graph(path, "Code", hot)
    finally:
        graph_module.write_text_atomic = original_write

    assert path.read_bytes() == original_graph
    assert (store / f"{keep.id}.json").read_bytes() == original_keep
    assert (store / f"{stale.id}.json").read_bytes() == original_stale
    assert sorted(item.name for item in store.iterdir()) == sorted(
        [f"{keep.id}.json", f"{stale.id}.json"]
    )
    assert list(path.parent.glob(".*")) == []


def test_save_writes_only_new_or_changed_body_files(tmp_path):
    import os

    graph = memory_graph()
    unchanged = graph.add_node(hot_node("unchanged", "unchanged"))
    changed = graph.add_node(hot_node("changed", "changed"))
    graph.put_payload(unchanged.id, b"same body")
    graph.put_payload(changed.id, b"old body")
    path = tmp_path / "graph.json"
    save_graph(path, "Code", graph)
    store = path.parent / "payloads"
    unchanged_path = store / f"{unchanged.id}.json"
    changed_path = store / f"{changed.id}.json"
    unchanged_path.chmod(0o644)
    os.utime(unchanged_path, ns=(1_000_000_000, 1_000_000_000))
    before_stat = unchanged_path.stat()
    before_changed = changed_path.read_bytes()

    graph.put_payload(changed.id, b"new body")
    save_graph(path, "Code", graph)

    after_stat = unchanged_path.stat()
    assert after_stat.st_mtime_ns == before_stat.st_mtime_ns
    assert after_stat.st_ino == before_stat.st_ino
    assert unchanged_path.read_bytes() == b'{"text": "same body"}\n'
    assert changed_path.read_bytes() != before_changed
    assert read_payload(path, changed.id) == b"new body"
    assert not any(item.name.startswith(".") for item in store.iterdir())


def test_save_leaves_no_temp_files_after_success_and_removes_stale_after_commit(tmp_path):
    graph = memory_graph()
    keep = graph.add_node(hot_node("keep", "keep"))
    stale = graph.add_node(hot_node("stale", "stale"))
    graph.put_payload(keep.id, b"keep body")
    graph.put_payload(stale.id, b"stale body")
    path = tmp_path / "graph.json"
    save_graph(path, "Code", graph)
    stale_path = path.parent / "payloads" / f"{stale.id}.json"

    graph.remove_node(stale.id)
    save_graph(path, "Code", graph)

    assert not stale_path.exists()
    assert sorted(item.name for item in (path.parent / "payloads").iterdir()) == [
        f"{keep.id}.json"
    ]


def test_load_save_and_read_reject_symlinked_payload_store(tmp_path):
    graph = memory_graph()
    caller = graph.add_node(hot_node("login", "login"))
    graph.put_payload(caller.id, b"secret body")
    path = tmp_path / "graph.json"
    save_graph(path, "Code", graph)
    store = path.parent / "payloads"
    import shutil

    shutil.rmtree(store)
    outside = tmp_path / "outside"
    outside.mkdir()
    body_file = outside / f"{caller.id}.json"
    body_file.write_text('{"text": "outside body"}\n', encoding="utf-8")
    store.symlink_to(outside, target_is_directory=True)
    original_graph = path.read_bytes()

    with pytest.raises(ValueError):
        load_graph(path)
    with pytest.raises(ValueError):
        load_graph(path, load_payloads=False)
    with pytest.raises(ValueError):
        read_payload(path, caller.id)
    with pytest.raises(ValueError):
        save_graph(path, "Code", graph)

    assert path.read_bytes() == original_graph
    assert body_file.read_text(encoding="utf-8") == '{"text": "outside body"}\n'
    assert sorted(item.name for item in outside.iterdir()) == [body_file.name]
    assert store.is_symlink()


def test_save_rejects_payload_path_resolving_outside_graph_directory(tmp_path):
    graph_dir = tmp_path / "graph"
    graph_dir.mkdir()
    path = graph_dir / "graph.json"
    outside = tmp_path / "outside.json"
    outside.write_text('{"text": "outside"}\n', encoding="utf-8")
    graph = memory_graph()
    caller = graph.add_node(hot_node("login", "login"))
    graph.put_payload(caller.id, b"new body")
    store = graph_dir / "payloads"
    store.mkdir()
    (store / f"{caller.id}.json").symlink_to(outside)
    path.write_text(
        json.dumps({"name": "Code", "nodes": [], "edges": [], "payloads": {}}),
        encoding="utf-8",
    )
    original_graph = path.read_bytes()

    with pytest.raises(ValueError):
        save_graph(path, "Code", graph)

    assert path.read_bytes() == original_graph
    assert outside.read_text(encoding="utf-8") == '{"text": "outside"}\n'
    assert (store / f"{caller.id}.json").is_symlink()


def test_failed_body_promotion_restores_graph_and_previous_bodies(tmp_path):
    import os

    graph = memory_graph()
    keep = graph.add_node(hot_node("keep", "keep"))
    stale = graph.add_node(hot_node("stale", "stale"))
    graph.put_payload(keep.id, b"old keep body")
    graph.put_payload(stale.id, b"stale body")
    path = tmp_path / "graph.json"
    save_graph(path, "Code", graph)
    store = path.parent / "payloads"
    original_graph = path.read_bytes()
    keep_path = store / f"{keep.id}.json"
    original_keep = keep_path.read_bytes()
    original_stale = (store / f"{stale.id}.json").read_bytes()

    _, hot = load_graph(path, load_payloads=False)
    hot.remove_node(stale.id)
    hot.put_payload(keep.id, b"new keep body")
    new_node = hot.add_node(hot_node("new", "new"))
    hot.put_payload(new_node.id, b"new node body")

    original_replace = os.replace

    def fail_new_body_promotion(src, dst):
        if Path(src).suffix == ".tmp" and Path(dst) == keep_path:
            raise OSError("promote failed")
        return original_replace(src, dst)

    os.replace = fail_new_body_promotion
    try:
        with pytest.raises(OSError, match="promote failed"):
            save_graph(path, "Code", hot)
    finally:
        os.replace = original_replace

    assert path.read_bytes() == original_graph
    assert keep_path.read_bytes() == original_keep
    assert (store / f"{stale.id}.json").read_bytes() == original_stale
    assert not (store / f"{new_node.id}.json").exists()
    assert sorted(item.name for item in store.iterdir()) == sorted(
        [f"{keep.id}.json", f"{stale.id}.json"]
    )
    assert list(path.parent.glob(".*")) == []


def test_save_graph_cleanup_failure_keeps_committed_graph_and_bodies(tmp_path, monkeypatch):
    graph = memory_graph()
    keep = graph.add_node(hot_node("keep", "keep"))
    stale = graph.add_node(hot_node("stale", "stale"))
    graph.put_payload(keep.id, b"old keep body")
    graph.put_payload(stale.id, b"stale body")
    path = tmp_path / "graph.json"
    save_graph(path, "Code", graph)
    store = path.parent / "payloads"

    _, hot = load_graph(path, load_payloads=False)
    hot.remove_node(stale.id)
    hot.put_payload(keep.id, b"new keep body")
    added = hot.add_node(hot_node("new", "new"))
    hot.put_payload(added.id, b"new node body")

    original_unlink = Path.unlink
    failures = {"remaining": 1}

    def fail_backup_cleanup(self, *args, **kwargs):
        if self.suffix == ".bak" and failures["remaining"]:
            failures["remaining"] -= 1
            raise OSError("backup cleanup failed")
        return original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_backup_cleanup)

    save_graph(path, "Code", hot)

    name, reloaded = load_graph(path)
    assert name == "Code"
    assert set(reloaded.nodes) == {keep.id, added.id}
    assert read_payload(path, keep.id) == b"new keep body"
    assert read_payload(path, added.id) == b"new node body"
    assert read_payload(path, stale.id) is None
    assert sorted(
        item.name for item in store.iterdir() if not item.name.startswith(".")
    ) == sorted([f"{keep.id}.json", f"{added.id}.json"])
    assert not any(item.suffix == ".tmp" for item in store.iterdir())
    assert list(path.parent.glob(".*.tmp")) == []


def test_save_graph_from_full_load_removes_removed_payload(tmp_path):
    graph = memory_graph()
    node = graph.add_node(hot_node("login", "login"))
    graph.put_payload(node.id, b"old body")
    path = tmp_path / "graph.json"
    save_graph(path, "Code", graph)

    _name, loaded = load_graph(path)
    loaded.payloads.pop(node.id)
    save_graph(path, "Code", loaded)

    assert read_payload(path, node.id) is None
    assert not (path.parent / "payloads" / f"{node.id}.json").exists()
    assert load_graph(path)[1].payloads == {}


def test_save_hot_loaded_graph_removes_popped_payload_and_keeps_untouched(tmp_path):
    graph = memory_graph()
    dropped = graph.add_node(hot_node("dropped", "dropped"))
    kept = graph.add_node(hot_node("kept", "kept"))
    graph.put_payload(dropped.id, b"dropped body")
    graph.put_payload(kept.id, b"kept body")
    path = tmp_path / "graph.json"
    save_graph(path, "Code", graph)

    _name, hot = load_graph(path, load_payloads=False)
    hot.payloads.pop(dropped.id, None)
    save_graph(path, "Code", hot)

    assert read_payload(path, dropped.id) is None
    assert not (path.parent / "payloads" / f"{dropped.id}.json").exists()
    assert read_payload(path, kept.id) == b"kept body"


def test_save_hot_loaded_graph_clears_removal_when_payload_is_put_again(tmp_path):
    graph = memory_graph()
    node = graph.add_node(hot_node("login", "login"))
    graph.put_payload(node.id, b"old body")
    path = tmp_path / "graph.json"
    save_graph(path, "Code", graph)

    _name, hot = load_graph(path, load_payloads=False)
    hot.payloads.pop(node.id, None)
    hot.put_payload(node.id, b"new body")
    save_graph(path, "Code", hot)

    assert read_payload(path, node.id) == b"new body"


def test_large_side_store_graph_empty_payload_marker_before_large_tail_bypasses_json_decode(
    tmp_path, monkeypatch
):
    graph = memory_graph()
    node = graph.add_node(hot_node("note", "note"))
    graph.put_payload(node.id, b"body")
    graph.extra_provenance[node.id] = [
        Provenance("x" * 1000, None) for _ in range(1200)
    ]
    path = tmp_path / "graph.json"
    save_graph(path, "Code", graph)

    raw = path.read_bytes()
    marker_index = raw.index(b'"payloads": {}')
    assert len(raw) - marker_index > 1024 * 1024
    assert marker_index < len(raw) - 256 * 1024
    _name, hot = load_graph(path, load_payloads=False)
    graph_text = path.read_text(encoding="utf-8")

    import episodic.model.document as document

    original_loads = json.loads

    def refuse_graph_document_load(value, *args, **kwargs):
        if value == graph_text:
            raise AssertionError("decoded graph.json unnecessarily")
        return original_loads(value, *args, **kwargs)

    monkeypatch.setattr(document.json, "loads", refuse_graph_document_load)
    assert read_payload(path, node.id) == b"body"
    save_graph(path, "Code", hot)
    assert read_payload(path, node.id) == b"body"


def test_save_hot_loaded_graph_preserves_untouched_bodies_without_decoding(tmp_path, monkeypatch):
    graph = memory_graph()
    untouched = graph.add_node(hot_node("untouched", "untouched"))
    changed = graph.add_node(hot_node("changed", "changed"))
    removed = graph.add_node(hot_node("removed", "removed"))
    graph.put_payload(untouched.id, b"untouched body")
    graph.put_payload(changed.id, b"old changed body")
    graph.put_payload(removed.id, b"removed body")
    path = tmp_path / "graph.json"
    save_graph(path, "Code", graph)
    store = path.parent / "payloads"
    untouched_path = store / f"{untouched.id}.json"
    untouched_bytes = untouched_path.read_bytes()
    untouched_stat = untouched_path.stat()

    _name, hot = load_graph(path, load_payloads=False)
    hot.put_payload(changed.id, b"new changed body")
    hot.remove_node(removed.id)

    import episodic.model.document as document

    original_decode = document._decode_payload

    def refuse_untouched_decode(payload):
        if payload == {"text": "untouched body"}:
            raise AssertionError("decoded untouched cold body")
        return original_decode(payload)

    monkeypatch.setattr(document, "_decode_payload", refuse_untouched_decode)
    save_graph(path, "Code", hot)
    monkeypatch.setattr(document, "_decode_payload", original_decode)

    after_stat = untouched_path.stat()
    assert untouched_path.read_bytes() == untouched_bytes
    assert after_stat.st_mtime_ns == untouched_stat.st_mtime_ns
    assert after_stat.st_ino == untouched_stat.st_ino
    assert read_payload(path, untouched.id) == b"untouched body"
    assert read_payload(path, changed.id) == b"new changed body"
    assert read_payload(path, removed.id) is None
    assert not (store / f"{removed.id}.json").exists()


def test_save_graph_skips_graph_document_json_decode_for_empty_inline_payloads(
    tmp_path, monkeypatch
):
    graph = memory_graph()
    node = graph.add_node(hot_node("note", "note"))
    graph.put_payload(node.id, b"body")
    path = tmp_path / "graph.json"
    save_graph(path, "Code", graph)
    _name, hot = load_graph(path, load_payloads=False)
    hot.nodes[node.id] = HotNode(node.id, node.type, "renamed", node.provenance_ref)

    import episodic.model.document as document

    original_loads = document.json.loads
    parsed_documents = []

    def record_loads(value, *args, **kwargs):
        parsed_documents.append(value)
        return original_loads(value, *args, **kwargs)

    monkeypatch.setattr(document.json, "loads", record_loads)
    save_graph(path, "Code", hot)

    assert parsed_documents == []
    assert read_payload(path, node.id) == b"body"


def test_read_payload_skips_graph_document_json_decode_for_empty_inline_payloads(
    tmp_path, monkeypatch
):
    graph = memory_graph()
    node = graph.add_node(hot_node("note", "note"))
    graph.put_payload(node.id, b"body")
    path = tmp_path / "graph.json"
    save_graph(path, "Code", graph)
    graph_text = path.read_text(encoding="utf-8")

    import episodic.model.document as document

    original_loads = document.json.loads
    parsed_documents = []

    def record_loads(value, *args, **kwargs):
        parsed_documents.append(value)
        return original_loads(value, *args, **kwargs)

    monkeypatch.setattr(document.json, "loads", record_loads)

    assert read_payload(path, node.id) == b"body"
    assert graph_text not in parsed_documents


def test_read_payload_parity_for_inline_side_mixed_and_missing_nodes(tmp_path):
    graph = memory_graph()
    inline_only = graph.add_node(hot_node("inline only", "inline-only"))
    side_only = graph.add_node(hot_node("side only", "side-only"))
    both = graph.add_node(hot_node("both", "both"))
    missing = hot_node("missing", "missing")
    graph.put_payload(inline_only.id, b"stale inline side")
    graph.put_payload(side_only.id, b"side body")
    graph.put_payload(both.id, b"stale side for both")
    path = tmp_path / "graph.json"
    save_graph(path, "Code", graph)
    saved = json.loads(path.read_text(encoding="utf-8"))
    saved["payloads"] = {
        inline_only.id: {"text": "canonical inline"},
        both.id: {"text": "canonical both"},
    }
    path.write_text(json.dumps(saved, indent=2) + "\n", encoding="utf-8")

    assert read_payload(path, inline_only.id) == b"canonical inline"
    assert read_payload(path, side_only.id) == b"side body"
    assert read_payload(path, both.id) == b"canonical both"
    assert read_payload(path, missing.id) is None


def test_save_hot_loaded_graph_rejects_escaping_payload_symlink(tmp_path):
    graph = memory_graph()
    keep = graph.add_node(hot_node("keep", "keep"))
    escaped = graph.add_node(hot_node("escaped", "escaped"))
    graph.put_payload(keep.id, b"keep body")
    graph.put_payload(escaped.id, b"escaped body")
    path = tmp_path / "graph.json"
    save_graph(path, "Code", graph)
    store = path.parent / "payloads"
    outside = tmp_path / "outside.json"
    outside.write_text('{"text": "outside"}\n', encoding="utf-8")
    link = store / f"{escaped.id}.json"
    link.unlink()
    link.symlink_to(outside)
    original_graph = path.read_bytes()

    _name, hot = load_graph(path, load_payloads=False)
    hot.nodes[keep.id] = HotNode(keep.id, keep.type, "renamed", keep.provenance_ref)

    with pytest.raises(ValueError, match="escapes"):
        save_graph(path, "Code", hot)

    assert path.read_bytes() == original_graph
    assert outside.read_text(encoding="utf-8") == '{"text": "outside"}\n'
    assert link.is_symlink()


def test_failed_body_restore_keeps_backup_instead_of_deleting_old_body(tmp_path):
    import os

    graph = memory_graph()
    node = graph.add_node(hot_node("login", "login"))
    graph.put_payload(node.id, b"old body")
    path = tmp_path / "graph.json"
    save_graph(path, "Code", graph)
    store = path.parent / "payloads"
    node_path = store / f"{node.id}.json"
    original_graph = path.read_bytes()
    original_body = node_path.read_bytes()

    _name, loaded = load_graph(path)
    loaded.put_payload(node.id, b"new body")
    original_replace = os.replace

    def fail_promotion_and_restore(src, dst):
        if Path(src).suffix == ".tmp" and Path(dst) == node_path:
            raise OSError("promote failed")
        if Path(src).suffix == ".bak" and Path(dst) == node_path:
            raise OSError("restore failed")
        return original_replace(src, dst)

    os.replace = fail_promotion_and_restore
    try:
        with pytest.raises(OSError, match="promote failed"):
            save_graph(path, "Code", loaded)
    finally:
        os.replace = original_replace

    backups = list(store.glob(f".{node_path.name}.*.bak"))
    assert path.read_bytes() == original_graph
    assert len(backups) == 1
    assert backups[0].read_bytes() == original_body


def test_payload_map_update_accepts_generator_entries():
    graph = memory_graph()

    graph.payloads.update((key, b"body") for key in ("a", "b"))

    assert dict(graph.payloads) == {"a": b"body", "b": b"body"}


def test_hot_loaded_payload_clear_removes_side_store_bodies(tmp_path):
    graph = memory_graph()
    first = graph.add_node(hot_node("first", "first"))
    second = graph.add_node(hot_node("second", "second"))
    graph.put_payload(first.id, b"first body")
    graph.put_payload(second.id, b"second body")
    path = tmp_path / "graph.json"
    save_graph(path, "Code", graph)

    _name, hot = load_graph(path, load_payloads=False)
    hot.payloads.clear()
    hot.put_payload(first.id, b"replacement body")
    save_graph(path, "Code", hot)

    assert read_payload(path, first.id) == b"replacement body"
    assert read_payload(path, second.id) is None
    assert sorted(item.name for item in (path.parent / "payloads").iterdir()) == [
        f"{first.id}.json"
    ]
