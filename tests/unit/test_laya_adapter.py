from __future__ import annotations

import gc
import http.client
import json
import os
import re
import socket
import time
import warnings
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest


class _QuietThreadingHTTPServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        return

from episodic.model import Edge, HotNode, MemoryGraph, Provenance, edge_id, node_id
from episodic.search import (
    ContextSearchError,
    IncidentChoice,
    LayaSystemOneAdapter,
    context_search,
)


def make_node(name: str) -> HotNode:
    return HotNode(node_id("symbol", "src/app.py", name), "symbol", name, Provenance("src/app.py", name))


def link(graph: MemoryGraph, source: HotNode, target: HotNode, kind: str) -> str:
    eid = edge_id(source.id, target.id, kind)
    graph.add_edge(Edge(eid, kind, source.id, target.id))
    return eid


def make_two_node_graph() -> tuple[MemoryGraph, HotNode, HotNode, str]:
    graph = MemoryGraph()
    root = graph.add_node(make_node("root"))
    child = graph.add_node(make_node("child"))
    eid = link(graph, root, child, "contains")
    return graph, root, child, eid


def stop_response(eid: str, *, edge_prob: float = 0.1, stop_noul: float = 0.9):
    def respond(req, _handler):
        criteria = req["body"]["questions"]["next_hop"]["criteria"]
        key = next(iter(criteria), eid)
        return (
            200,
            {"answers": {"next_hop": {"probabilities": {key: edge_prob}}, "stop": {"noul": stop_noul}}},
            False,
        )

    return respond


class RecordingLayaServer:
    def __init__(self, handler_fn):
        self._handler_fn = handler_fn
        self.requests: list[dict] = []
        self.connection_count = 0
        self._seen_clients: set[tuple[str, int]] = set()
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                return

            def do_POST(self):
                if self.client_address not in server._seen_clients:
                    server._seen_clients.add(self.client_address)
                    server.connection_count += 1
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(length)
                parsed_body = json.loads(raw_body.decode("utf-8"))
                req = {
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": parsed_body,
                    "raw_text": raw_body.decode("utf-8"),
                    "call_index": len(server.requests),
                }
                server.requests.append(req)
                result = server._handler_fn(req, self)
                status, payload, close_conn = result[:3]
                extra_headers = result[3] if len(result) > 3 else None
                if status is None:
                    self.close_connection = True
                    return
                if isinstance(payload, (dict, list)):
                    raw_resp = json.dumps(payload).encode("utf-8")
                elif isinstance(payload, str):
                    raw_resp = payload.encode("utf-8")
                else:
                    raw_resp = payload
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw_resp)))
                if extra_headers:
                    if isinstance(extra_headers, dict):
                        extra_header_items = list(extra_headers.items())
                    else:
                        extra_header_items = list(extra_headers)
                    for header_name, header_value in extra_header_items:
                        self.send_header(header_name, header_value)
                if close_conn:
                    self.send_header("Connection", "close")
                    self.close_connection = True
                try:
                    self.end_headers()
                    self.wfile.write(raw_resp)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    self.close_connection = True

        self._httpd = _QuietThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = Thread(
            target=self._httpd.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=False,
        )

    @property
    def base_url(self) -> str:
        host, port = self._httpd.server_address
        return f"http://{host}:{port}"

    def __enter__(self) -> RecordingLayaServer:
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self._httpd.shutdown()
        self._thread.join(timeout=5.0)
        self._httpd.server_close()


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "   ",
        "127.0.0.1:8000",
        "ftp://127.0.0.1:8000",
        "http://",
        "http:///v1",
        "http://127.0.0.1:99999",
        "http://127.0.0.1:abc",
        "http://127.0.0.1:8000?foo=bar",
        "http://127.0.0.1:8000#frag",
        "http://user:pass@127.0.0.1:8000",
        "http://127.0.0.1:0",
        "http://127.0.0.1:8000/bad path",
    ],
)
def test_init_rejects_invalid_base_url(bad_url):
    with pytest.raises(ValueError):
        LayaSystemOneAdapter(bad_url)


@pytest.mark.parametrize("bad_timeout", [0, 0.0, -1.0, float("nan"), float("inf"), float("-inf"), True, False, "1"])
def test_init_rejects_invalid_timeout(bad_timeout):
    with pytest.raises(ValueError):
        LayaSystemOneAdapter("http://127.0.0.1:8000", timeout=bad_timeout)


def test_init_defaults_https_and_rejects_multiline_api_key():
    with LayaSystemOneAdapter() as default_adapter:
        assert default_adapter._timeout == 4.0
    with LayaSystemOneAdapter("https://laya.example.com/proxy/") as https_adapter:
        assert https_adapter is not None
    for bad_key in ("bad\nkey", "bad\rkey", "bad\x00key", "tokén-🚀"):
        with pytest.raises(ValueError):
            LayaSystemOneAdapter(api_key=bad_key)


def test_zero_inside_choices_skips_http_call_and_records_boundary():
    graph = MemoryGraph()
    root = graph.add_node(make_node("root"))
    outside = graph.add_node(make_node("outside"))
    link(graph, root, outside, "calls")

    with RecordingLayaServer(lambda req, handler: (500, {}, False)) as server:
        with LayaSystemOneAdapter(server.base_url) as adapter:
            package = context_search(graph, root.id, "where is root", adapter=adapter)

    assert len(server.requests) == 0
    assert package.model_call_count == 0
    assert [n.id for n in package.nodes] == [root.id]
    assert [(e.type, e.outside_id) for e in package.boundary_edges] == [("calls", outside.id)]


def test_algorithmic_walk_skips_adapter_http_calls():
    graph, root, _child, _eid = make_two_node_graph()

    with RecordingLayaServer(lambda req, handler: (500, {}, False)) as server:
        with LayaSystemOneAdapter(server.base_url) as adapter:
            package = context_search(graph, root.id, "goal", strategy="algorithmic_walk", adapter=adapter)

    assert server.requests == []
    assert package.strategy == "algorithmic_walk"
    assert package.model_call_count == 0


def test_hop_selection_request_contract_keepalive_and_close():
    graph = MemoryGraph()
    parent = graph.add_node(make_node("parent"))
    root = graph.add_node(make_node("root"))
    child = graph.add_node(make_node("child"))
    distractor = graph.add_node(make_node("distractor"))
    grandchild = graph.add_node(make_node("grandchild"))
    outside = graph.add_node(make_node("outside"))

    parent_to_root = link(graph, parent, root, "contains")
    root_to_child = link(graph, root, child, "contains")
    root_to_distractor = link(graph, root, distractor, "contains")
    child_to_grandchild = link(graph, child, grandchild, "contains")
    root_to_outside = link(graph, root, outside, "calls")

    def respond(req, handler):
        node = req["body"]["state"]["current_node"]["id"]
        criteria = req["body"]["questions"]["next_hop"]["criteria"]

        def score(preferred: str) -> dict[str, float]:
            return {key: (0.9 if preferred in text else 0.05) for key, text in criteria.items()}

        if node == root.id:
            probs = score(child.id)
            stop = 0.2
        elif node == child.id:
            probs = score(grandchild.id)
            stop = 0.2
        else:
            probs = {key: 0.1 for key in criteria}
            stop = 0.8
        return (
            200,
            {
                "answers": {
                    "next_hop": {"probabilities": probs},
                    "stop": {"noul": stop, "probabilities": {"true": stop, "false": 1.0 - stop}},
                }
            },
            False,
        )

    with RecordingLayaServer(respond) as server:
        adapter = LayaSystemOneAdapter(f"{server.base_url}/proxy/")
        package = context_search(graph, root.id, "find grandchild", adapter=adapter)
        assert server.connection_count == 1
        adapter.close()
        adapter.close()  # idempotent
        context_search(graph, root.id, "find grandchild", adapter=adapter)
        assert server.connection_count == 2
        adapter.close()

    assert package.strategy == "system_one_hop_choice"
    assert {n.id for n in package.nodes} == {root.id, child.id, grandchild.id}
    assert [(e.type, e.inside_id, e.outside_id) for e in package.boundary_edges] == [
        ("calls", root.id, outside.id),
        ("contains", root.id, parent.id),
    ]
    assert package.model_call_count == 2
    assert len(server.requests) == 4

    first = server.requests[0]
    assert first["path"] == "/proxy/v1/systemone"
    assert first["headers"]["content-type"] == "application/json"
    assert set(first["body"]) == {"state", "questions"}
    assert first["body"]["state"] == {"question": "find grandchild", "current_node": {"id": root.id}}
    assert first["body"]["questions"]["next_hop"]["type"] == "choice"
    assert first["body"]["questions"]["next_hop"]["instructions"].startswith("Select the most relevant")
    assert first["body"]["questions"]["next_hop"]["criteria"].keys() == {"1", "2"}
    assert root_to_child not in first["body"]["questions"]["next_hop"]["criteria"]
    assert child.id in "".join(first["body"]["questions"]["next_hop"]["criteria"].values())
    assert distractor.id in "".join(first["body"]["questions"]["next_hop"]["criteria"].values())
    assert first["body"]["questions"]["stop"] == {
        "type": "noul",
        "instructions": "Should traversal stop now because current_node already answers the question?",
    }
    all_criteria_text = "\n".join(
        text for req in server.requests for text in req["body"]["questions"]["next_hop"]["criteria"].values()
    )
    assert parent.id not in all_criteria_text
    assert outside.id not in all_criteria_text


@pytest.mark.parametrize(
    ("api_key", "expected_auth"),
    [
        ("  secret-token  ", "Bearer secret-token"),
        (None, None),
        ("   ", None),
    ],
)
def test_authorization_header_handling(api_key, expected_auth):
    graph, root, _child, eid = make_two_node_graph()

    with RecordingLayaServer(stop_response(eid)) as server:
        with LayaSystemOneAdapter(server.base_url, api_key=api_key) as adapter:
            context_search(graph, root.id, "goal", adapter=adapter)

    assert len(server.requests) == 1
    assert server.requests[0]["headers"].get("authorization") == expected_auth


@pytest.mark.parametrize(
    "next_hop_payload",
    [
        {"abstention": "abstained", "probabilities": {}},
        {"abstention": "abstained"},
    ],
)
def test_confidence_gate_abstention_halts_branch_expansion(next_hop_payload):
    graph, root, child, _eid = make_two_node_graph()

    def respond(req, handler):
        alias = next(iter(req["body"]["questions"]["next_hop"]["criteria"]))
        hop = dict(next_hop_payload)
        hop["probabilities"] = {alias: 0.99}
        return (200, {"answers": {"next_hop": hop, "stop": {"noul": 0.0}}}, False)

    with RecordingLayaServer(respond) as server:
        with LayaSystemOneAdapter(server.base_url) as adapter:
            package = context_search(graph, root.id, "goal", adapter=adapter)

    assert [n.id for n in package.nodes] == [root.id]
    assert child.id not in {n.id for n in package.nodes}
    assert package.interior_edges == ()
    assert package.model_call_count == 1


def test_conformal_abstain_continues_unless_opted_in():
    graph, root, child, _eid = make_two_node_graph()

    def respond(req, handler):
        criteria = req["body"]["questions"]["next_hop"]["criteria"]
        alias = next(iter(criteria))
        node = req["body"]["state"]["current_node"].get("id")
        if node == root.id:
            return (
                200,
                {
                    "answers": {
                        "next_hop": {"probabilities": {alias: 0.9}, "abstain": True},
                        "stop": {"noul": 0.1},
                    }
                },
                False,
            )
        return (
            200,
            {"answers": {"next_hop": {"probabilities": {alias: 0.05}}, "stop": {"noul": 0.95}}},
            False,
        )

    with RecordingLayaServer(respond) as server:
        with LayaSystemOneAdapter(server.base_url) as adapter:
            continued = context_search(graph, root.id, "goal", adapter=adapter)
        with LayaSystemOneAdapter(server.base_url, halt_on_model_abstain=True) as strict:
            halted = context_search(graph, root.id, "goal", adapter=strict)

    assert {n.id for n in continued.nodes} == {root.id, child.id}
    assert [n.id for n in halted.nodes] == [root.id]


def test_stop_abstain_true_with_valid_noul_does_not_block_traversal():
    graph, root, child, eid = make_two_node_graph()

    def respond(req, handler):
        node = req["body"]["state"]["current_node"]["id"]
        if node == root.id:
            criteria = req["body"]["questions"]["next_hop"]["criteria"]
            alias = next(iter(criteria))
            return (
                200,
                {
                    "answers": {
                        "next_hop": {"probabilities": {alias: 0.8}, "abstain": False, "abstention": "none"},
                        "stop": {"noul": 0.1, "abstain": True, "abstention": "abstained"},
                    }
                },
                False,
            )
        return (
            200,
            {
                "answers": {
                    "next_hop": {
                        "probabilities": {
                            next(iter(req["body"]["questions"]["next_hop"]["criteria"])): 0.1
                        }
                    },
                    "stop": {"noul": 0.9, "abstain": True},
                }
            },
            False,
        )

    with RecordingLayaServer(respond) as server:
        with LayaSystemOneAdapter(server.base_url) as adapter:
            package = context_search(graph, root.id, "goal", adapter=adapter)

    assert {n.id for n in package.nodes} == {root.id, child.id}
    assert package.model_call_count == 1


@pytest.mark.parametrize(
    "stop_payload",
    [
        {"noul": 0.2},  # strict minimal response shape: only noul, no extra keys
        {"noul": 0.0},  # zero noul must not be treated as falsy/missing
        {"probabilities": {"true": 0.2, "false": 0.8}},  # fallback when noul is absent
    ],
)
def test_strict_and_fallback_stop_shapes_and_unoffered_edge_filtering(stop_payload):
    graph, root, child, eid = make_two_node_graph()

    def respond(req, handler):
        node = req["body"]["state"]["current_node"]["id"]
        if node == root.id:
            criteria = req["body"]["questions"]["next_hop"]["criteria"]
            alias = next(iter(criteria))
            return (
                200,
                {
                    "answers": {
                        "next_hop": {"probabilities": {alias: 0.9, "invented_edge": 0.99}},
                        "stop": stop_payload,
                    }
                },
                False,
            )
        return stop_response(eid, edge_prob=0.05, stop_noul=0.95)(req, handler)

    with RecordingLayaServer(respond) as server:
        with LayaSystemOneAdapter(server.base_url) as adapter:
            package = context_search(graph, root.id, "goal", adapter=adapter)

    assert {n.id for n in package.nodes} == {root.id, child.id}
    assert len(package.interior_edges) == 1
    assert package.interior_edges[0].target_id == child.id


def test_keepalive_remote_disconnected_reconnects_once():
    graph = MemoryGraph()
    root = graph.add_node(make_node("root"))
    child = graph.add_node(make_node("child"))
    grandchild = graph.add_node(make_node("grandchild"))
    link(graph, root, child, "contains")
    link(graph, child, grandchild, "contains")

    def respond(req, handler):
        if req["call_index"] == 0:
            alias = next(iter(req["body"]["questions"]["next_hop"]["criteria"]))
            return (
                200,
                {"answers": {"next_hop": {"probabilities": {alias: 0.9}}, "stop": {"noul": 0.1}}},
                False,
            )
        if req["call_index"] == 1:
            return (None, b"", True)
        alias = next(iter(req["body"]["questions"]["next_hop"]["criteria"]))
        return (
            200,
            {"answers": {"next_hop": {"probabilities": {alias: 0.05}}, "stop": {"noul": 0.95}}},
            False,
        )

    with RecordingLayaServer(respond) as server:
        with LayaSystemOneAdapter(server.base_url) as adapter:
            package = context_search(graph, root.id, "goal", adapter=adapter)

    assert {n.id for n in package.nodes} == {root.id, child.id}
    assert package.model_call_count == 2
    assert server.connection_count == 2
    assert len(server.requests) == 3


def test_fresh_connection_remote_disconnected_does_not_retry():
    graph, root, _child, _eid = make_two_node_graph()

    with RecordingLayaServer(lambda req, handler: (None, b"", True)) as server:
        with LayaSystemOneAdapter(server.base_url) as adapter:
            with pytest.raises(ContextSearchError):
                context_search(graph, root.id, "goal", adapter=adapter)

    assert len(server.requests) == 1
    assert server.connection_count == 1


def test_unclosed_adapter_drops_socket_without_resource_warning():
    graph, root, _child, eid = make_two_node_graph()

    def run_inline(url: str):
        return context_search(graph, root.id, "goal", adapter=LayaSystemOneAdapter(url))

    with RecordingLayaServer(stop_response(eid)) as server:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", ResourceWarning)
            package = run_inline(server.base_url)
            gc.collect()

    assert [n.id for n in package.nodes] == [root.id]
    assert [w for w in caught if issubclass(w.category, ResourceWarning)] == []


def test_shared_adapter_handles_concurrent_searches_safely():
    graph, root, child, eid = make_two_node_graph()

    def respond(req, handler):
        time.sleep(0.03)
        node = req["body"]["state"]["current_node"]["id"]
        if node == root.id:
            return stop_response(eid, edge_prob=0.9, stop_noul=0.1)(req, handler)
        return stop_response(eid)(req, handler)

    with RecordingLayaServer(respond) as server:
        with LayaSystemOneAdapter(server.base_url, timeout=2.0) as adapter:
            with ThreadPoolExecutor(max_workers=4) as pool:
                packages = list(
                    pool.map(lambda i: context_search(graph, root.id, f"goal {i}", adapter=adapter), range(4))
                )

    assert len(packages) == 4
    assert all({n.id for n in pkg.nodes} == {root.id, child.id} for pkg in packages)


def test_self_loop_is_not_offered_to_system_one():
    graph = MemoryGraph()
    root = graph.add_node(make_node("root"))
    link(graph, root, root, "calls")

    with RecordingLayaServer(lambda req, handler: (200, {}, False)) as server:
        with LayaSystemOneAdapter(server.base_url) as adapter:
            package = context_search(graph, root.id, "recursive call", adapter=adapter)

    assert server.requests == []
    assert package.strategy == "system_one_hop_choice"
    assert [n.id for n in package.nodes] == [root.id]
    assert package.interior_edges == ()
    assert package.model_call_count == 0


@pytest.mark.parametrize("status", [401, 408, 413, 422, 500, 503])
def test_http_error_statuses_raise_without_retry_or_fallback(status):
    graph, root, _child, _eid = make_two_node_graph()

    with RecordingLayaServer(lambda req, handler: (status, {"detail": "err"}, False)) as server:
        with LayaSystemOneAdapter(server.base_url) as adapter:
            with pytest.raises(ContextSearchError):
                context_search(graph, root.id, "goal", adapter=adapter)

    assert len(server.requests) == 1


@pytest.mark.parametrize(
    "raw_payload",
    [
        "not valid json{",
        "[]",
        "{}",
        json.dumps({"answers": []}),
        json.dumps({"answers": {"stop": {"noul": 0.5}}}),
        json.dumps({"answers": {"next_hop": {"probabilities": {}}}}),
        json.dumps({"answers": {"next_hop": {}, "stop": {"noul": 0.5}}}),
        json.dumps({"answers": {"next_hop": {"probabilities": []}, "stop": {"noul": 0.5}}}),
        json.dumps({"answers": {"next_hop": {"probabilities": {"__eid__": True}}, "stop": {"noul": 0.5}}}),
        json.dumps({"answers": {"next_hop": {"probabilities": {"__eid__": "0.9"}}, "stop": {"noul": 0.5}}}),
        '{"answers": {"next_hop": {"probabilities": {"__eid__": NaN}}, "stop": {"noul": 0.5}}}',
        '{"answers": {"next_hop": {"probabilities": {"__eid__": Infinity}}, "stop": {"noul": 0.5}}}',
        json.dumps({"answers": {"next_hop": {"probabilities": {"__eid__": 0.5}}, "stop": {}}}),
        json.dumps({"answers": {"next_hop": {"probabilities": {"__eid__": 0.5}}, "stop": {"noul": True}}}),
        json.dumps({"answers": {"next_hop": {"probabilities": {"__eid__": 0.5}}, "stop": {"noul": "0.5"}}}),
        '{"answers": {"next_hop": {"probabilities": {"__eid__": 0.5}}, "stop": {"noul": NaN}}}',
        json.dumps({"answers": {"next_hop": {"probabilities": {"__eid__": 0.5}}, "stop": {"probabilities": {}}}}),
        json.dumps(
            {"answers": {"next_hop": {"probabilities": {"__eid__": 0.5}}, "stop": {"probabilities": {"true": False}}}}
        ),
    ],
)
def test_malformed_json_and_invalid_fields_raise_context_search_error(raw_payload):
    graph, root, _child, _eid = make_two_node_graph()
    body = raw_payload.replace("__eid__", "1")

    with RecordingLayaServer(lambda req, handler: (200, body, False)) as server:
        with LayaSystemOneAdapter(server.base_url) as adapter:
            with pytest.raises(ContextSearchError):
                context_search(graph, root.id, "goal", adapter=adapter)


def test_timeout_raises_context_search_error_without_retry():
    graph, root, _child, eid = make_two_node_graph()

    def slow_respond(req, handler):
        time.sleep(0.2)
        return stop_response(eid, edge_prob=0.9, stop_noul=0.1)(req, handler)

    with RecordingLayaServer(slow_respond) as server:
        with LayaSystemOneAdapter(server.base_url, timeout=0.05) as adapter:
            with pytest.raises(ContextSearchError):
                context_search(graph, root.id, "goal", adapter=adapter)

    assert len(server.requests) == 1


def test_unreachable_port_raises_context_search_error():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    _, closed_port = sock.getsockname()
    sock.close()

    graph, root, _child, _eid = make_two_node_graph()

    with LayaSystemOneAdapter(f"http://127.0.0.1:{closed_port}") as adapter:
        with pytest.raises(ContextSearchError):
            context_search(graph, root.id, "goal", adapter=adapter)


def test_graph_enrichment_uses_hot_fields_only_and_never_reads_payloads(monkeypatch):
    graph = MemoryGraph()
    root = graph.add_node(
        HotNode(
            node_id("symbol", "src/auth.py", "verify_token"),
            "symbol",
            "verify_token",
            Provenance("src/auth.py", "L10-L20"),
        )
    )
    child = graph.add_node(
        HotNode(
            node_id("file", "src/tokens.py", "tokens.py"),
            "file",
            "tokens.py",
            Provenance("src/tokens.py", None),
        )
    )
    eid = link(graph, root, child, "contains")
    graph.put_payload(root.id, b"SECRET_COLD_ROOT_BODY")
    graph.put_payload(child.id, b"SECRET_COLD_CHILD_BODY")

    def fail_get_payload(_node_id: str) -> bytes:
        raise AssertionError("get_payload must not be called")

    monkeypatch.setattr(graph, "get_payload", fail_get_payload)

    def respond(req, handler):
        label = req["body"]["state"]["current_node"]["label"]
        alias = next(iter(req["body"]["questions"]["next_hop"]["criteria"]))
        if label == "verify_token":
            return (
                200,
                {"answers": {"next_hop": {"probabilities": {alias: 0.9}}, "stop": {"noul": 0.1}}},
                False,
            )
        return (
            200,
            {"answers": {"next_hop": {"probabilities": {alias: 0.05}}, "stop": {"noul": 0.95}}},
            False,
        )

    with RecordingLayaServer(respond) as server:
        with LayaSystemOneAdapter(server.base_url, graph=graph) as adapter:
            package = context_search(graph, root.id, "find token logic", adapter=adapter)

    assert {n.id for n in package.nodes} == {root.id, child.id}
    assert len(server.requests) == 1

    first_body = server.requests[0]["body"]
    assert "id" not in first_body["state"]["current_node"]
    assert first_body["state"]["current_node"] == {
        "type": "symbol",
        "label": "verify_token",
        "source_path": "src/auth.py",
        "locator": "L10-L20",
    }
    assert first_body["questions"]["next_hop"]["criteria"] == {
        "1": "file tokens.py at src/tokens.py (out contains)",
    }

    serialized_requests = json.dumps([req["body"] for req in server.requests])
    assert "SECRET_COLD" not in serialized_requests


def test_bind_graph_enriches_criteria_and_state_with_labels_and_paths():
    graph = MemoryGraph()
    root = graph.add_node(
        HotNode(
            node_id("directory", "src", "src"),
            "directory",
            "src",
            Provenance("src", None),
        )
    )
    child = graph.add_node(
        HotNode(
            node_id("file", "src/auth.py", "auth.py"),
            "file",
            "auth.py",
            Provenance("src/auth.py", None),
        )
    )
    link(graph, root, child, "contains")

    def respond(req, handler):
        alias = next(iter(req["body"]["questions"]["next_hop"]["criteria"]))
        return (
            200,
            {"answers": {"next_hop": {"probabilities": {alias: 0.9}}, "stop": {"noul": 0.1}}},
            False,
        )

    with RecordingLayaServer(respond) as server:
        with LayaSystemOneAdapter(server.base_url) as adapter:
            adapter.bind_graph(graph)
            context_search(graph, root.id, "where is auth", adapter=adapter)

    body = server.requests[0]["body"]
    assert body["state"]["current_node"] == {
        "type": "directory",
        "label": "src",
        "source_path": "src",
    }
    criteria = body["questions"]["next_hop"]["criteria"]
    assert criteria == {"1": "file auth.py at src/auth.py (out contains)"}
    assert child.id not in json.dumps(body)
    assert re.search(r"[0-9a-f]{64}", json.dumps(body)) is None


def test_graph_enrichment_falls_back_when_node_missing_from_graph():
    search_graph = MemoryGraph()
    root = search_graph.add_node(make_node("root"))
    child = search_graph.add_node(make_node("child"))
    eid = link(search_graph, root, child, "contains")

    partial_graph = MemoryGraph()
    partial_graph.add_node(root)

    def respond(req, handler):
        alias = next(iter(req["body"]["questions"]["next_hop"]["criteria"]))
        return (
            200,
            {"answers": {"next_hop": {"probabilities": {alias: 0.1}}, "stop": {"noul": 0.9}}},
            False,
        )

    with RecordingLayaServer(respond) as server:
        with LayaSystemOneAdapter(server.base_url, graph=partial_graph) as adapter:
            context_search(search_graph, root.id, "goal", adapter=adapter)

    body = server.requests[0]["body"]
    assert "id" not in body["state"]["current_node"]
    assert body["state"]["current_node"]["label"] == "root"
    assert body["questions"]["next_hop"]["criteria"] == {"1": f"out contains -> {child.id}"}


@pytest.mark.parametrize("fill", ["x", "😀"])
def test_huge_hot_fields_and_question_bound_serialized_state_below_50000_chars(fill):
    huge = fill * 65_000
    graph = MemoryGraph()
    root = graph.add_node(
        HotNode(
            node_id("symbol", huge, "root"),
            "symbol",
            huge,
            Provenance(huge, huge),
        )
    )
    child = graph.add_node(
        HotNode(
            node_id("file", huge, "child"),
            "file",
            huge,
            Provenance(huge, None),
        )
    )
    eid = link(graph, root, child, "contains")

    def respond(req, handler):
        alias = next(iter(req["body"]["questions"]["next_hop"]["criteria"]))
        return (
            200,
            {"answers": {"next_hop": {"probabilities": {alias: 0.1}}, "stop": {"noul": 0.9}}},
            False,
        )

    with RecordingLayaServer(respond) as server:
        with LayaSystemOneAdapter(server.base_url, graph=graph) as adapter:
            context_search(graph, root.id, huge, adapter=adapter)

    body = server.requests[0]["body"]
    state = body["state"]
    assert len(json.dumps(state)) < 50_000
    assert len(json.dumps(state, ensure_ascii=False)) < 50_000
    assert len(state["question"]) < len(huge)
    assert len(state["current_node"]["label"]) < len(huge)
    assert len(state["current_node"]["source_path"]) < len(huge)
    assert len(state["current_node"]["locator"]) < len(huge)
    criterion = body["questions"]["next_hop"]["criteria"]["1"]
    assert len(criterion) <= 1_024
    assert criterion.endswith("(out contains)")


def test_high_fanout_node_bounds_serialized_state_and_criteria_below_50000_chars():
    graph = MemoryGraph()
    root = graph.add_node(
        HotNode(
            node_id("directory", "src", "root"),
            "directory",
            "😀" + "r" * 600,
            Provenance("src/" + "p" * 600, "L1"),
        )
    )
    edge_ids: list[str] = []
    for index in range(70):
        path = f"src/pkg_{index}/" + "segment_" * 70 + f"{index}.py"
        child = graph.add_node(
            HotNode(
                node_id("file", path, f"child_{index}"),
                "file",
                f"😀_label_{index}_" + "n" * 600,
                Provenance(path, None),
            )
        )
        edge_ids.append(link(graph, root, child, "contains"))

    def respond(req, handler):
        probs = {eid: 0.05 for eid in req["body"]["questions"]["next_hop"]["criteria"]}
        return (200, {"answers": {"next_hop": {"probabilities": probs}, "stop": {"noul": 0.9}}}, False)

    with RecordingLayaServer(respond) as server:
        with LayaSystemOneAdapter(server.base_url, graph=graph) as adapter:
            context_search(graph, root.id, "😀 " + "q" * 5_000, adapter=adapter)

    req = server.requests[0]
    state = req["body"]["state"]
    criteria = req["body"]["questions"]["next_hop"]["criteria"]
    assert set(criteria) == {str(index) for index in range(1, 65)}
    assert len(criteria) == 64
    assert len(json.dumps(state, ensure_ascii=False)) < 50_000
    assert len(json.dumps(criteria, ensure_ascii=False)) < 50_000
    assert "😀" in req["raw_text"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"min_confidence": -0.1},
        {"min_confidence": 1.5},
        {"min_confidence": float("nan")},
        {"min_confidence": float("inf")},
        {"min_confidence": float("-inf")},
        {"min_confidence": True},
        {"min_confidence": False},
        {"min_confidence": "0.5"},
        {"max_len": 0},
        {"max_len": -1},
        {"max_len": True},
        {"max_len": False},
        {"max_len": 1.5},
        {"head_max_len": 0},
        {"head_max_len": -5},
        {"head_max_len": True},
        {"head_max_len": 2.0},
        {"model": 123},
        {"task": 123},
        {"lang": 123},
        {"lang_guess": 123},
        {"halt_on_model_abstain": "false"},
        {"halt_on_model_abstain": 0},
        {"halt_on_model_abstain": 1},
    ],
)
def test_init_rejects_invalid_optional_controls(kwargs):
    with pytest.raises(ValueError):
        LayaSystemOneAdapter("http://127.0.0.1:8000", **kwargs)


def test_optional_controls_forwarded_when_set_and_omitted_when_none_or_blank():
    graph, root, _child, eid = make_two_node_graph()

    with RecordingLayaServer(stop_response(eid)) as server:
        with LayaSystemOneAdapter(
            server.base_url,
            model="  vega-v2  ",
            min_confidence=0.25,
            max_len=1024,
            head_max_len=256,
            task=" systemone ",
            lang="en",
            lang_guess=" python ",
        ) as configured:
            context_search(graph, root.id, "goal", adapter=configured)

        with LayaSystemOneAdapter(
            server.base_url,
            model="   ",
            min_confidence=0,
            max_len=1,
            head_max_len=None,
            task="",
            lang=None,
            lang_guess="  ",
        ) as minimal:
            context_search(graph, root.id, "goal", adapter=minimal)

    first_body = server.requests[0]["body"]
    assert first_body["model"] == "vega-v2"
    assert first_body["min_confidence"] == 0.25
    assert isinstance(first_body["min_confidence"], float)
    assert first_body["max_len"] == 1024
    assert first_body["head_max_len"] == 256
    assert first_body["task"] == "systemone"
    assert first_body["lang"] == "en"
    assert first_body["lang_guess"] == "python"

    second_body = server.requests[1]["body"]
    assert set(second_body) == {"state", "questions", "min_confidence", "max_len"}
    assert second_body["min_confidence"] == 0.0
    assert second_body["max_len"] == 1


def test_from_env_defaults_when_env_unset(monkeypatch):
    for var in ("EPISODIC_LAYA_URL", "EPISODIC_LAYA_API_KEY", "EPISODIC_LAYA_MODEL", "EPISODIC_LAYA_TIMEOUT"):
        monkeypatch.delenv(var, raising=False)

    graph, root, _child, eid = make_two_node_graph()

    with RecordingLayaServer(stop_response(eid)) as server:
        with LayaSystemOneAdapter.from_env(base_url=server.base_url) as adapter:
            assert adapter._timeout == 4.0
            context_search(graph, root.id, "goal", adapter=adapter)

    assert len(server.requests) == 1
    req = server.requests[0]
    assert req["path"] == "/v1/systemone"
    assert "authorization" not in req["headers"]
    assert "model" not in req["body"]

    with LayaSystemOneAdapter.from_env() as default_adapter:
        assert (default_adapter._scheme, default_adapter._host, default_adapter._port, default_adapter._path) == (
            "http",
            "127.0.0.1",
            8000,
            "/v1/systemone",
        )
        assert default_adapter._timeout == 4.0
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            if probe.connect_ex(("127.0.0.1", 8000)) != 0:
                with pytest.raises(ContextSearchError):
                    context_search(graph, root.id, "goal", adapter=default_adapter)


def test_from_env_reads_env_and_applies_kwarg_overrides(monkeypatch):
    graph, root, _child, eid = make_two_node_graph()

    def respond(req, handler):
        if req["call_index"] == 0:
            time.sleep(0.15)
        return stop_response(eid)(req, handler)

    with RecordingLayaServer(respond) as server:
        monkeypatch.setenv("EPISODIC_LAYA_URL", server.base_url)
        monkeypatch.setenv("EPISODIC_LAYA_API_KEY", "env-secret")
        monkeypatch.setenv("EPISODIC_LAYA_MODEL", "env-model")
        monkeypatch.setenv("EPISODIC_LAYA_TIMEOUT", "0.05")

        with LayaSystemOneAdapter.from_env() as timed_out_adapter:
            with pytest.raises(ContextSearchError):
                context_search(graph, root.id, "goal", adapter=timed_out_adapter)

        monkeypatch.setenv("EPISODIC_LAYA_TIMEOUT", "2.0")
        with LayaSystemOneAdapter.from_env(graph=graph) as env_adapter:
            context_search(graph, root.id, "goal", adapter=env_adapter)

        with LayaSystemOneAdapter.from_env(
            graph=graph,
            api_key="override-secret",
            model="",
            min_confidence=0.6,
            timeout=1.5,
        ) as override_adapter:
            context_search(graph, root.id, "goal", adapter=override_adapter)

        monkeypatch.setenv("EPISODIC_LAYA_API_KEY", "   ")
        monkeypatch.setenv("EPISODIC_LAYA_MODEL", "   ")
        monkeypatch.setenv("EPISODIC_LAYA_URL", "ftp://bad.example.com")
        monkeypatch.setenv("EPISODIC_LAYA_TIMEOUT", "not-a-float")
        with LayaSystemOneAdapter.from_env(base_url=server.base_url, timeout=1.0) as superseded_adapter:
            context_search(graph, root.id, "goal", adapter=superseded_adapter)

    env_req = server.requests[1]
    assert env_req["headers"].get("authorization") == "Bearer env-secret"
    assert env_req["body"]["model"] == "env-model"
    assert env_req["body"]["state"]["current_node"]["label"] == "root"

    override_req = server.requests[2]
    assert override_req["headers"].get("authorization") == "Bearer override-secret"
    assert "model" not in override_req["body"]
    assert override_req["body"]["min_confidence"] == 0.6

    superseded_req = server.requests[3]
    assert "authorization" not in superseded_req["headers"]
    assert "model" not in superseded_req["body"]
    assert superseded_req["body"]["state"]["current_node"] == {"id": root.id}

    with pytest.raises(TypeError):
        LayaSystemOneAdapter.from_env(unknown_kwarg=1)  # type: ignore[call-arg]


@pytest.mark.parametrize("bad_url", ["", "   ", "not-a-url", "ftp://127.0.0.1:8000"])
def test_from_env_rejects_invalid_url(monkeypatch, bad_url):
    monkeypatch.setenv("EPISODIC_LAYA_URL", bad_url)
    with pytest.raises(ValueError):
        LayaSystemOneAdapter.from_env()


@pytest.mark.parametrize("bad_timeout", ["", "   ", "abc", "0", "-1.5", "nan", "inf", "-inf"])
def test_from_env_rejects_invalid_timeout(monkeypatch, bad_timeout):
    monkeypatch.setenv("EPISODIC_LAYA_URL", "http://127.0.0.1:8000")
    monkeypatch.setenv("EPISODIC_LAYA_TIMEOUT", bad_timeout)
    with pytest.raises(ValueError):
        LayaSystemOneAdapter.from_env()


@pytest.mark.skipif(
    os.environ.get("EPISODIC_LAYA_LIVE_TEST") != "1",
    reason="set EPISODIC_LAYA_LIVE_TEST=1 to run live laya-router smoke test",
)
def test_live_laya_router_smoke():
    graph = MemoryGraph()
    root = graph.add_node(
        HotNode(node_id("directory", "src", "src"), "directory", "src", Provenance("src", None))
    )
    auth = graph.add_node(
        HotNode(node_id("file", "src/auth.py", "auth.py"), "file", "auth.py", Provenance("src/auth.py", None))
    )
    billing = graph.add_node(
        HotNode(node_id("file", "src/billing.py", "billing.py"), "file", "billing.py", Provenance("src/billing.py", None))
    )
    readme = graph.add_node(
        HotNode(node_id("file", "README.md", "README.md"), "file", "README.md", Provenance("README.md", None))
    )
    login = graph.add_node(
        HotNode(node_id("symbol", "src/auth.py", "login"), "symbol", "login", Provenance("src/auth.py", "login"))
    )
    link(graph, root, auth, "contains")
    link(graph, root, billing, "contains")
    link(graph, root, readme, "contains")
    link(graph, auth, login, "contains")

    with LayaSystemOneAdapter.from_env(graph=graph) as adapter:
        package = context_search(graph, root.id, "where is authentication login implemented?", adapter=adapter)

    assert package.strategy == "system_one_hop_choice"
    assert package.model_call_count >= 2
    assert auth in package.nodes






def test_choose_preserves_model_metadata_and_request_size():
    from episodic.search.context import IncidentChoice

    graph, root, child, eid = make_two_node_graph()
    choices = (IncidentChoice(eid, "contains", "out", child.id, True),)

    def respond(req, handler):
        return (
            200,
            {
                "answers": {
                    "next_hop": {
                        "probabilities": {"1": 0.7},
                        "abstain": True,
                        "route": "review",
                    },
                    "stop": {"noul": 0.2},
                },
                "routing": {"model": "vega"},
                "latency_ms": 12.5,
            },
            False,
        )

    with RecordingLayaServer(respond) as server:
        with LayaSystemOneAdapter(server.base_url, graph=graph) as adapter:
            decision = adapter.choose(root.id, "goal", choices)

    assert decision.probabilities == {eid: 0.7}
    assert decision.stop_score == 0.2
    assert decision.abstained is True
    assert decision.route == "review"
    assert decision.model == "vega"
    assert decision.latency_ms == 12.5
    assert decision.request_chars == len(json.dumps(server.requests[0]["body"]).encode("utf-8"))
    expected_criteria = {"1": "symbol child at src/app.py (out contains)"}
    assert decision.criteria_chars == len(json.dumps(expected_criteria, ensure_ascii=False))


def test_halt_on_model_abstain_still_preserves_metadata():
    from episodic.search.context import IncidentChoice

    graph, root, child, eid = make_two_node_graph()
    choices = (IncidentChoice(eid, "contains", "out", child.id, True),)

    def respond(req, handler):
        return (
            200,
            {
                "answers": {
                    "next_hop": {
                        "probabilities": {"1": 0.7},
                        "abstain": True,
                        "route": "review",
                    },
                    "stop": {"noul": 0.2},
                },
                "routing": {"model": "vega"},
                "latency_ms": 12.5,
            },
            False,
        )

    with RecordingLayaServer(respond) as server:
        with LayaSystemOneAdapter(
            server.base_url, graph=graph, halt_on_model_abstain=True
        ) as adapter:
            decision = adapter.choose(root.id, "goal", choices)

    assert decision.probabilities == {}
    assert decision.stop_score == 1.0
    assert decision.abstained is True
    assert decision.route == "review"
    assert decision.model == "vega"
    assert decision.latency_ms == 12.5


def _encoder_response(*, latency_ms: float | None = None):
    """Build a text-encoder style response body: no abstain, no route, no body latency."""

    body = {
        "answers": {
            "next_hop": {"probabilities": {"1": 0.7}},
            "stop": {"noul": 0.2},
        },
    }
    if latency_ms is not None:
        body["latency_ms"] = latency_ms
    return body


def _header_latency_case(
    headers: dict[str, str] | list[tuple[str, str]],
    *,
    body_latency_ms: float | None = None,
):
    from episodic.search.context import IncidentChoice

    graph, root, child, eid = make_two_node_graph()
    choices = (IncidentChoice(eid, "contains", "out", child.id, True),)

    def respond(req, handler):
        return (
            200,
            _encoder_response(latency_ms=body_latency_ms),
            False,
            headers,
        )

    with RecordingLayaServer(respond) as server:
        with LayaSystemOneAdapter(server.base_url, graph=graph) as adapter:
            decision = adapter.choose(root.id, "goal", choices)

    return decision


def test_latency_ms_falls_back_to_x_inference_time_ms_header():
    decision = _header_latency_case({"X-Inference-Time-Ms": "209.27"})

    assert decision.latency_ms == 209.27


def test_latency_ms_falls_back_to_server_timing_inference_header():
    decision = _header_latency_case({"Server-Timing": "inference;dur=209.27"})

    assert decision.latency_ms == 209.27


def test_server_timing_picks_inference_metric_among_several():
    decision = _header_latency_case(
        {"Server-Timing": "db;dur=1.5, inference;dur=209.27, cache;dur=0.5"}
    )

    assert decision.latency_ms == 209.27


def test_server_timing_accepts_quoted_duration():
    decision = _header_latency_case({"Server-Timing": 'inference;dur="209.27"'})

    assert decision.latency_ms == 209.27


def test_repeated_server_timing_headers_are_joined():
    decision = _header_latency_case(
        [
            ("Server-Timing", "db;dur=1.5"),
            ("Server-Timing", "inference;dur=209.27"),
        ]
    )

    assert decision.latency_ms == 209.27


def test_body_latency_ms_wins_over_response_headers():
    decision = _header_latency_case(
        {"X-Inference-Time-Ms": "209.27", "Server-Timing": "inference;dur=209.27"},
        body_latency_ms=12.5,
    )

    assert decision.latency_ms == 12.5


def test_negative_body_latency_ms_falls_back_to_x_inference_time_ms_header():
    decision = _header_latency_case(
        {"X-Inference-Time-Ms": "10"},
        body_latency_ms=-3,
    )

    assert decision.latency_ms == 10.0


def test_negative_body_latency_ms_without_headers_leaves_latency_ms_none():
    decision = _header_latency_case({}, body_latency_ms=-3)

    assert decision.latency_ms is None


def test_huge_body_latency_ms_falls_back_to_x_inference_time_ms_header():
    decision = _header_latency_case(
        {"X-Inference-Time-Ms": "10"},
        body_latency_ms=10**400,
    )

    assert decision.latency_ms == 10.0


def test_huge_body_latency_ms_without_headers_leaves_latency_ms_none():
    decision = _header_latency_case({}, body_latency_ms=10**400)

    assert decision.latency_ms is None


def test_invalid_x_inference_header_falls_back_to_server_timing():
    decision = _header_latency_case(
        {
            "X-Inference-Time-Ms": "not-a-number",
            "Server-Timing": "inference;dur=209.27",
        }
    )

    assert decision.latency_ms == 209.27


def test_server_timing_rejects_quoted_duration_containing_a_comma():
    decision = _header_latency_case({"Server-Timing": 'inference;dur="1,2"'})

    assert decision.latency_ms is None


def test_normalized_headers_keep_case_insensitive_lookup_end_to_end():
    import episodic.search.laya as laya

    message = http.client.HTTPMessage()
    message["X-Inference-Time-Ms"] = "209.27"
    message["Server-Timing"] = "inference;dur=11.5"

    collected = laya._collect_response_headers(message)

    assert set(collected) == {"x-inference-time-ms", "server-timing"}
    assert laya._header_latency_ms(collected) == 209.27


def test_x_inference_time_ms_header_wins_over_server_timing():
    decision = _header_latency_case(
        {"X-Inference-Time-Ms": "11.5", "Server-Timing": "inference;dur=209.27"}
    )

    assert decision.latency_ms == 11.5


@pytest.mark.parametrize("bad_value", ["abc", "", "-5", "nan", "inf", "-inf", "12.5ms"])
def test_malformed_latency_headers_leave_latency_ms_none(bad_value):
    decision = _header_latency_case(
        {"X-Inference-Time-Ms": bad_value, "Server-Timing": f"inference;dur={bad_value}"}
    )

    assert decision.latency_ms is None


def test_missing_latency_headers_leave_latency_ms_none():
    decision = _header_latency_case({})

    assert decision.latency_ms is None


def test_latency_header_lookup_is_case_insensitive():
    decision = _header_latency_case({"x-inference-time-ms": "209.27"})

    assert decision.latency_ms == 209.27


def test_encoder_response_without_abstain_route_or_model_uses_defaults():
    decision = _header_latency_case({"X-Inference-Time-Ms": "209.27"})

    assert decision.abstained is False
    assert decision.route is None
    assert decision.model is None
    assert decision.latency_ms == 209.27


def test_choose_bounds_criteria_once_and_reuses_it_for_chars_and_payload(monkeypatch):
    import episodic.search.laya as laya

    graph = MemoryGraph()
    root = graph.add_node(make_node("root"))
    choices = []
    for index in range(64):
        child = graph.add_node(
            HotNode(
                node_id("file", f"src/pkg_{index}/file.py", f"child_{index}"),
                "file",
                f"Child {index} " + "n" * 1_100,
                Provenance(f"src/pkg_{index}/" + "segment_" * 70 + f"{index}.py", None),
            )
        )
        eid = link(graph, root, child, "contains")
        choices.append(IncidentChoice(eid, "contains", "out", child.id, True))

    bound_calls = []
    real_bound = laya._bound_criteria

    def spy(criteria, *args, **kwargs):
        bound_calls.append(dict(criteria))
        return real_bound(criteria, *args, **kwargs)

    monkeypatch.setattr(laya, "_bound_criteria", spy)

    def respond(req, handler):
        criteria = req["body"]["questions"]["next_hop"]["criteria"]
        return (
            200,
            {
                "answers": {
                    "next_hop": {"probabilities": {key: 0.05 for key in criteria}},
                    "stop": {"noul": 0.9},
                }
            },
            False,
        )

    with RecordingLayaServer(respond) as server:
        with LayaSystemOneAdapter(server.base_url, graph=graph) as adapter:
            decision = adapter.choose(root.id, "goal", tuple(choices))

    assert len(bound_calls) == 1
    received = server.requests[0]["body"]["questions"]["next_hop"]["criteria"]
    assert len(received) == 64
    assert len(json.dumps(received, ensure_ascii=False)) <= 45_000
    assert decision.criteria_chars == len(json.dumps(received, ensure_ascii=False))
    assert decision.request_chars == len(server.requests[0]["raw_text"].encode("utf-8"))
    assert set(decision.probabilities) == {choice.edge_id for choice in choices}


def test_choose_deduplicates_repeated_edge_ids_and_payload_bytes_are_unchanged():
    graph = MemoryGraph()
    root = graph.add_node(
        HotNode(
            node_id("directory", "src", "root"),
            "directory",
            "root 😀",
            Provenance("src/root", None),
        )
    )
    child = graph.add_node(
        HotNode(
            node_id("file", "src/auth.py", "auth.py"),
            "file",
            "auth.py",
            Provenance("src/auth.py", "L1"),
        )
    )
    root_to_child = link(graph, root, child, "contains")
    self_loop = link(graph, root, root, "calls")
    choices = (
        IncidentChoice(root_to_child, "contains", "out", child.id, True),
        IncidentChoice(root_to_child, "contains", "in", child.id, True),
        IncidentChoice(self_loop, "calls", "out", root.id, True),
        IncidentChoice(self_loop, "calls", "in", root.id, True),
        IncidentChoice("outside-edge", "calls", "out", "outside", False),
    )

    def respond(req, handler):
        return (
            200,
            {
                "answers": {
                    "next_hop": {"probabilities": {"2": 0.8}},
                    "stop": {"noul": 0.2},
                }
            },
            False,
        )

    with RecordingLayaServer(respond) as server:
        with LayaSystemOneAdapter(server.base_url, graph=graph) as adapter:
            decision = adapter.choose(root.id, "find auth 😀", choices)

    request = server.requests[0]
    assert request["body"]["questions"]["next_hop"]["criteria"] == {
        "1": "file auth.py at src/auth.py (out contains)",
        "2": "directory root 😀 at src/root (out calls)",
    }
    assert decision.probabilities == {self_loop: 0.8}
    expected_body = {
        "state": {
            "question": "find auth 😀",
            "current_node": {
                "type": "directory",
                "label": "root 😀",
                "source_path": "src/root",
            },
        },
        "questions": {
            "next_hop": {
                "type": "choice",
                "instructions": (
                    "Select the most relevant incident edge to traverse next for the question. "
                    "Prefer exact matches on the target type, label, or source path."
                ),
                "criteria": {
                    "1": "file auth.py at src/auth.py (out contains)",
                    "2": "directory root 😀 at src/root (out calls)",
                },
            },
            "stop": {
                "type": "noul",
                "instructions": (
                    "Should traversal stop now because current_node already answers the question?"
                ),
            },
        },
    }
    expected_bytes = json.dumps(expected_body, ensure_ascii=False).encode("utf-8")
    assert request["raw_text"].encode("utf-8") == expected_bytes
    assert decision.request_chars == len(expected_bytes)
    assert decision.criteria_chars == len(
        json.dumps(expected_body["questions"]["next_hop"]["criteria"], ensure_ascii=False)
    )
