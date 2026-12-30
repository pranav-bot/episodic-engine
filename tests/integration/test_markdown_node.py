import json

import pytest

from episodic.ingest.markdown_node import (
    ingest_file_context,
    ingest_markdown_node,
    parse_markdown_node,
)
from episodic.model.document import load_graph, read_payload
from episodic.model.identity import node_id


def test_parse_markdown_node_uses_a_fingerprint(tmp_path):
    path = tmp_path / "note.md"
    path.write_text("# Authentication\n\nDetails\n", encoding="utf-8")

    node = parse_markdown_node(path)

    assert node.id == node_id("document", str(path.resolve()), "note.md")
    assert node.type == "document"
    assert node.label == "Authentication"
    assert not hasattr(node, "content")


def test_ingest_markdown_node_stores_headings_as_chunks(tmp_path):
    markdown = tmp_path / "note.md"
    markdown.write_text("# Authentication\n\nDetails\n\n# Tokens\n\nBudget\n", encoding="utf-8")
    graph = tmp_path / "graph.json"
    graph.write_text(
        '{"name": "notes", "nodes": [], "edges": [], "payloads": {}}\n',
        encoding="utf-8",
    )

    node = ingest_markdown_node(markdown, graph, tokens=9)

    saved = json.loads(graph.read_text(encoding="utf-8"))
    document = next(item for item in saved["nodes"] if item["type"] == "document")
    chunks = [item for item in saved["nodes"] if item["type"] == "chunk"]
    assert node["id"] == document["id"]
    assert node["tokens"] == {"graph": 9, "nodes": {document["id"]: 9}}
    assert document["label"] == "Authentication"
    assert {item["label"] for item in chunks} == {"Authentication", "Tokens"}
    assert saved["payloads"] == {}
    assert read_payload(graph, document["id"]) == markdown.read_text(encoding="utf-8").encode("utf-8")
    assert "content" not in document
    assert {edge["type"] for edge in saved["edges"]} == {"contains"}
    assert {edge["source"] for edge in saved["edges"]} == {document["id"]}


def test_ingest_markdown_node_uses_a_chosen_link_type(tmp_path):
    markdown = tmp_path / "note.md"
    markdown.write_text("# Login\n\nsecret\n\n# Tokens {describes}\n\nBudget\n", encoding="utf-8")
    graph = tmp_path / "graph.json"
    graph.write_text(
        '{"name": "notes", "nodes": [], "edges": [], "payloads": {}}\n',
        encoding="utf-8",
    )

    ingest_markdown_node(markdown, graph, edge_type="calls")

    saved = json.loads(graph.read_text(encoding="utf-8"))
    kinds = {edge["target"]: edge["type"] for edge in saved["edges"]}
    labels = {item["label"]: item["id"] for item in saved["nodes"] if item["type"] == "chunk"}
    assert kinds[labels["Login"]] == "calls"
    assert kinds[labels["Tokens"]] == "describes"


def test_ingest_markdown_node_updates_the_same_file_in_place(tmp_path):
    markdown = tmp_path / "note.md"
    markdown.write_text("# Authentication\n\nDetails\n", encoding="utf-8")
    graph = tmp_path / "graph.json"
    graph.write_text(
        '{"name": "notes", "nodes": [], "edges": [], "payloads": {}}\n',
        encoding="utf-8",
    )

    first = ingest_markdown_node(markdown, graph)
    markdown.write_text("# Authentication\n\nChanged\n", encoding="utf-8")
    second = ingest_markdown_node(markdown, graph)

    saved = json.loads(graph.read_text(encoding="utf-8"))
    assert second["id"] == first["id"]
    assert second["created"] is False
    assert sum(item["type"] == "document" for item in saved["nodes"]) == 1
    assert saved["payloads"] == {}
    assert read_payload(graph, first["id"]).decode("utf-8") == "# Authentication\n\nChanged\n"


def test_ingest_markdown_node_prunes_stale_chunks_and_updates_label(tmp_path):
    from episodic.model.document import save_graph
    from episodic.model.identity import edge_id
    from episodic.model.types import Edge, HotNode, Provenance

    markdown = tmp_path / "note.md"
    markdown.write_text(
        "# Old Auth\n\nDetails\n\n## Obsolete {references}\n\nOld body\n\n## Shared\n\nKeep me\n",
        encoding="utf-8",
    )
    graph = tmp_path / "graph.json"
    graph.write_text('{"name": "notes", "nodes": [], "edges": [], "payloads": {}}\n', encoding="utf-8")

    first = ingest_markdown_node(markdown, graph)
    gname, loaded = load_graph(graph)
    chunks = {loaded.nodes[cid].label: cid for cid in loaded.neighbors(first["id"])}
    peer = HotNode(node_id("file", str(tmp_path / "app.py"), "app.py"), "file", "app.py", Provenance("app.py", None))
    loaded.add_node(peer)
    loaded.add_edge(Edge(edge_id(peer.id, chunks["Shared"], "references"), "references", peer.id, chunks["Shared"]))
    save_graph(graph, gname, loaded)

    markdown.write_text("# New Auth\n\nUpdated\n\n## Tokens {describes}\n\nJWT\n", encoding="utf-8")
    second = ingest_markdown_node(markdown, graph)

    assert second["label"] == "New Auth"
    _, updated = load_graph(graph)
    doc_id = first["id"]
    assert updated.nodes[doc_id].label == "New Auth"
    assert chunks["Obsolete"] not in updated.nodes
    assert chunks["Obsolete"] not in updated.payloads
    assert chunks["Old Auth"] not in updated.nodes
    assert chunks["Shared"] in updated.nodes
    assert {updated.nodes[nid].label for nid in updated.neighbors(doc_id)} == {"New Auth", "Tokens"}


def test_ingest_markdown_node_preserves_cross_document_chunk_links(tmp_path):
    from episodic.model.document import save_graph
    from episodic.model.identity import edge_id
    from episodic.model.types import Edge

    first_md = tmp_path / "first.md"
    second_md = tmp_path / "second.md"
    first_md.write_text("# First\n\nIntro\n\n## Section\n\nOne\n", encoding="utf-8")
    second_md.write_text("# Second\n\nOther doc\n\n## Peer\n\nPeer body\n", encoding="utf-8")
    graph = tmp_path / "graph.json"
    graph.write_text(
        '{"name": "notes", "nodes": [], "edges": [], "payloads": {}}\n',
        encoding="utf-8",
    )

    first_doc = ingest_markdown_node(first_md, graph)
    second_doc = ingest_markdown_node(second_md, graph)
    gname, loaded = load_graph(graph)
    peer_chunk = next(
        cid
        for cid in loaded.neighbors(second_doc["id"])
        if loaded.nodes[cid].label == "Peer"
    )
    own_section = next(
        cid
        for cid in loaded.neighbors(first_doc["id"])
        if loaded.nodes[cid].label == "Section"
    )
    loaded.add_edge(
        Edge(edge_id(first_doc["id"], peer_chunk, "references"), "references", first_doc["id"], peer_chunk)
    )
    save_graph(graph, gname, loaded)

    first_md.write_text("# First\n\nIntro\n\n## Replacement\n\nTwo\n", encoding="utf-8")
    ingest_markdown_node(first_md, graph)

    _, updated = load_graph(graph)
    assert own_section not in updated.nodes
    assert peer_chunk in updated.nodes
    assert peer_chunk in {
        edge.target if edge.source == first_doc["id"] else edge.source
        for edge in updated.edges.values()
        if first_doc["id"] in {edge.source, edge.target}
        and edge.type == "references"
    }


def test_ingest_markdown_node_strips_crlf_from_chunk_payloads(tmp_path):
    markdown = tmp_path / "note.md"
    markdown.write_bytes(b"# Title\r\n\r\nBody line\r\n\r\n# Next\r\n\r\nMore\r\n")
    graph = tmp_path / "graph.json"
    graph.write_text(
        '{"name": "notes", "nodes": [], "edges": [], "payloads": {}}\n',
        encoding="utf-8",
    )

    result = ingest_markdown_node(markdown, graph)

    _, loaded = load_graph(graph)
    doc_payload = read_payload(graph, result["id"]).decode("utf-8")
    assert "\r" not in doc_payload
    chunk_ids = [nid for nid in loaded.neighbors(result["id"]) if loaded.nodes[nid].type == "chunk"]
    for chunk_id in chunk_ids:
        payload = read_payload(graph, chunk_id)
        assert payload is not None
        assert b"\r" not in payload
    assert loaded.nodes[result["id"]].label == "Title"


def test_load_graph_rejects_a_legacy_node(tmp_path):
    graph = tmp_path / "graph.json"
    graph.write_text(
        '{"name": "notes", "nodes": [{"id": "auth-note", "label": "Authentication", "content": "Details"}], "links": []}\n',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="invalid graph.json"):
        load_graph(graph)


def test_ingest_file_context_writes_md_in_graph_dir_and_links_nodes(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    source = repo / "billing.ts"
    source.write_text("export function charge() {}\n", encoding="utf-8")
    peer = repo / "auth.py"
    peer.write_text("def verify(): pass\n", encoding="utf-8")

    graph_dir = tmp_path / "graph"
    graph_dir.mkdir()
    graph = graph_dir / "graph.json"
    peer_id = node_id("file", str(peer.resolve()), "auth.py")
    graph.write_text(
        json.dumps(
            {
                "name": "app",
                "nodes": [
                    {
                        "id": peer_id,
                        "type": "file",
                        "label": "auth.py",
                        "provenance": {"source_path": str(peer.resolve()), "locator": None},
                    }
                ],
                "edges": [],
                "payloads": {},
            }
        )
        + "\n",
        encoding="utf-8",
    )

    result = ingest_file_context(
        source,
        graph,
        "# Billing\n\nCharges cards.\n\n## API {references}\n\nCalls verify.\n",
        links=[
            {"target": peer_id, "type": "references"},
            {"source": node_id("file", str(source.resolve()), "billing.ts"), "target": peer_id, "type": "calls"},
        ],
    )

    context_file = graph_dir / "context" / f"billing.ts-{result['file_id'][:8]}.md"
    assert result["created"] is True
    assert result["context_path"] == str(context_file)
    assert context_file.is_file()
    assert not (repo / "billing.ts.md").exists()

    _, loaded = load_graph(graph)
    assert result["file_id"] in loaded.neighbors(result["document_id"], edge_type="describes")
    assert peer_id in loaded.neighbors(result["document_id"], edge_type="references")
    assert peer_id in loaded.neighbors(result["file_id"], edge_type="calls")
    assert len(result["chunk_ids"]) == 2

    updated = ingest_file_context(source, graph, "# Billing\n\nUpdated.\n")
    assert updated["created"] is False
    assert updated["file_id"] == result["file_id"]


def test_ingest_file_context_rejects_missing_link_target_without_leaving_file(tmp_path):
    source = tmp_path / "app.ts"
    source.write_text("export const x = 1;\n", encoding="utf-8")
    graph_dir = tmp_path / "graph"
    graph_dir.mkdir()
    graph = graph_dir / "graph.json"
    graph.write_text('{"name": "app", "nodes": [], "edges": [], "payloads": {}}\n', encoding="utf-8")

    with pytest.raises(KeyError, match="missing-id"):
        ingest_file_context(
            source,
            graph,
            "# App\n\nDetails.\n",
            links=[{"target": "missing-id", "type": "references"}],
        )

    assert not (graph_dir / "context").exists()


def test_ingest_file_context_reingest_prunes_stale_chunks_edges_and_updates_label(tmp_path):
    from episodic.model.document import save_graph
    from episodic.model.identity import edge_id
    from episodic.model.types import Edge

    repo = tmp_path / "repo"
    repo.mkdir()
    source = repo / "billing.ts"
    source.write_text("export function charge() {}\n", encoding="utf-8")
    peer_a = repo / "auth.py"
    peer_a.write_text("def verify(): pass\n", encoding="utf-8")
    peer_b = repo / "ledger.py"
    peer_b.write_text("def record(): pass\n", encoding="utf-8")

    graph_dir = tmp_path / "graph"
    graph_dir.mkdir()
    graph = graph_dir / "graph.json"
    peer_a_id = node_id("file", str(peer_a.resolve()), "auth.py")
    peer_b_id = node_id("file", str(peer_b.resolve()), "ledger.py")
    graph.write_text(
        json.dumps(
            {
                "name": "app",
                "nodes": [
                    {
                        "id": peer_a_id,
                        "type": "file",
                        "label": "auth.py",
                        "provenance": {"source_path": str(peer_a.resolve()), "locator": None},
                    },
                    {
                        "id": peer_b_id,
                        "type": "file",
                        "label": "ledger.py",
                        "provenance": {"source_path": str(peer_b.resolve()), "locator": None},
                    },
                ],
                "edges": [],
                "payloads": {},
            }
        )
        + "\n",
        encoding="utf-8",
    )

    first = ingest_file_context(
        source,
        graph,
        "# Old Billing\n\nOld intro.\n\n## Obsolete Section {references}\n\nGone soon.\n\n## Shared Section\n\nReferenced externally.\n",
        links=[{"target": peer_a_id, "type": "references"}],
    )

    # Add an external reference from peer_b -> Shared Section so Shared Section must be kept.
    gname, loaded = load_graph(graph)
    chunks_by_label = {loaded.nodes[cid].label: cid for cid in first["chunk_ids"]}
    obsolete_id = chunks_by_label["Obsolete Section"]
    old_root_chunk_id = chunks_by_label["Old Billing"]
    shared_id = chunks_by_label["Shared Section"]
    loaded.add_edge(Edge(edge_id(peer_b_id, shared_id, "references"), "references", peer_b_id, shared_id))
    save_graph(graph, gname, loaded)

    second = ingest_file_context(
        source,
        graph,
        "# New Billing\n\nNew intro.\n\n## Ledger Hook {calls}\n\nRecords charge.\n",
        links=[{"target": peer_b_id, "type": "calls"}],
    )

    assert second["created"] is False
    assert second["document_id"] == first["document_id"]

    _, updated = load_graph(graph)
    doc_id = second["document_id"]
    assert updated.nodes[doc_id].label == "New Billing"
    assert obsolete_id not in updated.nodes
    assert obsolete_id not in updated.payloads
    assert old_root_chunk_id not in updated.nodes
    # Shared Section was referenced by peer_b, so it is preserved.
    assert shared_id in updated.nodes
    assert shared_id in updated.neighbors(peer_b_id, edge_type="references")
    # Caller-supplied manual links survive re-ingestion alongside the new links.
    assert peer_a_id in updated.neighbors(doc_id, edge_type="references")
    assert peer_b_id in updated.neighbors(doc_id, edge_type="calls")
    assert second["file_id"] in updated.neighbors(doc_id, edge_type="describes")
    assert {updated.nodes[cid].label for cid in second["chunk_ids"]} == {"New Billing", "Ledger Hook"}


def test_ingest_file_context_rejects_invalid_heading_edge_without_leaving_file(tmp_path):
    source = tmp_path / "app.ts"
    source.write_text("export const x = 1;\n", encoding="utf-8")
    graph_dir = tmp_path / "graph"
    graph_dir.mkdir()
    graph = graph_dir / "graph.json"
    graph.write_text('{"name": "app", "nodes": [], "edges": [], "payloads": {}}\n', encoding="utf-8")

    with pytest.raises(ValueError, match="unknown edge type"):
        ingest_file_context(source, graph, "# App\n\n## Broken {bogus}\n\nDetails.\n")

    assert not (graph_dir / "context").exists()


def test_ingest_file_context_is_safe_across_concurrent_subprocesses(tmp_path):
    import subprocess
    import sys

    repo = tmp_path / "repo"
    repo.mkdir()
    graph_dir = tmp_path / "graph"
    graph_dir.mkdir()
    graph = graph_dir / "graph.json"
    graph.write_text('{"name": "app", "nodes": [], "edges": [], "payloads": {}}\n', encoding="utf-8")

    sources = []
    for index in range(4):
        src = repo / f"mod_{index}.py"
        src.write_text(f"def fn_{index}():\n    return {index}\n", encoding="utf-8")
        sources.append(src)

    procs = [
        subprocess.Popen(
            [
                sys.executable,
                "-c",
                (
                    "from pathlib import Path; "
                    "from episodic.ingest.markdown_node import ingest_file_context; "
                    f"ingest_file_context(Path({str(src)!r}), Path({str(graph)!r}), "
                    f"'# Mod {index}\\n\\nBody {index}\\n')"
                ),
            ]
        )
        for index, src in enumerate(sources)
    ]
    for proc in procs:
        assert proc.wait(timeout=15) == 0

    _, loaded = load_graph(graph)
    labels = {node.label for node in loaded.nodes.values() if node.type == "file"}
    assert labels == {f"mod_{index}.py" for index in range(4)}



def test_ingest_file_context_rejects_symlinked_context_directory(tmp_path):
    source = tmp_path / "app.ts"
    source.write_text("export const x = 1;\n", encoding="utf-8")
    graph_dir = tmp_path / "graph"
    graph_dir.mkdir()
    graph = graph_dir / "graph.json"
    graph.write_text('{"name": "app", "nodes": [], "edges": [], "payloads": {}}\n', encoding="utf-8")
    original_graph = graph.read_bytes()
    outside = tmp_path / "outside-context"
    outside.mkdir()
    sentinel = outside / "sentinel.txt"
    sentinel.write_text("keep", encoding="utf-8")
    (graph_dir / "context").symlink_to(outside, target_is_directory=True)

    with pytest.raises(ValueError):
        ingest_file_context(source, graph, "# App\n\nDetails.\n")

    assert graph.read_bytes() == original_graph
    assert sentinel.read_text(encoding="utf-8") == "keep"
    assert sorted(item.name for item in outside.iterdir()) == [sentinel.name]
    assert (graph_dir / "context").is_symlink()


def test_ingest_file_context_rejects_context_path_resolving_outside_graph(tmp_path):
    source = tmp_path / "app.ts"
    source.write_text("export const x = 1;\n", encoding="utf-8")
    graph_dir = tmp_path / "graph"
    graph_dir.mkdir()
    graph = graph_dir / "graph.json"
    graph.write_text('{"name": "app", "nodes": [], "edges": [], "payloads": {}}\n', encoding="utf-8")
    original_graph = graph.read_bytes()
    context_dir = graph_dir / "context"
    context_dir.mkdir()
    outside = tmp_path / "outside.md"
    outside.write_text("# Outside\n", encoding="utf-8")
    file_id = node_id("file", str(source.resolve()), source.name)
    (context_dir / f"{source.name}-{file_id[:8]}.md").symlink_to(outside)

    with pytest.raises(ValueError):
        ingest_file_context(source, graph, "# App\n\nDetails.\n")

    assert graph.read_bytes() == original_graph
    assert outside.read_text(encoding="utf-8") == "# Outside\n"
    assert sorted(item.name for item in context_dir.iterdir()) == [
        f"{source.name}-{file_id[:8]}.md"
    ]


def test_reingest_markdown_drops_removed_chunk_body(tmp_path):
    markdown = tmp_path / "note.md"
    markdown.write_text("# Keep\n\nold body\n", encoding="utf-8")
    graph = tmp_path / "graph.json"
    graph.write_text(
        '{"name": "notes", "nodes": [], "edges": [], "payloads": {}}\n',
        encoding="utf-8",
    )
    ingest_markdown_node(markdown, graph)
    chunk_id = node_id("chunk", str(markdown.resolve()), "Keep")
    assert read_payload(graph, chunk_id) == b"old body"

    markdown.write_text("# Keep\n\n# Empty\n\nnew body\n", encoding="utf-8")
    ingest_markdown_node(markdown, graph)

    assert read_payload(graph, chunk_id) is None
    _name, loaded = load_graph(graph)
    assert loaded.payloads.get(chunk_id) is None
