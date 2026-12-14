"""Build a context graph for one code folder."""

from __future__ import annotations

import ast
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
from episodic.ingest.markdown_node import _has_edges, add_markdown_file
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
    """Register ``name`` and write a hot graph of ``folder``, returning a compact summary."""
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


def _refresh_folder_graph(existing: Any, fresh: Any, folder: Path) -> None:
    folder_nodes = {
        nid for nid, node in existing.nodes.items() if _in_folder(node.provenance_ref.source_path, folder)
    }
    for edge in list(existing.edges.values()):
        if (
            edge.source in folder_nodes
            and edge.target in folder_nodes
            and edge.type in ("contains", "imports", "calls")
            and edge.id not in fresh.edges
        ):
            _drop_edge(existing, edge)
    for node in fresh.nodes.values():
        if node.id not in existing.nodes:
            existing.add_node(node)
        elif existing.nodes[node.id] != node:
            existing.nodes[node.id] = node
        body = fresh.payloads.get(node.id)
        if body is not None:
            existing.put_payload(node.id, body)
        elif node.type in ("document", "chunk"):
            existing.payloads.pop(node.id, None)
    for edge in fresh.edges.values():
        if edge.id not in existing.edges:
            existing.add_edge(edge)
    for nid in folder_nodes:
        if nid not in fresh.nodes and not _has_edges(existing, nid):
            existing.nodes.pop(nid, None)
            existing.incoming.pop(nid, None)
            existing.outgoing.pop(nid, None)
            existing.payloads.pop(nid, None)


def _fill_tree(graph: Any, folder: Path) -> None:
    python: list[tuple[Path, ast.AST]] = []
    for directory, dirnames, filenames in os.walk(folder):
        dirnames[:] = sorted(name for name in dirnames if name not in _SKIP)
        current = Path(directory)
        graph.add_node(_directory_node(current))
        if current != folder:
            _contains(graph, _directory_id(current.parent), _directory_id(current))
        for filename in sorted(filenames):
            path = current / filename
            if path.suffix == ".py":
                python.append((path, _parsed(path)))
            elif path.suffix.lower() == ".md":
                document_id = add_markdown_file(graph, path)
                _contains(graph, _directory_id(path.parent), document_id)
    symbols: dict[Path, dict[str, str]] = {}
    file_ids: dict[Path, str] = {}
    for path, tree in python:
        file_node = _file_node(path)
        graph.add_node(file_node)
        file_ids[path.resolve()] = file_node.id
        _contains(graph, _directory_id(path.parent), file_node.id)
        symbols[path.resolve()] = _add_symbols(graph, file_node.id, path, tree)
    for path, tree in python:
        _add_imports_and_calls(graph, folder, path, tree, file_ids, symbols)


def _add_symbols(graph: Any, file_id: str, path: Path, tree: ast.AST) -> dict[str, str]:
    found: dict[str, str] = {}
    source = str(path.resolve())

    def walk(node: ast.AST, prefix: str) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            qual = f"{prefix}.{node.name}" if prefix else node.name
            symbol = HotNode(
                node_id("symbol", source, qual),
                "symbol",
                node.name,
                Provenance(source, str(node.lineno)),
            )
            graph.add_node(symbol)
            _contains(graph, file_id, symbol.id)
            found[qual] = symbol.id
            for child in node.body:
                walk(child, qual)
            return
        for child in ast.iter_child_nodes(node):
            walk(child, prefix)

    walk(tree, "")
    return found


def _add_imports_and_calls(
    graph: Any,
    folder: Path,
    path: Path,
    tree: ast.AST,
    file_ids: dict[Path, str],
    symbols: dict[Path, dict[str, str]],
) -> None:
    file_id = file_ids[path.resolve()]
    local = symbols[path.resolve()]
    bindings: dict[str, str] = {}
    modules: dict[str, Path] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                target = _module_file(folder, path, alias.name, 0)
                if target is None or target.resolve() not in file_ids:
                    continue
                _imports(graph, file_id, file_ids[target.resolve()])
                bound = alias.asname or alias.name.split(".")[0]
                modules[bound] = target.resolve()
        elif isinstance(node, ast.ImportFrom):
            target = _module_file(folder, path, node.module, node.level)
            if target is None or target.resolve() not in file_ids:
                continue
            _imports(graph, file_id, file_ids[target.resolve()])
            for alias in node.names:
                exported = symbols[target.resolve()].get(alias.name)
                if exported is not None:
                    bindings[alias.asname or alias.name] = exported
    _calls(graph, tree, file_id, local, bindings, modules, symbols)


def _calls(
    graph: Any,
    tree: ast.AST,
    file_id: str,
    local: dict[str, str],
    bindings: dict[str, str],
    modules: dict[str, Path],
    symbols: dict[Path, dict[str, str]],
) -> None:
    class Scan(ast.NodeVisitor):
        def __init__(self) -> None:
            self.caller = file_id
            self.stack = [""]

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            qual = _qual(self.stack[-1], node.name)
            self.stack.append(qual)
            for child in node.body:
                self.visit(child)
            self.stack.pop()

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self._enter(node)

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            self._enter(node)

        def _enter(self, node: ast.AST) -> None:
            qual = _qual(self.stack[-1], getattr(node, "name", ""))
            previous = self.caller
            self.caller = local.get(qual, previous)
            self.stack.append(qual)
            for child in getattr(node, "body", []):
                self.visit(child)
            self.stack.pop()
            self.caller = previous

        def visit_Call(self, node: ast.Call) -> None:
            target = _call_target(node.func, self.stack, local, bindings, modules, symbols)
            if target is not None and target != self.caller:
                graph.add_edge(Edge(edge_id(self.caller, target, "calls"), "calls", self.caller, target))
            self.generic_visit(node)

    Scan().visit(tree)


def _qual(prefix: str, name: str) -> str:
    return f"{prefix}.{name}" if prefix else name


def _call_target(
    func: ast.expr,
    stack: list[str],
    local: dict[str, str],
    bindings: dict[str, str],
    modules: dict[str, Path],
    symbols: dict[Path, dict[str, str]],
) -> str | None:
    if isinstance(func, ast.Name):
        imported = bindings.get(func.id)
        if imported is not None:
            return imported
        for prefix in reversed(stack):
            qual = _qual(prefix, func.id)
            if qual in local:
                return local[qual]
        return None
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        module = modules.get(func.value.id)
        if module is None:
            return None
        return symbols[module].get(func.attr)
    # shortcut: calls through a variable or an unresolved attribute are skipped, fill them in when a real repo needs them
    return None


def _module_file(folder: Path, current: Path, module: str | None, level: int) -> Path | None:
    parts = [part for part in (module or "").split(".") if part]
    if level:
        root = current.parent
        for _ in range(level - 1):
            root = root.parent
        return _lookup(root, parts)
    for root in (current.parent, folder):
        found = _lookup(root, parts)
        if found is not None:
            return found
    return None


def _lookup(root: Path, parts: list[str]) -> Path | None:
    if not parts:
        init = root / "__init__.py"
        return init.resolve() if init.is_file() else None
    candidate = root.joinpath(*parts)
    script = Path(str(candidate) + ".py")
    if script.is_file():
        return script.resolve()
    init = candidate / "__init__.py"
    if init.is_file():
        return init.resolve()
    return None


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


def _imports(graph: Any, source: str, target: str) -> None:
    graph.add_edge(Edge(edge_id(source, target, "imports"), "imports", source, target))


def _parsed(path: Path) -> ast.AST:
    try:
        return ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError as exc:
        raise ValueError(f"cannot parse {path}: {exc.msg}") from exc
    except UnicodeDecodeError as exc:
        raise ValueError(f"cannot parse {path}: not valid UTF-8") from exc
