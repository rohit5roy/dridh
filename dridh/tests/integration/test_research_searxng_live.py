"""Web search over real HTTP.

* The first group uses a local HTTP server that behaves like a SearXNG instance for the cases that matter (JSON disabled,
  an HTML page, a malformed answer, filters on the query string). It is NOT SearXNG: it shows that Dridh's own transport
  and error handling work over real sockets, nothing about SearXNG itself.
* The last test runs against a real SearXNG and is skipped unless ``DRIDH_SEARXNG_URL`` names one (for example
  ``http://127.0.0.1:8080``, JSON enabled under ``search.formats``). It is opt-in because it needs the service and the
  network; CI does not run it. See docs/architecture/RESEARCH-USE.md, "Checking a SearXNG instance".
"""

from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from dridh.common.errors import DridhError
from dridh.config.dridh_yaml import ResearchSearchProviderConfig
from dridh.research import search, sessions
from dridh.state.store import StateStore
from dridh.workspace.layout import init_workspace

ACTOR = "agent:dridh/researcher"


@pytest.fixture
def project(tmp_path: Path):
    root = tmp_path / "p"
    root.mkdir()
    info, _ = init_workspace(root, mode="new")
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        sessions.start(connection, info, question="What does the service do?", mode="technology", actor=ACTOR)
    return info


def serving(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def handler_for(status: int, body: bytes, content_type: str, seen: list[str]):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            seen.append(self.path)
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None:
            return

    return Handler


def ask(project, base_url: str, **kwargs):
    provider = ResearchSearchProviderConfig(name="local-searxng", kind="searxng", base_url=base_url)
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        return search.search(connection, session_id="RS-001", query="OpenCode AI coding agents", actor=ACTOR,
                             providers=[provider], fallback=False, **kwargs)


def test_over_real_http_a_json_answer_is_recorded_and_filters_are_on_the_query_string(project) -> None:
    seen: list[str] = []
    body = json.dumps({"results": [{"url": "https://opencode.ai/", "title": "OpenCode", "content": "An agent"}],
                       "unresponsive_engines": [["brave", "timeout"]]}).encode()
    server, base = serving(handler_for(200, body, "application/json", seen))
    try:
        record = ask(project, base, filters={"language": "en", "time_range": "month"})
    finally:
        server.shutdown()
    query = parse_qs(urlparse(seen[0]).query)
    assert urlparse(seen[0]).path == "/search" and query["format"] == ["json"] and query["q"] == ["OpenCode AI coding agents"]
    assert query["language"] == ["en"] and query["time_range"] == ["month"]
    assert record["results"][0]["url"] == "https://opencode.ai/" and record["diagnostics"]["engines_unresponsive"] == ["brave: timeout"]


@pytest.mark.parametrize(("status", "body", "content_type", "needle"), [
    (403, b"Forbidden", "text/html", "JSON format is probably disabled"),
    (429, b"Too Many Requests", "text/plain", "rate-limiting"),
    (200, b"<html><body>SearXNG</body></html>", "text/html", "not with JSON"),
    (200, b'{"error": "nope"}', "application/json", "does not recognise"),
])
def test_over_real_http_each_failure_is_reported_as_what_it_is(project, status, body, content_type, needle) -> None:
    server, base = serving(handler_for(status, body, content_type, []))
    try:
        with pytest.raises(DridhError) as caught:
            ask(project, base)
    finally:
        server.shutdown()
    assert needle in str(caught.value)
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        assert search.discoveries(connection, "RS-001") == []


def test_a_closed_port_is_reported_as_unreachable(project) -> None:
    server, base = serving(handler_for(200, b"{}", "application/json", []))
    server.shutdown()
    server.server_close()
    with pytest.raises(DridhError, match="could not be reached"):
        ask(project, base)


@pytest.mark.live
@pytest.mark.skipif(not os.environ.get("DRIDH_SEARXNG_URL"),
                    reason="Category B (live SearXNG, not enabled): set DRIDH_SEARXNG_URL to a real SearXNG with JSON enabled")
def test_a_real_searxng_returns_results_that_become_a_discovery_record(project) -> None:
    record = ask(project, os.environ["DRIDH_SEARXNG_URL"])
    assert record["results"], f"SearXNG answered but returned no results: {record['diagnostics']}"
    assert all(r["url"].startswith(("http://", "https://")) for r in record["results"])
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        stored = search.discoveries(connection, "RS-001")
    assert stored[0]["results"] == record["results"] and stored[0]["provider"] == "local-searxng"
