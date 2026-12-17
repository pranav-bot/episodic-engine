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
  "payloads": {"<document id>": {"text": "Markdown body"}}
}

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
        if graph_directory in {Path("/"), Path.home(), Path.cwd()}:
            raise ValueError(f"refusing to delete unsafe graph directory: {graph_directory}")

        with path_lock(graph_path):
            if graph_directory.is_dir():
                names = {item.name for item in graph_directory.iterdir()}
                if names <= {"graph.json"}:
                    shutil.rmtree(graph_directory)
                elif graph_path.is_file():
                    graph_path.unlink()
            updated = [item for item in data if str(Path(item).resolve()) != resolved]
            write_text_atomic(registry, json.dumps(sorted(updated), indent=2) + "\n")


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
                content = json.loads(graph.read_text(encoding="utf-8"))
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
