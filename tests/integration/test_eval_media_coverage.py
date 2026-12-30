import json
from dataclasses import replace
from pathlib import Path

from episodic.eval import ensure_eval_corpus
from episodic.eval.entrag import (
    entrag_corpus_relative_path,
    entrag_domain_coverage,
    entrag_manifest_from_records,
    load_entrag_fixture,
)
from episodic.eval.registry import ENTRAG_API_NAMES, dynamic_source_id
from episodic.model import node_id
from episodic.model.document import read_payload
from episodic.search import context_search

ENTRAG_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "entrag" / "sample_train.json"


def _directory_id(path: Path) -> str:
    resolved = path.resolve()
    return node_id("directory", str(resolved), resolved.name)


def _write_markdown(root: Path, relative: str, text: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _materialize_entrag_markdown(root: Path, records: list[dict[str, object]]) -> None:
    for record in records:
        domain = str(record["domain"])
        for source in record.get("sources") or []:
            if not isinstance(source, dict):
                continue
            relative = entrag_corpus_relative_path(domain, str(source["filename"]))
            if Path(relative).name in ENTRAG_API_NAMES:
                continue
            path = root / relative
            if path.exists():
                continue
            pages = source.get("pages") or [1]
            start = min(int(page) for page in pages)
            end = max(int(page) for page in pages)
            _write_markdown(
                root,
                relative,
                f"---\npage_start: {start}\npage_end: {end}\n---\n\n# {path.stem}\n\nEval body.\n",
            )


def _references(graph, source_id: str, target_id: str) -> list[object]:
    return [
        edge
        for edge in graph.edges.values()
        if edge.type == "references" and edge.source == source_id and edge.target == target_id
    ]


def test_eval_corpus_exercises_markdown_spans_dynamic_api_and_search(tmp_path: Path):
    root = tmp_path / "corpus"
    _write_markdown(
        root,
        "docs/handbook.md",
        "---\npage_start: 1\npage_end: 2\n---\n\n# Alpha widgets\n\nWidget notes.\n",
    )
    _write_markdown(
        root,
        "docs/design.md",
        "# Section 39\n\nDesign notes about section 39.\n",
    )
    _write_markdown(
        root,
        "docs/paged.md",
        "# Page 1\n\nFirst page.\n\n# Page 2\n\nSecond page.\n",
    )
    (root / "spans.csv").write_text(
        "filename,locator,page_start,page_end\ndocs/design.md,Section 39,39,40\n",
        encoding="utf-8",
    )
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
    root_id = _directory_id(root)
    api_id = dynamic_source_id("finance_api")
    manifest = {
        "version": 1,
        "preprocessor": "docling_v1",
        "tasks": [
            {
                "id": "front-matter-pages",
                "question": "where are alpha widgets",
                "sources": [{"filename": "docs/handbook.md", "pages": [2]}],
            },
            {
                "id": "sidecar-pages",
                "question": "where is section 39",
                "sources": [{"filename": "docs/design.md", "pages": [39]}],
            },
            {
                "id": "page-heading-pages",
                "question": "where is page two",
                "sources": [{"filename": "docs/paged.md", "pages": [2]}],
            },
            {
                "id": "dynamic-api",
                "question": "what is the quote",
                "sources": [{"filename": "finance_api"}],
                "root_id": root_id,
            },
        ],
    }
    versions = tmp_path / "versions"

    corpus = ensure_eval_corpus(
        root,
        manifest,
        versions_dir=versions,
        link_registry=True,
    )

    assert corpus.ingest_cost.model_calls == 0
    assert corpus.ingest_cost.markdown_files == 3
    assert corpus.graph.payloads == {}
    tasks = {task.id: task for task in corpus.tasks}
    front = tasks["front-matter-pages"].sources[0]
    sidecar = tasks["sidecar-pages"].sources[0]
    page_heading = tasks["page-heading-pages"].sources[0]
    dynamic = tasks["dynamic-api"].sources[0]
    assert front.resolution == "chunk_by_page"
    assert front.node_ids
    assert sidecar.resolution == "chunk_by_page"
    assert sidecar.node_ids
    assert page_heading.resolution == "chunk_by_page"
    assert page_heading.node_ids
    assert corpus.graph.nodes[page_heading.node_ids[0]].label == "Page 2"
    assert dynamic.resolution == "external_api"
    assert dynamic.registry_id == api_id
    assert dynamic.node_ids == (api_id,)
    assert any(node.id == api_id and node.type == "external_api" for node in corpus.graph.nodes.values())
    assert _references(corpus.graph, root_id, api_id)

    graph_file = versions / corpus.fingerprint / "graph.json"
    assert read_payload(graph_file, front.node_ids[0]) is not None
    assert read_payload(graph_file, sidecar.node_ids[0]) == b"Design notes about section 39."

    package = context_search(corpus.graph, corpus.root_id, "section 39", strategy="algorithmic_walk")
    ranked_labels = [hit.label for hit in package.ranked_documents]
    assert "Section 39" in ranked_labels
    assert ("references", corpus.root_id, api_id) in {
        (edge.type, edge.inside_id, edge.outside_id) for edge in package.boundary_edges
    }
    assert api_id not in {item.id for item in package.nodes}
    assert "Design notes" not in repr(package)


def test_eval_corpus_exercises_token_chunking_and_search(tmp_path: Path):
    root = tmp_path / "corpus"
    _write_markdown(root, "docs/tokens.md", "one two three four five\n")
    (root / "dynamic_sources.json").write_text(
        json.dumps(
            {
                "version": 1,
                "sources": [
                    {"name": "search_api", "kind": "mock_http", "base_url": "http://127.0.0.1:9002"}
                ],
            }
        ),
        encoding="utf-8",
    )
    root_id = _directory_id(root)
    api_id = dynamic_source_id("search_api")
    manifest = {
        "version": 1,
        "tasks": [
            {
                "id": "tokens",
                "question": "tokens",
                "sources": [{"filename": "docs/tokens.md"}],
            },
            {
                "id": "search-api",
                "question": "what does the search api do",
                "sources": [{"filename": "search_api"}],
                "root_id": root_id,
            },
        ],
    }
    versions = tmp_path / "versions"

    corpus = ensure_eval_corpus(
        root,
        manifest,
        versions_dir=versions,
        chunking="token",
        max_tokens=2,
        link_registry=True,
    )

    assert corpus.ingest_cost.model_calls == 0
    chunks = [node for node in corpus.graph.nodes.values() if node.type == "chunk"]
    assert len(chunks) == 3
    assert all((node.provenance_ref.locator or "").startswith("token:") for node in chunks)
    assert all(node.label in {"one two", "three four", "five"} for node in chunks)
    graph_file = versions / corpus.fingerprint / "graph.json"
    assert {read_payload(graph_file, chunk.id) for chunk in chunks} == {
        b"one two",
        b"three four",
        b"five",
    }
    dynamic = next(task for task in corpus.tasks if task.id == "search-api").sources[0]
    assert dynamic.resolution == "external_api"
    assert dynamic.node_ids == (api_id,)
    assert _references(corpus.graph, root_id, api_id)

    package = context_search(corpus.graph, corpus.root_id, "tokens", strategy="algorithmic_walk")
    assert ("references", corpus.root_id, api_id) in {
        (edge.type, edge.inside_id, edge.outside_id) for edge in package.boundary_edges
    }
    assert [hit.label for hit in package.ranked_documents] == ["tokens"]


def test_entrag_fixture_domains_and_dynamic_apis_are_exercised_through_eval_corpus(tmp_path: Path):
    records = load_entrag_fixture(ENTRAG_FIXTURE)
    corpus_root = tmp_path / "corpus"
    _materialize_entrag_markdown(corpus_root, records)
    root_id = _directory_id(corpus_root)
    manifest = entrag_manifest_from_records(records)
    rooted_manifest = replace(
        manifest,
        tasks=tuple(replace(task, root_id=root_id) for task in manifest.tasks),
    )
    versions = tmp_path / "versions"

    corpus = ensure_eval_corpus(
        corpus_root,
        rooted_manifest,
        versions_dir=versions,
        link_registry=True,
    )

    assert corpus.ingest_cost.model_calls == 0
    coverage = {item.domain: item for item in entrag_domain_coverage(records)}
    assert set(coverage) == {
        "Environment",
        "Finance",
        "Human Resources",
        "Legal & Compliance",
        "Marketing & Sales",
        "Technical Documentation",
    }
    assert coverage["Environment"].static_tasks == 3
    assert coverage["Finance"].dynamic_tasks == 1
    assert len(corpus.registry) == 4
    registry_ids = {entry.id for entry in corpus.registry}
    assert {
        node.id for node in corpus.graph.nodes.values() if node.type == "external_api"
    } == registry_ids
    for entry in corpus.registry:
        assert _references(corpus.graph, root_id, entry.id)

    for task in corpus.tasks:
        if task.id.startswith("entrag-Environment"):
            assert all(source.resolution == "chunk_by_page" for source in task.sources)
        if task.id.startswith("entrag-Finance"):
            assert task.sources[0].resolution == "external_api"
            assert task.sources[0].node_ids == (dynamic_source_id("finance_api"),)
        if task.id.startswith("entrag-Human_Resources"):
            resolutions = [source.resolution for source in task.sources]
            assert resolutions == ["chunk_by_page", "external_api"]

    package = context_search(
        corpus.graph,
        corpus.root_id,
        "Alphabet_Annual_Report_2024",
        strategy="algorithmic_walk",
    )
    assert package.ranked_documents
    assert package.ranked_documents[0].label == "Alphabet_Annual_Report_2024"
    assert all(node.id in corpus.graph.nodes for node in package.nodes)


def test_every_entrag_api_name_resolves_through_the_eval_corpus_seam(tmp_path: Path):
    root = tmp_path / "corpus"
    root.mkdir()
    manifest = {
        "version": 1,
        "tasks": [
            {"id": name, "sources": [{"filename": name}]}
            for name in sorted(ENTRAG_API_NAMES)
        ],
    }

    corpus = ensure_eval_corpus(root, manifest, versions_dir=tmp_path / "versions")

    assert {task.id for task in corpus.tasks} == set(ENTRAG_API_NAMES)
    for task in corpus.tasks:
        source = task.sources[0]
        assert source.resolution == "external_api"
        assert source.registry_id == dynamic_source_id(task.id)
        assert source.node_ids == ()
    assert corpus.ingest_cost.model_calls == 0
