"""Record context search against one whole-graph benchmark version."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from episodic.graph import write_text_atomic
from episodic.search.benchmark_graph import ensure_benchmark_graph
from episodic.search.benchmark_utils import mean, percentile
from episodic.search.context import (
    ALGORITHMIC_WALK,
    COOPERATIVE_WALK,
    SYSTEM_ONE_HOP_CHOICE,
    ContextSearchError,
    HopDecision,
    IncidentChoice,
    SystemOneAdapter,
    bind_adapter_graph,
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
    calls: list[dict[str, Any]] = field(default_factory=list)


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


_FOLLOW_INSIDE_NAME = "follow_inside"


def _choice_record(choice: IncidentChoice) -> dict[str, Any]:
    return {
        "edge_id": choice.edge_id,
        "edge_type": choice.edge_type,
        "direction": choice.direction,
        "other_id": choice.other_id,
        "inside": choice.inside,
    }


def _trace_record(
    node_id: str,
    question: str,
    choices: tuple[IncidentChoice, ...],
    elapsed_ms: float,
    *,
    decision: HopDecision | None = None,
    error: Exception | None = None,
) -> dict[str, Any]:
    probabilities = (
        {str(key): float(value) for key, value in decision.probabilities.items()}
        if decision is not None
        else {}
    )
    top_choice = (
        max(probabilities, key=lambda key: (probabilities[key], key))
        if probabilities
        else None
    )
    choice_size = len(
        json.dumps([_choice_record(choice) for choice in choices], ensure_ascii=False)
    )
    return {
        "node_id": node_id,
        "question": question,
        "option_count": len(choices),
        "choices": [_choice_record(choice) for choice in choices],
        "elapsed_ms": elapsed_ms,
        "probabilities": probabilities,
        "top_choice": top_choice,
        "stop_score": decision.stop_score if decision is not None else None,
        "abstained": decision.abstained if decision is not None else None,
        "route": decision.route if decision is not None else None,
        "model": decision.model if decision is not None else None,
        "latency_ms": decision.latency_ms if decision is not None else None,
        "request_chars": decision.request_chars if decision is not None else None,
        "criteria_chars": (
            decision.criteria_chars
            if decision is not None and decision.criteria_chars is not None
            else choice_size
        ),
        "error": f"{type(error).__name__}: {error}" if error is not None else None,
    }


class _RecordingAdapter:
    def __init__(self, adapter: SystemOneAdapter) -> None:
        self._adapter = adapter
        self.calls: list[dict[str, Any]] = []

    def reset(self) -> None:
        self.calls = []

    def bind_graph(self, graph: Any) -> None:
        bind_adapter_graph(self._adapter, graph)

    def choose(
        self,
        node_id: str,
        question: str,
        choices: tuple[IncidentChoice, ...],
    ) -> HopDecision:
        started = time.perf_counter()
        try:
            decision = self._adapter.choose(node_id, question, choices)
        except Exception as exc:
            self.calls.append(
                _trace_record(
                    node_id,
                    question,
                    choices,
                    (time.perf_counter() - started) * 1000,
                    error=exc,
                )
            )
            raise
        self.calls.append(
            _trace_record(
                node_id,
                question,
                choices,
                (time.perf_counter() - started) * 1000,
                decision=decision,
            )
        )
        return decision


def _adapter_name(adapter: SystemOneAdapter | None) -> str:
    if adapter is None:
        return _FOLLOW_INSIDE_NAME
    return type(adapter).__name__


def _recorded_search(
    version: Any,
    question: Any,
    strategy: str,
    adapter: SystemOneAdapter | None,
) -> tuple[Any, ContextSearchError | None, list[dict[str, Any]]]:
    recorder = adapter if isinstance(adapter, _RecordingAdapter) else None
    if recorder is not None:
        recorder.reset()
    try:
        package = _search(version, question, strategy, adapter)
    except ContextSearchError as exc:
        return None, exc, list(recorder.calls) if recorder is not None else []
    return package, None, list(recorder.calls) if recorder is not None else []


def _validate_iterations(iterations: int) -> None:
    if iterations < 1:
        raise ValueError("iterations must be a positive count")


def _resolve_adapter(adapter: SystemOneAdapter | None) -> tuple[SystemOneAdapter, str]:
    if adapter is None:
        return _FollowInside(), _FOLLOW_INSIDE_NAME
    return adapter, "caller"


def _build_runner_report(
    version: Any,
    *,
    documents: int,
    iterations: int,
    system_one_adapter: str,
    strategies: dict[str, dict[str, float | int]],
) -> dict[str, Any]:
    nodes = len(version.graph.nodes)
    edges = len(version.graph.edges)
    return {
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


def _write_runner_report(directory: Path, report: dict[str, Any]) -> None:
    report_dir = directory / "reports"
    report_dir.mkdir(parents=True, exist_ok=True)
    stem = report_dir / report["fingerprint"]
    write_text_atomic(stem.with_suffix(".json"), json.dumps(report, indent=2) + "\n")
    write_text_atomic(stem.with_suffix(".md"), _markdown(report))


def run_context_search_benchmark(
    directory: Path,
    *,
    documents: int,
    iterations: int = 5,
    adapter: SystemOneAdapter | None = None,
) -> dict[str, Any]:
    """Search the current whole-graph version and write a record named by its fingerprint."""
    _validate_iterations(iterations)
    directory = Path(directory)
    version = ensure_benchmark_graph(directory, documents=documents)
    model, system_one_adapter = _resolve_adapter(adapter)
    bind_adapter_graph(model, version.graph)
    strategies = {
        ALGORITHMIC_WALK: _measure(version, ALGORITHMIC_WALK, None, iterations),
        SYSTEM_ONE_HOP_CHOICE: _measure(version, SYSTEM_ONE_HOP_CHOICE, model, iterations),
        COOPERATIVE_WALK: _measure(version, COOPERATIVE_WALK, model, iterations),
    }
    report = _build_runner_report(
        version,
        documents=documents,
        iterations=iterations,
        system_one_adapter=system_one_adapter,
        strategies=strategies,
    )
    _write_runner_report(directory, report)
    return report


def _sample_strategy(
    version: Any,
    strategy: str,
    adapter: SystemOneAdapter | None,
    iterations: int,
) -> tuple[_QuestionTiming, ...]:
    for question in version.questions:
        _recorded_search(version, question, strategy, adapter)
    timings: list[_QuestionTiming] = []
    for index, question in enumerate(version.questions):
        samples_ms: list[float] = []
        recalls: list[float] = []
        irrelevant: list[int] = []
        model_calls: list[int] = []
        failed = 0
        traces: list[dict[str, Any]] = []
        for sample_index in range(iterations):
            started = time.perf_counter()
            package, error, calls = _recorded_search(version, question, strategy, adapter)
            for call in calls:
                call["sample_index"] = sample_index
                traces.append(call)
            if error is not None:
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
                calls=traces,
            )
        )
    return tuple(timings)


def _aggregate_timings(timings: tuple[_QuestionTiming, ...]) -> dict[str, float | int]:
    samples = [elapsed_ms for timing in timings for elapsed_ms in timing.samples_ms]
    recalls = [recall for timing in timings for recall in timing.recalls]
    irrelevant = [nodes for timing in timings for nodes in timing.irrelevant]
    model_calls = [calls for timing in timings for calls in timing.model_calls]
    return {
        "samples": len(samples),
        "failed": sum(timing.failed for timing in timings),
        "p50_ms": percentile(samples, 50),
        "p95_ms": percentile(samples, 95),
        "max_ms": max(samples, default=0.0),
        "mean_recall": mean(recalls),
        "mean_irrelevant_nodes": mean(irrelevant),
        "mean_model_calls": mean(model_calls),
        "total_model_calls": sum(model_calls),
    }


def _runner_strategy_stats(
    timings: tuple[_QuestionTiming, ...],
) -> dict[str, float | int]:
    aggregate = _aggregate_timings(timings)
    on_target = missed_target = over_10s = 0
    for timing in timings:
        for elapsed_ms in timing.samples_ms:
            bucket = _latency_bucket(elapsed_ms)
            if bucket == "missed_target":
                missed_target += 1
            elif bucket == "over_10s":
                over_10s += 1
            else:
                on_target += 1
    return {
        "p50_ms": aggregate["p50_ms"],
        "p95_ms": aggregate["p95_ms"],
        "max_ms": aggregate["max_ms"],
        "on_target": on_target,
        "missed_target": missed_target,
        "over_10s": over_10s,
        "failed": aggregate["failed"],
        "mean_recall": aggregate["mean_recall"],
        "mean_irrelevant_nodes": aggregate["mean_irrelevant_nodes"],
        "mean_model_calls": aggregate["mean_model_calls"],
        "total_model_calls": aggregate["total_model_calls"],
    }


def _measure(
    version: Any,
    strategy: str,
    adapter: SystemOneAdapter | None,
    iterations: int,
) -> dict[str, float | int]:
    timings = _sample_strategy(version, strategy, adapter, iterations)
    return _runner_strategy_stats(timings)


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
    version = ensure_benchmark_graph(directory, documents=documents)
    model, system_one_adapter = _resolve_adapter(adapter)
    algorithmic_model = _RecordingAdapter(_FollowInside())
    system_one_model = _RecordingAdapter(model)
    cooperative_model = _RecordingAdapter(model)
    system_one_model.bind_graph(version.graph)
    timings_by_strategy = {
        ALGORITHMIC_WALK: _sample_strategy(
            version, ALGORITHMIC_WALK, algorithmic_model, iterations
        ),
        SYSTEM_ONE_HOP_CHOICE: _sample_strategy(
            version, SYSTEM_ONE_HOP_CHOICE, system_one_model, iterations
        ),
        COOPERATIVE_WALK: _sample_strategy(
            version, COOPERATIVE_WALK, cooperative_model, iterations
        ),
    }
    runner_report = _build_runner_report(
        version,
        documents=documents,
        iterations=iterations,
        system_one_adapter=system_one_adapter,
        strategies={
            strategy: _runner_strategy_stats(timings)
            for strategy, timings in timings_by_strategy.items()
        },
    )
    _write_runner_report(directory, runner_report)
    strategies = {
        strategy: _profile_strategy_stats(timings)
        for strategy, timings in timings_by_strategy.items()
    }
    report = {
        "driver": "in-memory-adjacency",
        "fingerprint": version.fingerprint,
        "documents": documents,
        "iterations": iterations,
        "task_count": len(version.questions),
        "system_one_adapter": system_one_adapter,
        "adapter_name": _adapter_name(adapter),
        "strategies": strategies,
        "deltas": _deltas(strategies),
    }
    report_dir = directory / "profiles"
    report_dir.mkdir(parents=True, exist_ok=True)
    stem = report_dir / version.fingerprint
    write_text_atomic(stem.with_suffix(".json"), json.dumps(report, indent=2) + "\n")
    write_text_atomic(stem.with_suffix(".md"), _profile_markdown(report))
    return report


def _profile_strategy_stats(
    timings: tuple[_QuestionTiming, ...],
) -> dict[str, Any]:
    per_question = [
        {
            "question_index": timing.question_index,
            "question": timing.question,
            "root_id": timing.root_id,
            "samples": len(timing.samples_ms),
            "samples_ms": list(timing.samples_ms),
            "failed": timing.failed,
            "p50_ms": percentile(timing.samples_ms, 50),
            "p95_ms": percentile(timing.samples_ms, 95),
            "max_ms": max(timing.samples_ms, default=0.0),
            "mean_recall": mean(timing.recalls),
            "mean_irrelevant_nodes": mean(timing.irrelevant),
            "mean_model_calls": mean(timing.model_calls),
            "total_model_calls": sum(timing.model_calls),
            "calls": timing.calls,
        }
        for timing in timings
    ]
    return {**_aggregate_timings(timings), "per_question": per_question}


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
                first["per_question"], second["per_question"], strict=True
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


def _latency_bucket(elapsed_ms: float) -> str:
    if elapsed_ms < 1000:
        return "on_target"
    if elapsed_ms <= 10_000:
        return "missed_target"
    return "over_10s"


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
        f"- driver={report['driver']}",
        f"- documents: {report['documents']}",
        f"- iterations: {report['iterations']}",
        f"- tasks: {report['task_count']}",
        f"- system one adapter: {report['system_one_adapter']}",
        f"- adapter: {report['adapter_name']}",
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
            for call in question.get("calls", []):
                if call.get("error") is not None:
                    lines.append(
                        f"    - call node={call['node_id']} options={call['option_count']} "
                        f"elapsed={call['elapsed_ms']:.3f} ms error={call['error']}"
                    )
                else:
                    stop_score = call.get("stop_score")
                    stop_text = "n/a" if stop_score is None else f"{stop_score:.3f}"
                    lines.append(
                        f"    - call node={call['node_id']} options={call['option_count']} "
                        f"elapsed={call['elapsed_ms']:.3f} ms top={call.get('top_choice')} "
                        f"stop={stop_text} abstained={call.get('abstained')} "
                        f"route={call.get('route')} model={call.get('model')} "
                        f"router_ms={call.get('latency_ms')}"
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
