"""Jev at the first health check: what already works on this machine is saved; otherwise the person is asked, once."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from dridh.cli.render import render
from dridh.config.dridh_yaml import CONFIG_FILENAME, load_config
from dridh.jev import providers
from dridh.workspace.layout import init_workspace

SAMPLE_ANSWERS = {"readiness": {"type": "noul", "noul": 0.9},
                  "next_action": {"type": "choice", "choice": "ready", "confidence": 1,
                                  "probabilities": {"ready": 1, "repair": 0, "human": 0}}}


class Server:
    """A local SystemOne (POST) that answers or refuses, and a local model server (GET /v1/models)."""

    def __init__(self) -> None:
        self.answer = True
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # noqa: ANN002
                return

            def _send(self, code: int, body: dict) -> None:
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:  # noqa: N802
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                if outer.answer:
                    self._send(200, {"model": "jev-1.13-free", "answers": SAMPLE_ANSWERS, "usage": {}})
                else:
                    self._send(403, {"error": "credential is not authorised for this endpoint"})

            def do_GET(self) -> None:  # noqa: N802
                self._send(200, {"data": [{"id": "llama3.2"}, {"id": "qwen3"}]})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()


@pytest.fixture()
def server():  # type: ignore[no-untyped-def]
    running = Server()
    yield running
    running.httpd.shutdown()


@pytest.fixture()
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    for name in ("DRIDH_JEV_API_KEY", "OPENCODE_PROVIDER_CREDENTIAL", "DRIDH_JEV_URL", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(providers, "LOCAL_SERVERS", {"ollama": "http://127.0.0.1:9/v1", "litellm": "http://127.0.0.1:9"})  # nothing there
    (tmp_path / "project").mkdir()
    info, _ = init_workspace(tmp_path / "project", mode="new")
    return info


def saved(info) -> list:  # type: ignore[no-untyped-def]
    return load_config(info.root / CONFIG_FILENAME).jev.providers


def test_a_systemone_key_that_answers_is_saved_and_jev_is_set_up(project, server, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("OPENCODE_PROVIDER_CREDENTIAL", "sk-test")
    monkeypatch.setenv("DRIDH_JEV_URL", server.url)
    result = providers.first_run(project)
    assert result["status"] == "set_up" and "answered with sample text" in result["detail"]
    (provider,) = saved(project)
    assert provider.kind == "systemone" and provider.key_env == "OPENCODE_PROVIDER_CREDENTIAL"  # the variable's name, never the key
    assert "sk-test" not in (project.root / CONFIG_FILENAME).read_text()
    assert providers.first_run(project)["status"] == "configured"  # nothing more to do


def test_a_key_that_does_not_answer_is_not_saved_and_the_person_is_asked_once(project, server, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("OPENCODE_PROVIDER_CREDENTIAL", "sk-wrong")
    monkeypatch.setenv("DRIDH_JEV_URL", server.url)
    server.answer = False
    result = providers.first_run(project)
    assert result["status"] == "needs_choice" and saved(project) == []
    assert result["tried"] and "OpenCode SystemOne" in result["detail"]
    assert providers.first_run(project)["status"] == "asked"  # asked once; health keeps the way to set it up


def test_a_running_local_model_server_is_offered_never_chosen_for_the_person(project, server, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(providers, "LOCAL_SERVERS", {"ollama": f"{server.url}/v1", "litellm": "http://127.0.0.1:9"})
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    result = providers.first_run(project)
    found = {item["preset"]: item for item in result["found"]}
    assert result["status"] == "needs_choice" and saved(project) == []
    assert set(found) == {"openrouter", "ollama", "opencode"} and found["opencode"]["free"] is True and found["opencode"]["ready"] is False and found["ollama"]["models"] == ["llama3.2", "qwen3"]
    assert "Choose one and its model" in result["detail"]


def test_with_nothing_found_the_person_is_asked_where_jevs_advice_comes_from(project) -> None:  # type: ignore[no-untyped-def]
    result = providers.first_run(project)
    assert result["status"] == "needs_choice" and [i["preset"] for i in result["found"]] == ["opencode"] and result["found"][0]["free"] and result["tried"] == []
    text = render(result, "jev-first-run")
    assert "No evaluator was found" in text and "free model" in text and "opencode.ai" in text and "dridh jev setup" in text and "/dridh-evaluator" in text


def test_again_looks_once_more_after_the_person_was_asked(project, server, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    assert providers.first_run(project)["status"] == "needs_choice"
    monkeypatch.setenv("OPENCODE_PROVIDER_CREDENTIAL", "sk-test")
    monkeypatch.setenv("DRIDH_JEV_URL", server.url)
    assert providers.first_run(project)["status"] == "asked"
    assert providers.first_run(project, again=True)["status"] == "set_up"


def test_an_evaluator_already_chosen_is_left_alone(project, server, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from dridh.config.dridh_yaml import JevProviderConfig

    providers.upsert(project, JevProviderConfig(name="ollama", kind="openai_compatible", base_url="http://localhost:11434/v1",
                                                model="llama3.2"), first=True)
    monkeypatch.setenv("OPENCODE_PROVIDER_CREDENTIAL", "sk-test")
    monkeypatch.setenv("DRIDH_JEV_URL", server.url)
    assert providers.first_run(project) == {"status": "configured", "provider": "ollama", "model": "llama3.2"}
    assert [p.name for p in saved(project)] == ["ollama"]
