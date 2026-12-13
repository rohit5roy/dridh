"""Jev's advisory review of the feature's engineering findings: typed questions, bounded, never a verdict.

A real local HTTP server stands in for the provider (the project's own test rule: no mocks).
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from dridh.engineering.review import MAX_QUESTIONS, questions, run
from dridh.jev import JevClient

API_KEY = "synthetic-jev-key-7f3a9c"


class Stub:
    def __init__(self) -> None:
        self.mode = "true"
        self.requests: list[dict] = []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_POST(self):  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                stub.requests.append(body)
                if stub.mode == "fail":
                    self._send(500, {"error": "upstream is down"})
                    return
                answers = {key: {"type": "choice", "choice": stub.mode, "confidence": 0.9,
                                "probabilities": {stub.mode: 0.9, ("false" if stub.mode == "true" else "true"): 0.1}}
                           for key in body["questions"]}
                self._send(200, {"model": "jev-test", "answers": answers, "usage": {}})

            def _send(self, status, payload):
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def stub():
    server = Stub()
    yield server
    server.close()


def client_for(stub: Stub) -> JevClient:
    return JevClient(base_url=stub.base_url, api_key=API_KEY, timeout_seconds=2.0, sleep=lambda _: None)


SCAN = {"findings": [
    {"id": "ENG-0000000001", "check": "duplicate", "blocking": False, "path": "src/orders.py", "message": "Near-identical code: 0.92 like normalise"},
    {"id": "ENG-0000000002", "check": "architecture", "blocking": True, "path": "src/sender.py", "message": "CMP-02 depends on CMP-01"},
    {"id": "ENG-0000000003", "check": "duplicate", "blocking": True, "path": "src/paid.py", "message": "Near-identical code: 0.97"},
]}


def test_questions_are_bounded_typed_and_about_what_was_seen():
    items = questions(SCAN, ["src/orders.py", "src/sender.py"])
    assert [item["key"] for item in items] == ["dup.1", "design.2"]
    assert items[0]["target"] == "src/orders.py" and "0.92" in items[0]["state"]
    assert items[1]["target"] == "src/sender.py"
    assert items[0]["question"]["criteria"].keys() == {"true", "false"}
    long_scan = {"findings": [{"check": "duplicate", "blocking": False, "path": f"src/f{i}.py", "message": "x"} for i in range(20)]}
    assert len(questions(long_scan, [])) == MAX_QUESTIONS


def test_nothing_to_look_at_asks_nothing():
    assert questions({"findings": []}, []) == []


def test_jev_flags_a_concern_and_it_stays_advice(stub):
    advisory = run(None, SCAN, ["src/orders.py"], chain=client_for(stub))
    assert advisory["status"] == "COMPLETED" and advisory["advisory"] is True
    assert [c["key"] for c in advisory["concerns"]] == ["dup.1", "design.2"]
    assert all(not answer.get("self_reported") for answer in advisory["answers"])
    assert {"model", "state", "questions"} == set(stub.requests[0])


def test_no_concern_is_said_without_claiming_a_pass(stub):
    stub.mode = "false"
    advisory = run(None, SCAN, ["src/orders.py"], chain=client_for(stub))
    assert advisory["concerns"] == [] and "never passes or fails" in advisory["detail"]


def test_a_jev_failure_is_recorded_and_never_raised(stub):
    stub.mode = "fail"
    advisory = run(None, SCAN, ["src/orders.py"], chain=client_for(stub))
    assert advisory["status"] == "UNAVAILABLE" and advisory["advisory"] is True
    assert advisory["concerns"] == [] and "did not answer" in advisory["detail"]


def test_an_unreachable_chain_is_unavailable_not_an_error():
    class Broken:
        def evaluate(self, *args, **kwargs):
            raise RuntimeError("no provider")

    advisory = run(None, SCAN, ["src/orders.py"], chain=Broken())
    assert advisory["status"] == "UNAVAILABLE" and "no provider" in advisory["detail"]
