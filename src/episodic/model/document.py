"""Read and write a MemoryGraph as graph.json."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

from episodic.model.adjacency import MemoryGraph
from episodic.model.identity import edge_id
from episodic.model.types import EDGE_TYPES, Edge, HotNode, MergeConflict, Provenance


def empty_graph_text(name: str) -> str:
    return json.dumps(_document(name, MemoryGraph()), indent=2) + "\n"


def load_graph(path: Path, load_payloads: bool = True, *, load_edges: bool = True) -> tuple[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("nodes"), list):
        raise ValueError(f"invalid graph.json: {path}")
    try:
        graph = MemoryGraph()
        for raw in data["nodes"]:
            provenance = raw["provenance"]
            graph.add_node(
                HotNode(
                    str(raw["id"]),
                    str(raw["type"]),
                    str(raw["label"]),
                    Provenance(str(provenance["source_path"]), provenance.get("locator")),
                )
            )
        if load_payloads:
            for node_id, payload in (data.get("payloads") or {}).items():
                graph.put_payload(str(node_id), _decode_payload(payload))
            _load_payload_store(path, graph)
        if load_edges:
            for raw in data.get("edges") or []:
                kind = str(raw["type"])
                if kind not in EDGE_TYPES:
                    raise ValueError(f"unknown edge type: {kind}")
                source = str(raw["source"])
                target = str(raw["target"])
                graph.add_edge(
                    Edge(str(raw.get("id") or edge_id(source, target, kind)), kind, source, target)
                )
            for raw in data.get("conflicts") or []:
                graph.conflicts.append(
                    MergeConflict(
                        str(raw["node_id"]),
                        str(raw["field"]),
                        str(raw["destination"]),
                        str(raw["source"]),
                    )
                )
            for node_id, refs in (data.get("extra_provenance") or {}).items():
                graph.extra_provenance[str(node_id)] = [
                    Provenance(str(ref.get("source_path") or ""), ref.get("locator")) for ref in refs
                ]
    except (KeyError, TypeError) as exc:
        raise ValueError(f"invalid graph.json: {path}") from exc
    name = data.get("name")
    return (name if isinstance(name, str) else path.parent.name), graph


def save_graph(path: Path, name: str, graph: Any) -> None:
    from episodic.graph import write_text_atomic

    if path.is_file():
        _merge_inline_payloads_for_save(graph, json.loads(path.read_text(encoding="utf-8")))
    _sync_payload_store(path, graph)
    write_text_atomic(path, json.dumps(_document(name, graph), ensure_ascii=False, indent=2) + "\n")


def _document(name: str, graph: Any) -> dict[str, Any]:
    return {
        "name": name,
        "nodes": [
            {
                "id": node.id,
                "type": node.type,
                "label": node.label,
                "provenance": {
                    "source_path": node.provenance_ref.source_path,
                    "locator": node.provenance_ref.locator,
                },
            }
            for node in graph.nodes.values()
        ],
        "edges": [
            {"id": edge.id, "type": edge.type, "source": edge.source, "target": edge.target}
            for edge in graph.edges.values()
        ],
        "payloads": {},
        "conflicts": [
            {
                "node_id": item.node_id,
                "field": item.field,
                "destination": item.destination,
                "source": item.source,
            }
            for item in graph.conflicts
        ],
        "extra_provenance": {
            node_id: [
                {"source_path": ref.source_path, "locator": ref.locator} for ref in refs
            ]
            for node_id, refs in graph.extra_provenance.items()
        },
    }


def _encode_payload(body: bytes) -> dict[str, str]:
    try:
        return {"text": body.decode("utf-8")}
    except UnicodeDecodeError:
        return {"base64": base64.b64encode(body).decode("ascii")}


def _decode_payload(payload: dict[str, str]) -> bytes:
    if "text" in payload:
        return payload["text"].encode("utf-8")
    return base64.b64decode(payload["base64"])


def payload_store_dir(graph_path: Path) -> Path:
    return graph_path.parent / "payloads"


def _payload_path(store: Path, node_id: str) -> Path:
    resolved_store = store.resolve()
    candidate = store / f"{node_id}.json"
    resolved = candidate.resolve()
    if resolved == resolved_store or not resolved.is_relative_to(resolved_store):
        raise ValueError(f"payload id escapes payload store: {node_id}")
    return candidate


def read_payload(graph_path: Path, node_id: str) -> bytes | None:
    """Read one node's cold body; inline graph.json wins over the side store when both exist."""
    side_path = _payload_path(payload_store_dir(graph_path), node_id)
    if graph_path.is_file():
        encoded = (json.loads(graph_path.read_text(encoding="utf-8")).get("payloads") or {}).get(
            node_id
        )
        if encoded is not None:
            return _decode_payload(encoded)
    if side_path.is_file():
        return _decode_payload(json.loads(side_path.read_text(encoding="utf-8")))
    return None


def _merge_inline_payloads_for_save(graph: Any, data: dict[str, Any]) -> None:
    """Move legacy inline bodies into memory so the next save can rewrite the side store."""
    for node_id, encoded in (data.get("payloads") or {}).items():
        if node_id in graph.nodes and node_id not in graph.payloads:
            graph.put_payload(str(node_id), _decode_payload(encoded))


def _load_payload_store(graph_path: Path, graph: Any) -> None:
    store = payload_store_dir(graph_path)
    if not store.is_dir():
        return
    resolved_store = store.resolve()
    for item in store.iterdir():
        if item.suffix != ".json" or item.name.startswith("."):
            continue
        node_id = item.stem
        if node_id not in graph.nodes or node_id in graph.payloads:
            continue
        if not item.resolve().is_relative_to(resolved_store):
            continue
        graph.put_payload(node_id, _decode_payload(json.loads(item.read_text(encoding="utf-8"))))


def _sync_payload_store(graph_path: Path, graph: Any) -> None:
    from episodic.graph import write_text_atomic

    store = payload_store_dir(graph_path)
    paths = {node_id: _payload_path(store, node_id) for node_id in graph.payloads}
    store.mkdir(parents=True, exist_ok=True)
    keep = set(graph.payloads)
    for node_id, body in graph.payloads.items():
        write_text_atomic(
            paths[node_id],
            json.dumps(_encode_payload(body), ensure_ascii=False) + "\n",
        )
    for item in store.iterdir():
        if item.suffix == ".json" and item.stem not in keep:
            item.unlink(missing_ok=True)
