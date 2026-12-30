"""CLI for file-based knowledge graphs."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import typer

from episodic.epgraph import load_epgraph, save_epgraph
from episodic.graph import (
    GRAPH_STRUCTURE,
    clean_graphs,
    create_registered_graph,
    delete_graph,
    delete_node,
    link_nodes,
    list_registered_graphs,
    merge_graphs,
    resolve_registered_graph,
)
from episodic.ingest.markdown_node import ingest_markdown_node
from episodic.model.document import load_graph
from episodic.search.context import context_search

app = typer.Typer(
    name="episodic",
    help=(
        "Create and manage file-based knowledge graphs.\n\n"
        "Typical workflow:\n"
        "  1. episodic create-graph --name \"My graph\" "
        "--directory ./my-graph\n"
        "  2. episodic ingest-node --source note.md "
        "--name \"My graph\"\n"
        "  3. episodic link --name \"My graph\" --source a --target b --type calls\n"
        "  4. episodic neighbors --name \"My graph\" --node a\n"
        "  5. episodic graphs"
    ),
    no_args_is_help=True,
)


@app.command("create-graph")
def create_graph_cmd(
    name: str = typer.Option(..., "--name", help="Name for the graph"),
    directory: Path = typer.Option(
        Path(".episodic"),
        "--directory",
        help="Directory for graph.json (default: .episodic/)",
    ),
) -> None:
    """Create an empty graph.json.

    The command creates the directory when needed and never overwrites an
    existing graph.json.

    Example:
        episodic create-graph --name "My graph" --directory ./my-graph
    """
    try:
        graph_path = create_registered_graph(name, directory)
    except (FileExistsError, OSError, ValueError, json.JSONDecodeError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(f"created: {graph_path}")
    typer.echo(GRAPH_STRUCTURE)


@app.command("graphs")
def graphs_cmd(
) -> None:
    """List every graph recorded in ~/.episodic/graphs.json."""
    try:
        graphs = list_registered_graphs()
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    if not graphs:
        typer.echo("No graphs registered.")
        return

    headers = ("GRAPH NAME", "LAST UPDATED", "NODES")
    rows = [
        (name, updated or "missing or invalid", "-" if node_count is None else str(node_count))
        for name, _, node_count, updated in graphs
    ]
    widths = [max(len(header), *(len(row[index]) for row in rows)) for index, header in enumerate(headers)]
    separator = "+-" + "-+-".join("-" * width for width in widths) + "-+"
    typer.echo(separator)
    typer.echo("| " + " | ".join(header.ljust(width) for header, width in zip(headers, widths)) + " |")
    typer.echo(separator)
    for row in rows:
        typer.echo("| " + " | ".join(value.ljust(width) for value, width in zip(row, widths)) + " |")
    typer.echo(separator)


@app.command("delete-graph")
def delete_graph_cmd(
    name: str = typer.Option(..., "--name", help="Name of the registered graph to delete"),
    yes: bool = typer.Option(False, "--yes", help="Skip confirmation"),
) -> None:
    """Delete a registered graph and its registry entry.

    Managed graphs under ~/.episodic/graphs/ lose the whole directory
    when it holds only owned files; a managed directory with other
    files keeps them and its owned folders, and only graph.json is
    removed. A custom directory also loses its owned files:
    graph.json, payloads/, context/, and the ingest_tokens.json token
    ledger are removed. Unrelated files in a custom directory are
    kept, and the directory itself is removed only when nothing
    remains.
    """
    if not yes:
        typer.confirm(
            f"Delete the registered graph named {name}?",
            abort=True,
        )
    try:
        delete_graph(name)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(f"deleted: {name}")


@app.command("clean-graphs")
def clean_graphs_cmd(
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview cleanup candidates without mutation"),
    yes: bool = typer.Option(False, "--yes", help="Skip confirmation"),
) -> None:
    """Prune missing graph registrations and unregistered managed graph folders."""
    if not dry_run and not yes:
        typer.confirm("Clean stale registry entries and unregistered managed graph folders?", abort=True)
    try:
        result = clean_graphs(dry_run=dry_run)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    action = "would remove" if dry_run else "removed"
    typer.echo(
        f"{action}: registry_entries={len(result['removed_registry_entries'])} "
        f"directories={len(result['removed_directories'])}"
    )
    for path in result["removed_registry_entries"]:
        typer.echo(f"registry: {path}")
    for path in result["removed_directories"]:
        typer.echo(f"directory: {path}")
    if dry_run:
        typer.echo("dry run: no changes made")


@app.command("delete-node")
def delete_node_cmd(
    name: str = typer.Option(..., "--name", help="Registered graph name"),
    node: str = typer.Option(..., "--node", help="ID of the node to delete"),
    cascade: bool = typer.Option(
        True,
        "--cascade/--no-cascade",
        help="Also remove unreferenced child chunk nodes",
    ),
    yes: bool = typer.Option(False, "--yes", help="Skip confirmation"),
) -> None:
    """Delete a node and its edges, payload, and eligible owned context files."""
    if not yes:
        typer.confirm(f"Delete node {node} from graph {name}?", abort=True)
    try:
        result = delete_node(name, node, cascade=cascade)
    except (FileNotFoundError, KeyError, OSError, ValueError, json.JSONDecodeError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(
        f"deleted: {result['deleted']} nodes={len(result['removed_nodes'])} "
        f"edges={result['removed_edges']} context_files={len(result['removed_context_files'])}"
    )


@app.command("ingest-node")
def ingest_node_cmd(
    source: Path = typer.Option(..., "--source", help="Markdown node file"),
    name: str = typer.Option(..., "--name", help="Registered graph name to update"),
    edge_type: str = typer.Option(
        "contains",
        "--type",
        help="Link from the document to each heading. A heading can override it with {calls}.",
    ),
) -> None:
    """Append a Markdown file as a document node.

    The node id is a fingerprint of the file. Each heading becomes a chunk.
    The link type defaults to contains. Pass --type, or write the type on a
    heading, to use another one: imports, calls, references, or describes.

    Example:
        episodic ingest-node --source note.md --name "My graph" --type describes
    """
    try:
        graph_path = resolve_registered_graph(name)
        node = ingest_markdown_node(source, graph_path, edge_type=edge_type)
    except (FileNotFoundError, ValueError, OSError, json.JSONDecodeError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(f"{'added' if node['created'] else 'updated'}: node={node['id']} graph={name}")


@app.command("link")
def link_cmd(
    name: str = typer.Option(..., "--name", help="Registered graph name"),
    source: str = typer.Option(..., "--source", help="Source node id"),
    target: str = typer.Option(..., "--target", help="Target node id"),
    edge_type: str = typer.Option(..., "--type", help="contains, imports, calls, references, or describes"),
) -> None:
    """Add one typed edge between two nodes that are already in the graph."""
    try:
        link_nodes(name, source, target, edge_type)
    except (FileNotFoundError, KeyError, OSError, ValueError, json.JSONDecodeError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"linked: {source} -{edge_type}-> {target}")


@app.command("neighbors")
def neighbors_cmd(
    name: str = typer.Option(..., "--name", help="Registered graph name"),
    node: str = typer.Option(..., "--node", help="Start node id"),
    edge_type: str | None = typer.Option(None, "--edge-type", help="Limit to one edge type"),
    direction: str = typer.Option("out", "--direction", help="out or in"),
) -> None:
    """Print the nodes one step from a node. File bytes are not read."""
    try:
        _graph_name, graph = load_graph(resolve_registered_graph(name), load_payloads=False)
        neighbor_ids = graph.neighbors(node, edge_type=edge_type, direction=direction)
    except (FileNotFoundError, KeyError, OSError, ValueError, json.JSONDecodeError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    if not neighbor_ids:
        typer.echo("(none)")
        return
    for neighbor_id in neighbor_ids:
        label = graph.nodes[neighbor_id].label
        typer.echo(f"{neighbor_id}\t{label}")


@app.command("context-search")
def context_search_cmd(
    name: str = typer.Option(..., "--name", help="Registered graph name"),
    root_id: str = typer.Option(..., "--root-id", "--root", help="Subtree root node id"),
    question: str = typer.Option(..., "--question", help="Question to search the subtree for"),
    strategy: str | None = typer.Option(
        None,
        "--strategy",
        help=(
            "Optional strategy: algorithmic_walk (default). system_one_hop_choice and "
            "cooperative_walk need a configured adapter."
        ),
    ),
) -> None:
    """Search one contains subtree and print ranked documents, then package counts."""
    try:
        _graph_name, graph = load_graph(
            resolve_registered_graph(name), load_payloads=False
        )
        package = context_search(graph, root_id, question, strategy=strategy)
    except (FileNotFoundError, KeyError, OSError, ValueError, json.JSONDecodeError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    for hit in package.ranked_documents:
        locator = "" if hit.provenance.locator is None else hit.provenance.locator
        typer.echo(
            f"{hit.rank}\t{hit.score}\t{hit.label}\t{hit.id}\t{hit.type}\t"
            f"{hit.provenance.source_path}\t{locator}"
        )
    typer.echo(
        f"nodes={len(package.nodes)} interior_edges={len(package.interior_edges)} "
        f"boundary_edges={len(package.boundary_edges)} "
        f"ranked_documents={len(package.ranked_documents)} "
        f"strategy={package.strategy} latency_class={package.latency_class} "
        f"model_call_count={package.model_call_count} question={package.question}"
    )


@app.command("save-epgraph")
def save_epgraph_cmd(
    file: Path = typer.Option(..., "--file", help="Output .epgraph file"),
    graph: str = typer.Option(
        ...,
        "--graph",
        help="Path to a graph.json or graph directory, or a registered graph name",
    ),
) -> None:
    """Save a context graph into an .epgraph file as a new episode.

    Saving the same graph again leaves the latest episode unchanged.
    """
    try:
        source = Path(graph).expanduser()
        if not source.exists():
            source = resolve_registered_graph(graph)
        info = save_epgraph(file, source)
    except (
        FileNotFoundError,
        KeyError,
        OSError,
        TypeError,
        ValueError,
        json.JSONDecodeError,
        zipfile.BadZipFile,
    ) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(f"saved: {file} fingerprint={info.fingerprint} saved_at={info.saved_at}")


@app.command("load-epgraph")
def load_epgraph_cmd(
    file: Path = typer.Option(..., "--file", help="Input .epgraph file"),
    directory: Path = typer.Option(
        ...,
        "--directory",
        "--destination",
        help="Directory to write graph.json and payloads/ into",
    ),
    fingerprint: str | None = typer.Option(
        None,
        "--fingerprint",
        help="Open only the episode with this fingerprint",
    ),
    at: str | None = typer.Option(
        None,
        "--at",
        "--time",
        help="UTC ISO-8601 time; open the last episode saved at or before it",
    ),
) -> None:
    """Load one episode from an .epgraph file as a normal context graph."""
    try:
        info = load_epgraph(file, directory, fingerprint=fingerprint, at=at)
    except (
        FileNotFoundError,
        KeyError,
        OSError,
        TypeError,
        ValueError,
        json.JSONDecodeError,
        zipfile.BadZipFile,
    ) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(f"fingerprint: {info.fingerprint}")
    typer.echo(f"saved_at: {info.saved_at}")


@app.command("merge-graphs")
def merge_graphs_cmd(
    into: str = typer.Option(..., "--into", help="Graph that receives the merge"),
    source_name: str = typer.Option(..., "--from", help="Graph that is copied in and left unchanged"),
) -> None:
    """Copy nodes, edges, and missing payloads from one graph into another.

    A label or type clash keeps the destination value and is saved on the
    destination graph.
    """
    try:
        added = merge_graphs(into, source_name)
    except (FileNotFoundError, KeyError, OSError, ValueError, json.JSONDecodeError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"merged: into={into} from={source_name} conflicts={len(added)}")
    for conflict in added:
        typer.echo(
            f"conflict: {conflict.node_id} {conflict.field} "
            f"kept={conflict.destination} source={conflict.source}"
        )


if __name__ == "__main__":
    app()
