"""Laya HTTP adapter for System One hop choice."""

from __future__ import annotations

import http.client
import json
import math
import os
from typing import Any
from urllib.parse import urlsplit

from episodic.model.adjacency import MemoryGraph
from episodic.search.context import ContextSearchError, HopDecision, IncidentChoice

_NEXT_HOP_INSTRUCTIONS = "Select the most relevant incident edge to traverse next for the question."
_STOP_INSTRUCTIONS = "Is the context gathered at this node already sufficient to stop traversing?"
_MAX_STATE_CHARS = 45_000
_MAX_QUESTION_CHARS = 2_000
_MAX_TYPE_CHARS = 128
_MAX_LABEL_CHARS = 512
_MAX_PATH_CHARS = 512
_MAX_LOCATOR_CHARS = 512
_MAX_CRITERION_CHARS = 1_024


class LayaSystemOneAdapter:
    """SystemOneAdapter backed by a stateless laya-router /v1/systemone endpoint."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8000",
        *,
        api_key: str | None = None,
        graph: MemoryGraph | None = None,
        timeout: float = 5.0,
        model: str | None = None,
        min_confidence: float | None = None,
        max_len: int | None = None,
        head_max_len: int | None = None,
        task: str | None = None,
        lang: str | None = None,
        lang_guess: str | None = None,
    ) -> None:
        if not isinstance(base_url, str):
            raise ValueError("base_url must be a string")
        parsed = urlsplit(base_url.strip())
        if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
            raise ValueError("base_url must be an http or https URL with a host")
        if parsed.query or parsed.fragment:
            raise ValueError("base_url must not include query parameters or fragments")
        port = parsed.port
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be a finite positive number")
        cleaned_key = _optional_str(api_key, "api_key")
        if cleaned_key is not None and any(ch in cleaned_key for ch in ("\r", "\n")):
            raise ValueError("api_key must not contain newlines")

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
        self._timeout = float(timeout)
        self._api_key = cleaned_key
        self._graph = graph
        self._controls = controls
        self._conn: http.client.HTTPConnection | None = None

    @classmethod
    def from_env(
        cls,
        *,
        graph: MemoryGraph | None = None,
        **overrides: Any,
    ) -> LayaSystemOneAdapter:
        kwargs: dict[str, Any] = {
            "base_url": os.environ.get("EPISODIC_LAYA_URL", "http://127.0.0.1:8000"),
            "api_key": os.environ.get("EPISODIC_LAYA_API_KEY"),
            "model": os.environ.get("EPISODIC_LAYA_MODEL"),
            "graph": graph,
        }
        if "timeout" not in overrides:
            raw_timeout = os.environ.get("EPISODIC_LAYA_TIMEOUT")
            if raw_timeout is None:
                kwargs["timeout"] = 5.0
            else:
                try:
                    kwargs["timeout"] = float(raw_timeout)
                except ValueError as exc:
                    raise ValueError("EPISODIC_LAYA_TIMEOUT must be a finite positive float") from exc
        kwargs.update(overrides)
        return cls(**kwargs)

    def choose(
        self,
        node_id: str,
        question: str,
        choices: tuple[IncidentChoice, ...],
    ) -> HopDecision:
        inside_choices = [choice for choice in choices if choice.inside]
        if not inside_choices:
            return HopDecision(probabilities={}, stop_score=1.0)

        body = _build_payload(
            node_id,
            question,
            inside_choices,
            graph=self._graph,
            controls=self._controls,
        )
        data = self._post_json(body)
        return _parse_response(data, {choice.edge_id for choice in inside_choices})

    def _open_connection(self) -> http.client.HTTPConnection:
        if self._scheme == "https":
            return http.client.HTTPSConnection(self._host, self._port, timeout=self._timeout)
        return http.client.HTTPConnection(self._host, self._port, timeout=self._timeout)

    def _post_json(self, body: bytes) -> object:
        headers = {"Content-Type": "application/json"}
        if self._api_key is not None:
            headers["Authorization"] = f"Bearer {self._api_key}"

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
                if response.will_close:
                    self.close()
                break
            except TimeoutError as exc:
                self.close()
                raise ContextSearchError("laya-router request timed out") from exc
            except (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError) as exc:
                self.close()
                if reused and attempt == 0:
                    continue
                raise ContextSearchError(f"laya-router connection error: {exc}") from exc
            except (http.client.HTTPException, OSError) as exc:
                self.close()
                raise ContextSearchError(f"laya-router transport error: {exc}") from exc

        if status < 200 or status >= 300:
            self.close()
            raise ContextSearchError(f"laya-router returned HTTP {status} {reason}")

        try:
            return json.loads(raw_response.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self.close()
            raise ContextSearchError("laya-router returned invalid JSON") from exc

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def __enter__(self) -> LayaSystemOneAdapter:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()


def _optional_str(value: str | None, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string or None")
    return value.strip() or None


def _optional_confidence(value: float | None) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("min_confidence must be a finite number in [0.0, 1.0]")
    number = float(value)
    if not math.isfinite(number) or not (0.0 <= number <= 1.0):
        raise ValueError("min_confidence must be a finite number in [0.0, 1.0]")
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
    if other is None:
        return _clip(f"{choice.direction} {choice.edge_type} -> {choice.other_id}", _MAX_CRITERION_CHARS)
    other_type = _clip(other.type, _MAX_TYPE_CHARS)
    other_label = _clip(other.label, _MAX_LABEL_CHARS)
    other_path = _clip(other.provenance_ref.source_path, _MAX_PATH_CHARS)
    suffix = f" ({other_path})" if other_path else ""
    return _clip(f"{choice.direction} {choice.edge_type} -> {other_type} {other_label}{suffix}", _MAX_CRITERION_CHARS)


def _build_state(node_id: str, question: str, graph: MemoryGraph | None) -> dict[str, object]:
    current_node: dict[str, object] = {"id": node_id}
    node = graph.nodes.get(node_id) if graph is not None else None
    if node is not None:
        current_node["type"] = _clip(node.type, _MAX_TYPE_CHARS)
        current_node["label"] = _clip(node.label, _MAX_LABEL_CHARS)
        current_node["source_path"] = _clip(node.provenance_ref.source_path, _MAX_PATH_CHARS)
        if node.provenance_ref.locator:
            current_node["locator"] = _clip(node.provenance_ref.locator, _MAX_LOCATOR_CHARS)
    state: dict[str, object] = {
        "question": _clip(question, _MAX_QUESTION_CHARS),
        "current_node": current_node,
    }
    while len(json.dumps(state)) > _MAX_STATE_CHARS:
        candidates: list[tuple[dict[str, object], str, str]] = [
            (state, "question", str(state["question"])),
        ]
        for key, value in current_node.items():
            if isinstance(value, str):
                candidates.append((current_node, key, value))
        target, key, longest = max(candidates, key=lambda item: len(item[2]))
        if len(longest) <= 16:
            break
        target[key] = _clip(longest, max(16, len(longest) // 2))
    return state


def _build_payload(
    node_id: str,
    question: str,
    inside_choices: list[IncidentChoice],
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
                "criteria": {choice.edge_id: _format_choice(choice, graph) for choice in inside_choices},
            },
            "stop": {
                "type": "noul",
                "instructions": _STOP_INSTRUCTIONS,
            },
        },
    }
    if controls:
        payload.update(controls)
    return json.dumps(payload).encode("utf-8")


def _finite_float(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ContextSearchError(f"laya-router field {field} must be numeric")
    number = float(value)
    if not math.isfinite(number):
        raise ContextSearchError(f"laya-router field {field} must be finite")
    return number


def _parse_response(data: object, offered_ids: set[str]) -> HopDecision:
    if not isinstance(data, dict):
        raise ContextSearchError("laya-router response must be a JSON object")
    answers = data.get("answers")
    if not isinstance(answers, dict):
        raise ContextSearchError("laya-router response missing answers object")
    next_hop = answers.get("next_hop")
    if not isinstance(next_hop, dict):
        raise ContextSearchError("laya-router response missing answers.next_hop object")
    if next_hop.get("abstain") is True or next_hop.get("abstention") == "abstained":
        return HopDecision(probabilities={}, stop_score=1.0)
    stop_answer = answers.get("stop")
    if not isinstance(stop_answer, dict):
        raise ContextSearchError("laya-router response missing answers.stop object")

    raw_probs = next_hop.get("probabilities")
    if not isinstance(raw_probs, dict):
        raise ContextSearchError("laya-router answers.next_hop missing probabilities object")
    probabilities = {
        edge_key: _finite_float(prob, f"answers.next_hop.probabilities[{edge_key!r}]")
        for edge_key, prob in raw_probs.items()
        if edge_key in offered_ids
    }

    if "noul" in stop_answer and stop_answer["noul"] is not None:
        stop_score = _finite_float(stop_answer["noul"], "answers.stop.noul")
    else:
        stop_probs = stop_answer.get("probabilities")
        if not isinstance(stop_probs, dict) or "true" not in stop_probs:
            raise ContextSearchError("laya-router answers.stop missing noul and probabilities.true")
        stop_score = _finite_float(stop_probs["true"], "answers.stop.probabilities.true")

    return HopDecision(probabilities=probabilities, stop_score=stop_score)
