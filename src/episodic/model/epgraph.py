"""Save and load versioned context-graph bundles (``.epgraph``)."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from episodic.graph import path_lock
from episodic.model import EDGE_TYPES, Edge, HotNode, MemoryGraph, MergeConflict, Provenance
from episodic.model.document import (
    _decode_payload,
    _document,
    _encode_payload,
    load_graph,
    save_graph,
)
from episodic.model.identity import edge_id

EPGRAPH_VERSION = 1
MANIFEST_NAME = "manifest.json"
_EPISODES_DIR = "episodes"
_PAYLOADS_DIR = "payloads"
_GRAPH_NAME = "graph.json"


@dataclass(frozen=True)
class EpisodeInfo:
    fingerprint: str
    saved_at: str

    def as_dict(self) -> dict[str, str]:
        return {"fingerprint": self.fingerprint, "saved_at": self.saved_at}


def save_epgraph(
    path: Path | str | MemoryGraph,
    graph: MemoryGraph | str | Path,
    name: str | MemoryGraph | None = None,
    *,
    clock: Callable[[], datetime | str] | None = None,
    saved_at: datetime | str | None = None,
) -> EpisodeInfo:
    """Append one episode for ``graph`` to a zip-based ``.epgraph`` bundle.

    ``graph`` may be a ``MemoryGraph`` or a path to a current ``graph.json``
    (or a directory containing one). With a graph path, ``path`` names the
    resulting bundle.
    """
    if isinstance(path, MemoryGraph) and isinstance(graph, (str, Path)):
        path, graph = graph, path
    if isinstance(graph, str) and isinstance(name, MemoryGraph):
        graph, name = name, graph
    if (
        isinstance(graph, str)
        and _graph_file_for(graph) is None
        and _graph_file_for(name) is not None
    ):
        graph, name = name, graph
    graph_path = Path(path)
    if not isinstance(graph, MemoryGraph):
        source_file = _graph_file_for(graph)
        if source_file is None:
            source_file = _graph_file_for(path)
            if source_file is not None:
                graph_path = Path(graph)
        if source_file is not None:
            loaded_name, graph = load_graph(source_file)
            if not isinstance(name, str) or not name:
                name = loaded_name
    if not isinstance(graph, MemoryGraph):
        raise TypeError("graph must be a MemoryGraph or a graph.json path")
    graph_name = name if isinstance(name, str) and name else graph_path.stem
    _validate_payload_node_ids(graph)

    fingerprint = _fingerprint(graph)
    with path_lock(graph_path):
        episodes = _read_episodes(graph_path) if graph_path.is_file() else []
        if episodes and episodes[-1]["fingerprint"] == fingerprint:
            return EpisodeInfo(
                fingerprint=fingerprint,
                saved_at=episodes[-1]["saved_at"],
            )

        timestamp = _format_saved_at(saved_at if saved_at is not None else _clock_now(clock))
        index = len(episodes)
        entries = _episode_entries(graph_name, graph, index)
        manifest = {
            "version": EPGRAPH_VERSION,
            "episodes": [
                *episodes,
                {"fingerprint": fingerprint, "saved_at": timestamp},
            ],
        }
        _write_bundle_atomic(graph_path, entries, manifest)
        return EpisodeInfo(fingerprint=fingerprint, saved_at=timestamp)


def load_epgraph(
    path: Path | str,
    destination: Path | str,
    *,
    fingerprint: str | None = None,
    at: datetime | str | None = None,
    time: datetime | str | None = None,
) -> EpisodeInfo:
    """Load one episode from ``path`` into ``destination`` as graph.json + payloads/."""
    if at is not None and time is not None:
        raise ValueError("pass only one of at or time")
    requested_time = at if at is not None else time
    if fingerprint is not None and requested_time is not None:
        raise ValueError("pass only one of fingerprint or at/time")
    graph_path = Path(path)
    destination_dir = Path(destination)
    if not graph_path.is_file() and destination_dir.is_file():
        graph_path, destination_dir = destination_dir, graph_path
    with path_lock(graph_path):
        try:
            with zipfile.ZipFile(graph_path, "r") as archive:
                episodes = _read_manifest_from_zip(archive)["episodes"]
                index, info = _select_episode(episodes, fingerprint=fingerprint, at=requested_time)
                prefix = _episode_prefix(index)
                try:
                    raw_graph = archive.read(prefix + _GRAPH_NAME)
                except KeyError as exc:
                    raise ValueError(f"episode entry is missing: {prefix}{_GRAPH_NAME}") from exc
                graph_name, graph = _graph_from_entries(archive, prefix, raw_graph, graph_path)
                if _fingerprint(graph) != info.fingerprint:
                    raise ValueError(f"epgraph episode fingerprint mismatch: {info.fingerprint}")
        except zipfile.BadZipFile as exc:
            raise ValueError(f"invalid epgraph: {graph_path}") from exc
    destination_graph = destination_dir / _GRAPH_NAME
    with path_lock(destination_graph):
        save_graph(destination_graph, graph_name, graph)
    return info


def read_manifest(path: Path | str) -> dict[str, Any]:
    """Return the validated manifest from an ``.epgraph`` file."""
    try:
        with zipfile.ZipFile(path, "r") as archive:
            return _read_manifest_from_zip(archive)
    except zipfile.BadZipFile as exc:
        raise ValueError(f"invalid epgraph: {path}") from exc


save_episode = save_epgraph
load_episode = load_epgraph


def _graph_file_for(candidate: object) -> Path | None:
    if not isinstance(candidate, (str, Path)):
        return None
    path = Path(candidate)
    if path.is_file() and path.suffix == ".json":
        return path
    if path.is_dir() and (path / _GRAPH_NAME).is_file():
        return path / _GRAPH_NAME
    return None


def _validate_payload_node_ids(graph: MemoryGraph) -> None:
    for node_id in graph.payloads:
        _validate_payload_node_id(node_id)


def _validate_payload_node_id(node_id: str) -> None:
    if (
        not isinstance(node_id, str)
        or node_id == ""
        or node_id in {".", ".."}
        or "/" in node_id
        or "\\" in node_id
        or "\x00" in node_id
    ):
        raise ValueError(f"payload id escapes episode: {node_id}")


def _graph_hot_payload(graph: MemoryGraph) -> dict[str, Any]:
    return {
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
            for node in sorted(graph.nodes.values(), key=lambda item: item.id)
        ],
        "edges": [
            {"id": edge.id, "type": edge.type, "source": edge.source, "target": edge.target}
            for edge in sorted(graph.edges.values(), key=lambda item: item.id)
        ],
        "conflicts": sorted(
            (
                {
                    "node_id": item.node_id,
                    "field": item.field,
                    "destination": item.destination,
                    "source": item.source,
                }
                for item in graph.conflicts
            ),
            key=lambda item: (
                item["node_id"],
                item["field"],
                item["destination"],
                item["source"],
            ),
        ),
        "extra_provenance": {
            node_id: [
                {"source_path": ref.source_path, "locator": ref.locator}
                for ref in graph.extra_provenance[node_id]
            ]
            for node_id in sorted(graph.extra_provenance)
        },
    }


def _fingerprint(graph: MemoryGraph) -> str:
    digest = hashlib.sha256()
    digest.update(b"epgraph-v1\0")
    hot = json.dumps(
        _graph_hot_payload(graph),
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    digest.update(hot.encode("utf-8"))
    for node_id in sorted(graph.payloads):
        body = graph.payloads[node_id]
        digest.update(b"\0payload\0")
        digest.update(node_id.encode("utf-8"))
        digest.update(b"\0")
        digest.update(len(body).to_bytes(8, "big"))
        digest.update(body)
    return digest.hexdigest()


def _clock_now(clock: Callable[[], datetime | str] | None) -> datetime | str:
    if clock is not None:
        return clock()
    return datetime.now(timezone.utc)


def _format_saved_at(value: datetime | str) -> str:
    if isinstance(value, str):
        parsed = _parse_utc_time(value)
    elif isinstance(value, datetime):
        parsed = value
    else:
        raise TypeError("saved_at must be a datetime or ISO-8601 string")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_utc_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _episode_prefix(index: int) -> str:
    return f"{_EPISODES_DIR}/{index:06d}/"


def _episode_entries(name: str, graph: MemoryGraph, index: int) -> list[tuple[str, bytes]]:
    prefix = _episode_prefix(index)
    entries = [
        (
            prefix + _GRAPH_NAME,
            (
                json.dumps(_document(name, graph), ensure_ascii=False, indent=2) + "\n"
            ).encode("utf-8"),
        )
    ]
    for node_id in sorted(graph.payloads):
        encoded = json.dumps(
            _encode_payload(graph.payloads[node_id]),
            ensure_ascii=False,
        )
        entries.append(
            (
                f"{prefix}{_PAYLOADS_DIR}/{node_id}.json",
                encoded.encode("utf-8"),
            )
        )
    return entries


def _write_bundle_atomic(
    path: Path,
    new_entries: list[tuple[str, bytes]],
    manifest: dict[str, Any],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    old_entries: list[tuple[str, bytes]] = []
    if path.is_file():
        with zipfile.ZipFile(path, "r") as existing:
            for item in existing.infolist():
                if item.is_dir() or item.filename == MANIFEST_NAME:
                    continue
                old_entries.append((item.filename, existing.read(item)))
    handle, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    os.close(handle)
    temporary = Path(temporary_name)
    try:
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(
                MANIFEST_NAME,
                json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
            )
            for entry_name, data in old_entries:
                archive.writestr(entry_name, data)
            for entry_name, data in new_entries:
                archive.writestr(entry_name, data)
        os.replace(temporary, path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def _read_episodes(path: Path) -> list[dict[str, str]]:
    try:
        with zipfile.ZipFile(path, "r") as archive:
            return _read_manifest_from_zip(archive)["episodes"]
    except zipfile.BadZipFile as exc:
        raise ValueError(f"invalid epgraph: {path}") from exc


def _read_manifest_from_zip(archive: zipfile.ZipFile) -> dict[str, Any]:
    try:
        raw = archive.read(MANIFEST_NAME)
    except KeyError as exc:
        raise ValueError(f"epgraph manifest is missing: {MANIFEST_NAME}") from exc
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("epgraph manifest is not valid JSON") from exc
    version = manifest.get("version") if isinstance(manifest, dict) else None
    if type(version) is not int or version != EPGRAPH_VERSION:
        raise ValueError("epgraph manifest version is unsupported")
    episodes = manifest.get("episodes")
    if not isinstance(episodes, list):
        raise ValueError("epgraph manifest episodes must be a list")
    checked: list[dict[str, str]] = []
    for item in episodes:
        if not isinstance(item, dict):
            raise ValueError("epgraph manifest episode is invalid")
        fingerprint = item.get("fingerprint")
        saved_at = item.get("saved_at")
        if (
            not isinstance(fingerprint, str)
            or len(fingerprint) != 64
            or any(character not in "0123456789abcdef" for character in fingerprint)
            or not isinstance(saved_at, str)
            or not saved_at.endswith("Z")
        ):
            raise ValueError("epgraph manifest episode is invalid")
        _parse_utc_time(saved_at)
        checked.append({"fingerprint": fingerprint, "saved_at": saved_at})
    return {"version": EPGRAPH_VERSION, "episodes": checked}


def _select_episode(
    episodes: list[dict[str, str]],
    *,
    fingerprint: str | None,
    at: datetime | str | None,
) -> tuple[int, EpisodeInfo]:
    if not episodes:
        raise ValueError("epgraph has no episodes")
    if fingerprint is not None:
        matches = [index for index, item in enumerate(episodes) if item["fingerprint"] == fingerprint]
        if not matches:
            raise ValueError(f"episode fingerprint not found: {fingerprint}")
        # Saving A, then B, then A repeats A's fingerprint; open the latest matching episode.
        index = matches[-1]
        item = episodes[index]
        return index, EpisodeInfo(item["fingerprint"], item["saved_at"])
    if at is not None:
        requested = _parse_utc_time(at) if isinstance(at, str) else at
        if requested.tzinfo is None:
            requested = requested.replace(tzinfo=timezone.utc)
        requested = requested.astimezone(timezone.utc)
        selected: int | None = None
        for index, item in enumerate(episodes):
            if _parse_utc_time(item["saved_at"]) <= requested:
                selected = index
        if selected is None:
            raise ValueError(f"no episode at or before {requested.isoformat()}")
        item = episodes[selected]
        return selected, EpisodeInfo(item["fingerprint"], item["saved_at"])
    index = len(episodes) - 1
    item = episodes[index]
    return index, EpisodeInfo(item["fingerprint"], item["saved_at"])


def _graph_from_entries(
    archive: zipfile.ZipFile,
    prefix: str,
    raw_graph: bytes,
    bundle_path: Path,
) -> tuple[str, MemoryGraph]:
    try:
        document = json.loads(raw_graph.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid episode graph.json: {bundle_path}") from exc
    if not isinstance(document, dict) or not isinstance(document.get("nodes"), list):
        raise ValueError(f"invalid episode graph.json: {bundle_path}")
    try:
        graph = MemoryGraph()
        for raw_node in document["nodes"]:
            provenance = raw_node["provenance"]
            graph.add_node(
                HotNode(
                    str(raw_node["id"]),
                    str(raw_node["type"]),
                    str(raw_node["label"]),
                    Provenance(str(provenance["source_path"]), provenance.get("locator")),
                )
            )
        for raw_edge in document.get("edges") or []:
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
        for raw_conflict in document.get("conflicts") or []:
            graph.conflicts.append(
                MergeConflict(
                    str(raw_conflict["node_id"]),
                    str(raw_conflict["field"]),
                    str(raw_conflict["destination"]),
                    str(raw_conflict["source"]),
                )
            )
        for node_id, refs in (document.get("extra_provenance") or {}).items():
            graph.extra_provenance[str(node_id)] = [
                Provenance(str(ref.get("source_path") or ""), ref.get("locator")) for ref in refs
            ]
    except (KeyError, TypeError) as exc:
        raise ValueError(f"invalid episode graph.json: {bundle_path}") from exc

    payload_prefix = prefix + _PAYLOADS_DIR + "/"
    for entry_name in archive.namelist():
        if not entry_name.startswith(payload_prefix):
            continue
        relative = entry_name[len(payload_prefix) :]
        if "/" in relative or "\\" in relative or not relative.endswith(".json"):
            raise ValueError(f"payload entry escapes episode: {entry_name}")
        node_id = relative[: -len(".json")]
        _validate_payload_node_id(node_id)
        if node_id not in graph.nodes:
            raise ValueError(f"payload entry has no node: {entry_name}")
        try:
            encoded = json.loads(archive.read(entry_name).decode("utf-8"))
            graph.put_payload(node_id, _decode_payload(encoded))
        except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError) as exc:
            raise ValueError(f"invalid payload entry: {entry_name}") from exc
    name = document.get("name")
    return (name if isinstance(name, str) else bundle_path.stem), graph
