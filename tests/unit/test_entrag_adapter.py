from pathlib import Path

import pytest

from episodic.eval.entrag import (
    entrag_corpus_relative_path,
    entrag_domain_coverage,
    entrag_manifest_from_records,
    load_entrag_fixture,
)
from episodic.eval.manifest import resolve_manifest
from episodic.model import MemoryGraph


FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "entrag" / "sample_train.json"


def test_entrag_domain_coverage_matches_published_split_counts():
    records = load_entrag_fixture(FIXTURE)
    coverage = {item.domain: (item.static_tasks, item.dynamic_tasks) for item in entrag_domain_coverage(records)}

    assert coverage == {
        "Environment": (3, 0),
        "Finance": (0, 1),
        "Human Resources": (0, 1),
        "Legal & Compliance": (0, 1),
        "Marketing & Sales": (1, 1),
        "Technical Documentation": (0, 1),
    }


def test_entrag_manifest_maps_pdfs_into_domain_markdown_paths():
    records = load_entrag_fixture(FIXTURE)
    manifest = entrag_manifest_from_records([records[0]])

    assert manifest.preprocessor == "docling_v1"
    assert manifest.tasks[0].sources[0].filename == "Environment/Alphabet_Annual_Report_2024.md"
    assert manifest.tasks[0].sources[1].filename == "Environment/Alphabet_Environmental_Report_2024.md"
    assert manifest.tasks[0].sources[0].pages == (16,)


def test_entrag_manifest_keeps_api_sources_unmodified():
    records = load_entrag_fixture(FIXTURE)
    manifest = entrag_manifest_from_records([records[3], records[4]])

    assert manifest.tasks[0].sources[0].filename == "finance_api"
    assert manifest.tasks[1].sources[0].filename == "filings_type_api"


def test_dynamic_tasks_resolve_to_external_api_without_files(tmp_path: Path):
    records = load_entrag_fixture(FIXTURE)
    manifest = entrag_manifest_from_records([records[3]])
    graph = MemoryGraph()

    resolved = resolve_manifest(graph, tmp_path / "empty", manifest)

    assert resolved[0].sources[0].resolution == "external_api"
    assert resolved[0].sources[0].node_ids == ()


def test_entrag_corpus_relative_path_slugifies_domain_dirs():
    assert entrag_corpus_relative_path(
        "Legal & Compliance",
        "Google_terms_of_service_en_eu.pdf",
    ) == "Legal_and_Compliance/Google_terms_of_service_en_eu.md"


@pytest.mark.parametrize(
    ("domain", "source", "expected"),
    [
        ("Marketing & Sales", "search_api", "search_api"),
        ("Human Resources", "gpg_statistics_api", "gpg_statistics_api"),
    ],
)
def test_entrag_layout_preserves_api_names(domain: str, source: str, expected: str):
    assert entrag_corpus_relative_path(domain, source) == expected


def test_entrag_manifest_rejects_unknown_preprocessor():
    records = load_entrag_fixture(FIXTURE)
    with pytest.raises(ValueError, match="preprocessor"):
        entrag_manifest_from_records(records, preprocessor="bogus")


@pytest.mark.parametrize("pages", [None, "1", "16", True, 16, {"1": 16}, [True], ["16"]])
def test_entrag_manifest_rejects_invalid_pages(pages):
    record = {
        "id": 1,
        "domain": "Environment",
        "sources": [{"filename": "Report.pdf", "pages": pages}],
    }
    with pytest.raises(ValueError, match="pages"):
        entrag_manifest_from_records([record])


def test_entrag_manifest_absent_pages_defaults_to_empty_tuple():
    record = {
        "id": 1,
        "domain": "Environment",
        "sources": [{"filename": "Report.pdf"}],
    }

    manifest = entrag_manifest_from_records([record])

    assert manifest.tasks[0].sources[0].pages == ()
