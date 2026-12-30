import json
from pathlib import Path

from episodic.eval import ensure_eval_corpus
from episodic.model import node_id


def _corpus(tmp_path: Path) -> tuple[Path, dict]:
    root = tmp_path / "corpus"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "a.md").write_text("# Alpha\n\nOne.\n", encoding="utf-8")
    (root / "dynamic_sources.json").write_text(
        json.dumps(
            {
                "version": 1,
                "sources": [
                    {
                        "name": "finance_api",
                        "kind": "mock_http",
                        "base_url": "http://127.0.0.1:9001",
                        "paths": {"quote": "/quote"},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    manifest = {
        "version": 1,
        "tasks": [
            {"id": "static", "sources": [{"filename": "docs/a.md"}]},
            {
                "id": "hybrid",
                "sources": [{"filename": "docs/a.md"}, {"filename": "finance_api"}],
            },
        ],
    }
    return root, manifest


def _references(graph, source, target):
    return [
        edge
        for edge in graph.edges.values()
        if edge.type == "references" and edge.source == source and edge.target == target
    ]


def test_registry_marks_api_sources_and_keeps_them_out_of_the_graph(tmp_path: Path):
    root, manifest = _corpus(tmp_path)
    versions = tmp_path / "versions"

    corpus = ensure_eval_corpus(root, manifest, versions_dir=versions)

    static = next(task for task in corpus.tasks if task.id == "static")
    hybrid = next(task for task in corpus.tasks if task.id == "hybrid")
    assert static.sources[0].resolution == "document_only"
    assert static.sources[0].node_ids
    assert static.sources[0].registry_id is None
    document, api = hybrid.sources
    assert document.resolution == "document_only"
    assert api.resolution == "external_api"
    assert api.node_ids == ()
    assert api.registry_id == node_id("external_api", "finance_api", "finance_api")
    assert corpus.ingest_cost.model_calls == 0
    assert not any(node.type == "external_api" for node in corpus.graph.nodes.values())
    stored = json.loads(
        (versions / corpus.fingerprint / "dynamic_sources.json").read_text(encoding="utf-8")
    )
    assert stored["version"] == 1
    assert stored["sources"][0]["base_url"] == "http://127.0.0.1:9001"
    assert stored["sources"][0]["paths"] == {"quote": "/quote"}

    again = ensure_eval_corpus(root, manifest, versions_dir=versions)
    assert again.fingerprint == corpus.fingerprint
    reloaded = next(task for task in again.tasks if task.id == "hybrid")
    assert reloaded.sources[1].registry_id == api.registry_id


def test_registry_url_change_stores_a_new_version(tmp_path: Path):
    root, manifest = _corpus(tmp_path)
    versions = tmp_path / "versions"
    first = ensure_eval_corpus(root, manifest, versions_dir=versions)
    (root / "dynamic_sources.json").write_text(
        json.dumps(
            {
                "version": 1,
                "sources": [
                    {
                        "name": "finance_api",
                        "kind": "mock_http",
                        "base_url": "http://127.0.0.1:9002",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    second = ensure_eval_corpus(root, manifest, versions_dir=versions)

    assert second.fingerprint != first.fingerprint
    assert second.tasks[1].sources[1].registry_id == first.tasks[1].sources[1].registry_id
    reloaded = ensure_eval_corpus(root, manifest, versions_dir=versions, fingerprint=first.fingerprint)
    old = json.loads((versions / reloaded.fingerprint / "dynamic_sources.json").read_text(encoding="utf-8"))
    assert old["sources"][0]["base_url"] == "http://127.0.0.1:9001"


def test_saved_version_loads_when_the_registry_file_is_broken(tmp_path: Path):
    root, manifest = _corpus(tmp_path)
    versions = tmp_path / "versions"
    first = ensure_eval_corpus(root, manifest, versions_dir=versions)
    (root / "dynamic_sources.json").write_text("{", encoding="utf-8")

    loaded = ensure_eval_corpus(root, manifest, versions_dir=versions, fingerprint=first.fingerprint)

    stored = json.loads((versions / loaded.fingerprint / "dynamic_sources.json").read_text(encoding="utf-8"))
    assert stored["sources"][0]["base_url"] == "http://127.0.0.1:9001"
    hybrid = next(task for task in loaded.tasks if task.id == "hybrid")
    assert hybrid.sources[1].registry_id == node_id("external_api", "finance_api", "finance_api")


def test_link_registry_does_not_invent_graph_nodes_without_a_root(tmp_path: Path):
    root, manifest = _corpus(tmp_path)
    manifest["tasks"][0]["root_id"] = node_id("directory", str(root.resolve()), root.name)

    corpus = ensure_eval_corpus(root, manifest, versions_dir=tmp_path / "versions", link_registry=True)

    hybrid = next(task for task in corpus.tasks if task.id == "hybrid")
    assert hybrid.sources[1].resolution == "external_api"
    assert hybrid.sources[1].registry_id == node_id("external_api", "finance_api", "finance_api")
    assert hybrid.sources[1].node_ids == ()
    assert not any(node.type == "external_api" for node in corpus.graph.nodes.values())


def test_link_registry_adds_references_only_when_asked(tmp_path: Path):
    root, manifest = _corpus(tmp_path)
    root_id = node_id("directory", str(root.resolve()), root.name)
    manifest["tasks"][1]["root_id"] = root_id
    versions = tmp_path / "versions"

    plain = ensure_eval_corpus(root, manifest, versions_dir=versions)
    linked = ensure_eval_corpus(root, manifest, versions_dir=versions, link_registry=True)

    assert linked.fingerprint != plain.fingerprint
    assert not any(node.type == "external_api" for node in plain.graph.nodes.values())
    api_id = node_id("external_api", "finance_api", "finance_api")
    assert _references(linked.graph, root_id, api_id)
    hybrid = next(task for task in linked.tasks if task.id == "hybrid")
    assert hybrid.sources[1].node_ids == (api_id,)
    assert hybrid.sources[1].resolution == "external_api"


def test_link_registry_mixed_rooted_and_rootless_tasks_sharing_one_api(tmp_path: Path):
    root, manifest = _corpus(tmp_path)
    root_id = node_id("directory", str(root.resolve()), root.name)
    api_id = node_id("external_api", "finance_api", "finance_api")
    manifest["tasks"] = [
        {"id": "rooted", "sources": [{"filename": "finance_api"}], "root_id": root_id},
        {"id": "rootless", "sources": [{"filename": "finance_api"}]},
    ]

    corpus = ensure_eval_corpus(root, manifest, versions_dir=tmp_path / "versions", link_registry=True)

    rooted = next(task for task in corpus.tasks if task.id == "rooted")
    rootless = next(task for task in corpus.tasks if task.id == "rootless")
    assert rooted.sources[0].node_ids == (api_id,)
    assert rooted.sources[0].resolution == "external_api"
    assert rooted.sources[0].registry_id == api_id
    assert rootless.sources[0].node_ids == ()
    assert rootless.sources[0].resolution == "external_api"
    assert rootless.sources[0].registry_id == api_id
    assert [node for node in corpus.graph.nodes.values() if node.type == "external_api"] == [
        corpus.graph.nodes[api_id]
    ]
    assert len(_references(corpus.graph, root_id, api_id)) == 1


def test_link_registry_two_rooted_tasks_sharing_one_api(tmp_path: Path):
    root, manifest = _corpus(tmp_path)
    root_id = node_id("directory", str(root.resolve()), root.name)
    docs_id = node_id("directory", str((root / "docs").resolve()), "docs")
    api_id = node_id("external_api", "finance_api", "finance_api")
    manifest["tasks"] = [
        {"id": "one", "sources": [{"filename": "finance_api"}], "root_id": root_id},
        {"id": "two", "sources": [{"filename": "finance_api"}], "root_id": docs_id},
    ]

    corpus = ensure_eval_corpus(root, manifest, versions_dir=tmp_path / "versions", link_registry=True)

    for task_id in ("one", "two"):
        task = next(item for item in corpus.tasks if item.id == task_id)
        assert task.sources[0].node_ids == (api_id,)
        assert task.sources[0].resolution == "external_api"
        assert task.sources[0].registry_id == api_id
    assert [node for node in corpus.graph.nodes.values() if node.type == "external_api"] == [
        corpus.graph.nodes[api_id]
    ]
    assert len(_references(corpus.graph, root_id, api_id)) == 1
    assert len(_references(corpus.graph, docs_id, api_id)) == 1


def test_link_registry_rooted_task_citing_two_apis(tmp_path: Path):
    root, manifest = _corpus(tmp_path)
    (root / "dynamic_sources.json").write_text(
        json.dumps(
            {
                "version": 1,
                "sources": [
                    {
                        "name": "finance_api",
                        "kind": "mock_http",
                        "base_url": "http://127.0.0.1:9001",
                        "paths": {"quote": "/quote"},
                    },
                    {
                        "name": "weather_api",
                        "kind": "mock_http",
                        "base_url": "http://127.0.0.1:9003",
                        "paths": {"current": "/current"},
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    root_id = node_id("directory", str(root.resolve()), root.name)
    finance_id = node_id("external_api", "finance_api", "finance_api")
    weather_id = node_id("external_api", "weather_api", "weather_api")
    manifest["tasks"] = [
        {
            "id": "dual",
            "sources": [{"filename": "finance_api"}, {"filename": "weather_api"}],
            "root_id": root_id,
        }
    ]

    corpus = ensure_eval_corpus(root, manifest, versions_dir=tmp_path / "versions", link_registry=True)

    assert {node.id for node in corpus.graph.nodes.values() if node.type == "external_api"} == {
        finance_id,
        weather_id,
    }
    assert len(_references(corpus.graph, root_id, finance_id)) == 1
    assert len(_references(corpus.graph, root_id, weather_id)) == 1
    task = next(item for item in corpus.tasks if item.id == "dual")
    assert task.sources[0].filename == "finance_api"
    assert task.sources[0].node_ids == (finance_id,)
    assert task.sources[0].resolution == "external_api"
    assert task.sources[0].registry_id == finance_id
    assert task.sources[1].filename == "weather_api"
    assert task.sources[1].node_ids == (weather_id,)
    assert task.sources[1].resolution == "external_api"
    assert task.sources[1].registry_id == weather_id


def test_stored_version_drops_stale_external_api_node_ids_on_load(tmp_path: Path):
    root, manifest = _corpus(tmp_path)
    root_id = node_id("directory", str(root.resolve()), root.name)
    api_id = node_id("external_api", "finance_api", "finance_api")
    bogus_id = node_id("external_api", "bogus_api", "bogus_api")
    manifest["tasks"] = [
        {"id": "rooted", "sources": [{"filename": "finance_api"}], "root_id": root_id}
    ]
    versions = tmp_path / "versions"
    corpus = ensure_eval_corpus(root, manifest, versions_dir=versions, link_registry=True)
    rooted = next(task for task in corpus.tasks if task.id == "rooted")
    assert rooted.sources[0].node_ids == (api_id,)

    tasks_path = versions / corpus.fingerprint / "resolved_tasks.json"
    rows = json.loads(tasks_path.read_text(encoding="utf-8"))
    for task in rows:
        if task["id"] == "rooted":
            for source in task["sources"]:
                if source["resolution"] == "external_api":
                    source["node_ids"] = [api_id, bogus_id]
    tasks_path.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")

    reloaded = ensure_eval_corpus(
        root, manifest, versions_dir=versions, fingerprint=corpus.fingerprint
    )

    task = next(item for item in reloaded.tasks if item.id == "rooted")
    assert task.sources[0].node_ids == (api_id,)
    assert task.sources[0].filename == "finance_api"
    assert task.sources[0].resolution == "external_api"
    assert task.sources[0].registry_id == api_id
    stored = json.loads(tasks_path.read_text(encoding="utf-8"))
    stored_rooted = next(item for item in stored if item["id"] == "rooted")
    assert stored_rooted["sources"][0]["node_ids"] == [api_id, bogus_id]
