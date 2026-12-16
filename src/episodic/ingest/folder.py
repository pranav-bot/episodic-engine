"""Initialize a context graph with a folder's directory and file skeleton."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

from episodic.graph import (
    GraphNotFoundError,
    create_graph,
    managed_graph_directory,
    path_lock,
    register_graph,
    registry_path,
    resolve_registered_graph,
)
from episodic.model.document import load_graph, memory_graph_class, save_graph
from episodic.model.identity import edge_id, node_id
from episodic.model.types import Edge, HotNode, Provenance

_SKIP = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build"}
OnExistsMode = Literal["error", "refresh", "overwrite"]
_ON_EXISTS_MODES = frozenset({"error", "refresh", "overwrite"})


def create_context_graph(
    folder: Path,
    name: str,
    *,
    registry: Path | None = None,
    on_exists: OnExistsMode = "error",
) -> dict[str, Any]:
    """Register ``name`` and initialize a compact structural graph for ``folder``."""
    if on_exists not in _ON_EXISTS_MODES:
        raise ValueError(f"unknown on_exists mode: {on_exists}")
    folder = folder.resolve()
    if not folder.is_dir():
        raise FileNotFoundError(f"folder not found: {folder}")
    name = name.strip()
    if not name:
        raise ValueError("graph name cannot be empty")
    registry = registry or registry_path()
    managed_graph_directory(name, registry)
    if on_exists == "error" and _find_registered_graph(name, registry) is not None:
        raise FileExistsError(f"graph already exists: {name}")

    fresh = memory_graph_class()()
    _fill_tree(fresh, folder)
    with path_lock(registry):
        existing_path = _find_registered_graph(name, registry)
        if existing_path is not None and on_exists == "error":
            raise FileExistsError(f"graph already exists: {name}")
        if existing_path is None:
            graph_path = create_graph(managed_graph_directory(name, registry), name)
            register_graph(graph_path, registry)
        else:
            graph_path = existing_path
        with path_lock(graph_path):
            if existing_path is not None and on_exists == "refresh":
                _existing_name, target = load_graph(graph_path)
                _refresh_folder_graph(target, fresh, folder)
            else:
                target = fresh
            save_graph(graph_path, name, target)

    root_id = _directory_id(folder)
    top_level_nodes = [
        {
            "id": target.nodes[nid].id,
            "type": target.nodes[nid].type,
            "label": target.nodes[nid].label,
        }
        for nid in target.neighbors(root_id, edge_type="contains", direction="out")
    ]
    return {
        "name": name,
        "path": str(graph_path),
        "root_id": root_id,
        "node_count": len(target.nodes),
        "edge_count": len(target.edges),
        "top_level_nodes": top_level_nodes,
    }


def _find_registered_graph(name: str, registry: Path) -> Path | None:
    try:
        return resolve_registered_graph(name, registry)
    except GraphNotFoundError:
        return None


def _in_folder(source_path: str, folder: Path) -> bool:
    if not source_path:
        return False
    try:
        return Path(source_path).resolve().is_relative_to(folder)
    except OSError:
        return False


def _is_folder_node(node: HotNode, folder: Path) -> bool:
    return node.type in {"directory", "file"} and _in_folder(node.provenance_ref.source_path, folder)


def _is_skeleton_edge(graph: Any, edge: Edge, folder: Path) -> bool:
    if edge.type != "contains":
        return False
    source = graph.nodes.get(edge.source)
    target = graph.nodes.get(edge.target)
    if source is None or target is None or source.type != "directory":
        return False
    if not _is_folder_node(source, folder) or not _is_folder_node(target, folder):
        return False
    return Path(target.provenance_ref.source_path).parent == Path(source.provenance_ref.source_path)


def _drop_edge(graph: Any, edge: Edge) -> None:
    graph.edges.pop(edge.id, None)
    out_bucket = graph.outgoing.get(edge.source, {})
    if edge.type in out_bucket:
        out_bucket[edge.type].pop(edge.target, None)
        if not out_bucket[edge.type]:
            del out_bucket[edge.type]
    in_bucket = graph.incoming.get(edge.target, {})
    if edge.type in in_bucket:
        in_bucket[edge.type].pop(edge.source, None)
        if not in_bucket[edge.type]:
            del in_bucket[edge.type]


def _incident_edges(graph: Any, nid: str) -> list[Edge]:
    return [
        graph.edges[eid]
        for table in (graph.incoming, graph.outgoing)
        for by_type in table.get(nid, {}).values()
        for eid in by_type.values()
    ]


def _refresh_folder_graph(existing: Any, fresh: Any, folder: Path) -> None:
    folder_nodes = {
        nid for nid, node in existing.nodes.items() if _is_folder_node(node, folder)
    }
    fresh_folder_nodes = {
        nid for nid, node in fresh.nodes.items() if _is_folder_node(node, folder)
    }
    stale_nodes = folder_nodes - fresh_folder_nodes
    protected = {
        nid
        for nid in stale_nodes
        if any(
            not _is_skeleton_edge(existing, edge, folder)
            for edge in _incident_edges(existing, nid)
        )
    }

    # Keep stale parent directories that anchor retained enriched descendants.
    for nid in list(protected):
        node_path = Path(existing.nodes[nid].provenance_ref.source_path)
        if existing.nodes[nid].type != "file":
            continue
        parent = node_path.parent
        while parent.is_relative_to(folder):
            ancestor_id = _directory_id(parent)
            if ancestor_id in stale_nodes:
                protected.add(ancestor_id)
            if parent == folder:
                break
            parent = parent.parent

    removable = stale_nodes - protected
    for edge in list(existing.edges.values()):
        if edge.source in removable or edge.target in removable:
            _drop_edge(existing, edge)
    for nid in removable:
        existing.nodes.pop(nid, None)
        existing.incoming.pop(nid, None)
        existing.outgoing.pop(nid, None)
        existing.payloads.pop(nid, None)

    for node in fresh.nodes.values():
        if node.id not in existing.nodes:
            existing.add_node(node)
        elif existing.nodes[node.id] != node:
            existing.nodes[node.id] = node
    for edge in fresh.edges.values():
        if edge.id not in existing.edges:
            existing.add_edge(edge)


def _fill_tree(graph: Any, folder: Path) -> None:
    for directory, dirnames, filenames in os.walk(folder):
        dirnames[:] = sorted(name for name in dirnames if name not in _SKIP)
        current = Path(directory).resolve()
        graph.add_node(_directory_node(current))
        if current != folder:
            _contains(graph, _directory_id(current.parent), _directory_id(current))
        for filename in sorted(filenames):
            path = current / filename
            file_node = _file_node(path)
            graph.add_node(file_node)
            _contains(graph, _directory_id(current), file_node.id)


def _directory_node(path: Path) -> HotNode:
    resolved = str(path.resolve())
    return HotNode(_directory_id(path), "directory", path.name, Provenance(resolved, None))


def _directory_id(path: Path) -> str:
    return node_id("directory", str(path.resolve()), path.name)


def _file_node(path: Path) -> HotNode:
    resolved = str(path.resolve())
    return HotNode(node_id("file", resolved, path.name), "file", path.name, Provenance(resolved, None))


def _contains(graph: Any, source: str, target: str) -> None:
    graph.add_edge(Edge(edge_id(source, target, "contains"), "contains", source, target))
