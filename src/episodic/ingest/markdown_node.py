"""Ingest one Markdown file as a document node and its heading chunks."""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any

from episodic.graph import path_lock, write_text_atomic
from episodic.ingest.tokens import load_ingest_tokens, record_ingest_tokens
from episodic.model.document import load_graph, save_graph
from episodic.model.identity import edge_id, node_id
from episodic.model.types import EDGE_TYPES, Edge, HotNode, Provenance

_HEADING = re.compile(r"(?m)^(#{1,6})[ \t]+(.+?)\s*$")
_WORD = re.compile(r"\S+")
_FENCE_OPEN = re.compile(r"^ {0,3}(?P<fence>`{3,}|~{3,})(?P<info>.*)$")
_FENCE_CLOSE = re.compile(r"^ {0,3}(?P<fence>`{3,}|~{3,})[ \t]*$")
_KIND = re.compile(r"^(?P<title>.+?)\s*\{(?P<kind>[a-z_]+)\}\s*$")


def parse_markdown_node(path: Path) -> HotNode:
    """Build the document node. The id is a fingerprint of type, path, and file name."""
    resolved = _markdown_file(path)
    text = resolved.read_text(encoding="utf-8")
    sections = _sections(text)
    label = _link_type(sections[0][0], "contains")[0] if sections else resolved.stem
    return HotNode(
        node_id("document", str(resolved), resolved.name),
        "document",
        label,
        Provenance(str(resolved), None),
    )


def add_markdown_file(
    graph: Any,
    markdown_path: Path,
    *,
    edge_type: str = "contains",
    text: str | None = None,
    chunking: str = "heading",
    max_tokens: int | None = None,
) -> str:
    """Add one Markdown file to an in-memory graph, pruning obsolete chunks on re-ingest."""
    _validate_markdown_request(edge_type, chunking, max_tokens)
    resolved = _markdown_file(markdown_path)
    return _add_markdown_file_resolved(
        graph,
        resolved,
        edge_type=edge_type,
        text=text,
        chunking=chunking,
        max_tokens=max_tokens,
    )


def _validate_markdown_request(
    edge_type: str,
    chunking: str,
    max_tokens: int | None,
) -> None:
    if edge_type not in EDGE_TYPES:
        raise ValueError(f"unknown edge type: {edge_type}")
    if chunking not in {"heading", "token"}:
        raise ValueError(f"unsupported chunking mode: {chunking}")
    if chunking == "token" and (isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens < 1):
        raise ValueError("token chunking requires a positive max_tokens")
    if chunking != "token" and max_tokens is not None:
        raise ValueError("max_tokens requires token chunking")


def _add_markdown_file_resolved(
    graph: Any,
    resolved: Path,
    *,
    edge_type: str = "contains",
    text: str | None = None,
    chunking: str = "heading",
    max_tokens: int | None = None,
) -> str:
    """Add Markdown from an already-resolved path without resolving it again."""
    _validate_markdown_request(edge_type, chunking, max_tokens)
    if text is None:
        text = resolved.read_text(encoding="utf-8")
    return _add_markdown_text(
        graph,
        resolved,
        text,
        edge_type=edge_type,
        chunking=chunking,
        max_tokens=max_tokens,
    )


def _add_markdown_document(
    graph: Any,
    resolved: Path,
    *,
    edge_type: str = "contains",
    text: str | None = None,
    chunking: str = "heading",
    max_tokens: int | None = None,
) -> str:
    """Add a Markdown document from a resolved path and attach it to its folder."""
    document_id = _add_markdown_file_resolved(
        graph,
        resolved,
        edge_type=edge_type,
        text=text,
        chunking=chunking,
        max_tokens=max_tokens,
    )
    _attach_to_folder(graph, resolved, document_id)
    return document_id


def _add_markdown_text(
    graph: Any,
    resolved_path: Path,
    text: str,
    *,
    edge_type: str = "contains",
    chunking: str = "heading",
    max_tokens: int | None = None,
) -> str:
    """Add supplied Markdown text to an in-memory graph as if it were resolved_path."""
    if edge_type not in EDGE_TYPES:
        raise ValueError(f"unknown edge type: {edge_type}")
    source_path = str(resolved_path)
    sections: list[tuple[str, str]] = []
    if chunking == "token":
        label = resolved_path.stem
    else:
        sections = _sections(text)
        label = _link_type(sections[0][0], edge_type)[0] if sections else resolved_path.stem
    document = HotNode(
        node_id("document", source_path, resolved_path.name),
        "document",
        label,
        Provenance(source_path, None),
    )
    prior_chunks = (
        [
            nid
            for nid in graph.neighbors(document.id)
            if graph.nodes[nid].type == "chunk"
            and graph.nodes[nid].provenance_ref.source_path == source_path
        ]
        if document.id in graph.nodes
        else []
    )
    if document.id in graph.nodes:
        _remove_outgoing_edges(graph, document.id, targets=set(prior_chunks))

    existing = graph.nodes.get(document.id)
    if existing is None:
        graph.add_node(document)
    elif existing != document:
        graph.nodes[document.id] = document
    graph.put_payload(document.id, text.encode("utf-8"))

    current_chunks: set[str] = set()
    if chunking == "token":
        if not isinstance(max_tokens, int):
            raise ValueError("token chunking requires a positive max_tokens")
        _add_token_chunks(graph, document.id, source_path, text, max_tokens, current_chunks)
        _prune_orphan_chunks(graph, prior_chunks, current_chunks)
        return document.id
    resolved_sections = [
        (*_link_type(heading, edge_type), body) for heading, body in sections
    ]
    reserved_locators = {title for title, _kind, _body in resolved_sections}
    used_locators: set[str] = set()
    heading_occurrences: dict[str, int] = {}
    for title, kind, body in resolved_sections:
        occurrence = heading_occurrences.get(title, 0) + 1
        heading_occurrences[title] = occurrence
        if occurrence == 1:
            locator = title
        else:
            suffix = occurrence
            locator = f"{title}#{suffix}"
            while locator in reserved_locators or locator in used_locators:
                suffix += 1
                locator = f"{title}#{suffix}"
        used_locators.add(locator)
        chunk = HotNode(
            node_id("chunk", source_path, locator),
            "chunk",
            title,
            Provenance(source_path, locator),
        )
        graph.add_node(chunk)
        current_chunks.add(chunk.id)
        if body:
            graph.put_payload(chunk.id, body.encode("utf-8"))
        else:
            graph.payloads.pop(chunk.id, None)
        graph.add_edge(Edge(edge_id(document.id, chunk.id, kind), kind, document.id, chunk.id))

    _prune_orphan_chunks(graph, prior_chunks, current_chunks)
    return document.id


def ingest_markdown_node(
    markdown_path: Path,
    graph_json_path: Path,
    *,
    edge_type: str = "contains",
    tokens: int | None = None,
) -> dict[str, Any]:
    """Add or update one Markdown file. Each heading links to the document.

    ``edge_type`` is the link used when a heading does not name one. A heading
    can name its own link: ``# Tokens {describes}``. ``tokens`` is the model
    token count reported by the harness for this document.
    """
    _require_token_count(tokens)
    resolved = _markdown_file(markdown_path)
    graph_path = graph_json_path.resolve()
    with path_lock(graph_path):
        if not graph_path.is_file():
            raise FileNotFoundError(f"graph.json not found: {graph_path}")
        name, graph = load_graph(graph_path)
        text = resolved.read_text(encoding="utf-8")
        document_id = node_id("document", str(resolved), resolved.name)
        created = document_id not in graph.nodes
        _add_markdown_document(graph, resolved, edge_type=edge_type, text=text)
        save_graph(graph_path, name, graph)
        recorded = _remember_tokens(graph_path, document_id, tokens)
        return {
            "id": document_id,
            "label": graph.nodes[document_id].label,
            "created": created,
            "tokens": recorded,
        }


def ingest_file_context(
    source_path: Path,
    graph_json_path: Path,
    markdown: str,
    *,
    links: list[dict[str, str]] | None = None,
    tokens: int | None = None,
) -> dict[str, Any]:
    """Ingest any file by saving harness-authored Markdown in <graph_dir>/context/ and linking it."""
    _require_token_count(tokens)
    resolved_source = source_path.resolve()
    if not resolved_source.is_file():
        raise FileNotFoundError(f"Source file not found: {resolved_source}")
    body = markdown.strip()
    if not body:
        raise ValueError("markdown context cannot be empty")
    for heading, _section_body in _sections(body):
        _link_type(heading, "contains")
    parsed_links = _validate_links(links)

    graph_path = graph_json_path.resolve()
    with path_lock(graph_path):
        if not graph_path.is_file():
            raise FileNotFoundError(f"graph.json not found: {graph_path}")
        name, graph = load_graph(graph_path)

        file_node = HotNode(
            node_id("file", str(resolved_source), resolved_source.name),
            "file",
            resolved_source.name,
            Provenance(str(resolved_source), None),
        )
        created = file_node.id not in graph.nodes
        context_dir = graph_path.parent / "context"
        context_path = context_dir / f"{resolved_source.name}-{file_node.id[:8]}.md"
        _validate_context_path(graph_path, context_path)
        resolved_context_path = context_path.resolve()
        document_id = node_id("document", str(resolved_context_path), resolved_context_path.name)
        known = set(graph.nodes) | {file_node.id, document_id}
        for src, dst, _kind in parsed_links:
            endpoint = src if src is not None else document_id
            if endpoint not in known:
                raise KeyError(endpoint)
            if dst not in known:
                raise KeyError(dst)

        graph.add_node(file_node)
        parent = resolved_source.parent
        parent_id = node_id("directory", str(parent), parent.name)
        if parent_id in graph.nodes and graph.nodes[parent_id].type == "directory":
            graph.add_edge(
                Edge(edge_id(parent_id, file_node.id, "contains"), "contains", parent_id, file_node.id)
            )
        _add_markdown_text(graph, resolved_context_path, body + "\n")
        graph.add_edge(Edge(edge_id(document_id, file_node.id, "describes"), "describes", document_id, file_node.id))
        for src, dst, kind in parsed_links:
            endpoint = src if src is not None else document_id
            graph.add_edge(Edge(edge_id(endpoint, dst, kind), kind, endpoint, dst))

        context_dir.mkdir(parents=True, exist_ok=True)
        temporary = context_dir / f".{context_path.name}.{os.getpid()}.tmp"
        try:
            write_text_atomic(temporary, body + "\n")
            save_graph(graph_path, name, graph)
            os.replace(temporary, context_path)
        finally:
            temporary.unlink(missing_ok=True)
        chunk_ids = [nid for nid in graph.neighbors(document_id) if graph.nodes[nid].type == "chunk"]
        recorded = _remember_tokens(graph_path, document_id, tokens)
        return {
            "file_id": file_node.id,
            "document_id": document_id,
            "context_path": str(context_path),
            "chunk_ids": chunk_ids,
            "created": created,
            "tokens": recorded,
        }


def _validate_context_path(graph_path: Path, context_path: Path) -> None:
    graph_dir = graph_path.parent.resolve()
    context_dir = context_path.parent
    if context_dir.is_symlink():
        raise ValueError(f"context directory cannot be a symlink: {context_dir}")
    resolved_context = context_dir.resolve()
    if not resolved_context.is_relative_to(graph_dir):
        raise ValueError(f"context directory escapes graph directory: {context_dir}")
    resolved_path = context_path.resolve()
    if not resolved_path.is_relative_to(graph_dir):
        raise ValueError(f"context path escapes graph directory: {context_path}")


def _require_token_count(tokens: int | None) -> None:
    if tokens is not None and (isinstance(tokens, bool) or not isinstance(tokens, int) or tokens < 0):
        raise ValueError("ingest token counts must be non-negative integers")


def _remember_tokens(graph_path: Path, node_id: str, tokens: int | None) -> dict[str, object]:
    recorded = record_ingest_tokens(graph_path, {node_id: tokens}) if tokens is not None else load_ingest_tokens(graph_path)
    return {"graph": recorded.graph_tokens, "nodes": dict(recorded.nodes)}


def _token_pieces(text: str, max_tokens: int) -> list[str]:
    """One token is one whitespace-separated word. Each chunk is the original slice covering that window."""
    words = list(_WORD.finditer(text))
    return [
        text[words[start].start():words[min(start + max_tokens, len(words)) - 1].end()]
        for start in range(0, len(words), max_tokens)
    ]


def _add_token_chunks(
    graph: Any,
    document_id: str,
    source_path: str,
    text: str,
    max_tokens: int,
    current_chunks: set[str],
) -> None:
    for index, piece in enumerate(_token_pieces(text, max_tokens)):
        content_hash = hashlib.sha256(piece.encode()).hexdigest()[:16]
        locator = f"token:{index}:{content_hash}"
        chunk = HotNode(
            node_id("chunk", source_path, locator),
            "chunk",
            piece if len(piece) <= 80 else f"{piece[:77]}...",
            Provenance(source_path, locator),
        )
        graph.add_node(chunk)
        current_chunks.add(chunk.id)
        graph.put_payload(chunk.id, piece.encode("utf-8"))
        graph.add_edge(Edge(edge_id(document_id, chunk.id, "contains"), "contains", document_id, chunk.id))


def _prune_orphan_chunks(graph: Any, prior_chunks: list[str], current_chunks: set[str]) -> None:
    for chunk_id in prior_chunks:
        if chunk_id in current_chunks or _has_edges(graph, chunk_id):
            continue
        graph.remove_node(chunk_id)


def _remove_outgoing_edges(graph: Any, source_id: str, *, targets: set[str] | None = None) -> None:
    by_type = graph.outgoing.get(source_id)
    if not by_type:
        return
    for edge_targets in list(by_type.values()):
        for target_id, edge_id_value in list(edge_targets.items()):
            if targets is not None and target_id not in targets:
                continue
            graph.remove_edge(edge_id_value)


def _has_edges(graph: Any, node_id_value: str) -> bool:
    return any(graph.incoming.get(node_id_value, {}).values()) or any(
        graph.outgoing.get(node_id_value, {}).values()
    )


def _attach_to_folder(
    graph: Any,
    resolved_path: Path,
    document_id: str,
) -> None:
    parent = resolved_path.parent
    parent_id = node_id("directory", str(parent), parent.name)
    parent_node = graph.nodes.get(parent_id)
    if parent_node is None or parent_node.type != "directory":
        return

    stub_id = node_id("file", str(resolved_path), resolved_path.name)
    stub = graph.nodes.get(stub_id)
    if stub is not None and stub.type == "file":
        related_nodes = [
            graph.nodes[nid]
            for nid in set(graph.neighbors(stub_id)) | set(graph.neighbors(stub_id, direction="in"))
            if nid in graph.nodes
        ]
        enriched = any(node.type in {"document", "chunk"} for node in related_nodes)
        if not enriched and stub_id != document_id:
            for edge in graph._incident_edges(stub_id):
                graph.remove_edge(edge.id)
                source = document_id if edge.source == stub_id else edge.source
                target = document_id if edge.target == stub_id else edge.target
                graph.add_edge(Edge(edge_id(source, target, edge.type), edge.type, source, target))
            graph.remove_node(stub_id)

    graph.add_edge(Edge(edge_id(parent_id, document_id, "contains"), "contains", parent_id, document_id))


def _validate_links(links: list[dict[str, str]] | None) -> list[tuple[str | None, str, str]]:
    parsed: list[tuple[str | None, str, str]] = []
    for item in links or []:
        if not isinstance(item, dict) or "target" not in item or "type" not in item:
            raise ValueError("each link must be a dict with 'target' and 'type'")
        kind = str(item["type"])
        if kind not in EDGE_TYPES:
            raise ValueError(f"unknown edge type: {kind}")
        src = item.get("source")
        parsed.append((None if src is None else str(src), str(item["target"]), kind))
    return parsed


def _markdown_file(path: Path) -> Path:
    resolved = path.resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"Markdown file not found: {resolved}")
    if resolved.suffix.lower() != ".md":
        raise ValueError(f"Markdown source must have a .md extension: {resolved}")
    return resolved


def _link_type(heading: str, default: str) -> tuple[str, str]:
    match = _KIND.match(heading)
    if match is None:
        return heading, default
    kind = match.group("kind")
    if kind not in EDGE_TYPES:
        raise ValueError(f"unknown edge type: {kind}")
    return match.group("title").strip(), kind


def _sections(text: str) -> list[tuple[str, str]]:
    matches: list[tuple[int, int, str]] = []
    offset = 0
    fence_char: str | None = None
    fence_length = 0
    for line in text.splitlines(keepends=True):
        content = line.rstrip("\r\n")
        if fence_char is not None:
            closing = _FENCE_CLOSE.match(content)
            if (
                closing is not None
                and closing.group("fence")[0] == fence_char
                and len(closing.group("fence")) >= fence_length
            ):
                fence_char = None
                fence_length = 0
        else:
            opening = _FENCE_OPEN.match(content)
            if opening is not None and not (
                opening.group("fence")[0] == "`" and "`" in opening.group("info")
            ):
                fence_char = opening.group("fence")[0]
                fence_length = len(opening.group("fence"))
            else:
                heading = _HEADING.match(text, offset)
                if heading is not None:
                    matches.append((offset, heading.end(), heading.group(2).strip()))
        offset += len(line)

    sections: list[tuple[str, str]] = []
    for index, (_heading_start, start, heading) in enumerate(matches):
        end = matches[index + 1][0] if index + 1 < len(matches) else len(text)
        sections.append((heading, text[start:end].strip("\r\n")))
    return sections
