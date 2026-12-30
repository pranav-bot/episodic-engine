"""Graph file creation helpers."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import IO, Any

from episodic.model.types import HotNode

from episodic.model.document import empty_graph_text, load_graph, save_graph
from episodic.model.identity import edge_id
from episodic.model.types import EDGE_TYPES, Edge, MergeConflict


_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[Path, threading.RLock] = {}
_LOCK_DEPTHS: dict[Path, int] = {}
_LOCK_HANDLES: dict[Path, IO[str]] = {}

_TOKEN_LEDGER_NAME = "ingest_tokens.json"
_OWNED_GRAPH_DIRS = ("payloads", "context")
_OWNED_GRAPH_ENTRIES = frozenset({"graph.json", *_OWNED_GRAPH_DIRS, _TOKEN_LEDGER_NAME})


def _lock_file_for(resolved: Path) -> Path:
    digest = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"episodic-{digest}.lock"


@contextmanager
def path_lock(*paths: Path) -> Iterator[None]:
    """Serialize in-process and cross-process operations touching the same resolved paths."""
    ordered = sorted({path.resolve() for path in paths}, key=str)
    with _LOCKS_GUARD:
        locks = [(path, _PATH_LOCKS.setdefault(path, threading.RLock())) for path in ordered]
    acquired: list[tuple[Path, threading.RLock]] = []
    try:
        for path, lock in locks:
            lock.acquire()
            acquired.append((path, lock))
            depth = _LOCK_DEPTHS.get(path, 0)
            if depth == 0:
                handle = open(_lock_file_for(path), "a+", encoding="utf-8")
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                except Exception:
                    handle.close()
                    raise
                _LOCK_HANDLES[path] = handle
            _LOCK_DEPTHS[path] = depth + 1
        yield
    finally:
        for path, lock in reversed(acquired):
            depth = _LOCK_DEPTHS.get(path, 1) - 1
            if depth <= 0:
                _LOCK_DEPTHS.pop(path, None)
                handle = _LOCK_HANDLES.pop(path, None)
                if handle is not None:
                    try:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                    finally:
                        handle.close()
            else:
                _LOCK_DEPTHS[path] = depth
            lock.release()


def benchmark_runner_run_root(work_dir: Path, run_subdir: str, *, label: str) -> Path:
    """Resolve a benchmark runner directory without following a final symlink."""
    work_root = Path(work_dir).resolve()
    run_root = work_root / run_subdir
    if run_root.is_symlink():
        raise ValueError(f"{label} runner directory must not be a symlink: {run_root}")
    resolved = run_root.resolve()
    if not resolved.is_relative_to(work_root):
        raise ValueError(f"{label} runner directory resolves outside work_dir: {run_root}")
    return resolved


GRAPH_STRUCTURE = """Graph files keep walk data separate from file bytes.
Node ids are fingerprints of type, path, and name. Ingest creates them.

{
  "name": "My knowledge graph",
  "nodes": [
    {
      "id": "<fingerprint>",
      "type": "document",
      "label": "Authentication",
      "provenance": {"source_path": "note.md", "locator": null}
    }
  ],
  "edges": [
    {"source": "<document id>", "target": "<chunk id>", "type": "contains"}
  ],
}

Cold bodies live under payloads/<node id>.json next to graph.json.

Edge types: contains, imports, calls, references, describes.

  episodic ingest-node --source note.md --name "My graph" --type describes
  episodic neighbors --name "My graph" --node <document id> --edge-type contains
  episodic merge-graphs --into "My graph" --from "Other graph"
"""

def write_text_atomic(path: Path, text: str) -> None:
    """Replace path in one step so a reader never sees a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.{os.getpid()}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            handle.write(text)
        os.replace(temporary, path)
    except Exception:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        raise


def registry_path() -> Path:
    """Return the central graph registry path."""
    return Path.home() / ".episodic" / "graphs.json"


def owned_context_markdown_path(graph_path: Path, node: HotNode) -> Path | None:
    """Resolve an owned context Markdown file for a document node, if eligible."""
    if node.type != "document":
        return None
    context_root = graph_path.parent / "context"
    source = Path(node.provenance_ref.source_path)
    try:
        resolved_graph_directory = graph_path.parent.resolve(strict=True)
        resolved_context = context_root.resolve(strict=True)
        resolved_source = source.resolve(strict=True)
        if (
            not context_root.is_symlink()
            and resolved_context.is_dir()
            and resolved_context.is_relative_to(resolved_graph_directory)
            and resolved_source.is_file()
            and resolved_source.suffix.lower() == ".md"
            and resolved_source.is_relative_to(resolved_context)
        ):
            return resolved_source
    except (OSError, RuntimeError):
        pass
    return None


def iter_owned_context_markdown_paths(graph_path: Path, graph: Any) -> list[Path]:
    paths: list[Path] = []
    seen: set[Path] = set()
    for node in graph.nodes.values():
        candidate = owned_context_markdown_path(graph_path, node)
        if candidate is not None and candidate not in seen:
            seen.add(candidate)
            paths.append(candidate)
    return paths


def managed_graph_directory(name: str, registry: Path | None = None) -> Path:
    """Return the managed directory under graphs/ for name, rejecting path escapes."""
    clean = name.strip()
    if not clean:
        raise ValueError("graph name cannot be empty")
    if "/" in clean or "\\" in clean:
        raise ValueError(
            f"graph name cannot contain path separators and must stay inside the graphs directory: {name}"
        )
    root = ((registry or registry_path()).parent / "graphs").resolve()
    target = (root / clean).resolve()
    if target == root or not target.is_relative_to(root):
        raise ValueError(f"graph name must stay inside the graphs directory: {name}")
    return target


def create_graph(directory: Path, name: str) -> Path:
    """Create an empty graph.json in a directory without overwriting it."""
    name = name.strip()
    if not name:
        raise ValueError("graph name cannot be empty")
    directory = directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    graph_path = directory / "graph.json"
    with path_lock(graph_path):
        if graph_path.exists():
            raise FileExistsError(f"graph already exists: {graph_path}")
        write_text_atomic(graph_path, empty_graph_text(name))
        return graph_path


def create_registered_graph(name: str, directory: Path, path: Path | None = None) -> Path:
    """Create a graph in directory and register it atomically under the registry lock."""
    clean = name.strip()
    registry = path or registry_path()
    with path_lock(registry):
        ensure_graph_name_available(clean, registry)
        graph_path = create_graph(directory, clean)
        register_graph(graph_path, registry)
        return graph_path


class GraphNotFoundError(ValueError):
    """Raised when a requested graph name is not registered."""


def _read_graph_name(graph_path: Path) -> str:
    graph_name = graph_path.parent.name
    if graph_path.is_file():
        try:
            content = json.loads(graph_path.read_text(encoding="utf-8"))
            candidate = content.get("name", graph_name)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, AttributeError):
            pass
    return graph_name.strip()


def _read_registry_entries(registry: Path) -> dict[str, str]:
    if not registry.exists():
        return {}
    data = json.loads(registry.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        entries: dict[str, str] = {}
        for raw_name, raw_path in data.items():
            if (
                not isinstance(raw_name, str)
                or not raw_name.strip()
                or not isinstance(raw_path, str)
                or not raw_path.strip()
            ):
                raise ValueError(f"invalid graph registry: {registry}")
            clean_name = raw_name.strip()
            existing = entries.get(clean_name)
            if existing is not None and str(Path(existing).resolve()) != str(Path(raw_path).resolve()):
                raise ValueError(f"invalid graph registry: {registry}")
            entries[clean_name] = raw_path
        return entries
    if isinstance(data, list) and all(isinstance(item, str) and item.strip() for item in data):
        entries = {}
        for item in data:
            graph_name = _read_graph_name(Path(item))
            if not graph_name:
                raise ValueError(f"invalid graph registry: {registry}")
            existing = entries.get(graph_name)
            if existing is not None:
                if str(Path(existing).resolve()) != str(Path(item).resolve()):
                    raise ValueError(f"multiple registered graphs have the name: {graph_name}")
                continue
            entries[graph_name] = item
        return entries
    raise ValueError(f"invalid graph registry: {registry}")


def _write_registry_entries(registry: Path, entries: dict[str, str]) -> None:
    normalized = {
        name.strip(): str(Path(item).resolve())
        for name, item in sorted(entries.items(), key=lambda pair: pair[0].strip())
    }
    write_text_atomic(registry, json.dumps(normalized, indent=2) + "\n")


def ensure_graph_name_available(name: str, path: Path | None = None) -> None:
    """Fail if a graph with the given name is already registered."""
    clean = name.strip()
    if not clean:
        raise ValueError("graph name cannot be empty")
    registry = path or registry_path()
    with path_lock(registry):
        entries = _read_registry_entries(registry)
        if clean in entries:
            raise ValueError(f"graph is already registered: {clean}")


def register_graph(graph_path: Path, path: Path | None = None) -> None:
    """Register a graph path in the central JSON registry."""
    registry = path or registry_path()
    registry.parent.mkdir(parents=True, exist_ok=True)
    with path_lock(registry):
        entries = _read_registry_entries(registry)
        resolved_path = graph_path.resolve()
        resolved = str(resolved_path)
        candidate_name = _read_graph_name(resolved_path)
        if not candidate_name:
            raise ValueError("graph name cannot be empty")
        existing = entries.get(candidate_name)
        if existing is not None and str(Path(existing).resolve()) != resolved:
            raise ValueError(f"graph is already registered: {candidate_name}")
        entries = {
            key: item
            for key, item in entries.items()
            if str(Path(item).resolve()) != resolved
        }
        entries[candidate_name] = resolved
        _write_registry_entries(registry, entries)


def _lookup_registered_path(entries: dict[str, str], name: str) -> tuple[str, Path]:
    clean = name.strip()
    target = entries.get(clean) if clean else None
    if target is None:
        raise GraphNotFoundError(f"graph is not registered: {name}")
    return clean, Path(target)


def resolve_registered_graph(name: str, path: Path | None = None) -> Path:
    """Resolve a unique graph path by its registered graph name."""
    registry = path or registry_path()
    with path_lock(registry):
        if not registry.is_file():
            raise GraphNotFoundError(f"graph is not registered: {name}")

        _clean, graph_path = _lookup_registered_path(_read_registry_entries(registry), name)
        return graph_path


def delete_graph(name: str, path: Path | None = None) -> None:
    """Delete a named registered graph. Remove its folder only when it holds nothing else."""
    registry = path or registry_path()
    with path_lock(registry):
        if not registry.is_file():
            raise GraphNotFoundError(f"graph is not registered: {name}")

        entries = _read_registry_entries(registry)
        clean, graph_path = _lookup_registered_path(entries, name)
        registered_directory = graph_path.parent
        if registered_directory.is_symlink():
            raise ValueError(f"refusing to delete symlinked graph directory: {registered_directory}")
        resolved_graph_path = graph_path.resolve()
        registered_absolute_directory = Path(os.path.abspath(graph_path)).parent
        if resolved_graph_path.parent != registered_absolute_directory:
            raise ValueError(
                f"refusing to delete graph that resolves to a different directory: {graph_path}"
            )
        resolved = str(resolved_graph_path)

        graph_directory = resolved_graph_path.parent
        managed_root = (registry.parent / "graphs").resolve()
        if graph_directory in {Path("/"), Path.home().resolve(), Path.cwd().resolve(), managed_root}:
            raise ValueError(f"refusing to delete unsafe graph directory: {graph_directory}")

        updated = {
            key: item
            for key, item in entries.items()
            if key != clean and str(Path(item).resolve()) != resolved
        }
        with path_lock(graph_path):
            if not graph_directory.is_dir():
                _write_registry_entries(registry, updated)
            else:
                names = {item.name for item in graph_directory.iterdir()}
                managed = graph_directory.is_relative_to(managed_root)
                ledger = graph_directory / _TOKEN_LEDGER_NAME
                managed_contents = names <= _OWNED_GRAPH_ENTRIES and (
                    _TOKEN_LEDGER_NAME not in names
                    or (not ledger.is_symlink() and ledger.is_file())
                ) and all(
                    owned_name not in names
                    or (
                        not (graph_directory / owned_name).is_symlink()
                        and (graph_directory / owned_name).is_dir()
                    )
                    for owned_name in _OWNED_GRAPH_DIRS
                )
                # Registry removed once deletion begins, even if cleanup fails.
                deletion_begun = False
                try:
                    if managed and managed_contents:
                        deletion_begun = True
                        shutil.rmtree(graph_directory)
                    else:
                        deletion_begun = not graph_path.is_file()
                        if graph_path.is_file():
                            graph_path.unlink()
                            deletion_begun = True
                        if not managed:
                            for owned_name in _OWNED_GRAPH_DIRS:
                                owned_path = graph_directory / owned_name
                                if owned_path.is_symlink():
                                    continue
                                if owned_path.is_dir():
                                    shutil.rmtree(owned_path)
                            if not ledger.is_symlink() and ledger.is_file():
                                ledger.unlink()
                            if graph_directory.is_dir() and not any(graph_directory.iterdir()):
                                graph_directory.rmdir()
                finally:
                    if deletion_begun:
                        _write_registry_entries(registry, updated)


def clean_graphs(
    path: Path | None = None,
    *,
    dry_run: bool = False,
) -> dict[str, object]:
    """Prune missing registry entries and unregistered direct children of graphs/."""
    registry = path or registry_path()
    with path_lock(registry):
        entries = _read_registry_entries(registry)
        existing = {name: item for name, item in entries.items() if Path(item).is_file()}
        stale = sorted(item for item in entries.values() if not Path(item).is_file())

        managed_root = (registry.parent / "graphs").resolve()
        registered_directories: set[Path] = set()
        for item in existing.values():
            graph_path = Path(item).resolve()
            try:
                relative = graph_path.relative_to(managed_root)
            except ValueError:
                continue
            if len(relative.parts) >= 2:
                registered_directories.add(managed_root / relative.parts[0])

        directories: list[Path] = []
        if managed_root.is_dir():
            directories = sorted(
                (
                    child
                    for child in managed_root.iterdir()
                    if not child.is_symlink()
                    and child.is_dir()
                    and child not in registered_directories
                ),
                key=str,
            )

        removed_directories = [str(directory) for directory in directories] if dry_run else []
        if not dry_run:
            if stale:
                _write_registry_entries(registry, existing)
            for directory in directories:
                graph_path = directory / "graph.json"
                with path_lock(graph_path):
                    if not directory.is_symlink() and directory.is_dir():
                        shutil.rmtree(directory)
                        removed_directories.append(str(directory))

        return {
            "dry_run": dry_run,
            "removed_registry_entries": stale,
            "removed_directories": removed_directories,
        }


def delete_node(
    name: str,
    node_id: str,
    *,
    cascade: bool = True,
    path: Path | None = None,
) -> dict[str, object]:
    """Delete a graph node, its edges and payload, and eligible owned artifacts."""
    graph_path = resolve_registered_graph(name, path)
    with path_lock(graph_path):
        graph_name, graph = load_graph(graph_path)
        node = graph.nodes.get(node_id)
        if node is None:
            raise KeyError(node_id)

        cascade_ids: list[str] = []
        if cascade and node.type == "document":
            for candidate_id in graph.neighbors(node_id):
                if graph.nodes[candidate_id].type != "chunk":
                    continue
                outside_edges = [
                    edge
                    for edge in graph._incident_edges(candidate_id)
                    if edge.source != node_id and edge.target != node_id
                ]
                if not outside_edges:
                    cascade_ids.append(candidate_id)

        context_file = owned_context_markdown_path(graph_path, node)

        before_edges = len(graph.edges)
        graph.remove_node(node_id)
        for candidate_id in cascade_ids:
            graph.remove_node(candidate_id)
        removed_nodes = sorted([node_id, *cascade_ids])
        removed_edges = before_edges - len(graph.edges)
        save_graph(graph_path, graph_name, graph)
        from episodic.ingest.tokens import drop_ingest_tokens

        drop_ingest_tokens(graph_path, removed_nodes)

        removed_context_files: list[str] = []
        if context_file is not None:
            context_file.unlink(missing_ok=True)
            if not context_file.exists():
                removed_context_files.append(str(context_file))

        return {
            "deleted": node_id,
            "removed_nodes": removed_nodes,
            "removed_edges": removed_edges,
            "removed_context_files": removed_context_files,
        }


def link_nodes(
    name: str,
    source: str,
    target: str,
    edge_type: str,
    path: Path | None = None,
) -> Edge:
    """Add one typed edge between two existing nodes in a registered graph."""
    if edge_type not in EDGE_TYPES:
        raise ValueError(f"unknown edge type: {edge_type}")
    graph_path = resolve_registered_graph(name, path)
    with path_lock(graph_path):
        graph_name, graph = load_graph(graph_path)
        edge = graph.add_edge(Edge(edge_id(source, target, edge_type), edge_type, source, target))
        save_graph(graph_path, graph_name, graph)
    return edge


def merge_graphs(
    into: str,
    source_name: str,
    path: Path | None = None,
) -> list[MergeConflict]:
    """Copy nodes, edges, and missing payloads from source_name into into."""
    registry = path or registry_path()
    with path_lock(registry):
        into_path = resolve_registered_graph(into, registry)
        source_path = resolve_registered_graph(source_name, registry)
    with path_lock(into_path, source_path):
        into_name, destination = load_graph(into_path)
        _source_name, source_graph = load_graph(source_path)
        conflicts = destination.merge(source_graph)
        save_graph(into_path, into_name, destination)
    return conflicts


def list_registered_graphs(
    path: Path | None = None,
) -> list[tuple[str, Path, int | None, str | None]]:
    """Read registered graphs and return names, node counts, and update times."""
    registry = path or registry_path()
    with path_lock(registry):
        if not registry.is_file():
            return []
        data = _read_registry_entries(registry)

        graphs: list[tuple[str, Path, int | None, str | None]] = []
        for item in data.values():
            graph_path = Path(item)
            if not graph_path.is_file():
                graphs.append((graph_path.parent.name, graph_path, None, None))
                continue
            try:
                name, graph = load_graph(graph_path, load_payloads=False, load_edges=False)
                if not name.strip():
                    raise ValueError
            except (OSError, UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, ValueError):
                graphs.append((graph_path.parent.name, graph_path, None, None))
                continue
            updated = datetime.fromtimestamp(graph_path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
            graphs.append((name.strip(), graph_path, len(graph.nodes), updated))
        return graphs
