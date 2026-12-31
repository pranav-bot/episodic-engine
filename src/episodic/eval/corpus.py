"""Versioned eval corpus compile, load, and ingest cost."""

from __future__ import annotations

import base64
import hashlib
import json
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from episodic.graph import path_lock, write_text_atomic
from episodic.ingest.folder import (
    _FolderScan,
    _fill_tree,
    _iter_markdown_files,
    _resolved_directory_id,
    _scan_folder,
)
from episodic.ingest.markdown_node import _add_markdown_file_resolved, _attach_to_folder
from episodic.model import Edge, HotNode, MemoryGraph, Provenance, edge_id, node_id
from episodic.model.document import load_graph, payload_store_dir, save_graph
from episodic.eval.manifest import EvalManifest, ResolvedEvalTask, ResolvedSource, load_manifest, resolve_manifest
from episodic.eval.registry import (
    DynamicSource,
    dynamic_source_name,
    load_dynamic_sources,
    registry_covering,
    registry_record,
    registry_text,
)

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
    registry: tuple[DynamicSource, ...] = ()


def ensure_eval_corpus(
    corpus_root: Path,
    manifest: EvalManifest | Path | dict[str, Any],
    *,
    versions_dir: Path,
    chunking: str = "heading",
    max_tokens: int | None = None,
    fingerprint: str | None = None,
    dynamic_sources: Path | dict[str, Any] | None = None,
    link_registry: bool = False,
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

    covered = registry_covering(
        tuple(source.filename for task in loaded_manifest.tasks for source in task.sources),
        _load_registry(corpus_root, dynamic_sources),
    )
    record = registry_record(covered) if covered else None
    registry_key = _registry_key(record)
    scan = _scan_folder(corpus_root)
    corpus_hash = _corpus_bytes_hash(
        corpus_root,
        include_registry_file=dynamic_sources is None,
        markdown_paths=scan.markdown_files,
    )
    cached = _stored_fingerprint(
        versions_dir,
        loaded_manifest,
        chunking,
        max_tokens,
        corpus_hash,
        registry_key,
        link_registry,
    )
    if cached is not None:
        return _load_version(versions_dir, cached, loaded_manifest, chunking, max_tokens, root_id)

    started = time.perf_counter()
    graph, bytes_read, markdown_files = _compile_corpus(
        corpus_root,
        chunking,
        max_tokens,
        scan=scan,
    )
    linked_ids: set[str] = set()
    if link_registry:
        linked_ids = _link_registry(graph, loaded_manifest, covered)
    resolved = resolve_manifest(graph, corpus_root, loaded_manifest, covered)
    if link_registry:
        resolved = _stamp_registry_nodes(resolved, linked_ids)
    elapsed = time.perf_counter() - started
    digest = _fingerprint(graph, loaded_manifest, chunking, max_tokens, record, link_registry)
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
            stored_tasks = _drop_stale_api_node_ids(loaded_graph, _read_resolved_tasks(tasks_path))
            stored_registry = _read_registry(version_dir / "dynamic_sources.json")
            _assert_manifest_compatible(manifest_path, loaded_manifest, chunking, max_tokens)
        else:
            version_dir.mkdir(parents=True, exist_ok=True)
            save_graph(graph_path, _GRAPH_NAME, graph)
            write_text_atomic(
                manifest_path,
                _manifest_text(loaded_manifest, chunking, max_tokens, link_registry),
            )
            write_text_atomic(tasks_path, _resolved_tasks_text(resolved))
            write_text_atomic(cost_path, _cost_text(cost))
            if covered:
                write_text_atomic(version_dir / "dynamic_sources.json", registry_text(covered))
            _, loaded_graph = load_graph(graph_path, load_payloads=False)
            stored_tasks = resolved
            stored_cost = cost
            stored_registry = covered
            wrote_new_version = True
        _append_catalog(
            catalog_path,
            digest,
            loaded_manifest,
            chunking,
            max_tokens,
            corpus_hash,
            registry_key,
            link_registry,
            len(loaded_graph.nodes),
            len(loaded_graph.edges),
        )
        if wrote_new_version:
            write_text_atomic(latest_path, digest + "\n")
    return EvalCorpus(loaded_graph, root_id, digest, stored_tasks, stored_cost, stored_registry)


def _load_registry(corpus_root: Path, dynamic_sources: Path | dict[str, Any] | None) -> tuple[DynamicSource, ...]:
    if dynamic_sources is None:
        path = corpus_root / "dynamic_sources.json"
        if not path.is_file():
            return ()
        return load_dynamic_sources(path)
    return load_dynamic_sources(dynamic_sources)


def _read_registry(path: Path) -> tuple[DynamicSource, ...]:
    if not path.is_file():
        return ()
    return load_dynamic_sources(path)


def _registry_key(record: dict[str, object] | None) -> str | None:
    if record is None:
        return None
    body = json.dumps(record, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()


def _link_registry(graph: MemoryGraph, manifest: EvalManifest, sources: tuple[DynamicSource, ...]) -> set[str]:
    if not sources:
        raise ValueError("link_registry requires a dynamic source")
    if not any(task.root_id for task in manifest.tasks):
        raise ValueError("link_registry requires a task root_id")
    by_name = {item.name: item for item in sources}
    linked: set[str] = set()
    for task in manifest.tasks:
        if not task.root_id:
            continue
        if task.root_id not in graph.nodes:
            raise ValueError(f"eval task root is not in the graph: {task.root_id}")
        for source in task.sources:
            name = dynamic_source_name(source.filename, by_name)
            if name is None:
                continue
            entry = by_name[name]
            if entry.id not in linked:
                graph.add_node(HotNode(entry.id, "external_api", entry.name, Provenance(entry.name, None)))
                linked.add(entry.id)
            graph.add_edge(Edge(edge_id(task.root_id, entry.id, "references"), "references", task.root_id, entry.id))
    return linked


def _stamp_registry_nodes(
    tasks: tuple[ResolvedEvalTask, ...],
    linked_ids: set[str],
) -> tuple[ResolvedEvalTask, ...]:
    stamped: list[ResolvedEvalTask] = []
    for task in tasks:
        updated: list[ResolvedSource] = []
        for source in task.sources:
            if source.registry_id is None or source.registry_id not in linked_ids or not task.root_id:
                updated.append(source)
                continue
            updated.append(replace(source, node_ids=(source.registry_id,)))
        stamped.append(replace(task, sources=tuple(updated)))
    return tuple(stamped)


def _drop_stale_api_node_ids(
    graph: MemoryGraph,
    tasks: tuple[ResolvedEvalTask, ...],
) -> tuple[ResolvedEvalTask, ...]:
    filtered: list[ResolvedEvalTask] = []
    for task in tasks:
        sources: list[ResolvedSource] = []
        for source in task.sources:
            if source.resolution != "external_api":
                sources.append(source)
                continue
            kept = tuple(candidate for candidate in source.node_ids if candidate in graph.nodes)
            if kept == source.node_ids:
                sources.append(source)
            else:
                sources.append(replace(source, node_ids=kept))
        filtered.append(replace(task, sources=tuple(sources)))
    return tuple(filtered)


def _resolved_source_row(source: ResolvedSource) -> dict[str, object]:
    row: dict[str, object] = {
        "filename": source.filename,
        "node_ids": list(source.node_ids),
        "resolution": source.resolution,
    }
    if source.registry_id is not None:
        row["registry_id"] = source.registry_id
    return row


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
    *,
    scan: _FolderScan | None = None,
) -> tuple[MemoryGraph, int, int]:
    graph = MemoryGraph()
    markdown_paths = _fill_tree(graph, corpus_root, markdown_mode=True, scan=scan)
    bytes_read = 0
    for md_path in markdown_paths:
        text = md_path.read_text(encoding="utf-8")
        bytes_read += len(text.encode("utf-8"))
        _add_markdown_file_resolved(graph, md_path, text=text, chunking=chunking, max_tokens=max_tokens)
        document_id = node_id("document", str(md_path), md_path.name)
        _attach_to_folder(graph, md_path, document_id, resolved=True)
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
    stored = _assert_manifest_compatible(manifest_path, manifest, chunking, max_tokens)
    _, graph = load_graph(graph_path, load_payloads=False)
    expected = _stored_version_fingerprint(
        graph,
        graph_path,
        load_manifest(stored),
        chunking,
        max_tokens,
        _read_registry_record(version_dir / "dynamic_sources.json"),
        bool(stored.get("link_registry", False)),
    )
    if expected != fingerprint:
        raise ValueError("eval corpus version fingerprint mismatch")
    return EvalCorpus(
        graph,
        root_id,
        fingerprint,
        _drop_stale_api_node_ids(graph, _read_resolved_tasks(tasks_path)),
        _read_cost(cost_path),
        _read_registry(version_dir / "dynamic_sources.json"),
    )


def _read_registry_record(path: Path) -> dict[str, object] | None:
    if not path.is_file():
        return None
    loaded = json.loads(path.read_text(encoding="utf-8"))
    return loaded if isinstance(loaded, dict) else None


def _corpus_bytes_hash(
    corpus_root: Path,
    *,
    include_registry_file: bool,
    markdown_paths: tuple[Path, ...] | None = None,
) -> str:
    digest = hashlib.sha256()
    paths = _iter_markdown_files(corpus_root) if markdown_paths is None else list(markdown_paths)
    for path in sorted(
        paths,
        key=lambda item: item.relative_to(corpus_root).as_posix(),
    ):
        relative = path.relative_to(corpus_root).as_posix()
        data = path.read_bytes()
        digest.update(b"\0markdown\0")
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    spans = corpus_root / "spans.csv"
    if spans.is_file():
        digest.update(b"\0spans.csv\0")
        digest.update(spans.read_bytes())
    registry = corpus_root / "dynamic_sources.json"
    if include_registry_file and registry.is_file():
        digest.update(b"\0dynamic_sources.json\0")
        digest.update(registry.read_bytes())
    return digest.hexdigest()


_EMPTY_INLINE_PAYLOADS = b'"payloads": {}'
_PAYLOAD_SCAN_CHUNK = 64 * 1024


def _fingerprint_digest(
    graph: MemoryGraph,
    manifest: EvalManifest,
    chunking: str,
    max_tokens: int | None,
    registry: dict[str, object] | None,
    link_registry: bool,
) -> Any:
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
    payload: dict[str, object] = {
        "chunking": chunking,
        "max_tokens": max_tokens,
        "edges": sorted(edges, key=lambda item: item["id"]),
        "manifest": _manifest_record(manifest),
        "nodes": sorted(nodes, key=lambda item: item["id"]),
    }
    if registry is not None:
        payload["registry"] = registry
    if link_registry:
        payload["link_registry"] = True
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(body.encode("utf-8"))


def _update_payload_digest(digest: Any, node_id: str, cold_body: bytes) -> None:
    digest.update(b"\0payload\0")
    digest.update(node_id.encode("utf-8"))
    digest.update(b"\0")
    digest.update(len(cold_body).to_bytes(8, "big"))
    digest.update(cold_body)


def _fingerprint(
    graph: MemoryGraph,
    manifest: EvalManifest,
    chunking: str,
    max_tokens: int | None,
    registry: dict[str, object] | None,
    link_registry: bool,
) -> str:
    digest = _fingerprint_digest(graph, manifest, chunking, max_tokens, registry, link_registry)
    for node_id in sorted(graph.payloads):
        _update_payload_digest(digest, node_id, graph.payloads[node_id])
    return digest.hexdigest()


def _has_empty_inline_payloads_marker(graph_path: Path) -> bool:
    overlap = len(_EMPTY_INLINE_PAYLOADS) - 1
    tail = b""
    with graph_path.open("rb") as handle:
        while True:
            chunk = handle.read(_PAYLOAD_SCAN_CHUNK)
            if not chunk:
                return False
            window = tail + chunk
            if _EMPTY_INLINE_PAYLOADS in window:
                return True
            tail = window[-overlap:] if overlap else b""


def _decode_stored_payload(payload: Any) -> bytes:
    if "text" in payload:
        return payload["text"].encode("utf-8")
    return base64.b64decode(payload["base64"])


def _stored_version_fingerprint(
    graph: MemoryGraph,
    graph_path: Path,
    manifest: EvalManifest,
    chunking: str,
    max_tokens: int | None,
    registry: dict[str, object] | None,
    link_registry: bool,
) -> str:
    digest = _fingerprint_digest(graph, manifest, chunking, max_tokens, registry, link_registry)
    inline_raw: dict[str, Any] = {}
    if not _has_empty_inline_payloads_marker(graph_path):
        loaded = json.loads(graph_path.read_text(encoding="utf-8"))
        payloads = loaded.get("payloads") or {}
        if not isinstance(payloads, dict):
            raise ValueError(f"invalid graph.json: {graph_path}")
        for raw_node_id, raw_payload in payloads.items():
            raw_node_id = str(raw_node_id)
            if raw_node_id not in graph.nodes:
                raise ValueError(f"invalid graph.json: {graph_path}")
            inline_raw[raw_node_id] = raw_payload
    side_paths: dict[str, Path] = {}
    store = payload_store_dir(graph_path)
    if store.is_dir():
        resolved_store = store.resolve()
        for item in store.iterdir():
            if item.name.startswith(".") or item.suffix != ".json":
                continue
            if not item.resolve().is_relative_to(resolved_store):
                raise ValueError(f"payload path escapes payload store: {item}")
            node_id_value = item.stem
            if node_id_value not in graph.nodes or node_id_value in inline_raw:
                continue
            side_paths[node_id_value] = item
    for node_id_value in sorted(set(inline_raw) | set(side_paths)):
        if node_id_value in inline_raw:
            cold_body = _decode_stored_payload(inline_raw[node_id_value])
        else:
            raw = json.loads(side_paths[node_id_value].read_text(encoding="utf-8"))
            cold_body = _decode_stored_payload(raw)
        _update_payload_digest(digest, node_id_value, cold_body)
    return digest.hexdigest()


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


def _manifest_text(
    manifest: EvalManifest,
    chunking: str,
    max_tokens: int | None,
    link_registry: bool = False,
) -> str:
    record = {
        "chunking": chunking,
        "max_tokens": max_tokens,
        "link_registry": link_registry,
        **_manifest_record(manifest),
    }
    return json.dumps(record, indent=2) + "\n"


def _assert_manifest_compatible(
    path: Path,
    manifest: EvalManifest,
    chunking: str,
    max_tokens: int | None,
) -> dict[str, Any]:
    stored = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(stored, dict):
        raise ValueError("eval corpus manifest must be a JSON object")
    if stored.get("chunking") != chunking or stored.get("max_tokens") != max_tokens:
        raise ValueError("eval corpus chunking does not match the stored version")
    stored_record = {
        "version": stored.get("version"),
        "preprocessor": stored.get("preprocessor", "none"),
        "tasks": stored.get("tasks"),
    }
    if stored_record != _manifest_record(manifest):
        raise ValueError("eval manifest does not match the stored version")
    return stored


def _resolved_tasks_text(tasks: tuple[ResolvedEvalTask, ...]) -> str:
    rows = [
        {
            "id": task.id,
            "sources": [_resolved_source_row(source) for source in task.sources],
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
                None if source.get("registry_id") is None else str(source["registry_id"]),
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
    registry_key: str | None,
    link_registry: bool,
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
            or row.get("registry_key") != registry_key
            or row.get("link_registry", False) != link_registry
            or row.get("manifest_key") != manifest_key
            or row.get("corpus_hash") != corpus_hash
        ):
            continue
        fingerprint = row.get("fingerprint")
        if not isinstance(fingerprint, str):
            continue
        version_dir = versions_dir / fingerprint
        required = ["graph.json", "manifest.json", "resolved_tasks.json", "ingest_cost.json"]
        if registry_key is not None:
            required.append("dynamic_sources.json")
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
    registry_key: str | None,
    link_registry: bool,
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
            "registry_key": registry_key,
            "link_registry": link_registry,
            "manifest_key": manifest_key,
            "manifest_version": manifest.version,
            "corpus_hash": corpus_hash,
            "nodes": nodes,
            "edges": edges,
        }
    )
    write_text_atomic(path, json.dumps(rows, indent=2) + "\n")