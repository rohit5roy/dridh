"""Jev: decision models versus chat models, the address Dridh calls, and where keys may be kept. Local stub servers only."""

from __future__ import annotations

import json
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

from dridh.common.errors import DridhError
from dridh.config.dridh_yaml import CONFIG_FILENAME, JevProviderConfig, load_config, load_user_config
from dridh.jev import JevClient, JevQuestion, JevStatus, providers
from dridh.jev.client import CHAT_PATH, ENDPOINT_PATH, normalise_address
from dridh.workspace.layout import init_workspace

KEY = "synthetic-provider-key-7f3a91c2"
QUESTION = [JevQuestion("readiness", "noul", "How ready?"),
            JevQuestion("next_action", "choice", "What next?", {"ready": "Go on.", "repair": "Fix first.", "human": "Ask."})]
DECISION_ANSWER = {"model": "m", "answers": {"readiness": {"type": "noul", "noul": 0.91},
                                             "next_action": {"type": "choice", "choice": "ready", "confidence": 0.9,
                                                             "probabilities": {"ready": 0.9, "repair": 0.05, "human": 0.05}}}}
CHAT_ANSWER = {"answers": {"readiness": {"type": "noul", "noul": 0.91},
                           "next_action": {"type": "choice", "choice": "ready", "confidence": 0.9}}}


def fallback(question: JevQuestion):
    return {"type": question.type, "fallback": True}


class Provider:
    """Answers as a decision model at the decision endpoint (``serves="decision"``) or as a chat model at the
    chat-completions endpoint (``serves="chat"``); anything else is 404. Records each request's path and key."""

    def __init__(self, serves: str) -> None:
        self.serves, self.delay = serves, 0.0
        self.decision_path = ENDPOINT_PATH  # where it answers as a decision model
        self.chat_reply: dict | None = None  # a chat reply other than the well-formed answer
        self.requests: list[tuple[str, str | None]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def _send(self, code: int, body: dict) -> None:
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):  # noqa: N802
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                outer.requests.append((self.path, self.headers.get("Authorization")))
                time.sleep(outer.delay)
                if outer.serves == "decision" and self.path == outer.decision_path:
                    self._send(200, DECISION_ANSWER)
                elif outer.serves == "chat" and self.path.endswith(CHAT_PATH):
                    self._send(200, outer.chat_reply or {"choices": [{"message": {"role": "assistant", "content": json.dumps(CHAT_ANSWER)}}]})
                else:
                    self._send(404, {"error": "no such route"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()


@pytest.fixture()
def decision():
    server = Provider("decision")
    yield server
    server.close()


@pytest.fixture()
def chat():
    server = Provider("chat")
    yield server
    server.close()


@pytest.fixture()
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "home-config"))
    for name in ("OPENCODE_PROVIDER_CREDENTIAL", "DRIDH_JEV_API_KEY", "DRIDH_JEV_URL", "DRIDH_JEV_PATH"):
        monkeypatch.delenv(name, raising=False)
    root = tmp_path / "proj"
    root.mkdir()
    info, _ = init_workspace(root, mode="new")
    return info


def write_providers(info, providers_list: list[dict]) -> None:
    path = info.root / CONFIG_FILENAME
    data = yaml.safe_load(path.read_text())
    data.setdefault("jev", {})["providers"] = providers_list
    path.write_text(yaml.safe_dump(data))


# --- the address Dridh calls ------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("given", "kind", "called", "noted"), [
    ("https://gw.example/v1/chat/completions", "openai_compatible", "https://gw.example/v1", "Removed /chat/completions"),
    ("https://gw.example/v1/", "openai_compatible", "https://gw.example/v1", None),
    ("https://gw.example", "openai_compatible", "https://gw.example", "usually ends in a version"),
    ("https://dm.example/inference/systemone/v1/systemone", "systemone", "https://dm.example", "Removed /inference/systemone"),
    ("https://dm.example/", "systemone", "https://dm.example", None),
])
def test_a_pasted_endpoint_is_removed_and_a_missing_version_is_noted(given: str, kind: str, called: str, noted: str | None) -> None:
    address, notes = normalise_address(given, kind)
    assert address == called
    assert (noted is None and notes == []) or any(noted in note for note in notes)


def test_a_chat_address_pasted_with_its_endpoint_now_works(chat: Provider) -> None:
    client = JevClient(base_url=f"{chat.url}/v1/chat/completions", model="m", api_key=KEY, kind="openai_compatible", sleep=lambda _s: None)
    outcome = client.evaluate("state", QUESTION, fallback)
    assert outcome.status is JevStatus.ANSWERED and chat.requests[-1][0] == "/v1/chat/completions"  # not doubled


def test_an_http_error_names_the_url_called_and_how_to_fix_it(decision: Provider) -> None:
    client = JevClient(base_url=decision.url, model="m", api_key=KEY, kind="openai_compatible", sleep=lambda _s: None)
    outcome = client.evaluate("state", QUESTION, fallback)
    assert outcome.status is JevStatus.PROVIDER_FAILURE
    assert f"{decision.url}{CHAT_PATH}" in outcome.detail and "A decision model's path can be set" in outcome.detail


def test_a_timeout_says_how_long_each_attempt_waited(chat: Provider) -> None:
    chat.delay = 0.6
    client = JevClient(base_url=f"{chat.url}/v1", model="slow-model", api_key=KEY, kind="openai_compatible", timeout_seconds=0.2,
                       sleep=lambda _s: None)
    outcome = client.evaluate("state", QUESTION, fallback)
    assert outcome.status is JevStatus.TIMEOUT
    assert "2 attempts of 0.2 seconds each" in outcome.detail and "slow-model" in outcome.detail


# --- decision model or chat model -------------------------------------------------------------------------------------

@pytest.mark.parametrize(("reply", "says"), [
    ({"choices": [{"finish_reason": "length", "message": {"role": "assistant", "content": None, "reasoning": "thinking..."}}]},
     "used its whole answer budget thinking"),
    ({"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": ""}}]}, "returned an empty answer"),
    ({"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "I think it is ready."}}]},
     "not with the JSON answers asked for"),
])
def test_a_chat_model_that_does_not_answer_in_json_is_told_apart(chat: Provider, reply: dict, says: str) -> None:
    chat.chat_reply = reply
    client = JevClient(base_url=f"{chat.url}/v1", model="m", api_key=KEY, kind="openai_compatible", sleep=lambda _s: None)
    outcome = client.evaluate("state", QUESTION, fallback)
    assert outcome.status is JevStatus.MALFORMED and outcome.used_fallback
    assert says in outcome.detail


def test_a_decision_model_can_live_at_any_address(decision: Provider, workspace) -> None:
    spec = providers.draft_spec("custom", base_url=decision.url, model="decision-1", kind="systemone")
    result = providers.probe(spec)
    assert result["ok"] and decision.requests[-1][0] == ENDPOINT_PATH and result["kind_label"] == "decision model"
    assert not result["self_reported"]


def test_testing_another_address_finds_out_which_kind_it_is(decision: Provider, chat: Provider) -> None:
    found_decision = providers.probe(providers.draft_spec("custom", base_url=decision.url, model="d"))
    found_chat = providers.probe(providers.draft_spec("custom", base_url=f"{chat.url}/v1", model="c"))
    assert found_decision["ok"] and found_decision["detected_kind"] == "systemone"
    assert found_chat["ok"] and found_chat["detected_kind"] == "openai_compatible" and "advice only" in found_chat["detail"]


def test_a_litellm_gateway_is_tried_as_a_decision_model_first(decision: Provider, chat: Provider) -> None:
    assert providers.PRESETS["litellm"]["kind"] == "auto"  # never assumed to be chat: a gateway may front SystemOne
    in_front_of_systemone = providers.probe(providers.draft_spec("litellm", base_url=decision.url, model="d"))
    in_front_of_chat = providers.probe(providers.draft_spec("litellm", base_url=f"{chat.url}/v1", model="c"))
    assert in_front_of_systemone["ok"] and in_front_of_systemone["detected_kind"] == "systemone"
    assert in_front_of_chat["ok"] and in_front_of_chat["detected_kind"] == "openai_compatible"


def test_a_chat_model_is_advice_only_and_never_passes_a_threshold(chat: Provider, workspace) -> None:
    from dridh.automation.evidence import jev_passes
    from dridh.jev.checkpoints import run_checkpoint
    from dridh.jev.evaluation import JevEvaluationService

    client = JevClient(base_url=f"{chat.url}/v1", model="c", api_key=KEY, kind="openai_compatible", name="gw", sleep=lambda _s: None)
    service = JevEvaluationService(workspace, client=providers.JevChain([client]))
    result = run_checkpoint(workspace, stage="executor", subject_id="s1", agent_id="dridh/test", summary="All done.", service=service)
    assert result["decision"] == "ADVICE_ONLY" and result["advice_only"] and result["threshold"] is None and not result["flagged"]
    passed, why = jev_passes(result)
    assert passed is False and "advice only" in why


# --- keys --------------------------------------------------------------------------------------------------------------

def test_a_key_may_be_given_as_env_file_or_itself(chat: Provider, workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    key_file = tmp_path / "key.txt"
    key_file.write_text(KEY + "\n")
    monkeypatch.setenv("GW_KEY", KEY)
    for reference in ("{env:GW_KEY}", f"{{file:{key_file}}}", KEY):
        write_providers(workspace, [{"name": "gw", "kind": "openai_compatible", "base_url": f"{chat.url}/v1", "model": "c",
                                     "api_key": reference}])
        spec = providers.specs(workspace)[0]
        assert spec.key_status() == "found" and KEY not in json.dumps(spec.public())
        assert providers.probe(spec)["ok"] and chat.requests[-1][1] == f"Bearer {KEY}"


def test_a_key_itself_is_refused_in_a_file_git_tracks(chat: Provider, workspace) -> None:
    write_providers(workspace, [{"name": "gw", "kind": "openai_compatible", "base_url": f"{chat.url}/v1", "model": "c", "api_key": KEY}])
    subprocess.run(["git", "init", "-q"], cwd=workspace.root, check=True)
    subprocess.run(["git", "add", CONFIG_FILENAME], cwd=workspace.root, check=True)
    spec = providers.specs(workspace)[0]
    assert spec.key_status() == "refused" and spec.api_key() is None
    result = providers.probe(spec)
    assert result["status"] == "KEY_REFUSED" and "dridh jev key gw" in result["detail"] and chat.requests == []
    with pytest.raises(DridhError, match="cannot be saved in dridh.yaml while Git tracks it"):
        providers.upsert(workspace, JevProviderConfig(name="other", kind="openai_compatible", base_url=f"{chat.url}/v1", model="c",
                                                      api_key=KEY), first=False)


def test_a_key_saved_in_your_own_file_is_used_by_name_and_kept_private(chat: Provider, workspace) -> None:
    write_providers(workspace, [{"name": "gw", "kind": "openai_compatible", "base_url": f"{chat.url}/v1", "model": "c"}])
    path = providers.set_key("gw", KEY)
    assert oct(path.stat().st_mode & 0o777) == "0o600" and load_user_config().jev.keys == {"gw": KEY}
    spec = providers.specs(workspace)[0]
    assert spec.key_from == "user" and spec.key_status() == "found" and spec.key_hint() == "key: saved in your Dridh settings"
    assert providers.probe(spec)["ok"]
    assert KEY not in (workspace.root / CONFIG_FILENAME).read_text()  # the project file never holds it
    providers.clear_key("gw")
    assert load_user_config().jev.keys == {}


def test_a_local_server_without_a_key_is_not_reported_as_missing(chat: Provider, workspace) -> None:
    write_providers(workspace, [{"name": "litellm", "kind": "openai_compatible", "base_url": f"{chat.url}/v1", "model": "c",
                                 "key_env": "LITELLM_API_KEY"}])
    spec = providers.specs(workspace)[0]
    assert spec.key_status() == "optional"
    assert providers.probe(spec)["ok"]


def test_an_invalid_key_is_never_echoed_in_the_error(workspace) -> None:
    write_providers(workspace, [{"name": "gw", "kind": "openai_compatible", "base_url": "https://gw.example/v1", "model": "c",
                                 "api_key": "has spaces in-it-secret"}])
    with pytest.raises(DridhError) as caught:
        load_config(workspace.root / CONFIG_FILENAME)
    assert "in-it-secret" not in str(caught.value) + "".join(caught.value.details)


def test_the_builtin_systemone_reads_opencodes_own_key_name_and_says_when_none_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("DRIDH_JEV_URL", "DRIDH_JEV_API_KEY", "OPENCODE_PROVIDER_CREDENTIAL", "OPENCODE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DRIDH_JEV_MODEL", "jev-1.13")  # a model that needs a key (the free one needs none)
    missing = providers.probe(providers.builtin_spec())
    assert missing["status"] == "KEY_MISSING" and "dridh jev key opencode" in missing["detail"] and "address" not in missing["detail"]
    monkeypatch.delenv("DRIDH_JEV_MODEL")
    monkeypatch.setenv("OPENCODE_API_KEY", KEY)
    spec = providers.builtin_spec()
    assert spec.base_url == "https://opencode.ai" and spec.key_status() == "found"
    assert JevClient(model="jev-1.13-free").base_url == "https://opencode.ai"


# ------------------------------------------------------------------------------- a decision model at its own path

def test_a_decision_model_is_called_at_the_path_it_is_configured_with(decision: Provider, workspace) -> None:
    decision.decision_path = "/v2/decide"
    spec = providers.draft_spec("custom", base_url=decision.url, model="d", kind="systemone", path="v2/decide/")
    assert spec.path == "/v2/decide" and spec.public()["endpoint"] == f"{decision.url}/v2/decide"
    result = providers.probe(spec)
    assert result["ok"] and decision.requests[-1][0] == "/v2/decide"
    providers.upsert(workspace, spec.to_config(), first=True)
    saved = load_config(workspace.root / CONFIG_FILENAME).jev.providers[0]
    assert saved.path == "/v2/decide" and providers.specs(workspace)[0].path == "/v2/decide"  # kept in dridh.yaml and used


def test_without_a_path_the_systemone_path_is_used_and_not_written(decision: Provider, workspace) -> None:
    spec = providers.draft_spec("custom", base_url=decision.url, model="d", kind="systemone")
    assert spec.path is None and spec.public()["path"] == ENDPOINT_PATH and providers.probe(spec)["ok"]
    assert "path" not in spec.to_config().model_dump(exclude_none=True)


def test_testing_another_address_tries_the_given_decision_path_first(decision: Provider) -> None:
    decision.decision_path = "/elsewhere/decide"
    found = providers.probe(providers.draft_spec("litellm", base_url=decision.url, model="d", path="/elsewhere/decide"))
    assert found["ok"] and found["detected_kind"] == "systemone"


def test_a_pasted_address_ending_in_the_path_is_trimmed() -> None:
    assert normalise_address("https://gateway.example.com/team/v2/decide", "systemone", "/v2/decide")[0] == "https://gateway.example.com/team"


@pytest.mark.parametrize("bad", ["/a?b=1", "/../x", "/a b", "http://x/y"])
def test_a_path_that_is_not_a_plain_path_is_refused(bad: str) -> None:
    with pytest.raises(ValueError):
        JevProviderConfig(name="d", kind="systemone", base_url="https://example.com", model="m", path=bad)


def test_a_path_is_refused_for_a_chat_model() -> None:
    with pytest.raises(ValueError, match="path is for decision models"):
        JevProviderConfig(name="c", kind="openai_compatible", base_url="https://example.com/v1", model="m", path="/x")
    with pytest.raises(DridhError, match="A path is for decision models"):
        providers.draft_spec("openrouter", model="m", path="/x")


def test_the_builtin_systemone_takes_its_path_from_the_environment(decision: Provider, monkeypatch: pytest.MonkeyPatch) -> None:
    decision.decision_path = "/custom/systemone"
    monkeypatch.setenv("DRIDH_JEV_URL", decision.url)
    monkeypatch.setenv("DRIDH_JEV_PATH", "/custom/systemone")
    monkeypatch.setenv("DRIDH_JEV_API_KEY", KEY)
    spec = providers.builtin_spec()
    assert spec.path == "/custom/systemone" and providers.probe(spec)["ok"]
