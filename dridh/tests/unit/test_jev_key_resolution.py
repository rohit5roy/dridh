"""Jev's credential resolver and the free SystemOne model, against a local stub that speaks SystemOne's real format.

The stub mirrors what opencode.ai's SystemOne does (checked on 18 Dec): a ``-free`` model answers with no Authorization
header and answers 401 to an invalid key; any other model answers 401 without a key. Real HTTP, a temporary config folder.
"""

from __future__ import annotations

import json
import os
import stat
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from dridh.cli.main import app
from dridh.config.dridh_yaml import CONFIG_FILENAME
from dridh.jev import providers
from dridh.workspace.layout import init_workspace

KEY = "synthetic-saved-key-31c4e8a0"
STRAY = "synthetic-stray-env-key-9b27d1f5"
ANSWER = {"model": "m", "answers": {
    "readiness": {"type": "noul", "noul": 0.9},
    "next_action": {"type": "choice", "choice": "ready", "confidence": 0.9,
                    "probabilities": {"ready": 0.9, "repair": 0.05, "human": 0.05}}}}


class SystemOne:
    """The decision endpoint. ``accepts`` is the set of keys it takes; ``proxy`` makes a key required for every model."""

    def __init__(self, accepts: set[str] | None = None, *, proxy: bool = False) -> None:
        self.accepts = accepts if accepts is not None else {KEY}
        self.proxy = proxy
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a):
                return

            def do_POST(self):  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
                header = self.headers.get("Authorization")
                outer.requests.append({"path": self.path, "authorization": header, "model": body.get("model")})
                free = str(body.get("model", "")).endswith("-free") and not outer.proxy
                token = header.removeprefix("Bearer ") if header else None
                if token is None and not free:
                    return self._send(401, {"error": "Missing API key"})
                if token is not None and token not in outer.accepts:
                    return self._send(401, {"error": "Invalid credential"})
                self._send(200, ANSWER)

            def _send(self, code: int, doc: dict) -> None:
                raw = json.dumps(doc).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()


@pytest.fixture()
def stub():
    server = SystemOne()
    yield server
    server.close()


@pytest.fixture()
def info(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stub: SystemOne):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    for name in providers.BUILTIN_KEY_ENVS + ("DRIDH_JEV_PATH", "DRIDH_JEV_MODEL", "LITELLM_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DRIDH_JEV_URL", stub.url)  # the built-in provider's address: the stub
    root = tmp_path / "proj"
    root.mkdir()
    return init_workspace(root, mode="new")[0]


def builtin() -> providers.ProviderSpec:
    return providers.builtin_spec()


def test_a_saved_key_is_used_by_the_builtin_provider(info, stub: SystemOne, monkeypatch) -> None:
    monkeypatch.setenv("DRIDH_JEV_MODEL", "jev-1.13")
    providers.set_key("opencode", KEY)
    resolved = builtin().resolve_key()
    assert resolved.source == "saved" and resolved.value == KEY
    assert KEY not in repr(resolved)
    result = providers.probe(builtin())
    assert result["ok"] and result["key_source"] == "saved" and result["key"] == "found"
    assert {r["authorization"] for r in stub.requests} == {f"Bearer {KEY}"}
    assert providers.status(info)["providers"][0]["key_label"] == "key: saved in your Dridh settings"


def test_clearing_the_key_goes_back_to_no_key_and_the_free_model_sends_no_header(info, stub: SystemOne) -> None:
    providers.set_key("opencode", KEY)
    providers.clear_key("opencode")
    assert builtin().resolve_key().source == "none"
    result = providers.probe(builtin())  # the default model is the free one
    assert result["ok"]
    assert stub.requests[-1]["authorization"] is None  # no header at all, not an empty one


def test_the_free_model_works_with_no_key_anywhere_and_warns_of_nothing(info, stub: SystemOne) -> None:
    spec = builtin()
    assert spec.model.endswith("-free") and spec.base_url == stub.url
    assert spec.key_status() == "optional"
    result = providers.probe(spec)
    assert result["ok"] and stub.requests
    providers.record_probe(info, spec, result)
    state = providers.status(info)
    assert state["providers"][0]["check"] == "passed" and state["providers"][0]["last"] == "HEALTHY"
    from dridh import health

    check = next(c for c in health.health(info)["checks"] if c["id"] == "jev")
    assert check["state"] in ("ok", "info") and "key" not in check["detail"].lower()


def test_a_model_that_needs_a_key_is_missing_without_calling_the_service(info, stub: SystemOne, monkeypatch) -> None:
    monkeypatch.setenv("DRIDH_JEV_MODEL", "jev-1.13")
    result = providers.probe(builtin())
    assert not result["ok"] and result["status"] == "KEY_MISSING" and stub.requests == []
    assert "dridh jev key opencode" in result["detail"]


def test_the_saved_key_beats_a_stray_environment_key(info, stub: SystemOne, monkeypatch) -> None:
    monkeypatch.setenv("DRIDH_JEV_MODEL", "jev-1.13")
    monkeypatch.setenv("OPENCODE_API_KEY", STRAY)
    providers.set_key("opencode", KEY)
    assert providers.probe(builtin())["ok"]
    assert {r["authorization"] for r in stub.requests} == {f"Bearer {KEY}"}


def test_a_stray_environment_key_is_refused_with_a_message_that_names_it(info, stub: SystemOne, monkeypatch) -> None:
    monkeypatch.setenv("OPENCODE_API_KEY", STRAY)
    result = providers.probe(builtin())
    assert not result["ok"] and result["status"] == "KEY_REFUSED"
    assert "OPENCODE_API_KEY" in result["detail"] and "free model needs no key" in result["detail"]
    assert "dridh jev key opencode" in result["detail"] and STRAY not in json.dumps(result)


def test_a_provider_with_a_key_env_still_uses_the_key_saved_for_it(info, stub: SystemOne, monkeypatch) -> None:
    """The bug on main: every preset sets key_env, so the saved key was never read."""
    stub.proxy = True
    path = info.root / CONFIG_FILENAME
    data = yaml.safe_load(path.read_text())
    data.setdefault("jev", {})["providers"] = [{"name": "litellm", "kind": "systemone", "base_url": stub.url, "model": "any",
                                                 "key_env": "LITELLM_API_KEY"}]
    path.write_text(yaml.safe_dump(data))
    providers.set_key("litellm", KEY)
    assert providers.probe(providers.specs(info)[0])["ok"]
    assert stub.requests[-1]["authorization"] == f"Bearer {KEY}"


def test_a_local_proxy_that_refuses_with_no_key_is_reported_as_needing_one(info, stub: SystemOne) -> None:
    stub.proxy = True
    path = info.root / CONFIG_FILENAME
    data = yaml.safe_load(path.read_text())
    data.setdefault("jev", {})["providers"] = [{"name": "litellm", "kind": "systemone", "base_url": stub.url, "model": "any",
                                                 "key_env": "LITELLM_API_KEY"}]
    path.write_text(yaml.safe_dump(data))
    spec = providers.specs(info)[0]
    assert providers.status(info)["providers"][0]["key_label"] == "optional until tested"
    result = providers.probe(spec)
    assert not result["ok"] and result["status"] == "KEY_REFUSED"
    providers.record_probe(info, spec, result)
    entry = providers.status(info)["providers"][0]
    assert entry["key"] == "needs_key" and entry["key_label"] == "the proxy needs a key" and entry["check"] == "refused"


def test_add_without_a_key_env_saves_none_and_a_free_model_passes(info, stub: SystemOne, monkeypatch) -> None:
    monkeypatch.chdir(info.root)
    result = CliRunner().invoke(app, ["jev", "add", "--preset", "opencode", "--model", "jev-1.13-free", "--base-url", stub.url,
                                      "--no-key-env", "--json"] if False else
                                ["jev", "add", "--preset", "opencode", "--model", "jev-1.13-free", "--base-url", stub.url, "--no-key-env"])
    assert result.exit_code == 0, result.output
    saved = yaml.safe_load((info.root / CONFIG_FILENAME).read_text())["jev"]["providers"][0]
    assert not saved.get("key_env")
    assert providers.specs(info)[0].api_key() is None and stub.requests[-1]["authorization"] is None


def test_the_saved_key_file_is_private_and_the_key_appears_nowhere_else(info, stub: SystemOne, monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DRIDH_JEV_MODEL", "jev-1.13")
    monkeypatch.chdir(info.root)
    runner = CliRunner()
    saved = runner.invoke(app, ["jev", "key", "opencode"], input=KEY + "\n")
    checked = runner.invoke(app, ["jev", "check"])
    status = runner.invoke(app, ["jev", "status"])
    assert saved.exit_code == 0 and checked.exit_code == 0 and status.exit_code == 0, (saved.output, checked.output, status.output)
    for text in (saved.output, checked.output, status.output):
        assert KEY not in text
    config = __import__("dridh.config.dridh_yaml", fromlist=["x"]).user_config_path()
    assert stat.S_IMODE(config.stat().st_mode) == 0o600 and KEY in config.read_text()
    leaks = [str(p) for p in tmp_path.rglob("*") if p.is_file() and p != config and p.suffix != ".pyc"
             and KEY.encode() in p.read_bytes()]
    assert leaks == []


@pytest.mark.live
@pytest.mark.skipif(os.environ.get("DRIDH_LIVE_JEV") != "1", reason="Category B (live SystemOne, not enabled): set DRIDH_LIVE_JEV=1")
def test_live_the_free_model_answers_with_no_key() -> None:
    from dridh.jev import JevClient, JevQuestion

    client = JevClient(base_url="https://opencode.ai", api_key="", model="jev-1.13-free")
    outcome = client.evaluate("Which job queue libraries suit a small Python service?",
                              [JevQuestion("readiness", "noul", "How well-formed is this question?")], lambda q: {"type": q.type})
    assert outcome.decided_by_jev, outcome.detail
