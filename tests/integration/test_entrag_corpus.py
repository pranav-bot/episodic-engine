from pathlib import Path

from episodic.eval import ensure_eval_corpus
from episodic.eval.entrag import (
    entrag_corpus_relative_path,
    entrag_manifest_from_records,
    load_entrag_fixture,
)
from episodic.eval.manifest import _DYNAMIC_SOURCES

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "entrag" / "sample_train.json"


def _materialize_markdown(corpus_root: Path, records: list[dict[str, object]]) -> None:
    seen: set[str] = set()
    for record in records:
        domain = str(record["domain"])
        sources = record.get("sources")
        if not isinstance(sources, list):
            continue
        for source in sources:
            if not isinstance(source, dict):
                continue
            filename = str(source["filename"])
            relative = entrag_corpus_relative_path(domain, filename)
            if Path(relative).name in _DYNAMIC_SOURCES:
                continue
            if relative in seen:
                continue
            seen.add(relative)
            pages = source.get("pages") or [1]
            if not isinstance(pages, list) or not pages:
                pages = [1]
            start = min(int(page) for page in pages)
            end = max(int(page) for page in pages)
            path = corpus_root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                f"---\npage_start: {start}\npage_end: {end}\n---\n\n# {path.stem}\n\nEval body.\n",
                encoding="utf-8",
            )


def test_environment_fixture_reaches_full_static_resolution(tmp_path: Path):
    records = load_entrag_fixture(FIXTURE)
    environment = [row for row in records if row.get("domain") == "Environment"]
    corpus_root = tmp_path / "corpus"
    _materialize_markdown(corpus_root, environment)
    manifest = entrag_manifest_from_records(environment)

    corpus = ensure_eval_corpus(corpus_root, manifest, versions_dir=tmp_path / "versions")

    assert corpus.ingest_cost.model_calls == 0
    for task in corpus.tasks:
        assert task.sources
        for source in task.sources:
            assert source.resolution in {"document_only", "chunk_by_page"}
            assert source.node_ids


def test_hybrid_manifest_ensure_marks_api_sources_without_failing(tmp_path: Path):
    records = load_entrag_fixture(FIXTURE)
    corpus_root = tmp_path / "corpus"
    _materialize_markdown(corpus_root, records)
    manifest = entrag_manifest_from_records(records)

    corpus = ensure_eval_corpus(corpus_root, manifest, versions_dir=tmp_path / "versions")

    finance = next(task for task in corpus.tasks if task.id.startswith("entrag-Finance"))
    assert finance.sources[0].resolution == "external_api"
    legal = next(task for task in corpus.tasks if task.id.startswith("entrag-Legal_and_Compliance"))
    assert legal.sources[0].resolution == "external_api"
    environment = [task for task in corpus.tasks if task.id.startswith("entrag-Environment")]
    assert len(environment) == 3
    for task in environment:
        for source in task.sources:
            assert source.resolution != "external_api"
            assert source.node_ids