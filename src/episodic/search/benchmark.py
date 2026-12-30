"""Record context search against one whole-graph benchmark version."""

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any

from episodic.graph import write_text_atomic
from episodic.search.benchmark_graph import ensure_benchmark_graph
from episodic.search.context import (
    ALGORITHMIC_WALK,
    COOPERATIVE_WALK,
    SYSTEM_ONE_HOP_CHOICE,
    ContextSearchError,
    HopDecision,
    IncidentChoice,
    SystemOneAdapter,
    context_search,
)


class _FollowInside:
    def choose(
        self,
        node_id: str,
        question: str,
        choices: tuple[IncidentChoice, ...],
    ) -> HopDecision:
        return HopDecision(
            probabilities={choice.edge_id: 0.9 for choice in choices if choice.inside},
            stop_score=0.1,
        )


def run_context_search_benchmark(
    directory: Path,
    *,
    documents: int,
    iterations: int = 5,
    adapter: SystemOneAdapter | None = None,
) -> dict[str, Any]:
    """Search the current whole-graph version and write a record named by its fingerprint."""
    if iterations < 1:
        raise ValueError("iterations must be a positive count")
    version = ensure_benchmark_graph(directory, documents=documents)
    model = adapter if adapter is not None else _FollowInside()
    system_one_adapter = "follow_inside" if adapter is None else "caller"
    strategies = {
        ALGORITHMIC_WALK: _measure(version, ALGORITHMIC_WALK, None, iterations),
        SYSTEM_ONE_HOP_CHOICE: _measure(version, SYSTEM_ONE_HOP_CHOICE, model, iterations),
        COOPERATIVE_WALK: _measure(version, COOPERATIVE_WALK, model, iterations),
    }
    nodes = len(version.graph.nodes)
    edges = len(version.graph.edges)
    report = {
        "fingerprint": version.fingerprint,
        "nodes": nodes,
        "documents": documents,
        "edges": edges,
        "mean_out_degree": (edges / nodes) if nodes else 0.0,
        "system_one_adapter": system_one_adapter,
        "task_count": len(version.questions),
        "iterations": iterations,
        "strategies": strategies,
        "comparison": _comparison(strategies),
    }
    report_dir = Path(directory) / "reports"
    report_dir.mkdir(parents=True, exist_ok=True)
    stem = report_dir / version.fingerprint
    write_text_atomic(stem.with_suffix(".json"), json.dumps(report, indent=2) + "\n")
    write_text_atomic(stem.with_suffix(".md"), _markdown(report))
    return report


def _measure(version: Any, strategy: str, adapter: SystemOneAdapter | None, iterations: int) -> dict[str, float | int]:
    for question in version.questions:
        try:
            _search(version, question, strategy, adapter)
        except ContextSearchError:
            pass
    samples: list[float] = []
    recalls: list[float] = []
    irrelevant: list[int] = []
    model_calls: list[int] = []
    on_target = missed_target = over_10s = failed = 0
    for _ in range(iterations):
        for question in version.questions:
            started = time.perf_counter()
            try:
                package = _search(version, question, strategy, adapter)
            except ContextSearchError:
                failed += 1
                continue
            elapsed_ms = (time.perf_counter() - started) * 1000
            samples.append(elapsed_ms)
            node_ids = {node.id for node in package.nodes}
            recalls.append(
                sum(node_id in node_ids for node_id in question.relevant_ids) / len(question.relevant_ids)
            )
            irrelevant.append(sum(node_id in node_ids for node_id in question.distractor_ids))
            model_calls.append(package.model_call_count)
            bucket = _latency_bucket(elapsed_ms)
            if bucket == "missed_target":
                missed_target += 1
            elif bucket == "over_10s":
                over_10s += 1
            else:
                on_target += 1
    return {
        "p50_ms": _percentile(samples, 50),
        "p95_ms": _percentile(samples, 95),
        "max_ms": max(samples, default=0.0),
        "on_target": on_target,
        "missed_target": missed_target,
        "over_10s": over_10s,
        "failed": failed,
        "mean_recall": sum(recalls) / len(recalls) if recalls else 0.0,
        "mean_irrelevant_nodes": sum(irrelevant) / len(irrelevant) if irrelevant else 0.0,
        "mean_model_calls": sum(model_calls) / len(model_calls) if model_calls else 0.0,
        "total_model_calls": sum(model_calls),
    }


def _comparison(strategies: dict[str, dict[str, float | int]]) -> dict[str, object]:
    algorithmic = strategies[ALGORITHMIC_WALK]
    system_one = strategies[SYSTEM_ONE_HOP_CHOICE]
    cooperative = strategies[COOPERATIVE_WALK]
    saved_calls = int(system_one["total_model_calls"]) - int(
        cooperative["total_model_calls"]
    )
    system_calls = int(system_one["total_model_calls"])
    return {
        "same_corpus": True,
        "same_tasks": True,
        "model_calls": {
            ALGORITHMIC_WALK: algorithmic["total_model_calls"],
            SYSTEM_ONE_HOP_CHOICE: system_one["total_model_calls"],
            COOPERATIVE_WALK: cooperative["total_model_calls"],
        },
        "model_calls_saved": saved_calls,
        "model_call_reduction": (saved_calls / system_calls) if system_calls else 0.0,
        "p50_ms_saved_vs_system_one": float(system_one["p50_ms"])
        - float(cooperative["p50_ms"]),
        "p95_ms_saved_vs_system_one": float(system_one["p95_ms"])
        - float(cooperative["p95_ms"]),
        "cooperative_recall_delta_vs_system_one": float(cooperative["mean_recall"])
        - float(system_one["mean_recall"]),
        "cooperative_uses_algorithmic_walk": True,
        "cooperative_uses_system_one_hop_choice": True,
    }


def _search(version: Any, question: Any, strategy: str, adapter: SystemOneAdapter | None) -> Any:
    return context_search(
        version.graph,
        question.root_id,
        question.question,
        strategy=strategy,
        adapter=adapter,
    )


def _latency_bucket(elapsed_ms: float) -> str:
    if elapsed_ms < 1000:
        return "on_target"
    if elapsed_ms <= 10_000:
        return "missed_target"
    return "over_10s"


def _percentile(samples: list[float], percent: int) -> float:
    if not samples:
        return 0.0
    ordered = sorted(samples)
    index = min(len(ordered) - 1, max(0, math.ceil(percent / 100 * len(ordered)) - 1))
    return ordered[index]


def _markdown(report: dict[str, Any]) -> str:
    lines = [
        f"# Context search benchmark {report['fingerprint']}",
        "",
        f"- documents: {report['documents']}",
        f"- nodes: {report['nodes']}",
        f"- edges: {report['edges']}",
        f"- mean out degree: {report['mean_out_degree']}",
        f"- system one adapter: {report['system_one_adapter']}",
        "",
    ]
    for name, stats in report["strategies"].items():
        lines.append(
            f"- {name}: p50 {stats['p50_ms']:.3f} ms, p95 {stats['p95_ms']:.3f} ms, "
            f"recall {stats['mean_recall']:.3f}, model calls {stats['total_model_calls']}, "
            f"over 10s {stats['over_10s']}, failed {stats['failed']}"
        )
    comparison = report["comparison"]
    lines.extend(
        [
            "",
            f"- compared on the same {report['task_count']} tasks and corpus "
            f"({report['iterations']} iterations)",
            f"- cooperative_walk saved {comparison['model_calls_saved']} model calls "
            f"({comparison['model_call_reduction']:.1%}) against system_one_hop_choice",
            f"- cooperative_walk p50 delta {comparison['p50_ms_saved_vs_system_one']:.3f} ms, "
            f"p95 delta {comparison['p95_ms_saved_vs_system_one']:.3f} ms "
            "against system_one_hop_choice",
        ]
    )
    lines.append("")
    return "\n".join(lines)
