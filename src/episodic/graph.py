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
from typing import IO


_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[Path, threading.RLock] = {}
_LOCK_DEPTHS: dict[Path, int] = {}
_LOCK_HANDLES: dict[Path, IO[str]] = {}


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
        from episodic.model.document import empty_graph_text

        write_text_atomic(graph_path, empty_graph_text(name))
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
    return graph_name


def _read_registry_entries(registry: Path) -> list[str]:
    if not registry.exists():
        return []
    data = json.loads(registry.read_text(encoding="utf-8"))
    if not isinstance(data, list) or not all(isinstance(item, str) for item in data):
        raise ValueError(f"invalid graph registry: {registry}")
    return data


def ensure_graph_name_available(name: str, path: Path | None = None) -> None:
    """Fail if a graph with the given name is already registered."""
    clean = name.strip()
    if not clean:
        raise ValueError("graph name cannot be empty")
    registry = path or registry_path()
    with path_lock(registry):
        entries = _read_registry_entries(registry)
        for item in entries:
            if _read_graph_name(Path(item)) == clean:
                raise ValueError(f"graph is already registered: {clean}")


def register_graph(graph_path: Path, path: Path | None = None) -> None:
    """Register a graph path in the central JSON registry."""
    registry = path or registry_path()
    registry.parent.mkdir(parents=True, exist_ok=True)
    with path_lock(registry):
        entries = _read_registry_entries(registry)
        resolved = str(graph_path.resolve())
        resolved_entries = {str(Path(item).resolve()) for item in entries}
        if resolved not in resolved_entries:
            candidate_name = _read_graph_name(graph_path.resolve())
            for item in entries:
                if _read_graph_name(Path(item)) == candidate_name:
                    raise ValueError(f"graph is already registered: {candidate_name}")
            entries.append(resolved)
        write_text_atomic(registry, json.dumps(sorted(entries), indent=2) + "\n")


def resolve_registered_graph(name: str, path: Path | None = None) -> Path:
    """Resolve a unique graph path by its registered graph name."""
    clean = name.strip()
    registry = path or registry_path()
    with path_lock(registry):
        if not registry.is_file():
            raise GraphNotFoundError(f"graph is not registered: {name}")

        data = _read_registry_entries(registry)

        matches: list[Path] = []
        for item in data:
            graph_path = Path(item)
            if clean and _read_graph_name(graph_path) == clean:
                matches.append(graph_path)
        if not matches:
            raise GraphNotFoundError(f"graph is not registered: {name}")
        if len(matches) > 1:
            raise ValueError(f"multiple registered graphs have the name: {name}")
        return matches[0]


def delete_graph(name: str, path: Path | None = None) -> None:
    """Delete a named registered graph. Remove its folder only when it holds nothing else."""
    registry = path or registry_path()
    with path_lock(registry):
        if not registry.is_file():
            raise GraphNotFoundError(f"graph is not registered: {name}")

        data = _read_registry_entries(registry)

        graph_path = resolve_registered_graph(name, registry)
        resolved = str(graph_path.resolve())

        graph_directory = graph_path.resolve().parent
        managed_root = (registry.parent / "graphs").resolve()
        if graph_directory in {Path("/"), Path.home(), Path.cwd(), managed_root}:
            raise ValueError(f"refusing to delete unsafe graph directory: {graph_directory}")

        with path_lock(graph_path):
            if graph_directory.is_dir():
                names = {item.name for item in graph_directory.iterdir()}
                managed = graph_directory.is_relative_to(managed_root)
                owned_context = graph_directory / "context"
                owned_payloads = graph_directory / "payloads"
                managed_contents = names <= {"graph.json", "context", "payloads"} and (
                    "context" not in names
                    or (not owned_context.is_symlink() and owned_context.is_dir())
                ) and (
                    "payloads" not in names
                    or (not owned_payloads.is_symlink() and owned_payloads.is_dir())
                )
                if names <= {"graph.json"} or (managed and managed_contents):
                    shutil.rmtree(graph_directory)
                elif graph_path.is_file():
                    graph_path.unlink()
            updated = [item for item in data if str(Path(item).resolve()) != resolved]
            write_text_atomic(registry, json.dumps(sorted(updated), indent=2) + "\n")


def clean_graphs(
    path: Path | None = None,
    *,
    dry_run: bool = False,
) -> dict[str, object]:
    """Prune missing registry entries and unregistered direct children of graphs/."""
    registry = path or registry_path()
    with path_lock(registry):
        entries = _read_registry_entries(registry)
        existing = [item for item in entries if Path(item).is_file()]
        stale = sorted(item for item in entries if not Path(item).is_file())

        managed_root = (registry.parent / "graphs").resolve()
        registered_directories: set[Path] = set()
        for item in existing:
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
                write_text_atomic(registry, json.dumps(sorted(existing), indent=2) + "\n")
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
    from episodic.model.document import load_graph, save_graph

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

        context_file: Path | None = None
        if node.type == "document":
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
                    context_file = resolved_source
            except (OSError, RuntimeError):
                pass

        before_edges = len(graph.edges)
        graph.remove_node(node_id)
        for candidate_id in cascade_ids:
            graph.remove_node(candidate_id)
        removed_nodes = sorted([node_id, *cascade_ids])
        removed_edges = before_edges - len(graph.edges)
        save_graph(graph_path, graph_name, graph)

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


def _json_string_end(text: str, start: int) -> int | None:
    index = start + 1
    limit = len(text)
    while index < limit:
        if text[index] == "\\":
            index += 2
            continue
        if text[index] == '"':
            return index + 1
        index += 1
    return None


def _json_container_end(text: str, start: int) -> int | None:
    depth = 0
    index = start
    limit = len(text)
    while index < limit:
        char = text[index]
        if char == '"':
            end = _json_string_end(text, index)
            if end is None:
                return None
            index = end
            continue
        if char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    return None


def _without_payload_bodies(text: str) -> str:
    """Blank the top-level payloads object so a node count does not build bodies."""
    depth = 0
    index = 0
    limit = len(text)
    while index < limit:
        char = text[index]
        if char == '"':
            end = _json_string_end(text, index)
            if end is None:
                return text
            cursor = end
            while cursor < limit and text[cursor] in " \t\r\n":
                cursor += 1
            is_key = cursor < limit and text[cursor] == ":"
            if depth == 1 and is_key and text[index + 1 : end - 1] == "payloads":
                cursor += 1
                while cursor < limit and text[cursor] in " \t\r\n":
                    cursor += 1
                if cursor >= limit or text[cursor] != "{":
                    return text
                stop = _json_container_end(text, cursor)
                if stop is None:
                    return text
                return f"{text[:cursor]}{{}}{text[stop:]}"
            index = end
            continue
        if char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
        index += 1
    return text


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
        for item in data:
            graph = Path(item)
            if not graph.is_file():
                graphs.append((graph.parent.name, graph, None, None))
                continue
            try:
                content = json.loads(_without_payload_bodies(graph.read_text(encoding="utf-8")))
                if not isinstance(content, dict):
                    raise ValueError
                name = content.get("name", graph.parent.name)
                nodes = content["nodes"]
                if not isinstance(name, str) or not name.strip():
                    raise ValueError
                if not isinstance(nodes, list):
                    raise ValueError
            except (OSError, UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, ValueError):
                graphs.append((graph.parent.name, graph, None, None))
                continue
            updated = datetime.fromtimestamp(graph.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
            graphs.append((name.strip(), graph, len(nodes), updated))
        return graphs
