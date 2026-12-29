"""Eval corpus contracts."""

from episodic.eval.corpus import EvalCorpus, IngestCost, ensure_eval_corpus
from episodic.eval.entrag import (
    EntragDomainCoverage,
    entrag_corpus_relative_path,
    entrag_domain_coverage,
    entrag_manifest_from_records,
    load_entrag_fixture,
)
from episodic.eval.registry import DynamicSource, load_dynamic_sources
from episodic.eval.manifest import (
    EvalManifest,
    EvalSource,
    EvalTask,
    ResolvedEvalTask,
    ResolvedSource,
    load_manifest,
    resolve_manifest,
)

__all__ = [
    "EntragDomainCoverage",
    "DynamicSource",
    "EvalCorpus",
    "EvalManifest",
    "EvalSource",
    "EvalTask",
    "IngestCost",
    "ResolvedEvalTask",
    "ResolvedSource",
    "ensure_eval_corpus",
    "entrag_corpus_relative_path",
    "entrag_domain_coverage",
    "entrag_manifest_from_records",
    "load_entrag_fixture",
    "load_dynamic_sources",
    "load_manifest",
    "resolve_manifest",
]
