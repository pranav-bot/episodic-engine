"""Versioned eval corpus compile, load, and ingest cost."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from episodic.graph import path_lock, write_text_atomic
from episodic.ingest.folder import _fill_tree, _iter_markdown_files, _resolved_directory_id
from episodic.ingest.markdown_node import _attach_to_folder, add_markdown_file
from episodic.model import MemoryGraph, node_id
from episodic.model.document import load_graph, save_graph
from episodic.eval.manifest import EvalManifest, ResolvedEvalTask, load_manifest, resolve_manifest

_GRAPH_NAME = "eval"
_HEX = frozenset("0123456789abcdef")
_CHUNKING = frozenset({"heading", "token"})


@dataclass(frozen=True)
class IngestCost:
    seconds: float
    markdown_files: int
    bytes_read: int
    model_calls: int
    hot_node_count: int
    hot_edge_count: int


@dataclass(frozen=True)
class EvalCorpus:
    graph: MemoryGraph
    root_id: str
    fingerprint: str
    tasks: tuple[ResolvedEvalTask, ...]
    ingest_cost: IngestCost


def ensure_eval_corpus(
    corpus_root: Path,
    manifest: EvalManifest | Path | dict[str, Any],
    *,
    versions_dir: Path,
    chunking: str = "heading",
    max_tokens: int | None = None,
    fingerprint: str | None = None,
) -> EvalCorpus:
    """Compile or load a versioned eval corpus outside the user graph registry."""
    corpus_root = corpus_root.resolve()
    versions_dir = Path(versions_dir)
    if not corpus_root.is_dir():
        raise FileNotFoundError(f"corpus root not found: {corpus_root}")
    loaded_manifest = manifest if isinstance(manifest, EvalManifest) else load_manifest(manifest)
    _validate_chunking(chunking, max_tokens)
    root_id = _resolved_directory_id(corpus_root)
    if fingerprint is not None:
        return _load_version(versions_dir, fingerprint, loaded_manifest, chunking, max_tokens, root_id)

    corpus_hash = _corpus_bytes_hash(corpus_root)
    cached = _stored_fingerprint(versions_dir, loaded_manifest, chunking, max_tokens, corpus_hash)
    if cached is not None:
        return _load_version(versions_dir, cached, loaded_manifest, chunking, max_tokens, root_id)

    started = time.perf_counter()
    graph, bytes_read, markdown_files = _compile_corpus(corpus_root, chunking, max_tokens)
    resolved = resolve_manifest(graph, corpus_root, loaded_manifest)
    elapsed = time.perf_counter() - started
    digest = _fingerprint(graph, loaded_manifest, chunking, max_tokens)
    cost = IngestCost(
        seconds=elapsed,
        markdown_files=markdown_files,
        bytes_read=bytes_read,
        model_calls=0,
        hot_node_count=len(graph.nodes),
        hot_edge_count=len(graph.edges),
    )
    version_dir = versions_dir / digest
    graph_path = version_dir / "graph.json"
    manifest_path = version_dir / "manifest.json"
    tasks_path = version_dir / "resolved_tasks.json"
    cost_path = version_dir / "ingest_cost.json"
    catalog_path = versions_dir / "catalog.json"
    latest_path = versions_dir / "latest"
    wrote_new_version = False
    with path_lock(graph_path, catalog_path, latest_path):
        if graph_path.is_file():
            _, loaded_graph = load_graph(graph_path, load_payloads=False)
            stored_cost = _read_cost(cost_path)
            stored_tasks = _read_resolved_tasks(tasks_path)
            _assert_manifest_compatible(manifest_path, loaded_manifest, chunking, max_tokens)
        else:
            version_dir.mkdir(parents=True, exist_ok=True)
            save_graph(graph_path, _GRAPH_NAME, graph)
            write_text_atomic(manifest_path, _manifest_text(loaded_manifest, chunking, max_tokens))
            write_text_atomic(tasks_path, _resolved_tasks_text(resolved))
            write_text_atomic(cost_path, _cost_text(cost))
            _, loaded_graph = load_graph(graph_path, load_payloads=False)
            stored_tasks = resolved
            stored_cost = cost
            wrote_new_version = True
        _append_catalog(
            catalog_path,
            digest,
            loaded_manifest,
            chunking,
            max_tokens,
            corpus_hash,
            len(loaded_graph.nodes),
            len(loaded_graph.edges),
        )
        if wrote_new_version:
            write_text_atomic(latest_path, digest + "\n")
    return EvalCorpus(loaded_graph, root_id, digest, stored_tasks, stored_cost)


def _validate_chunking(chunking: str, max_tokens: int | None) -> None:
    if chunking not in _CHUNKING:
        raise ValueError(f"unsupported chunking mode: {chunking}")
    if chunking == "token" and (isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens < 1):
        raise ValueError("token chunking requires a positive max_tokens")
    if chunking != "token" and max_tokens is not None:
        raise ValueError("max_tokens requires token chunking")


def _compile_corpus(
    corpus_root: Path,
    chunking: str,
    max_tokens: int | None,
) -> tuple[MemoryGraph, int, int]:
    graph = MemoryGraph()
    _fill_tree(graph, corpus_root)
    bytes_read = 0
    markdown_paths = _iter_markdown_files(corpus_root)
    for md_path in markdown_paths:
        text = md_path.read_text(encoding="utf-8")
        bytes_read += len(text.encode("utf-8"))
        add_markdown_file(graph, md_path, text=text, chunking=chunking, max_tokens=max_tokens)
        document_id = node_id("document", str(md_path), md_path.name)
        _attach_to_folder(graph, md_path, document_id)
    return graph, bytes_read, len(markdown_paths)


def _load_version(
    versions_dir: Path,
    fingerprint: str,
    manifest: EvalManifest,
    chunking: str,
    max_tokens: int | None,
    root_id: str,
) -> EvalCorpus:
    if len(fingerprint) != 64 or any(character not in _HEX for character in fingerprint):
        raise ValueError("eval corpus version is not on disk")
    version_dir = versions_dir / fingerprint
    graph_path = version_dir / "graph.json"
    manifest_path = version_dir / "manifest.json"
    tasks_path = version_dir / "resolved_tasks.json"
    cost_path = version_dir / "ingest_cost.json"
    if not all(path.is_file() for path in (graph_path, manifest_path, tasks_path, cost_path)):
        raise ValueError("eval corpus version is not on disk")
    _assert_manifest_compatible(manifest_path, manifest, chunking, max_tokens)
    _, graph = load_graph(graph_path, load_payloads=False)
    return EvalCorpus(graph, root_id, fingerprint, _read_resolved_tasks(tasks_path), _read_cost(cost_path))


def _corpus_bytes_hash(corpus_root: Path) -> str:
    digest = hashlib.sha256()
    for path in _iter_markdown_files(corpus_root):
        digest.update(path.read_bytes())
    spans = corpus_root / "spans.csv"
    if spans.is_file():
        digest.update(b"\0spans.csv\0")
        digest.update(spans.read_bytes())
    return digest.hexdigest()


def _fingerprint(graph: MemoryGraph, manifest: EvalManifest, chunking: str, max_tokens: int | None) -> str:
    nodes = [
        {
            "id": node.id,
            "type": node.type,
            "label": node.label,
            "source_path": node.provenance_ref.source_path,
            "locator": node.provenance_ref.locator,
        }
        for node in graph.nodes.values()
    ]
    edges = [
        {"id": edge.id, "type": edge.type, "source": edge.source, "target": edge.target}
        for edge in graph.edges.values()
    ]
    body = json.dumps(
        {
            "chunking": chunking,
            "max_tokens": max_tokens,
            "edges": sorted(edges, key=lambda item: item["id"]),
            "manifest": _manifest_record(manifest),
            "nodes": sorted(nodes, key=lambda item: item["id"]),
        },
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return hashlib.sha256(body.encode()).hexdigest()


def _manifest_record(manifest: EvalManifest) -> dict[str, object]:
    return {
        "version": manifest.version,
        "preprocessor": manifest.preprocessor,
        "tasks": [
            {
                "id": task.id,
                "sources": [{"filename": source.filename, "pages": list(source.pages)} for source in task.sources],
                "question": task.question,
                "root_id": task.root_id,
                "relevant_ids": list(task.relevant_ids),
                "distractor_ids": list(task.distractor_ids),
            }
            for task in manifest.tasks
        ],
    }


def _manifest_text(manifest: EvalManifest, chunking: str, max_tokens: int | None) -> str:
    record = {"chunking": chunking, "max_tokens": max_tokens, **_manifest_record(manifest)}
    return json.dumps(record, indent=2) + "\n"


def _assert_manifest_compatible(
    path: Path,
    manifest: EvalManifest,
    chunking: str,
    max_tokens: int | None,
) -> None:
    stored = json.loads(path.read_text(encoding="utf-8"))
    if stored.get("chunking") != chunking or stored.get("max_tokens") != max_tokens:
        raise ValueError("eval corpus chunking does not match the stored version")
    stored_record = {
        "version": stored.get("version"),
        "preprocessor": stored.get("preprocessor", "none"),
        "tasks": stored.get("tasks"),
    }
    if stored_record != _manifest_record(manifest):
        raise ValueError("eval manifest does not match the stored version")


def _resolved_tasks_text(tasks: tuple[ResolvedEvalTask, ...]) -> str:
    rows = [
        {
            "id": task.id,
            "sources": [
                {
                    "filename": source.filename,
                    "node_ids": list(source.node_ids),
                    "resolution": source.resolution,
                }
                for source in task.sources
            ],
            "question": task.question,
            "root_id": task.root_id,
            "relevant_ids": list(task.relevant_ids),
            "distractor_ids": list(task.distractor_ids),
        }
        for task in tasks
    ]
    return json.dumps(rows, indent=2) + "\n"


def _read_resolved_tasks(path: Path) -> tuple[ResolvedEvalTask, ...]:
    from episodic.eval.manifest import ResolvedSource

    loaded = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, list):
        raise ValueError("eval corpus version is not on disk")
    tasks = []
    for item in loaded:
        if not isinstance(item, dict):
            raise ValueError("eval corpus version is not on disk")
        sources = tuple(
            ResolvedSource(
                str(source["filename"]),
                tuple(str(node_id) for node_id in source["node_ids"]),
                str(source["resolution"]),
            )
            for source in item["sources"]
        )
        tasks.append(
            ResolvedEvalTask(
                str(item["id"]),
                sources,
                item.get("question"),
                item.get("root_id"),
                tuple(item.get("relevant_ids") or ()),
                tuple(item.get("distractor_ids") or ()),
            )
        )
    return tuple(tasks)


def _cost_text(cost: IngestCost) -> str:
    return json.dumps(
        {
            "seconds": cost.seconds,
            "markdown_files": cost.markdown_files,
            "bytes_read": cost.bytes_read,
            "model_calls": cost.model_calls,
            "hot_node_count": cost.hot_node_count,
            "hot_edge_count": cost.hot_edge_count,
        },
        indent=2,
    ) + "\n"


def _read_cost(path: Path) -> IngestCost:
    record = json.loads(path.read_text(encoding="utf-8"))
    return IngestCost(
        float(record["seconds"]),
        int(record["markdown_files"]),
        int(record["bytes_read"]),
        int(record["model_calls"]),
        int(record["hot_node_count"]),
        int(record["hot_edge_count"]),
    )


def _stored_fingerprint(
    versions_dir: Path,
    manifest: EvalManifest,
    chunking: str,
    max_tokens: int | None,
    corpus_hash: str,
) -> str | None:
    catalog_path = versions_dir / "catalog.json"
    if not catalog_path.is_file():
        return None
    loaded = json.loads(catalog_path.read_text(encoding="utf-8"))
    if not isinstance(loaded, list):
        return None
    manifest_key = json.dumps(_manifest_record(manifest), sort_keys=True, separators=(",", ":"))
    for row in loaded:
        if not isinstance(row, dict):
            continue
        if (
            row.get("chunking") != chunking
            or row.get("max_tokens") != max_tokens
            or row.get("manifest_key") != manifest_key
            or row.get("corpus_hash") != corpus_hash
        ):
            continue
        fingerprint = row.get("fingerprint")
        if not isinstance(fingerprint, str):
            continue
        version_dir = versions_dir / fingerprint
        required = ("graph.json", "manifest.json", "resolved_tasks.json", "ingest_cost.json")
        if all((version_dir / name).is_file() for name in required):
            return fingerprint
    return None


def _append_catalog(
    path: Path,
    fingerprint: str,
    manifest: EvalManifest,
    chunking: str,
    max_tokens: int | None,
    corpus_hash: str,
    nodes: int,
    edges: int,
) -> None:
    rows: list[dict[str, object]] = []
    if path.is_file():
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(loaded, list):
            rows = [row for row in loaded if isinstance(row, dict)]
    manifest_key = json.dumps(_manifest_record(manifest), sort_keys=True, separators=(",", ":"))
    if any(row.get("fingerprint") == fingerprint for row in rows):
        return
    rows.append(
        {
            "fingerprint": fingerprint,
            "chunking": chunking,
            "max_tokens": max_tokens,
            "manifest_key": manifest_key,
            "manifest_version": manifest.version,
            "corpus_hash": corpus_hash,
            "nodes": nodes,
            "edges": edges,
        }
    )
    write_text_atomic(path, json.dumps(rows, indent=2) + "\n")