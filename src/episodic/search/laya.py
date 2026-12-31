"""Laya HTTP adapter for System One hop choice."""

from __future__ import annotations

import http.client
import json
import math
import os
import threading
from collections.abc import Iterable
from typing import Protocol
from urllib.parse import urlsplit

from episodic.model import MemoryGraph
from episodic.search.context import ContextSearchError, HopDecision, IncidentChoice

_DEFAULT_BASE_URL = "http://127.0.0.1:8000"
_DEFAULT_TIMEOUT = 4.0
_NEXT_HOP_INSTRUCTIONS = (
    "Select the most relevant incident edge to traverse next for the question. "
    "Prefer exact matches on the target type, label, or source path."
)
_STOP_INSTRUCTIONS = "Should traversal stop now because current_node already answers the question?"
_MAX_CRITERIA_CHARS = 45_000
_MAX_QUESTION_CHARS = 2_000
_MAX_TYPE_CHARS = 128
_MAX_LABEL_CHARS = 512
_MAX_PATH_CHARS = 512
_MAX_LOCATOR_CHARS = 512
_MAX_CRITERION_CHARS = 1_024
_INFERENCE_TIME_HEADER = "x-inference-time-ms"
_SERVER_TIMING_HEADER = "server-timing"
_INFERENCE_METRIC = "inference"
_DURATION_PARAM = "dur"


class _HeaderMessage(Protocol):
    """Minimal read-only view of an HTTP response header container."""

    def items(self) -> Iterable[tuple[str, str]]:
        """Return the (name, value) pairs of every header."""


class _NormalizedHeaders(dict[str, str]):
    """Response headers whose names are already lower-cased.

    Produced by :func:`_collect_response_headers`. The distinct type keeps
    the normalization contract honest: :func:`_header_latency_ms` looks up
    lower-cased names directly, so a caller that passes raw header names
    would silently miss the router's latency.
    """


class LayaSystemOneAdapter:
    """SystemOneAdapter backed by a stateless laya-router /v1/systemone endpoint.

    The router reports its inference latency in HTTP response headers rather
    than in the JSON body for text-encoder responses. This was observed on the
    text-first ``laya.serve`` router, which sets ``X-Inference-Time-Ms: <ms>``
    and ``Server-Timing: inference;dur=<ms>`` on its ``/v1/systemone``
    replies; that is a property of the external, unpinned ``laya`` package
    rather than a guarantee of this adapter, and a router that does not send
    the headers simply leaves ``HopDecision.latency_ms`` as ``None``.

    This adapter prefers a finite non-negative body ``latency_ms``
    (Vega-first deployments) and otherwise falls back to
    ``X-Inference-Time-Ms`` and then to the ``inference`` metric of
    ``Server-Timing``; malformed header values leave ``HopDecision.latency_ms``
    as ``None``.

    Encoder responses omit the optional decision fields: a missing ``abstain``
    key means the router did not abstain, so ``HopDecision.abstained`` is
    ``False``; a missing ``route`` means no route was reported, so
    ``HopDecision.route`` stays ``None``. Neither value is inferred from the
    model's confidence or probabilities.
    """

    def __init__(
        self,
        base_url: str = _DEFAULT_BASE_URL,
        *,
        api_key: str | None = None,
        graph: MemoryGraph | None = None,
        timeout: float = _DEFAULT_TIMEOUT,
        model: str | None = None,
        min_confidence: float | None = None,
        max_len: int | None = None,
        head_max_len: int | None = None,
        task: str | None = None,
        lang: str | None = None,
        lang_guess: str | None = None,
        halt_on_model_abstain: bool = False,
    ) -> None:
        self._conn: http.client.HTTPConnection | None = None
        if not isinstance(base_url, str):
            raise ValueError("base_url must be a string")
        parsed = urlsplit(base_url.strip())
        if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
            raise ValueError("base_url must be an http or https URL with a host")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("base_url must not include credentials")
        if parsed.query or parsed.fragment:
            raise ValueError("base_url must not include query parameters or fragments")
        if _has_control_char(parsed.path) or any(ch.isspace() for ch in parsed.path):
            raise ValueError("base_url path must not contain whitespace or control characters")
        port = parsed.port
        if port == 0:
            raise ValueError("base_url port must be positive")
        timeout_val = _finite_number(timeout, "timeout")
        if timeout_val <= 0:
            raise ValueError("timeout must be a finite positive number")
        if not isinstance(halt_on_model_abstain, bool):
            raise ValueError("halt_on_model_abstain must be a boolean")
        cleaned_key = _optional_str(api_key, "api_key")
        if cleaned_key is not None:
            if _has_control_char(cleaned_key):
                raise ValueError("api_key must not contain control characters")
            try:
                cleaned_key.encode("latin-1")
            except UnicodeEncodeError as exc:
                raise ValueError("api_key must contain latin-1 characters only") from exc

        controls: dict[str, object] = {}
        for key, normalized in (
            ("model", _optional_str(model, "model")),
            ("min_confidence", _optional_confidence(min_confidence)),
            ("max_len", _optional_positive_int(max_len, "max_len")),
            ("head_max_len", _optional_positive_int(head_max_len, "head_max_len")),
            ("task", _optional_str(task, "task")),
            ("lang", _optional_str(lang, "lang")),
            ("lang_guess", _optional_str(lang_guess, "lang_guess")),
        ):
            if normalized is not None:
                controls[key] = normalized

        self._scheme = parsed.scheme
        self._host = parsed.hostname
        self._port = port
        self._path = f"{parsed.path.rstrip('/')}/v1/systemone"
        self._timeout = timeout_val
        self._api_key = cleaned_key
        self._graph = graph
        self._controls = controls
        self._halt_on_model_abstain = halt_on_model_abstain
        self._lock = threading.Lock()

    @classmethod
    def from_env(
        cls,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        graph: MemoryGraph | None = None,
        timeout: float | None = None,
        model: str | None = None,
        min_confidence: float | None = None,
        max_len: int | None = None,
        head_max_len: int | None = None,
        task: str | None = None,
        lang: str | None = None,
        lang_guess: str | None = None,
        halt_on_model_abstain: bool = False,
    ) -> LayaSystemOneAdapter:
        if timeout is None:
            raw_timeout = os.environ.get("EPISODIC_LAYA_TIMEOUT")
            if raw_timeout is None:
                resolved_timeout: float = _DEFAULT_TIMEOUT
            else:
                try:
                    resolved_timeout = float(raw_timeout)
                except ValueError as exc:
                    raise ValueError("EPISODIC_LAYA_TIMEOUT must be a finite positive float") from exc
        else:
            resolved_timeout = timeout

        return cls(
            base_url=os.environ.get("EPISODIC_LAYA_URL", _DEFAULT_BASE_URL) if base_url is None else base_url,
            api_key=os.environ.get("EPISODIC_LAYA_API_KEY") if api_key is None else api_key,
            graph=graph,
            timeout=resolved_timeout,
            model=os.environ.get("EPISODIC_LAYA_MODEL") if model is None else model,
            min_confidence=min_confidence,
            max_len=max_len,
            head_max_len=head_max_len,
            task=task,
            lang=lang,
            lang_guess=lang_guess,
            halt_on_model_abstain=halt_on_model_abstain,
        )

    def bind_graph(self, graph: MemoryGraph) -> None:
        self._graph = graph

    def choose(
        self,
        node_id: str,
        question: str,
        choices: tuple[IncidentChoice, ...],
    ) -> HopDecision:
        unique_choices: dict[str, IncidentChoice] = {}
        for choice in choices:
            if choice.inside and choice.edge_id not in unique_choices:
                unique_choices[choice.edge_id] = choice
        if not unique_choices:
            return HopDecision(probabilities={}, stop_score=1.0)

        alias_to_edge: dict[str, str] = {}
        raw_criteria: dict[str, str] = {}
        for index, choice in enumerate(unique_choices.values(), start=1):
            alias = str(index)
            alias_to_edge[alias] = choice.edge_id
            raw_criteria[alias] = _format_choice(choice, self._graph)
        criteria = _bound_criteria(raw_criteria)
        criteria_chars = len(json.dumps(criteria, ensure_ascii=False))
        body = _build_payload(
            node_id,
            question,
            criteria,
            graph=self._graph,
            controls=self._controls,
        )
        data, response_headers = self._post_json(body)
        return _parse_response(
            data,
            alias_to_edge,
            headers=response_headers,
            halt_on_model_abstain=self._halt_on_model_abstain,
            request_chars=len(body),
            criteria_chars=criteria_chars,
        )

    def _open_connection(self) -> http.client.HTTPConnection:
        if self._scheme == "https":
            return http.client.HTTPSConnection(self._host, self._port, timeout=self._timeout)
        return http.client.HTTPConnection(self._host, self._port, timeout=self._timeout)

    def _post_json(self, body: bytes) -> tuple[object, dict[str, str]]:
        headers = {"Content-Type": "application/json"}
        if self._api_key is not None:
            headers["Authorization"] = f"Bearer {self._api_key}"

        with self._lock:
            for attempt in range(2):
                reused = self._conn is not None
                conn = self._conn
                if conn is None:
                    conn = self._open_connection()
                    self._conn = conn
                try:
                    conn.request("POST", self._path, body=body, headers=headers)
                    response = conn.getresponse()
                    raw_response = response.read()
                    status = response.status
                    reason = response.reason
                    response_headers = _collect_response_headers(response.headers)
                    if response.will_close:
                        self._close_locked()
                    break
                except TimeoutError as exc:
                    self._close_locked()
                    raise ContextSearchError("laya-router request timed out") from exc
                except (
                    http.client.RemoteDisconnected,
                    BrokenPipeError,
                    ConnectionResetError,
                    ConnectionAbortedError,
                ) as exc:
                    self._close_locked()
                    if reused and attempt == 0:
                        continue
                    raise ContextSearchError(f"laya-router connection error: {exc}") from exc
                except (http.client.HTTPException, OSError) as exc:
                    self._close_locked()
                    raise ContextSearchError(f"laya-router transport error: {exc}") from exc

            if status < 200 or status >= 300:
                self._close_locked()
                raise ContextSearchError(f"laya-router returned HTTP {status} {reason}")

        try:
            return json.loads(raw_response.decode("utf-8")), response_headers
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self.close()
            raise ContextSearchError("laya-router returned invalid JSON") from exc

    def _close_locked(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def close(self) -> None:
        with self._lock:
            self._close_locked()

    def __del__(self) -> None:
        conn = getattr(self, "_conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            finally:
                self._conn = None

    def __enter__(self) -> LayaSystemOneAdapter:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()


def _collect_response_headers(message: _HeaderMessage) -> _NormalizedHeaders:
    """Flatten response headers into a dict of lower-cased names, joining repeats.

    HTTP allows a header to appear more than once; comma-list headers such as
    ``Server-Timing`` are then equivalent to one comma-joined value. Names are
    lower-cased exactly once, here, so later lookups can use the normalized
    name directly.
    """

    collected: dict[str, list[str]] = {}
    for name, value in message.items():
        collected.setdefault(str(name).lower(), []).append(str(value))
    return _NormalizedHeaders(
        {name: ", ".join(values) for name, values in collected.items()}
    )


def _header_latency_ms(headers: _NormalizedHeaders | None) -> float | None:
    """Read the router-reported inference latency from response headers.

    ``X-Inference-Time-Ms`` wins over the ``inference`` metric of
    ``Server-Timing``. Header names are expected to be normalized already
    (lower-cased by :func:`_collect_response_headers`); lookup of the
    normalized names is therefore case-insensitive end to end. Malformed,
    negative, or non-finite values yield ``None`` instead of raising.
    """

    if not headers:
        return None
    direct = _parse_duration_ms(headers.get(_INFERENCE_TIME_HEADER))
    if direct is not None:
        return direct
    return _parse_server_timing_ms(headers.get(_SERVER_TIMING_HEADER))


def _parse_duration_ms(raw: object) -> float | None:
    """Parse a millisecond duration, rejecting anything not a plain number.

    The value must be a string holding a finite, non-negative number: empty
    text, negative durations, ``nan``/``inf``, and trailing units such as
    ``"12.5ms"`` all yield ``None``.
    """

    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    if not math.isfinite(number) or number < 0.0:
        return None
    return number


def _split_server_timing_metrics(raw: str) -> list[str]:
    """Split a ``Server-Timing`` value on commas outside of quoted strings.

    A quoted duration may itself contain a comma (``inference;dur="1,2"``), so
    commas inside double quotes do not separate metrics.
    """

    metrics: list[str] = []
    current: list[str] = []
    in_quotes = False
    for char in raw:
        if char == '"':
            in_quotes = not in_quotes
            current.append(char)
            continue
        if char == "," and not in_quotes:
            metrics.append("".join(current))
            current = []
            continue
        current.append(char)
    metrics.append("".join(current))
    return metrics


def _parse_server_timing_ms(raw: object) -> float | None:
    """Parse the ``inference`` metric out of a ``Server-Timing`` header value.

    Handles multiple metrics (``db;dur=1.5, inference;dur=209.27``) and quoted
    durations (``inference;dur="209.27"``). A quoted duration containing a comma
    is not a valid number, so it yields ``None`` rather than a partial value.
    """

    if not isinstance(raw, str):
        return None
    for metric in _split_server_timing_metrics(raw):
        parts = [part.strip() for part in metric.split(";")]
        if not parts or parts[0].lower() != _INFERENCE_METRIC:
            continue
        for param in parts[1:]:
            name, separator, value = param.partition("=")
            if not separator or name.strip().lower() != _DURATION_PARAM:
                continue
            parsed = _parse_duration_ms(value.strip().strip('"'))
            if parsed is not None:
                return parsed
    return None


def _optional_str(value: str | None, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string or None")
    return value.strip() or None


def _has_control_char(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def _finite_number(
    value: object,
    field: str,
    *,
    error_type: type[Exception] = ValueError,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise error_type(f"{field} must be numeric")
    number = float(value)
    if not math.isfinite(number):
        raise error_type(f"{field} must be finite")
    return number


def _optional_confidence(value: float | None) -> float | None:
    if value is None:
        return None
    number = _finite_number(value, "min_confidence")
    if not (0.0 <= number <= 1.0):
        raise ValueError("min_confidence must be in [0.0, 1.0]")
    return number


def _optional_positive_int(value: int | None, field: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{field} must be a positive integer")
    return value


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] if limit <= 3 else f"{text[: limit - 3]}..."


def _format_choice(choice: IncidentChoice, graph: MemoryGraph | None) -> str:
    other = graph.nodes.get(choice.other_id) if graph is not None else None
    edge = f"({choice.direction} {choice.edge_type})"
    if other is None:
        return _clip(f"{choice.direction} {choice.edge_type} -> {choice.other_id}", _MAX_CRITERION_CHARS)
    other_type = _clip(other.type, _MAX_TYPE_CHARS)
    other_label = _clip(other.label, _MAX_LABEL_CHARS)
    other_path = _clip(other.provenance_ref.source_path, _MAX_PATH_CHARS)
    prefix = (
        f"{other_type} {other_label} at {other_path}"
        if other_path
        else f"{other_type} {other_label}"
    )
    budget = max(0, _MAX_CRITERION_CHARS - len(edge) - 1)
    if len(prefix) > budget:
        prefix = _clip(prefix, budget)
    return f"{prefix} {edge}"


def _build_state(node_id: str, question: str, graph: MemoryGraph | None) -> dict[str, object]:
    node = graph.nodes.get(node_id) if graph is not None else None
    if node is None:
        current_node: dict[str, object] = {"id": node_id}
    else:
        current_node = {
            "type": _clip(node.type, _MAX_TYPE_CHARS),
            "label": _clip(node.label, _MAX_LABEL_CHARS),
            "source_path": _clip(node.provenance_ref.source_path, _MAX_PATH_CHARS),
        }
        if node.provenance_ref.locator:
            current_node["locator"] = _clip(node.provenance_ref.locator, _MAX_LOCATOR_CHARS)
    return {
        "question": _clip(question, _MAX_QUESTION_CHARS),
        "current_node": current_node,
    }


def _bound_criteria(criteria: dict[str, str], limit: int = _MAX_CRITERIA_CHARS) -> dict[str, str]:
    if not criteria or len(json.dumps(criteria, ensure_ascii=False)) <= limit:
        return criteria
    overhead = len(json.dumps({key: "" for key in criteria}, ensure_ascii=False))
    available = max(0, limit - overhead)
    per_entry = available // len(criteria)
    bounded = {key: _clip(text, per_entry) for key, text in criteria.items()}
    while per_entry > 0 and len(json.dumps(bounded, ensure_ascii=False)) > limit:
        per_entry = max(0, per_entry // 2 if per_entry > 16 else per_entry - 1)
        bounded = {key: _clip(text, per_entry) for key, text in criteria.items()}
    return bounded


def _build_payload(
    node_id: str,
    question: str,
    criteria: dict[str, str],
    *,
    graph: MemoryGraph | None = None,
    controls: dict[str, object] | None = None,
) -> bytes:
    payload: dict[str, object] = {
        "state": _build_state(node_id, question, graph),
        "questions": {
            "next_hop": {
                "type": "choice",
                "instructions": _NEXT_HOP_INSTRUCTIONS,
                "criteria": criteria,
            },
            "stop": {
                "type": "noul",
                "instructions": _STOP_INSTRUCTIONS,
            },
        },
    }
    if controls:
        payload.update(controls)
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _parse_response(
    data: object,
    alias_to_edge: dict[str, str],
    *,
    headers: _NormalizedHeaders | None = None,
    halt_on_model_abstain: bool,
    request_chars: int | None = None,
    criteria_chars: int | None = None,
) -> HopDecision:
    if not isinstance(data, dict):
        raise ContextSearchError("laya-router response must be a JSON object")
    answers = data.get("answers")
    if not isinstance(answers, dict):
        raise ContextSearchError("laya-router response missing answers object")
    next_hop = answers.get("next_hop")
    if not isinstance(next_hop, dict):
        raise ContextSearchError("laya-router response missing answers.next_hop object")
    raw_abstain = next_hop.get("abstain")
    abstained = raw_abstain is True or next_hop.get("abstention") == "abstained"
    raw_route = next_hop.get("route")
    route = raw_route if isinstance(raw_route, str) else None
    routing = data.get("routing")
    raw_model = routing.get("model") if isinstance(routing, dict) else None
    model = raw_model if isinstance(raw_model, str) else None
    raw_latency = data.get("latency_ms")
    latency_ms = (
        float(raw_latency)
        if isinstance(raw_latency, (int, float))
        and not isinstance(raw_latency, bool)
        and math.isfinite(float(raw_latency))
        and float(raw_latency) >= 0.0
        else None
    )
    if latency_ms is None:
        latency_ms = _header_latency_ms(headers)
    metadata = {
        "abstained": abstained,
        "route": route,
        "model": model,
        "latency_ms": latency_ms,
        "request_chars": request_chars,
        "criteria_chars": criteria_chars,
    }
    if next_hop.get("abstention") == "abstained" or (
        halt_on_model_abstain and abstained
    ):
        return HopDecision(probabilities={}, stop_score=1.0, **metadata)
    stop_answer = answers.get("stop")
    if not isinstance(stop_answer, dict):
        raise ContextSearchError("laya-router response missing answers.stop object")

    raw_probs = next_hop.get("probabilities")
    if not isinstance(raw_probs, dict):
        raise ContextSearchError("laya-router answers.next_hop missing probabilities object")
    probabilities = {}
    for edge_key, prob in raw_probs.items():
        real_edge_id = alias_to_edge.get(edge_key)
        if real_edge_id is None:
            continue
        probabilities[real_edge_id] = _finite_number(
            prob,
            f"answers.next_hop.probabilities[{edge_key!r}]",
            error_type=ContextSearchError,
        )

    if "noul" in stop_answer and stop_answer["noul"] is not None:
        stop_score = _finite_number(stop_answer["noul"], "answers.stop.noul", error_type=ContextSearchError)
    else:
        stop_probs = stop_answer.get("probabilities")
        if not isinstance(stop_probs, dict) or "true" not in stop_probs:
            raise ContextSearchError("laya-router answers.stop missing noul and probabilities.true")
        stop_score = _finite_number(
            stop_probs["true"],
            "answers.stop.probabilities.true",
            error_type=ContextSearchError,
        )

    return HopDecision(probabilities=probabilities, stop_score=stop_score, **metadata)
