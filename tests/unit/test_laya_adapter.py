from __future__ import annotations

import json
import socket
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from episodic.model import Edge, HotNode, MemoryGraph, Provenance, edge_id, node_id
from episodic.search import ContextSearchError, LayaSystemOneAdapter, context_search


def make_node(name: str) -> HotNode:
    return HotNode(node_id("symbol", "src/app.py", name), "symbol", name, Provenance("src/app.py", name))


def link(graph: MemoryGraph, source: HotNode, target: HotNode, kind: str) -> str:
    eid = edge_id(source.id, target.id, kind)
    graph.add_edge(Edge(eid, kind, source.id, target.id))
    return eid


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
                    "call_index": len(server.requests),
                }
                server.requests.append(req)
                status, payload, close_conn = server._handler_fn(req, self)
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
                if close_conn:
                    self.send_header("Connection", "close")
                    self.close_connection = True
                self.end_headers()
                self.wfile.write(raw_resp)

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = Thread(
            target=self._httpd.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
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
        self._httpd.server_close()
        self._thread.join(timeout=2.0)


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
        assert default_adapter is not None
    with LayaSystemOneAdapter("https://laya.example.com/proxy/") as https_adapter:
        assert https_adapter is not None
    with pytest.raises(ValueError):
        LayaSystemOneAdapter(api_key="bad\nkey")


def test_zero_inside_choices_skips_http_call_and_records_boundary():
    graph = MemoryGraph()
    root = graph.add_node(make_node("root"))
    outside = graph.add_node(make_node("outside"))
    link(graph, root, outside, "calls")

    with RecordingLayaServer(lambda req, handler: (500, {}, False)) as server:
        with LayaSystemOneAdapter(server.base_url) as adapter:
            package = context_search(graph, root.id, "where is root", adapter=adapter)

    assert server.requests == []
    assert [n.id for n in package.nodes] == [root.id]
    assert [(e.type, e.outside_id) for e in package.boundary_edges] == [("calls", outside.id)]


def test_algorithmic_walk_skips_adapter_http_calls():
    graph = MemoryGraph()
    root = graph.add_node(make_node("root"))
    child = graph.add_node(make_node("child"))
    link(graph, root, child, "contains")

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
        if node == root.id:
            probs = {eid: (0.9 if eid == root_to_child else 0.05) for eid in criteria}
            stop = 0.2
        elif node == child.id:
            probs = {eid: (0.95 if eid == child_to_grandchild else 0.05) for eid in criteria}
            stop = 0.2
        else:
            probs = {eid: 0.1 for eid in criteria}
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
    assert package.model_call_count == 3
    assert len(server.requests) == 6

    first = server.requests[0]
    assert first["path"] == "/proxy/v1/systemone"
    assert first["headers"]["content-type"] == "application/json"
    assert set(first["body"]) == {"state", "questions"}
    assert first["body"]["state"] == {"question": "find grandchild", "current_node": {"id": root.id}}
    assert first["body"]["questions"]["next_hop"] == {
        "type": "choice",
        "instructions": "Select the most relevant incident edge to traverse next for the question.",
        "criteria": {
            root_to_child: f"out contains -> {child.id}",
            root_to_distractor: f"out contains -> {distractor.id}",
        },
    }
    assert first["body"]["questions"]["stop"] == {
        "type": "noul",
        "instructions": "Is the context gathered at this node already sufficient to stop traversing?",
    }
    all_offered = {eid for req in server.requests for eid in req["body"]["questions"]["next_hop"]["criteria"]}
    assert parent_to_root not in all_offered
    assert root_to_outside not in all_offered


@pytest.mark.parametrize(
    ("api_key", "expected_auth"),
    [
        ("  secret-token  ", "Bearer secret-token"),
        (None, None),
        ("   ", None),
    ],
)
def test_authorization_header_handling(api_key, expected_auth):
    graph = MemoryGraph()
    root = graph.add_node(make_node("root"))
    child = graph.add_node(make_node("child"))
    eid = link(graph, root, child, "contains")

    def respond(req, handler):
        return (
            200,
            {
                "answers": {
                    "next_hop": {"probabilities": {eid: 0.1}},
                    "stop": {"noul": 0.9},
                }
            },
            False,
        )

    with RecordingLayaServer(respond) as server:
        with LayaSystemOneAdapter(server.base_url, api_key=api_key) as adapter:
            context_search(graph, root.id, "goal", adapter=adapter)

    assert len(server.requests) == 1
    assert server.requests[0]["headers"].get("authorization") == expected_auth


@pytest.mark.parametrize(
    "next_hop_payload",
    [
        {"abstain": True, "probabilities": {}},
        {"abstention": "abstained", "probabilities": {}},
        {"abstain": True},
        {"abstention": "abstained"},
    ],
)
def test_next_hop_abstention_halts_branch_expansion(next_hop_payload):
    graph = MemoryGraph()
    root = graph.add_node(make_node("root"))
    child = graph.add_node(make_node("child"))
    eid = link(graph, root, child, "contains")
    payload = dict(next_hop_payload)
    if "probabilities" in payload:
        payload["probabilities"] = {eid: 0.99}

    def respond(req, handler):
        return (200, {"answers": {"next_hop": payload, "stop": {"noul": 0.0}}}, False)

    with RecordingLayaServer(respond) as server:
        with LayaSystemOneAdapter(server.base_url) as adapter:
            package = context_search(graph, root.id, "goal", adapter=adapter)

    assert [n.id for n in package.nodes] == [root.id]
    assert package.interior_edges == ()
    assert package.model_call_count == 1


def test_stop_abstain_true_with_valid_noul_does_not_block_traversal():
    graph = MemoryGraph()
    root = graph.add_node(make_node("root"))
    child = graph.add_node(make_node("child"))
    eid = link(graph, root, child, "contains")

    def respond(req, handler):
        node = req["body"]["state"]["current_node"]["id"]
        if node == root.id:
            return (
                200,
                {
                    "answers": {
                        "next_hop": {"probabilities": {eid: 0.8}, "abstain": False, "abstention": "none"},
                        "stop": {"noul": 0.1, "abstain": True, "abstention": "abstained"},
                    }
                },
                False,
            )
        return (
            200,
            {
                "answers": {
                    "next_hop": {"probabilities": {eid: 0.1}},
                    "stop": {"noul": 0.9, "abstain": True},
                }
            },
            False,
        )

    with RecordingLayaServer(respond) as server:
        with LayaSystemOneAdapter(server.base_url) as adapter:
            package = context_search(graph, root.id, "goal", adapter=adapter)

    assert {n.id for n in package.nodes} == {root.id, child.id}
    assert package.model_call_count == 2


@pytest.mark.parametrize(
    "stop_payload",
    [
        {"noul": 0.2},  # LAYA_JEV_STRICT shape: only noul, no extra keys
        {"noul": 0.0},  # zero noul must not be treated as falsy/missing
        {"probabilities": {"true": 0.2, "false": 0.8}},  # fallback when noul is absent
    ],
)
def test_strict_and_fallback_stop_shapes_and_unoffered_edge_filtering(stop_payload):
    graph = MemoryGraph()
    root = graph.add_node(make_node("root"))
    child = graph.add_node(make_node("child"))
    eid = link(graph, root, child, "contains")

    def respond(req, handler):
        node = req["body"]["state"]["current_node"]["id"]
        if node == root.id:
            return (
                200,
                {
                    "answers": {
                        "next_hop": {"probabilities": {eid: 0.9, "invented_edge": 0.99}},
                        "stop": stop_payload,
                    }
                },
                False,
            )
        return (
            200,
            {
                "answers": {
                    "next_hop": {"probabilities": {eid: 0.05}},
                    "stop": {"noul": 0.95},
                }
            },
            False,
        )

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
    eid = link(graph, root, child, "contains")

    def respond(req, handler):
        if req["call_index"] == 0:
            return (
                200,
                {"answers": {"next_hop": {"probabilities": {eid: 0.9}}, "stop": {"noul": 0.1}}},
                False,
            )
        if req["call_index"] == 1:
            return (None, b"", True)
        return (
            200,
            {"answers": {"next_hop": {"probabilities": {eid: 0.1}}, "stop": {"noul": 0.9}}},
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
    graph = MemoryGraph()
    root = graph.add_node(make_node("root"))
    child = graph.add_node(make_node("child"))
    link(graph, root, child, "contains")

    with RecordingLayaServer(lambda req, handler: (None, b"", True)) as server:
        with LayaSystemOneAdapter(server.base_url) as adapter:
            with pytest.raises(ContextSearchError):
                context_search(graph, root.id, "goal", adapter=adapter)

    assert len(server.requests) == 1
    assert server.connection_count == 1


@pytest.mark.parametrize("status", [401, 408, 413, 422, 500, 503])
def test_http_error_statuses_raise_without_retry_or_fallback(status):
    graph = MemoryGraph()
    root = graph.add_node(make_node("root"))
    child = graph.add_node(make_node("child"))
    link(graph, root, child, "contains")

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
    graph = MemoryGraph()
    root = graph.add_node(make_node("root"))
    child = graph.add_node(make_node("child"))
    eid = link(graph, root, child, "contains")
    body = raw_payload.replace("__eid__", eid)

    with RecordingLayaServer(lambda req, handler: (200, body, False)) as server:
        with LayaSystemOneAdapter(server.base_url) as adapter:
            with pytest.raises(ContextSearchError):
                context_search(graph, root.id, "goal", adapter=adapter)


def test_timeout_raises_context_search_error_without_retry():
    graph = MemoryGraph()
    root = graph.add_node(make_node("root"))
    child = graph.add_node(make_node("child"))
    eid = link(graph, root, child, "contains")

    def slow_respond(req, handler):
        time.sleep(0.2)
        return (200, {"answers": {"next_hop": {"probabilities": {eid: 0.9}}, "stop": {"noul": 0.1}}}, False)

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

    graph = MemoryGraph()
    root = graph.add_node(make_node("root"))
    child = graph.add_node(make_node("child"))
    link(graph, root, child, "contains")

    with LayaSystemOneAdapter(f"http://127.0.0.1:{closed_port}") as adapter:
        with pytest.raises(ContextSearchError):
            context_search(graph, root.id, "goal", adapter=adapter)
