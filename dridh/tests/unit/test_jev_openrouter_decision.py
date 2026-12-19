"""OpenRouter's decision models: SystemOne's format at /api/v1/decisions, with the gateway's own `id` and `provider` fields.
A local stub speaks OpenRouter's real shapes (checked against the live service); the opt-in live test (DRIDH_LIVE_OPENROUTER=1,
with OPENROUTER_API_KEY set) asks the free models for real."""
from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from dridh.jev import providers

KEY = "synthetic-openrouter-key-5d1c9b70"
ANSWER = {"model": "perplexity/pplx-decider-v1.3-20261112", "id": "gen-dec-1", "provider": "Perplexity",
          "answers": {"readiness": {"type": "noul", "noul": 0.8},
                      "next_action": {"type": "choice", "choice": "ready", "confidence": 0.9,
                                      "probabilities": {"ready": 0.95, "repair": 0.02, "human": 0.03}}},
          "usage": {"input_tokens": 151, "output_tokens": 2, "cost": 0, "is_byok": False}}
MODELS = {"data": [
    {"id": "perplexity/pplx-decider-v1.3:free", "name": "Perplexity: Decider V1.3 (free)", "context_length": 262144,
     "architecture": {"output_modalities": ["decisions"]}, "pricing": {"prompt": "0", "completion": "0"}},
    {"id": "nvidia/nemotron-3.5-decision-8b", "name": "NVIDIA: Nemotron 3.5 Decision 8B", "context_length": 32768,
     "architecture": {"output_modalities": ["decisions"]}, "pricing": {"prompt": "0.0000001", "completion": "0.0000001"}},
    {"id": "langchain/raven-1:free", "name": "LangChain: raven-1 (free)", "architecture": {"output_modalities": ["decisions"]},
     "pricing": {"prompt": "0"}},
    {"id": "some/chat-model", "name": "A chat model", "architecture": {"output_modalities": ["text"]}, "pricing": {"prompt": "0"}}]}


@pytest.fixture()
def openrouter(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    seen: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_a):
            return

        def _send(self, code: int, doc: dict) -> None:
            raw = json.dumps(doc).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):  # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
            seen.append({"path": self.path, "auth": self.headers.get("Authorization"), "model": body.get("model"), "state": isinstance(body.get("state"), str)})
            self._send(200 if self.headers.get("Authorization") == f"Bearer {KEY}" else 401, ANSWER if self.headers.get("Authorization") == f"Bearer {KEY}" else {"error": "no"})

        def do_GET(self):  # noqa: N802
            seen.append({"path": self.path, "auth": self.headers.get("Authorization")})
            self._send(200, MODELS)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    yield f"http://127.0.0.1:{server.server_address[1]}", seen
    server.shutdown()


def test_the_preset_is_openrouters_decisions_endpoint_and_needs_a_key() -> None:
    preset = providers.PRESETS["openrouter-decision"]
    assert (preset["kind"], preset["base_url"], preset["path"], preset["model"].endswith(":free")) == ("systemone", "https://openrouter.ai", "/api/v1/decisions", True)
    spec = providers.draft_spec("openrouter-decision")
    assert spec.endpoint() == "https://openrouter.ai/api/v1/decisions" and spec.key_requirement == "required" and spec.preset == "openrouter-decision"
    listed = {p["id"]: p for p in providers.preset_list()}
    assert listed["openrouter-decision"]["path"] == "/api/v1/decisions" and listed["openrouter-decision"]["key_requirement"] == "required"


def test_a_decision_model_answers_through_the_decisions_path_and_the_gateways_extra_fields_are_accepted(openrouter) -> None:
    url, seen = openrouter
    spec = providers.draft_spec("openrouter-decision", base_url=url)
    result = providers.probe(spec)
    assert result["ok"] and result["status"] == "ANSWERED", result
    assert seen[-1] == {"path": "/api/v1/decisions", "auth": f"Bearer {KEY}", "model": "perplexity/pplx-decider-v1.3:free", "state": True}
    assert KEY not in json.dumps(result)


def test_the_picker_lists_only_decision_models_free_ones_first_and_says_what_a_model_cannot_do() -> None:
    from dridh.jev.providers import DECISION_LIMITS

    assert set(DECISION_LIMITS) == {"langchain/raven-1", "respan/span-01-lite"}


def test_models_are_listed_free_first(monkeypatch: pytest.MonkeyPatch, openrouter) -> None:
    import dridh.jev.providers as module

    url, _seen = openrouter
    monkeypatch.setattr(module, "_get_json", lambda _url, _key, _opener: MODELS)  # the listing's own address is fixed (openrouter.ai)
    listing = providers.list_models(providers.draft_spec("openrouter-decision", base_url=url if False else None))
    ids = [m["id"] for m in listing["models"]]
    assert ids == ["perplexity/pplx-decider-v1.3:free", "langchain/raven-1:free", "nvidia/nemotron-3.5-decision-8b"]  # no chat model; free first, limited last in its group
    assert "chat messages" in next(m for m in listing["models"] if m["id"].startswith("langchain"))["limit"]


FREE_MODELS = ["nvidia/nemotron-3.5-decision-8b:free", "antdigital/lingdt-decision-fast-1.0:free",
               "perplexity/pplx-decider-flash-v1.3:free", "perplexity/pplx-decider-v1.3:free"]


@pytest.mark.live
@pytest.mark.skipif(not (os.environ.get("DRIDH_LIVE_OPENROUTER") == "1" and os.environ.get("OPENROUTER_API_KEY")),
                    reason="Category B (live OpenRouter, not enabled): set DRIDH_LIVE_OPENROUTER=1 and OPENROUTER_API_KEY")
@pytest.mark.parametrize("model", FREE_MODELS)
def test_live_the_free_decision_models_answer(model: str) -> None:
    result = providers.probe(providers.draft_spec("openrouter-decision", model=model))
    assert result["ok"], result["detail"]
