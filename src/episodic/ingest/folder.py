"""Initialize a context graph with a folder's directory and file skeleton."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from episodic.graph import (
    GraphNotFoundError,
    iter_owned_context_markdown_paths,
    managed_graph_directory,
    path_lock,
    register_graph,
    registry_path,
    resolve_registered_graph,
)
from episodic.ingest.tokens import prune_ingest_tokens
from episodic.model import MemoryGraph
from episodic.model.document import load_graph, save_graph
from episodic.model.identity import edge_id, node_id
from episodic.model.types import EDGE_TYPES, Edge, HotNode, Provenance

_SKIP = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build"}
OnExistsMode = Literal["error", "refresh", "overwrite"]
_ON_EXISTS_MODES = frozenset({"error", "refresh", "overwrite"})
FolderIngestMode = Literal["markdown"]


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

    fresh = MemoryGraph()
    _fill_tree(fresh, folder)
    with path_lock(registry):
        existing_path = _find_registered_graph(name, registry)
        if existing_path is not None and on_exists == "error":
            raise FileExistsError(f"graph already exists: {name}")
        owned_context_files: list[Path] = []
        if existing_path is None:
            graph_dir = managed_graph_directory(name, registry)
            graph_dir.mkdir(parents=True, exist_ok=True)
            graph_path = graph_dir / "graph.json"
            with path_lock(graph_path):
                if graph_path.is_file():
                    raise FileExistsError(f"graph already exists: {graph_path}")
                save_graph(graph_path, name, fresh)
            register_graph(graph_path, registry)
            target = fresh
        else:
            graph_path = existing_path
            with path_lock(graph_path):
                graph_name, loaded = load_graph(graph_path)
                if on_exists == "overwrite":
                    owned_context_files = iter_owned_context_markdown_paths(graph_path, loaded)
                    target = fresh
                elif on_exists == "refresh":
                    target = loaded
                    _refresh_folder_graph(target, fresh, folder)
                else:
                    target = fresh
                save_graph(graph_path, graph_name, target)
                if on_exists == "overwrite":
                    prune_ingest_tokens(graph_path, target.nodes)
            for owned_path in owned_context_files:
                owned_path.unlink(missing_ok=True)

    root_id = _resolved_directory_id(folder)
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


def ingest_folder(
    folder: Path,
    name: str,
    *,
    mode: FolderIngestMode = "markdown",
    registry: Path | None = None,
    on_exists: OnExistsMode = "refresh",
    edge_type: str = "contains",
) -> dict[str, Any]:
    """Refresh the folder skeleton when needed, ingest every file for ``mode``, save once."""
    if mode != "markdown":
        raise ValueError(f"unknown ingest mode: {mode}")
    from episodic.ingest.markdown_node import (
        _add_markdown_file_resolved,
        _attach_to_folder,
    )

    if on_exists not in _ON_EXISTS_MODES:
        raise ValueError(f"unknown on_exists mode: {on_exists}")
    if edge_type not in EDGE_TYPES:
        raise ValueError(f"unknown edge type: {edge_type}")
    folder = folder.resolve()
    if not folder.is_dir():
        raise FileNotFoundError(f"folder not found: {folder}")
    name = name.strip()
    if not name:
        raise ValueError("graph name cannot be empty")
    registry = registry or registry_path()
    managed_graph_directory(name, registry)

    scan = _scan_folder(folder)
    fresh = MemoryGraph()
    markdown_paths = _fill_tree(fresh, folder, markdown_mode=True, scan=scan)
    scanned_markdown_paths = {str(path) for path in markdown_paths}

    with path_lock(registry):
        existing_path = _find_registered_graph(name, registry)
        if existing_path is not None and on_exists == "error":
            raise FileExistsError(f"graph already exists: {name}")
        owned_context_files: list[Path] = []
        if existing_path is None:
            graph_dir = managed_graph_directory(name, registry)
            graph_dir.mkdir(parents=True, exist_ok=True)
            graph_path = graph_dir / "graph.json"
            with path_lock(graph_path):
                if graph_path.is_file():
                    raise FileExistsError(f"graph already exists: {graph_path}")
                target: Any = fresh
                for md_path in markdown_paths:
                    _add_markdown_file_resolved(target, md_path, edge_type=edge_type)
                    document_id = node_id("document", str(md_path), md_path.name)
                    _attach_to_folder(target, md_path, document_id, resolved=True)
                save_graph(graph_path, name, target)
            register_graph(graph_path, registry)
            graph_name = name
        else:
            graph_path = existing_path
            with path_lock(graph_path):
                graph_name, target = load_graph(graph_path)
                if on_exists == "overwrite":
                    owned_context_files = iter_owned_context_markdown_paths(graph_path, target)
                    target = fresh
                elif on_exists == "refresh":
                    _refresh_folder_graph(target, fresh, folder)
                for md_path in markdown_paths:
                    _add_markdown_file_resolved(target, md_path, edge_type=edge_type)
                    document_id = node_id("document", str(md_path), md_path.name)
                    _attach_to_folder(target, md_path, document_id, resolved=True)
                save_graph(graph_path, graph_name, target)
                if on_exists == "overwrite":
                    prune_ingest_tokens(graph_path, target.nodes)
            for owned_path in owned_context_files:
                owned_path.unlink(missing_ok=True)

    documents = [
        node
        for node in target.nodes.values()
        if node.type == "document"
        and (
            node.provenance_ref.source_path in scanned_markdown_paths
            or _in_folder(node.provenance_ref.source_path, folder)
        )
    ]
    chunks = [
        node
        for node in target.nodes.values()
        if node.type == "chunk"
        and (
            node.provenance_ref.source_path in scanned_markdown_paths
            or _in_folder(node.provenance_ref.source_path, folder)
        )
    ]
    return {
        "name": name,
        "path": str(graph_path),
        "root_id": _resolved_directory_id(folder),
        "markdown_files": len(markdown_paths),
        "document_count": len(documents),
        "chunk_count": len(chunks),
        "node_count": len(target.nodes),
        "edge_count": len(target.edges),
    }


def ingest_folder_markdown(
    folder: Path,
    name: str,
    *,
    registry: Path | None = None,
    on_exists: OnExistsMode = "refresh",
    edge_type: str = "contains",
) -> dict[str, Any]:
    """Backward-compatible wrapper around :func:`ingest_folder`."""
    return ingest_folder(
        folder,
        name,
        mode="markdown",
        registry=registry,
        on_exists=on_exists,
        edge_type=edge_type,
    )


@dataclass(frozen=True)
class _ScannedDirectory:
    path: Path
    parent: Path | None
    files: tuple[Path, ...]


@dataclass(frozen=True)
class _FolderScan:
    directories: tuple[_ScannedDirectory, ...]
    markdown_files: tuple[Path, ...]


def _scan_folder(folder: Path) -> _FolderScan:
    """Walk a folder once, resolving each safe entry once and skipping symlinks."""
    directories: list[_ScannedDirectory] = []
    markdown_files: list[Path] = []
    stack: list[tuple[Path, Path | None]] = [(folder, None)]
    while stack:
        current, parent = stack.pop()
        try:
            with os.scandir(current) as iterator:
                entries = list(iterator)
        except OSError as error:
            _raise_walk_error(error)
        dir_entries: list[tuple[str, Path]] = []
        file_entries: list[tuple[str, Path]] = []
        for entry in entries:
            name = entry.name
            try:
                if entry.is_symlink():
                    continue
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError as error:
                _raise_walk_error(error)
            if is_dir and name in _SKIP:
                continue
            path = Path(entry.path)
            resolved = _resolve_folder_entry(path, folder)
            if resolved is None:
                continue
            if is_dir:
                dir_entries.append((name, resolved))
            else:
                file_entries.append((name, resolved))
        dir_entries.sort(key=lambda item: item[0])
        file_entries.sort(key=lambda item: item[0])
        files = tuple(path for _name, path in file_entries)
        directories.append(_ScannedDirectory(current, parent, files))
        for path in files:
            if path.suffix.lower() == ".md":
                markdown_files.append(path)
        for _name, child in reversed(dir_entries):
            stack.append((child, current))
    return _FolderScan(tuple(directories), tuple(markdown_files))


def _raise_walk_error(error: OSError) -> None:
    path = error.filename
    location = f" {path}" if path is not None else ""
    raise OSError(f"cannot traverse directory{location}: {error}") from error


def _iter_markdown_files(folder: Path) -> list[Path]:
    return list(_scan_folder(folder).markdown_files)


def _find_registered_graph(name: str, registry: Path) -> Path | None:
    try:
        return resolve_registered_graph(name, registry)
    except GraphNotFoundError:
        return None


def _resolved_source_path(source_path: str) -> Path | None:
    if not source_path:
        return None
    try:
        return Path(source_path).resolve()
    except (OSError, RuntimeError):
        return None


def _in_folder(source_path: str, folder: Path) -> bool:
    resolved = _resolved_source_path(source_path)
    return resolved is not None and resolved.is_relative_to(folder)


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


def _refresh_folder_graph(existing: Any, fresh: Any, folder: Path) -> None:
    folder_nodes = {
        nid for nid, node in existing.nodes.items() if _is_folder_node(node, folder)
    }
    fresh_folder_nodes = {
        nid for nid, node in fresh.nodes.items() if node.type in {"directory", "file"}
    }
    stale_nodes = folder_nodes - fresh_folder_nodes
    protected = {
        nid
        for nid in stale_nodes
        if any(
            not _is_skeleton_edge(existing, edge, folder)
            for edge in existing._incident_edges(nid)
        )
    }

    # Keep every stale ancestor needed to reach retained enriched descendants.
    for nid in list(protected):
        node_path = Path(existing.nodes[nid].provenance_ref.source_path)
        parent = node_path.parent
        while parent.is_relative_to(folder):
            ancestor_id = _resolved_directory_id(parent.resolve())
            if ancestor_id in stale_nodes:
                protected.add(ancestor_id)
            if parent == folder:
                break
            parent = parent.parent

    removable = stale_nodes - protected
    for nid in removable:
        existing.remove_node(nid)

    document_paths = {
        resolved
        for node in existing.nodes.values()
        if node.type == "document"
        and (resolved := _resolved_source_path(node.provenance_ref.source_path)) is not None
    }
    replaced_file_stubs = {
        nid
        for nid, node in fresh.nodes.items()
        if node.type == "file"
        and Path(node.provenance_ref.source_path) in document_paths
    }

    for node in fresh.nodes.values():
        if node.id in replaced_file_stubs:
            continue
        if node.id not in existing.nodes:
            existing.add_node(node)
        elif existing.nodes[node.id] != node:
            existing.nodes[node.id] = node
    for edge in fresh.edges.values():
        if edge.source in replaced_file_stubs or edge.target in replaced_file_stubs:
            continue
        if edge.id not in existing.edges:
            existing.add_edge(edge)


def _fill_tree(
    graph: Any,
    folder: Path,
    *,
    markdown_mode: bool = False,
    scan: _FolderScan | None = None,
) -> list[Path]:
    if scan is None:
        scan = _scan_folder(folder)
    for directory in scan.directories:
        graph.add_node(_directory_node(directory.path))
        if directory.parent is not None:
            _contains(
                graph,
                _resolved_directory_id(directory.parent),
                _resolved_directory_id(directory.path),
            )
        for path in directory.files:
            if markdown_mode and path.suffix.lower() == ".md":
                continue
            file_node = _file_node(path)
            graph.add_node(file_node)
            _contains(graph, _resolved_directory_id(directory.path), file_node.id)
    return list(scan.markdown_files)


def _resolve_folder_entry(path: Path, folder: Path) -> Path | None:
    try:
        resolved = path.resolve()
    except (OSError, RuntimeError) as exc:
        raise OSError(f"cannot resolve folder entry {path}: {exc}") from exc
    return resolved if resolved.is_relative_to(folder) else None


def _is_safe_folder_entry(path: Path, folder: Path) -> Path | None:
    if path.is_symlink():
        return None
    return _resolve_folder_entry(path, folder)


def _directory_node(path: Path) -> HotNode:
    resolved = str(path)
    return HotNode(
        _resolved_directory_id(path),
        "directory",
        path.name,
        Provenance(resolved, None),
    )


def _resolved_directory_id(path: Path) -> str:
    return node_id("directory", str(path), path.name)


def _file_node(path: Path) -> HotNode:
    resolved = str(path)
    return HotNode(
        node_id("file", resolved, path.name),
        "file",
        path.name,
        Provenance(resolved, None),
    )


def _contains(graph: Any, source: str, target: str) -> None:
    graph.add_edge(Edge(edge_id(source, target, "contains"), "contains", source, target))
