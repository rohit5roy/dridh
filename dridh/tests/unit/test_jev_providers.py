"""Jev providers: OpenAI-compatible answers, the priority chain, safe configuration. Local stub servers only."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from dridh.common.errors import DridhError
from dridh.config.dridh_yaml import CONFIG_FILENAME, JevProviderConfig, load_config
from dridh.jev import JevClient, JevQuestion, JevStatus
from dridh.jev import providers as jev_providers
from dridh.jev.evaluation import JevEvaluationService, default_evaluation_questions
from dridh.workspace.layout import init_workspace

QUESTIONS = [
    JevQuestion("readiness", "noul", "How ready?"),
    JevQuestion("route", "choice", "Which team?", {"billing": "Charges", "shipping": "Delivery", "other": "Anything else"}),
    JevQuestion("grade", "score", "Grade it.", ["poor", "fair", "good"]),
]
GOOD = {"answers": {"readiness": {"type": "noul", "noul": 0.93},
                    "route": {"type": "choice", "choice": "billing", "confidence": 0.8},
                    "grade": {"type": "score", "score": 2, "confidence": 0.7}}}


EVAL = {"answers": {"readiness": {"type": "noul", "noul": 0.97}, "next_action": {"type": "choice", "choice": "ready", "confidence": 0.9}}}


def fallback(question: JevQuestion):
    return {"type": question.type, "fallback": True}


class Chat:
    """A local chat-completions server; ``mode`` picks its behaviour."""

    def __init__(self) -> None:
        self.mode = "ok"
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def _send(self, code, body):
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):  # noqa: N802
                outer.requests.append({"path": self.path, "auth": self.headers.get("Authorization")})
                self._send(200, {"data": [{"id": "vendor/zeta", "context_length": 8000, "pricing": {"prompt": "0.000001"}}, {"id": "vendor/alpha"}, {"nope": 1}]})

            def do_POST(self):  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                outer.requests.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
                if outer.mode == "down":
                    self._send(503, {"error": "overloaded"})
                    return
                content = {"ok": json.dumps(GOOD), "eval": json.dumps(EVAL), "fenced": "```json\n" + json.dumps(GOOD) + "\n```",
                           "prose": "Sure! Here you go.", "bad-choice": json.dumps({"answers": {**GOOD["answers"], "route": {"type": "choice", "choice": "nope", "confidence": 0.5}}}),
                           "bad-confidence": json.dumps({"answers": {**GOOD["answers"], "route": {"type": "choice", "choice": "billing", "confidence": 7}}}),
                           "missing": json.dumps({"answers": {"readiness": {"type": "noul", "noul": 0.9}}})}[outer.mode]
                self._send(200, {"choices": [{"message": {"role": "assistant", "content": content}}]})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()


@pytest.fixture()
def chat():
    server = Chat()
    yield server
    server.close()


def client(chat: Chat, **kw) -> JevClient:
    return JevClient(base_url=chat.url, model="vendor/alpha", api_key="synthetic-jev-provider-key-4d2b81", kind="openai_compatible", name="gateway",
                     sleep=lambda _s: None, **kw)


def test_chat_answers_are_strict_typed_answers_without_invented_probabilities(chat: Chat) -> None:
    outcome = client(chat).evaluate("Plan is complete.", QUESTIONS, fallback)
    assert outcome.status is JevStatus.ANSWERED and outcome.decided_by_jev
    assert outcome.answers["readiness"] == {"type": "noul", "noul": 0.93}
    route = outcome.answers["route"]
    assert route["choice"] == "billing" and route["confidence"] == 0.8
    assert "probabilities" not in route  # a chat model states a confidence; Dridh never turns it into probabilities
    assert "probabilities" not in outcome.answers["grade"]
    assert outcome.answers["grade"]["score"] == 2 and outcome.answers["grade"]["legend"] == {"0": "poor", "1": "fair", "2": "good"}
    assert (outcome.provider, outcome.model, outcome.kind, outcome.self_reported) == ("gateway", "vendor/alpha", "openai_compatible", True)


def test_the_request_is_a_chat_completion_with_the_key_in_the_header_only(chat: Chat) -> None:
    client(chat).evaluate("Plan is complete.", QUESTIONS, fallback)
    request = chat.requests[0]
    assert request["path"] == "/chat/completions" and request["auth"] == "Bearer synthetic-jev-provider-key-4d2b81"
    body = request["body"]
    assert body["model"] == "vendor/alpha" and body["temperature"] == 0 and body["response_format"] == {"type": "json_object"}
    assert "synthetic-jev-provider-key-4d2b81" not in json.dumps(body)
    assert "Plan is complete." in body["messages"][1]["content"] and "billing" in body["messages"][1]["content"]


def test_fenced_json_is_accepted(chat: Chat) -> None:
    chat.mode = "fenced"
    assert client(chat).evaluate("x", QUESTIONS, fallback).decided_by_jev


@pytest.mark.parametrize("mode", ["prose", "bad-choice", "bad-confidence", "missing"])
def test_anything_off_is_malformed_and_falls_back(chat: Chat, mode: str) -> None:
    chat.mode = mode
    outcome = client(chat).evaluate("x", QUESTIONS, fallback)
    assert outcome.status is JevStatus.MALFORMED and outcome.used_fallback and not outcome.self_reported
    assert outcome.answers["readiness"] == {"type": "noul", "fallback": True}


def test_provider_outage_is_reported_after_a_bounded_retry(chat: Chat) -> None:
    chat.mode = "down"
    outcome = client(chat).evaluate("x", QUESTIONS, fallback)
    assert outcome.status is JevStatus.PROVIDER_FAILURE and outcome.attempts == 2 and len(chat.requests) == 2


def test_the_chain_uses_the_first_provider_that_answers(chat: Chat) -> None:
    dead = JevClient(base_url="http://127.0.0.1:9", model="m", timeout_seconds=1, sleep=lambda _s: None, name="opencode")
    outcome = jev_providers.JevChain([dead, client(chat)]).evaluate("x", QUESTIONS, fallback)
    assert outcome.decided_by_jev and outcome.provider == "gateway"
    assert "opencode: unavailable" in outcome.detail


def test_the_chain_falls_back_to_deterministic_answers_and_names_every_failure(chat: Chat) -> None:
    chat.mode = "down"
    dead = JevClient(base_url="http://127.0.0.1:9", model="m", timeout_seconds=1, sleep=lambda _s: None, name="opencode")
    outcome = jev_providers.JevChain([dead, client(chat)]).evaluate("x", QUESTIONS, fallback)
    assert outcome.used_fallback and outcome.provider == "opencode"
    assert [item.split(":")[0] for item in outcome.details] == ["opencode", "gateway"]


# --- configuration --------------------------------------------------------------------------------------------------

def provider(**kw) -> dict:
    return {"name": "router", "kind": "openai_compatible", "base_url": "https://openrouter.ai/api/v1", "model": "vendor/alpha",
            "key_env": "OPENROUTER_API_KEY", **kw}


@pytest.mark.parametrize("patch,message", [
    ({"name": "Bad Name"}, "lowercase"),
    ({"key_env": "sk-or-v1-abcdef"}, "NAME of an environment variable"),
    ({"base_url": "http://example.com/v1"}, "https"),
    ({"base_url": "https://user:pw@example.com/v1"}, "credentials"),
    ({"base_url": "https://example.com/v1?key=1"}, "credentials"),
    ({"base_url": "ftp://example.com"}, "http(s)"),
    ({"model": "two words"}, "without spaces"),
    ({"kind": "other"}, "kind"),
])
def test_unsafe_or_malformed_provider_settings_are_refused(patch: dict, message: str) -> None:
    with pytest.raises(ValidationError) as caught:
        JevProviderConfig(**provider(**patch))
    assert message in str(caught.value)


def test_plain_http_is_allowed_only_for_a_local_server() -> None:
    assert JevProviderConfig(**provider(base_url="http://localhost:4000/")).base_url == "http://localhost:4000"
    assert JevProviderConfig(**provider(base_url="http://127.0.0.1:11434/v1")).base_url == "http://127.0.0.1:11434/v1"


@pytest.fixture()
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    for name in ("DRIDH_JEV_URL", "DRIDH_JEV_API_KEY", "OPENCODE_PROVIDER_CREDENTIAL", "DRIDH_JEV_MODEL", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    info, _ = init_workspace(tmp_path, mode="new")
    return info


def listed(info) -> list[str]:
    return [p["name"] for p in yaml.safe_load((info.root / CONFIG_FILENAME).read_text())["jev"]["providers"]]


def test_without_a_list_the_built_in_default_is_used_and_needs_credentials(workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    first = jev_providers.specs(workspace)[0]
    assert (first.name, first.kind, first.model, first.base_url, first.builtin) == ("opencode", "systemone", "jev-1.13-free", "https://opencode.ai", True)
    assert first.key_status() == "optional"  # the free model needs no key, but nothing is sent until the person chooses it
    assert jev_providers.status(workspace)["configured"] is False and first.chosen is False
    monkeypatch.setenv("OPENCODE_PROVIDER_CREDENTIAL", "synthetic")
    assert jev_providers.specs(workspace)[0].base_url == "https://opencode.ai"
    monkeypatch.setenv("DRIDH_JEV_MODEL", "other-model")
    assert jev_providers.specs(workspace)[0].model == "other-model"


def test_adding_a_first_choice_keeps_the_default_as_a_fallback_with_its_key(workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_PROVIDER_CREDENTIAL", "synthetic")
    jev_providers.upsert(workspace, JevProviderConfig(**provider()), first=True)
    assert listed(workspace) == ["router", "opencode"]
    config = load_config(workspace.root / CONFIG_FILENAME)
    assert config.jev.providers[1].key_env == "OPENCODE_PROVIDER_CREDENTIAL"
    assert "synthetic" not in (workspace.root / CONFIG_FILENAME).read_text()  # only the NAME of the variable is saved
    assert jev_providers.specs(workspace)[1].key_status() == "found"


def test_adding_as_a_fallback_keeps_the_current_first_choice(workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_PROVIDER_CREDENTIAL", "synthetic")
    jev_providers.upsert(workspace, JevProviderConfig(**provider()), first=False)
    assert listed(workspace) == ["opencode", "router"]


def test_select_reorders_and_can_change_the_model_but_cannot_add_an_address(workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    jev_providers.upsert(workspace, JevProviderConfig(**provider()), first=True)
    jev_providers.upsert(workspace, JevProviderConfig(**provider(name="local", base_url="http://localhost:4000", key_env=None)), first=False)
    jev_providers.select(workspace, "local", model="vendor/zeta")
    assert listed(workspace) == ["local", "router"]
    assert jev_providers.specs(workspace)[0].model == "vendor/zeta"
    with pytest.raises(DridhError) as caught:
        jev_providers.select(workspace, "attacker")
    assert "not a configured Jev provider" in str(caught.value)
    with pytest.raises(ValidationError):
        jev_providers.select(workspace, "router", model="two words")


def test_remove_and_duplicates(workspace) -> None:
    jev_providers.upsert(workspace, JevProviderConfig(**provider()), first=True)
    jev_providers.upsert(workspace, JevProviderConfig(**provider(model="vendor/zeta")), first=True)
    assert listed(workspace) == ["router"]  # same name replaces, it does not duplicate
    jev_providers.remove(workspace, "router")
    assert listed(workspace) == []
    with pytest.raises(DridhError):
        jev_providers.remove(workspace, "router")


def test_list_models_and_probe_against_a_server(chat: Chat, workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "synthetic-jev-provider-key-4d2b81")
    spec = jev_providers.ProviderSpec("router", "openai_compatible", chat.url, "vendor/alpha", "OPENROUTER_API_KEY")
    listing = jev_providers.list_models(spec)
    assert [m["id"] for m in listing["models"]] == ["vendor/alpha", "vendor/zeta"]
    assert listing["models"][1] == {"id": "vendor/zeta", "context": 8000, "prompt_price": "0.000001", "free": False}
    assert chat.requests[0] == {"path": "/models", "auth": "Bearer synthetic-jev-provider-key-4d2b81"}
    chat.mode = "ok"
    # the sample answers are not for the sample questions, so the test reports a malformed reply rather than success
    result = jev_providers.probe(spec)
    assert result["ok"] is False and result["status"] == "MALFORMED"
    assert "synthetic-jev-provider-key-4d2b81" not in json.dumps(result)


def test_probe_says_when_the_key_is_missing_without_calling_out(workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    spec = jev_providers.ProviderSpec("router", "openai_compatible", "https://openrouter.ai/api/v1", "m", "OPENROUTER_API_KEY")
    result = jev_providers.probe(spec)
    assert result["status"] == "KEY_MISSING" and "OPENROUTER_API_KEY" in result["detail"]


def test_systemone_offers_only_its_known_model() -> None:
    spec = jev_providers.ProviderSpec("opencode", "systemone", "https://opencode.ai", "jev-1.13-free", "OPENCODE_PROVIDER_CREDENTIAL")
    listing = jev_providers.list_models(spec)
    assert listing["listed"] is False and listing["models"] == [{"id": "jev-1.13-free", "free": True}]


# --- what an evaluation records ---------------------------------------------------------------------------------------

def test_an_evaluation_records_the_real_provider_and_model(chat: Chat, workspace) -> None:
    chat.mode = "eval"
    service = JevEvaluationService(workspace, client=jev_providers.JevChain([client(chat)]))
    result = service.evaluate("All stories done.", default_evaluation_questions("story_readiness"), subject_type="TASK", subject_id="s1",
                              agent_id="dridh/test", session_id=None, evaluation_level="TASK", task_type="story_readiness")
    assert result.decision == "ADVICE_ONLY" and not result.used_fallback  # a chat model never passes a threshold
    assert result.readiness_probability is None
    from dridh.state.store import StateStore

    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        row = store.read().execute("SELECT provider, model, output_json, rationale FROM jev_evaluation").fetchone()
        health = store.read().execute("SELECT provider, model, status FROM jev_provider_health").fetchone()
    assert (row[0], row[1]) == ("gateway", "vendor/alpha") and tuple(health) == ("gateway", "vendor/alpha", "HEALTHY")
    output = json.loads(row[2])
    assert output["provider_kind"] == "openai_compatible" and output["confidence_basis"] == "self_reported"
    assert output["advice_only"] is True and row[3].startswith("Advice only") and "no threshold applies" in row[3]


def test_status_asks_for_a_choice_only_after_repeated_failures(workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_PROVIDER_CREDENTIAL", "synthetic")
    assert jev_providers.status(workspace)["needs_choice"] is False
    from dridh.state.execution import JevRepository
    from dridh.state.store import StateStore

    def record(status: str, n: int) -> None:
        with StateStore(workspace.state_db, workspace.workspace_id) as store, store.transaction() as conn:
            for i in range(n):
                JevRepository(conn, workspace.workspace_id).provider_health(health_id=f"h-{status}-{n}-{i}", provider="opencode", status=status, model="jev-1.13-free")

    record("UNAVAILABLE", 2)
    assert jev_providers.status(workspace)["needs_choice"] is False
    record("UNAVAILABLE", 1)
    state = jev_providers.status(workspace)
    assert state["needs_choice"] is True and "did not answer" in state["reason"]
    record("HEALTHY", 1)
    assert jev_providers.status(workspace)["needs_choice"] is False


def test_every_provider_that_was_asked_gets_a_health_row_even_when_a_fallback_answers(chat: Chat, workspace) -> None:
    chat.mode = "eval"
    dead = JevClient(base_url="http://127.0.0.1:9", model="m", timeout_seconds=1, sleep=lambda _s: None, name="opencode")
    service = JevEvaluationService(workspace, client=jev_providers.JevChain([dead, client(chat)]))
    result = service.evaluate("All stories done.", default_evaluation_questions("story_readiness"), subject_type="TASK", subject_id="s1",
                              agent_id="dridh/test", session_id=None, evaluation_level="TASK", task_type="story_readiness")
    assert not result.used_fallback
    from dridh.state.store import StateStore

    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        rows = store.read().execute("SELECT provider, status FROM jev_provider_health ORDER BY rowid").fetchall()
    assert [tuple(r) for r in rows] == [("opencode", "UNAVAILABLE"), ("gateway", "HEALTHY")]


def test_an_unconfigured_jev_is_never_reported_as_not_answering(workspace) -> None:
    from dridh.state.execution import JevRepository
    from dridh.state.store import StateStore

    with StateStore(workspace.state_db, workspace.workspace_id) as store, store.transaction() as conn:
        for i in range(5):
            JevRepository(conn, workspace.workspace_id).provider_health(health_id=f"d{i}", provider="opencode", status="DEGRADED", model="jev-1.13-free")
    state = jev_providers.status(workspace)
    assert state["configured"] is False and state["needs_choice"] is False and "not set up" in state["reason"]


def test_the_reason_names_the_provider_that_is_answering_instead(workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    from dridh.state.execution import JevRepository
    from dridh.state.store import StateStore

    monkeypatch.setenv("OPENCODE_PROVIDER_CREDENTIAL", "synthetic")
    jev_providers.upsert(workspace, JevProviderConfig(**provider(name="gateway", base_url="http://localhost:4000", key_env=None)), first=False)
    with StateStore(workspace.state_db, workspace.workspace_id) as store, store.transaction() as conn:
        repo = JevRepository(conn, workspace.workspace_id)
        for i in range(3):
            repo.provider_health(health_id=f"u{i}", provider="opencode", status="UNAVAILABLE", model="jev-1.13-free")
        repo.provider_health(health_id="ok", provider="gateway", status="HEALTHY", model="vendor/alpha")
    state = jev_providers.status(workspace)
    assert state["needs_choice"] is True and state["covered_by_fallback"] is True
    assert "gateway is answering instead" in state["reason"]


def test_opencode_gateway_requests_carry_its_session_header_and_others_do_not() -> None:
    """OpenCode's gateways (Zen, OpenCode Go) refuse a chat request without `x-opencode-session` (HTTP 400
    MissingSessionID): a person's OpenCode Go subscription could not answer Jev. Only that host gets the header."""
    sent: list[dict[str, str]] = []

    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def read(self, _limit: int) -> bytes:
            return json.dumps({"choices": [{"message": {"role": "assistant", "content": json.dumps(GOOD)}}]}).encode()

    def opener(request, timeout):  # noqa: ARG001
        sent.append({k.lower(): v for k, v in request.header_items()})
        return Reply()

    for base_url in ("https://opencode.ai/zen/go/v1", "https://openrouter.ai/api/v1"):
        outcome = JevClient(base_url=base_url, model="beam-contributor", api_key="synthetic-jev-provider-key-4d2b81",
                            kind="openai_compatible", name="judge", opener=opener, sleep=lambda _s: None).evaluate(
            "Plan is complete.", QUESTIONS, fallback)
        assert outcome.status is JevStatus.ANSWERED
    gateway, other = sent
    assert gateway["x-opencode-session"].startswith("dridh-jev-") and "x-opencode-session" not in other
    assert gateway["authorization"] == other["authorization"] == "Bearer synthetic-jev-provider-key-4d2b81"
