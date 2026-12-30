"""Record context search against one whole-graph benchmark version."""

from __future__ import annotations

import json
import math
import time
from collections.abc import Sequence
from dataclasses import dataclass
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


@dataclass(frozen=True)
class _QuestionTiming:
    question_index: int
    question: str
    root_id: str
    samples_ms: list[float]
    recalls: list[float]
    irrelevant: list[int]
    model_calls: list[int]
    failed: int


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


def _validate_iterations(iterations: int) -> None:
    if iterations < 1:
        raise ValueError("iterations must be a positive count")


def _resolve_adapter(adapter: SystemOneAdapter | None) -> tuple[SystemOneAdapter, str]:
    if adapter is None:
        return _FollowInside(), "follow_inside"
    return adapter, "caller"


def run_context_search_benchmark(
    directory: Path,
    *,
    documents: int,
    iterations: int = 5,
    adapter: SystemOneAdapter | None = None,
) -> dict[str, Any]:
    """Search the current whole-graph version and write a record named by its fingerprint."""
    _validate_iterations(iterations)
    version = ensure_benchmark_graph(directory, documents=documents)
    model, system_one_adapter = _resolve_adapter(adapter)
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


def _sample_strategy(
    version: Any,
    strategy: str,
    adapter: SystemOneAdapter | None,
    iterations: int,
) -> tuple[_QuestionTiming, ...]:
    for question in version.questions:
        try:
            _search(version, question, strategy, adapter)
        except ContextSearchError:
            pass
    timings: list[_QuestionTiming] = []
    for index, question in enumerate(version.questions):
        samples_ms: list[float] = []
        recalls: list[float] = []
        irrelevant: list[int] = []
        model_calls: list[int] = []
        failed = 0
        for _ in range(iterations):
            started = time.perf_counter()
            try:
                package = _search(version, question, strategy, adapter)
            except ContextSearchError:
                failed += 1
                continue
            elapsed_ms = (time.perf_counter() - started) * 1000
            samples_ms.append(elapsed_ms)
            node_ids = {node.id for node in package.nodes}
            recalls.append(
                sum(node_id in node_ids for node_id in question.relevant_ids)
                / len(question.relevant_ids)
            )
            irrelevant.append(sum(node_id in node_ids for node_id in question.distractor_ids))
            model_calls.append(package.model_call_count)
        timings.append(
            _QuestionTiming(
                question_index=index,
                question=question.question,
                root_id=question.root_id,
                samples_ms=samples_ms,
                recalls=recalls,
                irrelevant=irrelevant,
                model_calls=model_calls,
                failed=failed,
            )
        )
    return tuple(timings)


def _measure(version: Any, strategy: str, adapter: SystemOneAdapter | None, iterations: int) -> dict[str, float | int]:
    timings = _sample_strategy(version, strategy, adapter, iterations)
    samples = [elapsed_ms for timing in timings for elapsed_ms in timing.samples_ms]
    recalls = [recall for timing in timings for recall in timing.recalls]
    irrelevant = [nodes for timing in timings for nodes in timing.irrelevant]
    model_calls = [calls for timing in timings for calls in timing.model_calls]
    failed = sum(timing.failed for timing in timings)
    on_target = missed_target = over_10s = 0
    for elapsed_ms in samples:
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
        "model_calls": {
            ALGORITHMIC_WALK: algorithmic["total_model_calls"],
            SYSTEM_ONE_HOP_CHOICE: system_one["total_model_calls"],
            COOPERATIVE_WALK: cooperative["total_model_calls"],
        },
        "model_calls_saved": saved_calls,
        "model_call_reduction": (saved_calls / system_calls) if system_calls else 0.0,
        "p50_ms_delta_vs_system_one": float(system_one["p50_ms"])
        - float(cooperative["p50_ms"]),
        "p95_ms_delta_vs_system_one": float(system_one["p95_ms"])
        - float(cooperative["p95_ms"]),
        "recall_delta_vs_system_one": float(cooperative["mean_recall"])
        - float(system_one["mean_recall"]),
        "recall_delta_vs_algorithmic": float(cooperative["mean_recall"])
        - float(algorithmic["mean_recall"]),
    }


def _search(version: Any, question: Any, strategy: str, adapter: SystemOneAdapter | None) -> Any:
    return context_search(
        version.graph,
        question.root_id,
        question.question,
        strategy=strategy,
        adapter=adapter,
    )


def profile_context_search_benchmark(
    directory: Path,
    *,
    documents: int,
    iterations: int = 5,
    adapter: SystemOneAdapter | None = None,
) -> dict[str, Any]:
    """Profile the benchmark runner with per-question and per-strategy timings."""
    _validate_iterations(iterations)
    directory = Path(directory)
    runner_report = run_context_search_benchmark(
        directory, documents=documents, iterations=iterations, adapter=adapter
    )
    version = ensure_benchmark_graph(directory, fingerprint=runner_report["fingerprint"])
    model, system_one_adapter = _resolve_adapter(adapter)
    strategies = {
        ALGORITHMIC_WALK: _profile_strategy(version, ALGORITHMIC_WALK, None, iterations),
        SYSTEM_ONE_HOP_CHOICE: _profile_strategy(
            version, SYSTEM_ONE_HOP_CHOICE, model, iterations
        ),
        COOPERATIVE_WALK: _profile_strategy(version, COOPERATIVE_WALK, model, iterations),
    }
    report = {
        "driver": "in-memory-adjacency",
        "fingerprint": version.fingerprint,
        "documents": documents,
        "iterations": iterations,
        "task_count": len(version.questions),
        "system_one_adapter": system_one_adapter,
        "strategies": strategies,
        "deltas": _deltas(strategies),
    }
    report_dir = directory / "profiles"
    report_dir.mkdir(parents=True, exist_ok=True)
    stem = report_dir / version.fingerprint
    write_text_atomic(stem.with_suffix(".json"), json.dumps(report, indent=2) + "\n")
    write_text_atomic(stem.with_suffix(".md"), _profile_markdown(report))
    return report


def _profile_strategy(
    version: Any,
    strategy: str,
    adapter: SystemOneAdapter | None,
    iterations: int,
) -> dict[str, Any]:
    timings = _sample_strategy(version, strategy, adapter, iterations)
    samples: list[float] = []
    recalls: list[float] = []
    irrelevant: list[int] = []
    model_calls: list[int] = []
    per_question: list[dict[str, Any]] = []
    failed = 0
    for timing in timings:
        samples.extend(timing.samples_ms)
        recalls.extend(timing.recalls)
        irrelevant.extend(timing.irrelevant)
        model_calls.extend(timing.model_calls)
        failed += timing.failed
        per_question.append(
            {
                "question_index": timing.question_index,
                "question": timing.question,
                "root_id": timing.root_id,
                "samples": len(timing.samples_ms),
                "samples_ms": list(timing.samples_ms),
                "failed": timing.failed,
                "p50_ms": _percentile(timing.samples_ms, 50),
                "p95_ms": _percentile(timing.samples_ms, 95),
                "max_ms": max(timing.samples_ms, default=0.0),
                "mean_recall": _mean(timing.recalls),
                "mean_irrelevant_nodes": _mean(timing.irrelevant),
                "mean_model_calls": _mean(timing.model_calls),
                "total_model_calls": sum(timing.model_calls),
            }
        )
    return {
        "samples": len(samples),
        "failed": failed,
        "p50_ms": _percentile(samples, 50),
        "p95_ms": _percentile(samples, 95),
        "max_ms": max(samples, default=0.0),
        "mean_recall": _mean(recalls),
        "mean_irrelevant_nodes": _mean(irrelevant),
        "mean_model_calls": _mean(model_calls),
        "total_model_calls": sum(model_calls),
        "per_question": per_question,
    }


def _deltas(strategies: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    pairs = {
        f"{SYSTEM_ONE_HOP_CHOICE}_vs_{ALGORITHMIC_WALK}": (
            SYSTEM_ONE_HOP_CHOICE,
            ALGORITHMIC_WALK,
        ),
        f"{COOPERATIVE_WALK}_vs_{ALGORITHMIC_WALK}": (
            COOPERATIVE_WALK,
            ALGORITHMIC_WALK,
        ),
        f"{COOPERATIVE_WALK}_vs_{SYSTEM_ONE_HOP_CHOICE}": (
            COOPERATIVE_WALK,
            SYSTEM_ONE_HOP_CHOICE,
        ),
    }
    deltas: dict[str, dict[str, Any]] = {}
    for name, (first_name, second_name) in pairs.items():
        first = strategies[first_name]
        second = strategies[second_name]
        per_question = [
            {
                "question_index": first_question["question_index"],
                "question": first_question["question"],
                "root_id": first_question["root_id"],
                "p50_ms": first_question["p50_ms"] - second_question["p50_ms"],
                "p95_ms": first_question["p95_ms"] - second_question["p95_ms"],
            }
            for first_question, second_question in zip(
                first["per_question"], second["per_question"]
            )
        ]
        deltas[name] = {
            "p50_ms": first["p50_ms"] - second["p50_ms"],
            "p95_ms": first["p95_ms"] - second["p95_ms"],
            "mean_recall": first["mean_recall"] - second["mean_recall"],
            "total_model_calls": first["total_model_calls"] - second["total_model_calls"],
            "per_question": per_question,
        }
    return deltas


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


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
            f"- compared on the same {report['task_count']} tasks and benchmark graph "
            f"({report['iterations']} iterations)",
            f"- cooperative_walk saved {comparison['model_calls_saved']} model calls "
            f"({comparison['model_call_reduction']:.1%}) against system_one_hop_choice",
            f"- cooperative_walk p50 delta {comparison['p50_ms_delta_vs_system_one']:.3f} ms, "
            f"p95 delta {comparison['p95_ms_delta_vs_system_one']:.3f} ms "
            "against system_one_hop_choice",
        ]
    )
    lines.append("")
    return "\n".join(lines)


def _profile_markdown(report: dict[str, Any]) -> str:
    lines = [
        f"# Context search profile {report['fingerprint']}",
        "",
        "- driver=in-memory-adjacency",
        f"- documents: {report['documents']}",
        f"- iterations: {report['iterations']}",
        f"- tasks: {report['task_count']}",
        f"- system one adapter: {report['system_one_adapter']}",
        "",
    ]
    for name, stats in report["strategies"].items():
        lines.append(
            f"- {name}: p50 {stats['p50_ms']:.3f} ms, p95 {stats['p95_ms']:.3f} ms, "
            f"max {stats['max_ms']:.3f} ms, recall {stats['mean_recall']:.3f}, "
            f"model calls {stats['total_model_calls']}, samples {stats['samples']}, "
            f"failed {stats['failed']}"
        )
        for question in stats["per_question"]:
            lines.append(
                f"  - question {question['question_index']} "
                f"(root_id={question['root_id']}, question={question['question']}): "
                f"p50 {question['p50_ms']:.3f} ms, p95 {question['p95_ms']:.3f} ms, "
                f"recall {question['mean_recall']:.3f}, model calls "
                f"{question['total_model_calls']}, failed {question['failed']}"
            )
    lines.extend(["", "Deltas (first minus second):"])
    for name, delta in report["deltas"].items():
        lines.append(
            f"- {name}: p50 {delta['p50_ms']:.3f} ms, p95 {delta['p95_ms']:.3f} ms, "
            f"recall {delta['mean_recall']:.3f}, model calls "
            f"{delta['total_model_calls']}"
        )
    lines.append("")
    return "\n".join(lines)
