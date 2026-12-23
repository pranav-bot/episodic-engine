"""Laya HTTP adapter for System One hop choice."""

from __future__ import annotations

import http.client
import json
import math
from urllib.parse import urlsplit

from episodic.search.context import ContextSearchError, HopDecision, IncidentChoice

_NEXT_HOP_INSTRUCTIONS = "Select the most relevant incident edge to traverse next for the question."
_STOP_INSTRUCTIONS = "Is the context gathered at this node already sufficient to stop traversing?"


class LayaSystemOneAdapter:
    """SystemOneAdapter backed by a stateless laya-router /v1/systemone endpoint."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8000",
        *,
        api_key: str | None = None,
        timeout: float = 5.0,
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
        if api_key is not None and not isinstance(api_key, str):
            raise ValueError("api_key must be a string or None")

        self._scheme = parsed.scheme
        self._host = parsed.hostname
        self._port = port
        self._path = f"{parsed.path.rstrip('/')}/v1/systemone"
        self._timeout = float(timeout)
        stripped_key = api_key.strip() if api_key is not None else ""
        if any(ch in stripped_key for ch in ("\r", "\n")):
            raise ValueError("api_key must not contain newlines")
        self._api_key = stripped_key or None
        self._conn: http.client.HTTPConnection | None = None

    def choose(
        self,
        node_id: str,
        question: str,
        choices: tuple[IncidentChoice, ...],
    ) -> HopDecision:
        inside_choices = [choice for choice in choices if choice.inside]
        if not inside_choices:
            return HopDecision(probabilities={}, stop_score=1.0)

        body = _build_payload(node_id, question, inside_choices)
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


def _build_payload(node_id: str, question: str, inside_choices: list[IncidentChoice]) -> bytes:
    payload = {
        "state": {
            "question": question,
            "current_node": {"id": node_id},
        },
        "questions": {
            "next_hop": {
                "type": "choice",
                "instructions": _NEXT_HOP_INSTRUCTIONS,
                "criteria": {
                    choice.edge_id: f"{choice.direction} {choice.edge_type} -> {choice.other_id}"
                    for choice in inside_choices
                },
            },
            "stop": {
                "type": "noul",
                "instructions": _STOP_INSTRUCTIONS,
            },
        },
    }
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
