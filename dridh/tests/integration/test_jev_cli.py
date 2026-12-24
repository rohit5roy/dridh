"""`dridh jev`: status, check, add, use, remove, the guided setup and the doctor line. A local chat server stands in for a provider."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

from dridh.config.dridh_yaml import CONFIG_FILENAME
from dridh.jev import wizard
from dridh.workspace.layout import init_workspace

ANSWERS = {"answers": {"readiness": {"type": "noul", "noul": 0.9},
                       "next_action": {"type": "choice", "choice": "ready", "confidence": 0.8}}}


class Server:
    def __init__(self) -> None:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def _send(self, body):
                raw = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):  # noqa: N802
                self._send({"data": [{"id": "acme/fast-small"}, {"id": "acme/slow-large"}, {"id": "other/tiny"}]})

            def do_POST(self):  # noqa: N802
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                if outer.mode == "refused":  # an invalid credential: the provider refuses it
                    raw = b'{"error": "invalid api key"}'
                    self.send_response(401)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                content = json.dumps(ANSWERS)
                if outer.broken:
                    content = "not json"
                self._send({"choices": [{"message": {"content": content}}]})

        self.broken = False
        self.mode = "ok"
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture()
def server():
    s = Server()
    yield s
    s.server.shutdown()


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    init_workspace(root, mode="new")
    return root


def jev(project: Path, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    clean = {k: v for k, v in os.environ.items() if k not in {"DRIDH_JEV_URL", "DRIDH_JEV_API_KEY", "OPENCODE_PROVIDER_CREDENTIAL", "DRIDH_AGENT_SESSION"}}
    return subprocess.run([sys.executable, "-m", "dridh", "jev", *args, "--workspace", str(project)], capture_output=True, text=True, timeout=120,
                          env={**clean, "DRIDH_NO_COLOR": "1", **env})


def listed(project: Path) -> list[dict]:
    return yaml.safe_load((project / ".opencode" / "dridh" / CONFIG_FILENAME).read_text())["jev"]["providers"]


def test_status_without_setup_explains_the_fallback_and_how_to_set_up(project: Path) -> None:
    out = jev(project, "status")
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout)["configured"] is False
    # a terminal gets words, not JSON: the same view the command shows interactively
    from dridh.cli.render import render

    text = render(json.loads(out.stdout), "jev-status")
    assert "Not set up" in text and "dridh jev setup" in text


def test_add_tests_then_saves_and_use_reorders(project: Path, server: Server) -> None:
    added = jev(project, "add", "--preset", "custom", "--name", "gateway", "--base-url", server.url, "--model", "acme/fast-small")
    assert added.returncode == 0, added.stderr
    assert listed(project)[0]["name"] == "gateway" and listed(project)[0]["model"] == "acme/fast-small"
    assert json.loads(added.stdout)["test"]["ok"] is True
    second = jev(project, "add", "--preset", "custom", "--name", "second", "--base-url", server.url, "--model", "other/tiny", "--fallback")
    assert second.returncode == 0, second.stderr
    assert [p["name"] for p in listed(project)] == ["gateway", "second"]
    used = jev(project, "use", "second", "--model", "acme/slow-large")
    assert used.returncode == 0, used.stderr
    assert [p["name"] for p in listed(project)] == ["second", "gateway"] and listed(project)[0]["model"] == "acme/slow-large"
    removed = jev(project, "remove", "gateway")
    assert removed.returncode == 0 and [p["name"] for p in listed(project)] == ["second"]


def test_add_refuses_to_save_a_provider_whose_test_fails(project: Path, server: Server) -> None:
    server.broken = True
    out = jev(project, "add", "--preset", "custom", "--name", "gateway", "--base-url", server.url, "--model", "acme/fast-small")
    assert out.returncode != 0 and "Not saved" in out.stdout + out.stderr
    assert listed(project) == []
    forced = jev(project, "add", "--preset", "custom", "--name", "gateway", "--base-url", server.url, "--model", "acme/fast-small", "--kind", "chat", "--no-test")
    assert forced.returncode == 0 and len(listed(project)) == 1


def test_add_saves_a_decision_models_own_path_and_refuses_one_for_a_chat_model(project: Path, server: Server) -> None:
    out = jev(project, "add", "--preset", "custom", "--name", "decider", "--base-url", server.url, "--model", "d",
              "--kind", "decision", "--path", "/v2/decide", "--no-test")
    assert out.returncode == 0, out.stderr
    assert listed(project)[0]["path"] == "/v2/decide"
    assert json.loads(out.stdout)["providers"][0]["endpoint"] == f"{server.url}/v2/decide"
    chat = jev(project, "add", "--preset", "custom", "--name", "talker", "--base-url", server.url, "--model", "c",
               "--kind", "chat", "--path", "/v2/decide", "--no-test")
    assert chat.returncode != 0 and "A path is for decision models" in chat.stdout + chat.stderr


def test_add_refuses_a_key_pasted_where_a_variable_name_belongs(project: Path, server: Server) -> None:
    out = jev(project, "add", "--preset", "custom", "--base-url", server.url, "--model", "m", "--key-env", "sk-live-abc123", "--no-test")
    assert out.returncode != 0 and "NAME of an environment variable" in out.stdout + out.stderr
    assert "sk-live-abc123" not in (project / ".opencode" / "dridh" / CONFIG_FILENAME).read_text()


def test_changing_providers_is_refused_inside_an_agent_session(project: Path, server: Server) -> None:
    out = jev(project, "add", "--preset", "custom", "--base-url", server.url, "--model", "m", "--no-test", DRIDH_AGENT_SESSION="1")
    assert out.returncode != 0 and listed(project) == []
    assert jev(project, "status", DRIDH_AGENT_SESSION="1").returncode == 0  # reading is fine


def test_check_and_models(project: Path, server: Server) -> None:
    jev(project, "add", "--preset", "custom", "--name", "gateway", "--base-url", server.url, "--model", "acme/fast-small", "--kind", "chat", "--no-test")
    checked = json.loads(jev(project, "check").stdout)
    assert checked["ok"] is True and checked["passed"] is True and checked["results"][0]["name"] == "gateway"
    models = json.loads(jev(project, "models", "--contains", "acme").stdout)
    assert [m["id"] for m in models["models"]] == ["acme/fast-small", "acme/slow-large"]


def test_the_guided_setup_walks_provider_model_test_and_save(project: Path, server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    from dridh.workspace.layout import open_workspace

    workspace = open_workspace(project)
    said: list[str] = []
    script = iter([
        "7",            # preset: Other OpenAI-compatible
        server.url,     # address
        "",             # path: SystemOne's (tried first; this server is a chat model)
        "",             # key variable: none
        "acme",         # filter
        "2",            # the second match
        "1",            # make it the first choice
    ])
    asked: list[str] = []

    def ask(prompt: str, default: str | None) -> str:
        asked.append(prompt)
        return next(script)

    result = wizard.run(workspace, wizard.IO(say=said.append, ask=ask))
    assert result["saved"] is True and result["test"]["ok"] is True
    saved = listed(project)[0]
    assert saved["model"] == "acme/slow-large" and saved["name"] == "custom" and saved["base_url"] == server.url
    text = "\n".join(said)
    assert "3 models available" in text and "OK: answered" in text and "advice only" in text
    assert not any("api key" in p.lower() and "variable" not in p.lower() for p in asked)  # it asks for a variable NAME, never a key


def test_the_guided_setup_does_not_save_a_failing_provider_unless_told_to(project: Path, server: Server) -> None:
    from dridh.workspace.layout import open_workspace

    server.broken = True
    script = iter(["7", server.url, "", "", "", "1", "n"])
    result = wizard.run(open_workspace(project), wizard.IO(say=lambda _t: None, ask=lambda _p, _d: next(script)))
    assert result["saved"] is False and listed(project) == []


def test_doctor_reports_the_evaluator(project: Path) -> None:
    from dridh.diagnostics import check_jev

    check = check_jev(project)
    assert check is not None and check.status == "WARN" and "not set up" in check.detail


def test_the_picker_data_lists_presets_and_never_a_key(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = subprocess.run([sys.executable, "-m", "dridh", "ui", "jev", "--workspace", str(project), "--json"], capture_output=True, text=True, timeout=120,
                         env={**os.environ, "OPENROUTER_API_KEY": "synthetic-secret-value", "OPENCODE_PROVIDER_CREDENTIAL": ""})
    assert out.returncode == 0, out.stderr
    data = json.loads(out.stdout)
    presets = {p["id"]: p for p in data["presets"]}
    assert list(presets) == ["opencode", "openrouter-decision", "openrouter", "litellm", "ollama", "opencode-go", "custom"]
    assert presets["openrouter"]["key"] == "found" and presets["litellm"]["key"] == "missing" and presets["ollama"]["key"] == "not_needed"
    assert presets["opencode"]["key"] == "optional" and presets["opencode"]["no_key_choice"] is True
    assert "synthetic-secret-value" not in out.stdout


def test_models_and_test_only_work_for_a_provider_that_is_not_saved_yet(project: Path, server: Server) -> None:
    models = json.loads(jev(project, "models", "--preset", "custom", "--base-url", server.url, "--contains", "slow").stdout)
    assert [m["id"] for m in models["models"]] == ["acme/slow-large"]
    tested = json.loads(jev(project, "add", "--preset", "custom", "--base-url", server.url, "--model", "acme/fast-small", "--test-only").stdout)
    assert tested["ok"] is True and tested["passed"] is True and tested["saved"] is False and tested["test"]["self_reported"] is True
    assert listed(project) == []  # testing saved nothing
    server.broken = True
    failed = json.loads(jev(project, "add", "--preset", "custom", "--base-url", server.url, "--model", "acme/fast-small", "--test-only").stdout)
    assert failed["ok"] is True and failed["passed"] is False and failed["test"]["status"] == "MALFORMED"  # a failed test is a result, not a command error


def test_the_panel_state_carries_the_evaluator_and_asks_only_after_repeated_failures(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from dridh.state.execution import JevRepository
    from dridh.state.store import StateStore
    from dridh.ui.state import workspace_state
    from dridh.workspace.layout import open_workspace

    for name in ("DRIDH_JEV_URL", "DRIDH_JEV_API_KEY", "OPENCODE_PROVIDER_CREDENTIAL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENCODE_PROVIDER_CREDENTIAL", "synthetic")
    info = open_workspace(project)
    assert workspace_state(info)["jev"]["needs_choice"] is False
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as conn:
        for i in range(3):
            JevRepository(conn, info.workspace_id).provider_health(health_id=f"h{i}", provider="opencode", status="UNAVAILABLE", model="jev-1.13-free")
    state = workspace_state(info)["jev"]
    assert state["needs_choice"] is True and state["providers"][0]["unreachable"] is True and "did not answer" in state["reason"]


def test_a_check_reports_answered_refused_and_unreachable(project: Path, server: Server) -> None:
    """The three outcomes a person sees after saving a key, through the real CLI and client: the stub answers, refuses
    the credential, or is not reachable at all (a closed port)."""
    first = jev(project, "add", "--preset", "custom", "--name", "gateway", "--base-url", server.url, "--model", "acme/fast-small", "--kind", "chat", "--no-test")
    assert first.returncode == 0, first.stderr
    answered = json.loads(jev(project, "check", "--provider", "gateway").stdout)["results"][0]
    assert answered["ok"] is True and answered["latency_ms"] >= 0

    server.mode = "refused"
    refused = json.loads(jev(project, "check", "--provider", "gateway").stdout)["results"][0]
    assert refused["ok"] is False and "401" in str(refused["detail"])

    gone = jev(project, "add", "--preset", "custom", "--name", "gone", "--base-url", "http://127.0.0.1:1", "--model", "acme/fast-small", "--kind", "chat", "--no-test", "--fallback")
    assert gone.returncode == 0, gone.stderr
    unreachable = json.loads(jev(project, "check", "--provider", "gone").stdout)["results"][0]
    assert unreachable["ok"] is False and unreachable["detail"]
