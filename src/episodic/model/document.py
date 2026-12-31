"""Read and write a MemoryGraph as graph.json."""

from __future__ import annotations

import base64
import codecs
import json
import mmap
import os
import re
import tempfile
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from episodic.model.adjacency import MemoryGraph
from episodic.model.identity import edge_id
from episodic.model.types import EDGE_TYPES, Edge, HotNode, MergeConflict, Provenance

_HOT_CAPTURE_FIELDS = frozenset({"name", "nodes", "edges", "conflicts", "extra_provenance"})
_JSON_NUMBER = re.compile(rb"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
_HEX_DIGITS = frozenset(b"0123456789abcdefABCDEF")
_CONTROL_BYTES = bytes(1 if byte < 0x20 else 0 for byte in range(256))
_CONTAINER_TOKEN = re.compile(rb'"[^"\\]*(?:\\.[^"\\]*)*"|[\[\]{}]')
_VALIDATION_CHUNK = 256 * 1024
_EMPTY_PAYLOADS_MARKER = b'"payloads": {}'
_SMALL_FILE_BYTES = 1024 * 1024


class _HotDocumentReader:
    """Parse graph.json without materializing skipped cold payload strings."""

    def __init__(self, raw: mmap.mmap | bytes, path: Path, capture: frozenset[str]) -> None:
        self.raw = raw
        self.path = path
        self.size = len(raw)
        self.capture = capture

    def read(self) -> dict[str, Any]:
        pos = self._skip_ws(0)
        if self._byte(pos) != 0x7B:
            self._fail()
        fields: dict[str, Any] = {}
        pos = self._skip_ws(pos + 1)
        if self._byte(pos) == 0x7D:
            pos += 1
        else:
            while True:
                pos = self._skip_ws(pos)
                if self._byte(pos) != 0x22:
                    self._fail()
                key, pos = self._read_key(pos)
                pos = self._skip_ws(pos)
                if self._byte(pos) != 0x3A:
                    self._fail()
                pos = self._skip_ws(pos + 1)
                if key in self.capture:
                    start = pos
                    pos = self._captured_value_end(pos)
                    try:
                        fields[key] = json.loads(self.raw[start:pos])
                    except UnicodeDecodeError:
                        self._fail()
                else:
                    pos = self._skip_value(pos, validate_strings=True)
                pos = self._skip_ws(pos)
                kind = self._byte(pos)
                if kind == 0x2C:
                    pos = self._skip_ws(pos + 1)
                    continue
                if kind == 0x7D:
                    pos += 1
                    break
                self._fail()
        if self._skip_ws(pos) != self.size:
            self._fail()
        return fields

    def _captured_value_end(self, pos: int) -> int:
        kind = self._byte(pos)
        if kind == 0x22:
            return self._string_end(pos, validate_strings=False)
        if kind in (0x7B, 0x5B):
            depth = 0
            for match in _CONTAINER_TOKEN.finditer(self.raw, pos):
                kind = self.raw[match.start()]
                if kind in (0x7B, 0x5B):
                    depth += 1
                elif kind in (0x7D, 0x5D):
                    depth -= 1
                    if depth == 0:
                        return match.end()
            self._fail()
        return self._skip_value(pos, validate_strings=False)

    def _read_key(self, pos: int) -> tuple[str, int]:
        end = self._string_end(pos, validate_strings=False)
        try:
            key = json.loads(self.raw[pos:end])
        except UnicodeDecodeError:
            self._fail()
        if not isinstance(key, str):
            self._fail()
        return key, end

    def _skip_value(self, pos: int, *, validate_strings: bool) -> int:
        kind = self._byte(pos)
        if kind == 0x22:
            return self._string_end(pos, validate_strings=validate_strings)
        if kind == 0x7B:
            return self._skip_object(pos, validate_strings=validate_strings)
        if kind == 0x5B:
            return self._skip_array(pos, validate_strings=validate_strings)
        if kind == 0x74:
            return self._skip_literal(pos, b"true")
        if kind == 0x66:
            return self._skip_literal(pos, b"false")
        if kind == 0x6E:
            return self._skip_literal(pos, b"null")
        if kind == 0x4E:
            return self._skip_literal(pos, b"NaN")
        if kind == 0x49:
            return self._skip_literal(pos, b"Infinity")
        if kind == 0x2D and self.raw[pos : pos + 9] == b"-Infinity":
            return pos + 9
        if kind == 0x2D or (0x30 <= kind <= 0x39):
            match = _JSON_NUMBER.match(self.raw, pos)
            if match is None:
                self._fail()
            return match.end()
        self._fail()
        return pos

    def _skip_object(self, pos: int, *, validate_strings: bool) -> int:
        pos = self._skip_ws(pos + 1)
        if self._byte(pos) == 0x7D:
            return pos + 1
        while True:
            pos = self._skip_ws(pos)
            if self._byte(pos) != 0x22:
                self._fail()
            pos = self._string_end(pos, validate_strings=validate_strings)
            pos = self._skip_ws(pos)
            if self._byte(pos) != 0x3A:
                self._fail()
            pos = self._skip_ws(pos + 1)
            pos = self._skip_value(pos, validate_strings=validate_strings)
            pos = self._skip_ws(pos)
            kind = self._byte(pos)
            if kind == 0x2C:
                pos = self._skip_ws(pos + 1)
                continue
            if kind == 0x7D:
                return pos + 1
            self._fail()
            return pos

    def _skip_array(self, pos: int, *, validate_strings: bool) -> int:
        pos = self._skip_ws(pos + 1)
        if self._byte(pos) == 0x5D:
            return pos + 1
        while True:
            pos = self._skip_ws(pos)
            pos = self._skip_value(pos, validate_strings=validate_strings)
            pos = self._skip_ws(pos)
            kind = self._byte(pos)
            if kind == 0x2C:
                pos = self._skip_ws(pos + 1)
                continue
            if kind == 0x5D:
                return pos + 1
            self._fail()
            return pos

    def _skip_literal(self, pos: int, literal: bytes) -> int:
        if self.raw[pos : pos + len(literal)] != literal:
            self._fail()
        return pos + len(literal)

    def _string_end(self, pos: int, *, validate_strings: bool) -> int:
        quote = self.raw.find(b'"', pos + 1)
        while quote != -1:
            backslashes = 0
            index = quote - 1
            while index > pos and self.raw[index] == 0x5C:
                backslashes += 1
                index -= 1
            if backslashes % 2 == 0:
                break
            quote = self.raw.find(b'"', quote + 1)
        if quote == -1:
            self._fail()
        if validate_strings:
            self._validate_string_body(pos + 1, quote)
        return quote + 1

    def _validate_string_body(self, start: int, end: int) -> None:
        pos = self.raw.find(b"\\", start, end)
        while pos != -1:
            if pos + 1 >= end:
                self._fail()
            kind = self.raw[pos + 1]
            if kind == 0x75:
                if pos + 6 > end or any(
                    byte not in _HEX_DIGITS for byte in self.raw[pos + 2 : pos + 6]
                ):
                    self._fail()
                pos += 6
            elif kind in b'"\\/bfnrt':
                pos += 2
            else:
                self._fail()
            pos = self.raw.find(b"\\", pos, end)

        if end - start <= _VALIDATION_CHUNK:
            self._validate_text_chunk(self.raw[start:end])
            return
        decoder = codecs.getincrementaldecoder("utf-8")()
        chunk_start = start
        while chunk_start < end:
            chunk_end = min(chunk_start + _VALIDATION_CHUNK, end)
            chunk = self.raw[chunk_start:chunk_end]
            try:
                decoder.decode(chunk, final=chunk_end == end)
            except UnicodeDecodeError:
                self._fail()
            self._validate_control_bytes(chunk)
            chunk_start = chunk_end

    def _validate_text_chunk(self, chunk: bytes) -> None:
        try:
            chunk.decode("utf-8")
        except UnicodeDecodeError:
            self._fail()
        self._validate_control_bytes(chunk)

    def _validate_control_bytes(self, chunk: bytes) -> None:
        if chunk.translate(_CONTROL_BYTES).find(b"\x01") != -1:
            self._fail()

    def _skip_ws(self, pos: int) -> int:
        while pos < self.size and self.raw[pos] in b" \t\r\n":
            pos += 1
        return pos

    def _byte(self, pos: int) -> int:
        return self.raw[pos] if pos < self.size else -1

    def _fail(self) -> None:
        raise json.JSONDecodeError(f"invalid graph.json: {self.path}", "", 0)


def empty_graph_text(name: str) -> str:
    return json.dumps(_document(name, MemoryGraph()), indent=2) + "\n"


def _bytes_have_empty_payloads_marker(raw: bytes) -> bool:
    return _EMPTY_PAYLOADS_MARKER in raw


def _file_has_empty_payloads_marker(path: Path) -> bool:
    with path.open("rb") as handle:
        size = os.fstat(handle.fileno()).st_size
        if size < _SMALL_FILE_BYTES:
            return _EMPTY_PAYLOADS_MARKER in handle.read()
        with mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as raw:
            return raw.find(_EMPTY_PAYLOADS_MARKER) != -1


def load_graph(path: Path, load_payloads: bool = True, *, load_edges: bool = True) -> tuple[str, Any]:
    graph_dir, store, resolved_store = _resolve_graph_and_payload_store(path)
    if not load_payloads:
        capture = set(_HOT_CAPTURE_FIELDS)
        if not load_edges:
            capture.difference_update({"edges", "conflicts", "extra_provenance"})
        with path.open("rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            if size == 0:
                json.loads("")
            if size < _SMALL_FILE_BYTES:
                file_bytes = handle.read()
                if _EMPTY_PAYLOADS_MARKER in file_bytes:
                    data: Any = json.loads(file_bytes.decode("utf-8"))
                else:
                    data = _HotDocumentReader(file_bytes, path, frozenset(capture)).read()
            else:
                with mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as raw:
                    if raw.find(_EMPTY_PAYLOADS_MARKER) != -1:
                        handle.seek(0)
                        data = json.loads(handle.read().decode("utf-8"))
                    else:
                        data = _HotDocumentReader(raw, path, frozenset(capture)).read()
    else:
        data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("nodes"), list):
        raise ValueError(f"invalid graph.json: {path}")
    try:
        graph = MemoryGraph()
        if not load_payloads:
            graph._payloads_skipped = True
        for raw_node in data["nodes"]:
            provenance = raw_node["provenance"]
            graph.add_node(
                HotNode(
                    str(raw_node["id"]),
                    str(raw_node["type"]),
                    str(raw_node["label"]),
                    Provenance(str(provenance["source_path"]), provenance.get("locator")),
                )
            )
        if load_payloads:
            for node_id, payload in (data.get("payloads") or {}).items():
                graph.put_payload(str(node_id), _decode_payload(payload))
            _load_payload_store(
                path,
                graph,
                graph_dir=graph_dir,
                store=store,
                resolved_store=resolved_store,
            )
        if load_edges:
            for raw_edge in data.get("edges") or []:
                kind = str(raw_edge["type"])
                if kind not in EDGE_TYPES:
                    raise ValueError(f"unknown edge type: {kind}")
                source = str(raw_edge["source"])
                target = str(raw_edge["target"])
                graph.add_edge(
                    Edge(
                        str(raw_edge.get("id") or edge_id(source, target, kind)),
                        kind,
                        source,
                        target,
                    )
                )
            for raw_conflict in data.get("conflicts") or []:
                graph.conflicts.append(
                    MergeConflict(
                        str(raw_conflict["node_id"]),
                        str(raw_conflict["field"]),
                        str(raw_conflict["destination"]),
                        str(raw_conflict["source"]),
                    )
                )
            for node_id, refs in (data.get("extra_provenance") or {}).items():
                graph.extra_provenance[str(node_id)] = [
                    Provenance(str(ref.get("source_path") or ""), ref.get("locator"))
                    for ref in refs
                ]
    except (KeyError, TypeError) as exc:
        raise ValueError(f"invalid graph.json: {path}") from exc
    name = data.get("name")
    return (name if isinstance(name, str) else path.parent.name), graph


def save_graph(path: Path, name: str, graph: Any) -> None:
    graph_dir, store, resolved_store = _resolve_graph_and_payload_store(path)
    hot_load = bool(getattr(graph, "_payloads_skipped", False))
    old_graph_text: str | None = None
    if path.is_file():
        raw_old = path.read_bytes()
        old_graph_text = raw_old.decode("utf-8")
        if not _bytes_have_empty_payloads_marker(raw_old):
            _merge_inline_payloads_for_save(graph, json.loads(old_graph_text))
    if hot_load and store.is_dir():
        _validate_side_store_entries(store, resolved_store, graph_dir)

    targets: list[tuple[Path, str]] = []
    for node_id, body in graph.payloads.items():
        target = _payload_path(
            store,
            node_id,
            graph_dir,
            resolved_store=resolved_store,
            resolved_graph_dir=graph_dir,
        )
        encoded_text = json.dumps(_encode_payload(body), ensure_ascii=False) + "\n"
        targets.append((target, encoded_text))

    changed: list[tuple[Path, str]] = []
    for target, encoded_text in targets:
        if target.is_symlink() or not target.is_file():
            changed.append((target, encoded_text))
            continue
        try:
            existing = target.read_text(encoding="utf-8")
        except OSError:
            changed.append((target, encoded_text))
            continue
        if existing != encoded_text:
            changed.append((target, encoded_text))

    document_text = json.dumps(_document(name, graph), ensure_ascii=False, indent=2) + "\n"

    from episodic.graph import write_text_atomic

    created_store = False
    staged: list[tuple[Path, Path]] = []
    try:
        if not store.exists():
            store.mkdir(parents=True, exist_ok=True)
            created_store = True
        elif not store.is_dir():
            raise NotADirectoryError(f"payload store is not a directory: {store}")
        for target, encoded_text in changed:
            staged.append((_write_staging_file(store, target.name, encoded_text), target))
        write_text_atomic(path, document_text)
    except BaseException:
        _discard_staged(store, staged, created_store)
        raise

    keep = set(graph.payloads)
    if hot_load and not getattr(graph.payloads, "cleared_all", False):
        removed_payloads = getattr(graph.payloads, "removed", ())
        keep.update(
            node_id for node_id in graph.nodes if node_id not in removed_payloads
        )
    _commit_payload_store(
        path=path,
        store=store,
        staged=staged,
        keep=keep,
        old_graph_text=old_graph_text,
        created_store=created_store,
    )


def _commit_payload_store(
    *,
    path: Path,
    store: Path,
    staged: list[tuple[Path, Path]],
    keep: set[str],
    old_graph_text: str | None,
    created_store: bool,
) -> None:
    """Promote staged bodies and retire stale ones, rolling back before the commit point."""
    backups: dict[Path, Path | None] = {}
    promoted: list[Path] = []
    moved_stale: list[tuple[Path, Path]] = []
    try:
        for staged_path, target in staged:
            backup: Path | None = None
            if target.exists() or target.is_symlink():
                backup = _backup_path(store, target.name)
                os.replace(target, backup)
            backups[target] = backup
            os.replace(staged_path, target)
            promoted.append(target)

        for item in list(store.iterdir()):
            if item.name.startswith("."):
                continue
            if item.suffix == ".json" and item.stem not in keep:
                backup = _backup_path(store, item.name)
                os.replace(item, backup)
                moved_stale.append((item, backup))
    except BaseException:
        _rollback_payload_store(
            path=path,
            store=store,
            staged=staged,
            old_graph_text=old_graph_text,
            created_store=created_store,
            backups=backups,
            promoted=promoted,
            moved_stale=moved_stale,
        )
        raise

    # The graph and new bodies are committed; backup cleanup failures cannot roll back.
    _cleanup_payload_backups(
        [backup for backup in backups.values() if backup is not None]
        + [backup for _item, backup in moved_stale]
    )


def _rollback_payload_store(
    *,
    path: Path,
    store: Path,
    staged: list[tuple[Path, Path]],
    old_graph_text: str | None,
    created_store: bool,
    backups: dict[Path, Path | None],
    promoted: list[Path],
    moved_stale: list[tuple[Path, Path]],
) -> None:
    for target in reversed(promoted):
        backup = backups.get(target)
        try:
            if target.exists() or target.is_symlink():
                target.unlink()
        except OSError:
            pass
        if backup is not None and (backup.exists() or backup.is_symlink()):
            try:
                os.replace(backup, target)
            except OSError:
                pass
    for target, backup in backups.items():
        if target in promoted or backup is None:
            continue
        if backup.exists() or backup.is_symlink():
            try:
                if target.exists() or target.is_symlink():
                    target.unlink()
                os.replace(backup, target)
            except OSError:
                pass
    for item, backup in moved_stale:
        try:
            if backup.exists() or backup.is_symlink():
                if item.exists() or item.is_symlink():
                    item.unlink()
                os.replace(backup, item)
        except OSError:
            pass
    try:
        if old_graph_text is not None:
            _restore_text_atomic(path, old_graph_text)
        else:
            path.unlink(missing_ok=True)
    finally:
        _discard_staged(store, staged, created_store)
        # Keep any backup whose restore failed: it is the only copy of that old body.


def _discard_staged(store: Path, staged: list[tuple[Path, Path]], created_store: bool) -> None:
    for staged_path, _target in staged:
        staged_path.unlink(missing_ok=True)
    if created_store:
        _remove_dir_if_empty(store)


def _cleanup_payload_backups(backups: list[Path]) -> None:
    for backup in backups:
        try:
            backup.unlink(missing_ok=True)
        except OSError:
            pass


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


def _resolve_graph_and_payload_store(graph_path: Path) -> tuple[Path, Path, Path]:
    graph_dir = graph_path.parent.resolve()
    store = payload_store_dir(graph_path)
    if store.is_symlink():
        raise ValueError(f"payload store cannot be a symlink: {store}")
    resolved_store = store.resolve()
    if not resolved_store.is_relative_to(graph_dir):
        raise ValueError(f"payload store escapes graph directory: {store}")
    return graph_dir, store, resolved_store


def _payload_path(
    store: Path,
    node_id: str,
    graph_dir: Path,
    *,
    resolved_store: Path | None = None,
    resolved_graph_dir: Path | None = None,
) -> Path:
    resolved_store = store.resolve() if resolved_store is None else resolved_store
    resolved_graph_dir = graph_dir.resolve() if resolved_graph_dir is None else resolved_graph_dir
    candidate = store / f"{node_id}.json"
    resolved = candidate.resolve()
    if resolved == resolved_store or not resolved.is_relative_to(resolved_store):
        raise ValueError(f"payload id escapes payload store: {node_id}")
    if not resolved.is_relative_to(resolved_graph_dir):
        raise ValueError(f"payload path escapes graph directory: {node_id}")
    return candidate


def iter_stored_payloads(graph_path: Path, graph: MemoryGraph) -> Iterator[tuple[str, bytes]]:
    """Yield stored payload bodies for a hot-loaded graph sorted by node id, one at a time.

    Inline payloads in graph.json win over side-store files for the same node id.
    """
    _graph_dir, store, resolved_store = _resolve_graph_and_payload_store(graph_path)
    inline_raw: dict[str, Any] = {}
    if graph_path.is_file() and not _file_has_empty_payloads_marker(graph_path):
        loaded = json.loads(graph_path.read_text(encoding="utf-8"))
        payloads = loaded.get("payloads") or {}
        if not isinstance(payloads, dict):
            raise ValueError(f"invalid graph.json: {graph_path}")
        for raw_node_id, raw_payload in payloads.items():
            node_id_value = str(raw_node_id)
            if node_id_value not in graph.nodes:
                raise ValueError(f"invalid graph.json: {graph_path}")
            inline_raw[node_id_value] = raw_payload
    side_paths: dict[str, Path] = {}
    if store.is_dir():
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
            yield node_id_value, _decode_payload(inline_raw[node_id_value])
        else:
            raw = json.loads(side_paths[node_id_value].read_text(encoding="utf-8"))
            yield node_id_value, _decode_payload(raw)


def read_payload(graph_path: Path, node_id: str) -> bytes | None:
    """Read one node's cold body; inline graph.json wins over the side store when both exist."""
    graph_dir, store, resolved_store = _resolve_graph_and_payload_store(graph_path)
    side_path = _payload_path(
        store,
        node_id,
        graph_dir,
        resolved_store=resolved_store,
        resolved_graph_dir=graph_dir,
    )
    if graph_path.is_file() and not _file_has_empty_payloads_marker(graph_path):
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


def _validate_side_store_entries(store: Path, resolved_store: Path, graph_dir: Path) -> None:
    for item in store.iterdir():
        if item.name.startswith(".") or item.suffix != ".json":
            continue
        resolved_item = item.resolve()
        if not resolved_item.is_relative_to(resolved_store) or not resolved_item.is_relative_to(
            graph_dir
        ):
            raise ValueError(f"payload path escapes graph directory: {item}")


def _write_staging_file(store: Path, filename: str, text: str) -> Path:
    handle = tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=store,
        prefix=f".{filename}.",
        suffix=".tmp",
        delete=False,
    )
    path = Path(handle.name)
    try:
        with handle:
            handle.write(text)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


def _backup_path(store: Path, filename: str) -> Path:
    return store / f".{filename}.{os.getpid()}.{uuid.uuid4().hex[:8]}.bak"


def _restore_text_atomic(path: Path, text: str) -> None:
    temporary = _write_staging_file(path.parent, f"{path.name}.restore", text)
    try:
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _remove_dir_if_empty(path: Path) -> None:
    try:
        path.rmdir()
    except OSError:
        pass


def _load_payload_store(
    graph_path: Path,
    graph: Any,
    *,
    graph_dir: Path | None = None,
    store: Path | None = None,
    resolved_store: Path | None = None,
) -> None:
    if graph_dir is None or store is None or resolved_store is None:
        graph_dir, store, resolved_store = _resolve_graph_and_payload_store(graph_path)
    if not store.is_dir():
        return
    for item in store.iterdir():
        if item.suffix != ".json" or item.name.startswith("."):
            continue
        resolved_item = item.resolve()
        if not resolved_item.is_relative_to(resolved_store):
            raise ValueError(f"payload path escapes payload store: {item}")
        node_id = item.stem
        if node_id not in graph.nodes or node_id in graph.payloads:
            continue
        graph.put_payload(node_id, _decode_payload(json.loads(item.read_text(encoding="utf-8"))))
