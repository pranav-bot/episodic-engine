"""In-memory adjacency graph. Neighbors are map lookups, not edge scans."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from episodic.model.types import Edge, HotNode, MergeConflict, Provenance

_MISSING = object()


class _TrackedPayloads(dict[str, bytes]):
    """Payload map that records removed ids so hot saves can prune side-store files."""

    def __init__(self) -> None:
        super().__init__()
        self.removed: set[str] = set()
        self.cleared_all = False

    def __setitem__(self, key: str, value: bytes) -> None:
        self.removed.discard(key)
        super().__setitem__(key, value)

    def __delitem__(self, key: str) -> None:
        super().__delitem__(key)
        self.removed.add(key)

    def pop(self, key: str, default: Any = _MISSING) -> Any:
        if key in self:
            value = super().pop(key)
            self.removed.add(key)
            return value
        if default is not _MISSING:
            self.removed.add(key)
            return default
        raise KeyError(key)

    def popitem(self) -> tuple[str, bytes]:
        key, value = super().popitem()
        self.removed.add(key)
        return key, value

    def update(self, *args: Any, **kwargs: Any) -> None:
        incoming = dict(*args, **kwargs)
        super().update(incoming)
        self.removed.difference_update(incoming)

    def __ior__(self, other: Any) -> _TrackedPayloads:
        self.update(other)
        return self

    def setdefault(self, key: str, default: bytes = b"") -> bytes:
        if key in self:
            return self[key]
        self[key] = default
        return default

    def clear(self) -> None:
        self.removed.update(self)
        self.cleared_all = True
        super().clear()


class MemoryGraph:
    def __init__(self) -> None:
        self.nodes: dict[str, HotNode] = {}
        self.edges: dict[str, Edge] = {}
        self.outgoing: dict[str, dict[str, dict[str, str]]] = {}
        self.incoming: dict[str, dict[str, dict[str, str]]] = {}
        self.payloads: dict[str, bytes] = _TrackedPayloads()
        self._payloads_skipped = False
        self.extra_provenance: dict[str, list[Provenance]] = {}
        self.conflicts: list[MergeConflict] = []

    def add_node(self, node: HotNode) -> HotNode:
        found = self.nodes.get(node.id)
        if found is not None:
            return found
        self.nodes[node.id] = node
        self.outgoing[node.id] = {}
        self.incoming[node.id] = {}
        return node

    def add_edge(self, edge: Edge) -> Edge:
        if edge.source not in self.nodes:
            raise KeyError(edge.source)
        if edge.target not in self.nodes:
            raise KeyError(edge.target)
        found = self.edges.get(edge.id)
        if found is not None:
            return found
        self.edges[edge.id] = edge
        self.outgoing[edge.source].setdefault(edge.type, {})[edge.target] = edge.id
        self.incoming[edge.target].setdefault(edge.type, {})[edge.source] = edge.id
        return edge

    def remove_edge(self, edge_id: str) -> Edge | None:
        """Remove an edge and its adjacency entries, returning it if present."""
        edge = self.edges.pop(edge_id, None)
        if edge is None:
            return None

        outgoing = self.outgoing.get(edge.source, {}).get(edge.type)
        if outgoing is not None:
            outgoing.pop(edge.target, None)
            if not outgoing:
                self.outgoing[edge.source].pop(edge.type, None)

        incoming = self.incoming.get(edge.target, {}).get(edge.type)
        if incoming is not None:
            incoming.pop(edge.source, None)
            if not incoming:
                self.incoming[edge.target].pop(edge.type, None)
        return edge

    def _incident_edges(self, node_id: str) -> tuple[Edge, ...]:
        edge_ids = {
            edge_id
            for table in (self.incoming, self.outgoing)
            for edge_ids_by_neighbor in table.get(node_id, {}).values()
            for edge_id in edge_ids_by_neighbor.values()
        }
        return tuple(self.edges[edge_id] for edge_id in sorted(edge_ids))

    def remove_node(self, node_id: str) -> None:
        """Remove a node, its incident edges, adjacency entries, payload, conflicts, and extra provenance."""
        for edge in self._incident_edges(node_id):
            self.remove_edge(edge.id)

        self.nodes.pop(node_id, None)
        self.incoming.pop(node_id, None)
        self.outgoing.pop(node_id, None)
        self.payloads.pop(node_id, None)
        self.extra_provenance.pop(node_id, None)
        self.conflicts = [item for item in self.conflicts if item.node_id != node_id]

    def iter_neighbor_edges(
        self,
        node_id: str,
        *,
        edge_type: str | None = None,
        direction: str = "out",
    ) -> Iterator[tuple[str, str]]:
        """Yield ``(neighbor_id, stored_edge_id)`` directly from adjacency maps."""
        if node_id not in self.nodes:
            raise KeyError(node_id)
        if direction not in ("out", "in"):
            raise ValueError(f"unknown direction: {direction}")
        table = self.outgoing if direction == "out" else self.incoming
        bucket = table[node_id]
        if edge_type is not None:
            neighbor_map = bucket.get(edge_type)
            if neighbor_map is None:
                return iter(())
            return iter(neighbor_map.items())
        return (
            item
            for neighbor_map in bucket.values()
            for item in neighbor_map.items()
        )

    def iter_neighbors(
        self,
        node_id: str,
        *,
        edge_type: str | None = None,
        direction: str = "out",
    ) -> Iterator[str]:
        """Yield deduplicated adjacent node ids directly from adjacency maps."""
        pairs = self.iter_neighbor_edges(
            node_id, edge_type=edge_type, direction=direction
        )
        if edge_type is not None:
            return (neighbor_id for neighbor_id, _edge_id in pairs)

        def unique_neighbors() -> Iterator[str]:
            seen: set[str] = set()
            for neighbor_id, _edge_id in pairs:
                if neighbor_id not in seen:
                    seen.add(neighbor_id)
                    yield neighbor_id

        return unique_neighbors()

    def neighbors(
        self,
        node_id: str,
        *,
        edge_type: str | None = None,
        direction: str = "out",
    ) -> tuple[str, ...]:
        if node_id not in self.nodes:
            raise KeyError(node_id)
        if direction not in ("out", "in"):
            raise ValueError(f"unknown direction: {direction}")
        table = self.outgoing if direction == "out" else self.incoming
        bucket = table[node_id]
        if edge_type is None:
            ids = [item for group in bucket.values() for item in group]
        else:
            ids = list(bucket.get(edge_type, ()))
        return tuple(sorted(set(ids)))

    def put_payload(self, node_id: str, body: bytes) -> None:
        if node_id not in self.nodes:
            raise KeyError(node_id)
        self.payloads[node_id] = body

    def get_payload(self, node_id: str) -> bytes:
        return self.payloads[node_id]

    def merge(self, source: MemoryGraph) -> list[MergeConflict]:
        """Union source into this graph. source is left unchanged.

        Returns clashes added by this call. Older clashes stay stored.
        """
        before = len(self.conflicts)
        known_conflicts = set(self.conflicts)
        for node in source.nodes.values():
            current = self.nodes.get(node.id)
            if current is None:
                self.add_node(node)
            else:
                if current.label != node.label:
                    self._record_clash(
                        node, "label", current.label, node.label, known_conflicts
                    )
                if current.type != node.type:
                    self._record_clash(
                        node, "type", current.type, node.type, known_conflicts
                    )
            body = source.payloads.get(node.id)
            if body is not None and node.id not in self.payloads:
                self.payloads[node.id] = body
        for edge in source.edges.values():
            if edge.id not in self.edges:
                self.add_edge(edge)
        return self.conflicts[before:]

    def _record_clash(
        self,
        node: HotNode,
        field: str,
        destination: str,
        source: str,
        known_conflicts: set[MergeConflict],
    ) -> None:
        recorded = self.extra_provenance.setdefault(node.id, [])
        if node.provenance_ref not in recorded:
            recorded.append(node.provenance_ref)
        clash = MergeConflict(node.id, field, destination, source)
        if clash in known_conflicts:
            return
        known_conflicts.add(clash)
        self.conflicts.append(clash)
