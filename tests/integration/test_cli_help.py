import json

from typer.testing import CliRunner

from episodic.cli.main import app
from episodic.model.identity import node_id


def test_help_explains_graph_workflow():
    output = CliRunner().invoke(app, ["--help"]).stdout

    assert "Typical workflow" in output
    assert "create-graph" in output
    assert "ingest-node" in output
    assert "neighbors" in output
    assert "merge-graphs" in output
    assert ".episodic" in output


def test_ingest_help_explains_the_graph_model():
    output = CliRunner().invoke(
        app,
        ["ingest-node", "--help"],
        env={"TERM": "dumb"},
    ).stdout

    assert "fingerprint" in output
    assert "--type" in output
    assert "--name" in output


def test_delete_graph_requires_confirmation_and_removes_graph(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    graph_dir = tmp_path / "project" / "knowledge"
    CliRunner().invoke(
        app, ["create-graph", "--name", "Knowledge", "--directory", str(graph_dir)]
    )

    result = CliRunner().invoke(
        app,
        ["delete-graph", "--name", "Knowledge"],
        input="y\n",
    )

    assert result.exit_code == 0
    assert not graph_dir.exists()
    assert "deleted:" in result.stdout
    assert CliRunner().invoke(app, ["graphs"]).stdout == "No graphs registered.\n"


def test_delete_graph_can_be_cancelled(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    graph_dir = tmp_path / "project" / "knowledge"
    CliRunner().invoke(
        app, ["create-graph", "--name", "Knowledge", "--directory", str(graph_dir)]
    )

    result = CliRunner().invoke(
        app,
        ["delete-graph", "--name", "Knowledge"],
        input="n\n",
    )

    assert result.exit_code != 0
    assert graph_dir.exists()


def test_delete_graph_yes_skips_confirmation_without_stdin(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    graph_dir = tmp_path / "project" / "knowledge"
    runner = CliRunner()
    runner.invoke(
        app, ["create-graph", "--name", "Knowledge", "--directory", str(graph_dir)]
    )

    result = runner.invoke(app, ["delete-graph", "--name", "Knowledge", "--yes"])

    assert result.exit_code == 0
    assert not graph_dir.exists()
    assert "deleted: Knowledge" in result.stdout
    assert runner.invoke(app, ["graphs"]).stdout == "No graphs registered.\n"


def test_delete_graph_yes_removes_managed_context_directory(monkeypatch, tmp_path):
    from episodic.graph import create_graph, managed_graph_directory, register_graph

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    registry = tmp_path / "home" / ".episodic" / "graphs.json"
    graph_dir = managed_graph_directory("Managed", registry)
    register_graph(create_graph(graph_dir, "Managed"), registry)
    context = graph_dir / "context"
    context.mkdir()
    (context / "note.md").write_text("# Note\n", encoding="utf-8")

    result = CliRunner().invoke(app, ["delete-graph", "--name", "Managed", "--yes"])

    assert result.exit_code == 0
    assert not graph_dir.exists()
    assert json.loads(registry.read_text(encoding="utf-8")) == {}


def test_delete_graph_yes_keeps_unrelated_files_in_custom_directory(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    graph_dir = tmp_path / "project" / "knowledge"
    runner = CliRunner()
    runner.invoke(
        app, ["create-graph", "--name", "Knowledge", "--directory", str(graph_dir)]
    )
    (graph_dir / "notes.txt").write_text("keep me\n", encoding="utf-8")

    result = runner.invoke(app, ["delete-graph", "--name", "Knowledge", "--yes"])

    assert result.exit_code == 0
    assert not (graph_dir / "graph.json").exists()
    assert (graph_dir / "notes.txt").read_text(encoding="utf-8") == "keep me\n"


def test_delete_graph_help_documents_yes_and_cleanup_rules():
    output = CliRunner().invoke(
        app,
        ["delete-graph", "--help"],
        env={"TERM": "dumb"},
    ).stdout

    assert "--yes" in output
    assert "Skip confirmation" in output
    assert "context/" in output
    assert "graph.json" in output
    assert "custom" in output.lower()
    assert "payloads/" in output
    assert "ingest_tokens.json" in output
    assert "only graph.json is removed" in " ".join(output.split())


def test_delete_node_confirmation_and_no_cascade_flag(monkeypatch, tmp_path):
    from episodic.model.document import load_graph

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    graph_dir = tmp_path / "project" / "knowledge"
    source = tmp_path / "note.md"
    source.write_text("# First\n\nBody.\n\n# Second\n\nMore.\n", encoding="utf-8")
    runner = CliRunner()
    runner.invoke(app, ["create-graph", "--name", "Knowledge", "--directory", str(graph_dir)])
    runner.invoke(app, ["ingest-node", "--source", str(source), "--name", "Knowledge"])
    graph_name, graph = load_graph(graph_dir / "graph.json")
    document = next(node for node in graph.nodes.values() if node.type == "document")
    chunks = [node for node in graph.nodes.values() if node.type == "chunk"]

    cancelled = runner.invoke(
        app,
        ["delete-node", "--name", "Knowledge", "--node", document.id],
        input="n\n",
    )
    assert cancelled.exit_code != 0
    assert document.id in load_graph(graph_dir / "graph.json")[1].nodes

    deleted = runner.invoke(
        app,
        ["delete-node", "--name", "Knowledge", "--node", document.id, "--no-cascade", "--yes"],
    )

    assert deleted.exit_code == 0
    assert "nodes=1" in deleted.stdout
    remaining = load_graph(graph_dir / "graph.json")[1]
    assert document.id not in remaining.nodes
    assert all(chunk.id in remaining.nodes for chunk in chunks)
    assert source.is_file()


def test_clean_graphs_dry_run_confirmation_and_yes(monkeypatch, tmp_path):
    from episodic.graph import create_graph, managed_graph_directory, register_graph

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    registry = tmp_path / "home" / ".episodic" / "graphs.json"
    external = create_graph(tmp_path / "project" / "graph", "External")
    register_graph(external, registry)
    stale = managed_graph_directory("stale", registry) / "graph.json"
    register_graph(stale, registry)
    orphan = managed_graph_directory("orphan", registry)
    orphan.mkdir(parents=True)

    preview = CliRunner().invoke(app, ["clean-graphs", "--dry-run"])
    assert preview.exit_code == 0
    assert "would remove: registry_entries=1 directories=1" in preview.stdout
    assert stale.parent.exists() is False
    assert orphan.is_dir()

    cancelled = CliRunner().invoke(app, ["clean-graphs"], input="n\n")
    assert cancelled.exit_code != 0
    assert orphan.is_dir()
    assert stale.resolve().as_posix() in registry.read_text(encoding="utf-8")

    cleaned = CliRunner().invoke(app, ["clean-graphs", "--yes"])
    assert cleaned.exit_code == 0
    assert "removed: registry_entries=1 directories=1" in cleaned.stdout
    assert not orphan.exists()
    assert external.is_file()
    assert json.loads(registry.read_text(encoding="utf-8")) == {"External": str(external.resolve())}


def test_create_graph_registers_graph_outside_default_directory(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    graph_dir = tmp_path / "project" / "knowledge"

    result = CliRunner().invoke(
        app,
        ["create-graph", "--name", "Project knowledge", "--directory", str(graph_dir)],
    )
    listed = CliRunner().invoke(app, ["graphs"])

    assert result.exit_code == 0
    assert listed.exit_code == 0
    assert "Project knowledge" in listed.stdout
    assert "LAST UPDATED" in listed.stdout
    assert "NODES" in listed.stdout
    assert "0" in listed.stdout


def test_graphs_command_counts_hot_nodes_without_decoding_payloads(monkeypatch, tmp_path):
    from datetime import datetime

    import episodic.model.document as document
    from episodic.graph import register_graph
    from episodic.model import HotNode, Provenance
    from episodic.model.document import load_graph, save_graph

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    graph_dir = tmp_path / "project" / "payloads"
    runner = CliRunner()
    created = runner.invoke(
        app, ["create-graph", "--name", "Payloads", "--directory", str(graph_dir)]
    )
    assert created.exit_code == 0
    graph_path = graph_dir / "graph.json"
    graph_name, graph = load_graph(graph_path)
    binary = graph.add_node(
        HotNode(
            node_id("file", "diagram.bin", "diagram.bin"),
            "file",
            "diagram.bin",
            Provenance("diagram.bin", None),
        )
    )
    note = graph.add_node(
        HotNode(
            node_id("file", "note.txt", "note.txt"),
            "file",
            "note.txt",
            Provenance("note.txt", None),
        )
    )
    graph.put_payload(binary.id, b"\x89PNG\r\n\x1a\n\x00\xff\xfe\xfd")
    graph.put_payload(note.id, b'{"payloads": {"text": "brace }"}}')
    save_graph(graph_path, graph_name, graph)
    missing = tmp_path / "gone" / "graph.json"
    register_graph(missing)

    def fail_decode(_payload):
        raise AssertionError("payload decoded")

    import episodic.graph as graph_module

    parsed = []
    original_loads = graph_module.json.loads

    def spy_loads(text, *args, **kwargs):
        value = original_loads(text, *args, **kwargs)
        parsed.append(value)
        return value

    monkeypatch.setattr(document, "_decode_payload", fail_decode)
    monkeypatch.setattr(graph_module.json, "loads", spy_loads)
    listed = runner.invoke(app, ["graphs"])
    assert listed.exit_code == 0
    counted = [item for item in parsed if isinstance(item, dict) and "nodes" in item]
    assert len(counted) == 1
    assert graph_path.read_text(encoding="utf-8").count('"payloads"') == 1
    assert "base64" in (graph_path.parent / "payloads" / f"{binary.id}.json").read_text(encoding="utf-8")
    rows = {
        cells[0]: cells
        for line in listed.stdout.splitlines()
        if line.startswith("| ")
        for cells in [[cell.strip() for cell in line.strip("|").split("|")]]
        if cells[0] != "GRAPH NAME"
    }
    updated = datetime.fromtimestamp(graph_path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")

    assert rows["Payloads"] == ["Payloads", updated, "2"]
    assert rows["gone"] == ["gone", "missing or invalid", "-"]


def test_ingest_node_resolves_graph_by_name(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    graph_dir = tmp_path / "project" / "knowledge"
    source = tmp_path / "note.md"
    source.write_text("# Authentication\n\nDetails\n", encoding="utf-8")
    CliRunner().invoke(
        app,
        ["create-graph", "--name", "Project knowledge", "--directory", str(graph_dir)],
    )

    result = CliRunner().invoke(
        app,
        ["ingest-node", "--source", str(source), "--name", "Project knowledge"],
    )

    saved = json.loads((graph_dir / "graph.json").read_text(encoding="utf-8"))
    document_id = node_id("document", str(source.resolve()), "note.md")
    assert result.exit_code == 0
    assert saved["nodes"][0]["id"] == document_id
    assert "content" not in saved["nodes"][0]
    from episodic.model.document import read_payload

    assert json.loads((graph_dir / "graph.json").read_text(encoding="utf-8"))["payloads"] == {}
    assert read_payload(graph_dir / "graph.json", document_id).decode("utf-8").startswith(
        "# Authentication"
    )


def test_link_neighbors_and_merge(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    code = tmp_path / "code"
    docs = tmp_path / "docs"
    note = tmp_path / "note.md"
    other = tmp_path / "other.md"
    note.write_text("# Login\n\nsecret\n\n# Check\n\npassword\n", encoding="utf-8")
    other.write_text("# Extra\n\nmore\n", encoding="utf-8")
    runner = CliRunner()
    assert runner.invoke(app, ["create-graph", "--name", "Code", "--directory", str(code)]).exit_code == 0
    assert runner.invoke(app, ["create-graph", "--name", "Docs", "--directory", str(docs)]).exit_code == 0
    assert runner.invoke(app, ["ingest-node", "--source", str(note), "--name", "Code"]).exit_code == 0
    saved = json.loads((code / "graph.json").read_text(encoding="utf-8"))
    login = next(node for node in saved["nodes"] if node["label"] == "Login" and node["type"] == "chunk")
    check = next(node for node in saved["nodes"] if node["label"] == "Check")
    assert runner.invoke(
        app,
        ["link", "--name", "Code", "--source", login["id"], "--target", check["id"], "--type", "calls"],
    ).exit_code == 0

    import episodic.cli.main as cli_main

    original_load_graph = cli_main.load_graph
    load_options = []

    def observed_load_graph(path, **kwargs):
        load_options.append(kwargs)
        return original_load_graph(path, **kwargs)

    monkeypatch.setattr(cli_main, "load_graph", observed_load_graph)
    neighbors = runner.invoke(
        app,
        ["neighbors", "--name", "Code", "--node", login["id"], "--edge-type", "calls"],
    )
    assert neighbors.exit_code == 0
    assert load_options == [{"load_payloads": False}]
    assert f"{check['id']}\tCheck" in neighbors.stdout

    assert runner.invoke(app, ["ingest-node", "--source", str(other), "--name", "Docs"]).exit_code == 0
    merged = runner.invoke(app, ["merge-graphs", "--into", "Code", "--from", "Docs"])

    assert merged.exit_code == 0
    assert "conflicts=0" in merged.stdout
    code_saved = json.loads((code / "graph.json").read_text(encoding="utf-8"))
    extra_id = node_id("document", str(other.resolve()), "other.md")
    assert any(node["id"] == extra_id for node in code_saved["nodes"])
    docs_saved = json.loads((docs / "graph.json").read_text(encoding="utf-8"))
    assert any(node["id"] == extra_id for node in docs_saved["nodes"])
    assert not any(node["label"] == "Login" for node in docs_saved["nodes"])


def test_merge_graphs_prints_only_clashes_added_by_this_call(monkeypatch, tmp_path):
    from episodic.model.document import load_graph, save_graph
    from episodic.model.types import HotNode, Provenance

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    runner = CliRunner()
    repo = tmp_path / "repo"
    other = tmp_path / "other"
    third = tmp_path / "third"
    assert runner.invoke(app, ["create-graph", "--name", "Repo", "--directory", str(repo)]).exit_code == 0
    assert runner.invoke(app, ["create-graph", "--name", "Other", "--directory", str(other)]).exit_code == 0
    assert runner.invoke(app, ["create-graph", "--name", "Third", "--directory", str(third)]).exit_code == 0

    repo_path = repo / "graph.json"
    repo_name, repo_graph = load_graph(repo_path)
    kept_id = node_id("file", "kept.py", "kept.py")
    repo_graph.add_node(HotNode(kept_id, "file", "kept.py", Provenance("kept.py", None)))
    save_graph(repo_path, repo_name, repo_graph)

    other_path = other / "graph.json"
    other_name, other_graph = load_graph(other_path)
    other_graph.add_node(
        HotNode(kept_id, "file", "kept-alias.py", Provenance("docs/kept.md", None))
    )
    save_graph(other_path, other_name, other_graph)

    merged = runner.invoke(app, ["merge-graphs", "--into", "Repo", "--from", "Other"])
    assert merged.exit_code == 0
    assert "conflicts=1" in merged.stdout
    assert f"conflict: {kept_id} label kept=kept.py source=kept-alias.py" in merged.stdout

    quiet = runner.invoke(app, ["merge-graphs", "--into", "Repo", "--from", "Third"])
    assert quiet.exit_code == 0
    assert "conflicts=0" in quiet.stdout
    assert "conflict:" not in quiet.stdout

    saved = json.loads(repo_path.read_text(encoding="utf-8"))
    assert saved["conflicts"] == [
        {
            "node_id": kept_id,
            "field": "label",
            "destination": "kept.py",
            "source": "kept-alias.py",
        }
    ]
    kept = next(node for node in saved["nodes"] if node["id"] == kept_id)
    assert kept["label"] == "kept.py"
    assert kept["type"] == "file"


def test_create_graph_rejects_duplicate_name_via_cli(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    runner = CliRunner()
    first_dir = tmp_path / "first"
    second_dir = tmp_path / "second"

    first = runner.invoke(app, ["create-graph", "--name", "Shared", "--directory", str(first_dir)])
    second = runner.invoke(app, ["create-graph", "--name", "Shared", "--directory", str(second_dir)])

    assert first.exit_code == 0
    assert second.exit_code == 1
    assert "already registered" in second.output
    assert not second_dir.exists()
    registry = json.loads((tmp_path / "home" / ".episodic" / "graphs.json").read_text(encoding="utf-8"))
    assert registry == {"Shared": str((first_dir / "graph.json").resolve())}



def test_context_search_cli_prints_ranked_documents_then_counts(monkeypatch, tmp_path):
    from episodic.model import Edge, HotNode, Provenance, edge_id, node_id
    from episodic.model.document import load_graph, save_graph

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    runner = CliRunner()
    graph_dir = tmp_path / "knowledge"
    assert runner.invoke(
        app, ["create-graph", "--name", "Code", "--directory", str(graph_dir)]
    ).exit_code == 0
    graph_name, graph = load_graph(graph_dir / "graph.json")
    root = graph.add_node(
        HotNode(
            node_id("directory", "docs", "docs"),
            "directory",
            "docs",
            Provenance("docs", None),
        )
    )
    runbook = graph.add_node(
        HotNode(
            node_id("document", "docs/runbook.md", "runbook.md"),
            "document",
            "Runbook",
            Provenance("docs/runbook.md", None),
        )
    )
    runbook_chunk = graph.add_node(
        HotNode(
            node_id("chunk", "docs/runbook.md", "Section 39 mentioned"),
            "chunk",
            "Section 39 mentioned",
            Provenance("docs/runbook.md", "Section 39 mentioned"),
        )
    )
    design = graph.add_node(
        HotNode(
            node_id("document", "docs/design.md", "design.md"),
            "document",
            "Design",
            Provenance("docs/design.md", None),
        )
    )
    design_chunk = graph.add_node(
        HotNode(
            node_id("chunk", "docs/design.md", "Section 39"),
            "chunk",
            "Section 39",
            Provenance("docs/design.md", "Section 39"),
        )
    )
    for parent, child in (
        (root, runbook),
        (root, design),
        (runbook, runbook_chunk),
        (design, design_chunk),
    ):
        graph.add_edge(
            Edge(
                edge_id(parent.id, child.id, "contains"),
                "contains",
                parent.id,
                child.id,
            )
        )
    graph.put_payload(runbook.id, b"SECRET BODY 39")
    save_graph(graph_dir / "graph.json", graph_name, graph)

    result = runner.invoke(
        app,
        [
            "context-search",
            "--name",
            "Code",
            "--root-id",
            root.id,
            "--question",
            "where is section 39 mentioned",
        ],
    )

    assert result.exit_code == 0
    assert "Runbook" in result.stdout
    assert "SECRET BODY" not in result.stdout
    assert result.stdout.index("Runbook") < result.stdout.index("nodes=")
    assert "ranked_documents=2" in result.stdout
    assert "strategy=algorithmic_walk" in result.stdout
    assert "model_call_count=0" in result.stdout

    unknown_strategy = runner.invoke(
        app,
        [
            "context-search",
            "--name",
            "Code",
            "--root-id",
            root.id,
            "--question",
            "section 39",
            "--strategy",
            "page_rank",
        ],
    )
    assert unknown_strategy.exit_code == 1
    assert "strategy is unknown" in unknown_strategy.output

    no_model = runner.invoke(
        app,
        [
            "context-search",
            "--name",
            "Code",
            "--root",
            root.id,
            "--question",
            "section 39",
            "--strategy",
            "system_one_hop_choice",
        ],
    )
    assert no_model.exit_code == 1
    assert "system one hop choice needs a model" in no_model.output


def _write_tiny_registered_graph(graph_dir, runner):
    from episodic.model import Edge, HotNode, Provenance, edge_id
    from episodic.model.document import load_graph, save_graph

    assert runner.invoke(
        app, ["create-graph", "--name", "Knowledge", "--directory", str(graph_dir)]
    ).exit_code == 0
    graph_name, graph = load_graph(graph_dir / "graph.json")
    root = graph.add_node(
        HotNode(
            node_id("directory", "docs", "docs"),
            "directory",
            "docs",
            Provenance("docs", None),
        )
    )
    note = graph.add_node(
        HotNode(
            node_id("document", "docs/note.md", "note.md"),
            "document",
            "Note",
            Provenance("docs/note.md", None),
        )
    )
    graph.add_edge(Edge(edge_id(root.id, note.id, "contains"), "contains", root.id, note.id))
    graph.put_payload(note.id, b"cold body")
    save_graph(graph_dir / "graph.json", graph_name, graph)
    return graph, note


def test_cli_save_and_load_epgraph_round_trip(monkeypatch, tmp_path):
    from episodic.epgraph import read_manifest
    from episodic.model.document import load_graph, read_payload

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    graph_dir = tmp_path / "project" / "knowledge"
    runner = CliRunner()
    graph, note = _write_tiny_registered_graph(graph_dir, runner)
    bundle = tmp_path / "share.epgraph"

    saved = runner.invoke(
        app, ["save-epgraph", "--graph", "Knowledge", "--file", str(bundle)]
    )

    assert saved.exit_code == 0
    assert bundle.is_file()
    episode = read_manifest(bundle)["episodes"][-1]
    assert episode["fingerprint"] in saved.stdout
    assert episode["saved_at"] in saved.stdout

    latest_dir = tmp_path / "latest"
    loaded = runner.invoke(
        app, ["load-epgraph", "--file", str(bundle), "--directory", str(latest_dir)]
    )

    assert loaded.exit_code == 0
    assert episode["fingerprint"] in loaded.stdout
    assert episode["saved_at"] in loaded.stdout
    assert loaded.stdout.index("fingerprint:") < loaded.stdout.index("saved_at:")
    restored_name, restored = load_graph(latest_dir / "graph.json")
    assert restored_name == "Knowledge"
    assert restored.nodes == graph.nodes
    assert restored.edges == graph.edges
    assert read_payload(latest_dir / "graph.json", note.id) == b"cold body"

    by_fingerprint = tmp_path / "by-fingerprint"
    fingerprint_result = runner.invoke(
        app,
        [
            "load-epgraph",
            "--file",
            str(bundle),
            "--destination",
            str(by_fingerprint),
            "--fingerprint",
            episode["fingerprint"],
        ],
    )
    assert fingerprint_result.exit_code == 0
    assert episode["fingerprint"] in fingerprint_result.stdout

    by_time = tmp_path / "by-time"
    time_result = runner.invoke(
        app,
        [
            "load-epgraph",
            "--file",
            str(bundle),
            "--directory",
            str(by_time),
            "--time",
            episode["saved_at"],
        ],
    )
    assert time_result.exit_code == 0
    assert episode["saved_at"] in time_result.stdout


def test_cli_load_epgraph_missing_fingerprint_fails_without_writing(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    graph_dir = tmp_path / "project" / "knowledge"
    runner = CliRunner()
    _write_tiny_registered_graph(graph_dir, runner)
    bundle = tmp_path / "share.epgraph"
    assert runner.invoke(
        app, ["save-epgraph", "--graph", str(graph_dir), "--file", str(bundle)]
    ).exit_code == 0
    destination = tmp_path / "missing"

    result = runner.invoke(
        app,
        [
            "load-epgraph",
            "--file",
            str(bundle),
            "--directory",
            str(destination),
            "--fingerprint",
            "0" * 64,
        ],
    )

    assert result.exit_code == 1
    assert "episode fingerprint not found" in result.output
    assert not (destination / "graph.json").exists()


def test_cli_epgraph_commands_fail_cleanly_on_bad_input(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    runner = CliRunner()
    corrupt = tmp_path / "corrupt.epgraph"
    corrupt.write_text("not a zip", encoding="utf-8")

    load_result = runner.invoke(
        app,
        ["load-epgraph", "--file", str(corrupt), "--directory", str(tmp_path / "out")],
    )

    assert load_result.exit_code == 1
    assert "Traceback" not in load_result.output
    assert not (tmp_path / "out").exists()

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    save_result = runner.invoke(
        app,
        ["save-epgraph", "--graph", str(empty_dir), "--file", str(tmp_path / "out.epgraph")],
    )

    assert save_result.exit_code == 1
    assert "Traceback" not in save_result.output
    assert not (tmp_path / "out.epgraph").exists()
