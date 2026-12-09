"""Jev providers: which evaluator answers, in what order, and how a person changes that.

``dridh.yaml`` holds a priority list under ``jev.providers``. Each entry names the environment variable that holds
its key; the key itself is never written anywhere. With no list, the built-in default is used: OpenCode SystemOne,
configured by the DRIDH_JEV_* environment variables exactly as before.

Changing the list changes where project summaries are sent, so it is a human action (CLI or panel). An agent can only
choose among providers a person already configured (``select``), never add an address.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from pydantic import ValidationError

from dridh.common.errors import DridhError, ErrorCode
from dridh.common.redaction import redact
from dridh.config.dridh_yaml import CONFIG_FILENAME, DridhConfig, JevProviderConfig, load_config, save_config
from dridh.jev.client import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    DEFAULT_PROVIDER_NAME,
    JevClient,
    JevOutcome,
    JevQuestion,
    JevStatus,
)
from dridh.workspace.layout import WorkspaceInfo

BUILTIN_KEY_ENVS = ("DRIDH_JEV_API_KEY", "OPENCODE_PROVIDER_CREDENTIAL")
MODELS_TIMEOUT_SECONDS = 10.0
MAX_MODELS = 400
UNREACHABLE_AFTER = 3  # consecutive evaluations the first provider failed before the person is asked

# What the picker offers. ``model`` is a suggestion only for SystemOne (its one published model); the others are
# listed live from the provider. Nothing here is sent anywhere until a person chooses it and saves.
PRESETS: dict[str, dict[str, Any]] = {
    "opencode": {"label": "OpenCode SystemOne", "kind": "systemone", "base_url": DEFAULT_BASE_URL, "model": DEFAULT_MODEL,
                 "key_env": "OPENCODE_PROVIDER_CREDENTIAL", "needs_key": True,
                 "about": "Typed answers with real probabilities. The model Dridh's thresholds were tuned on."},
    "openrouter": {"label": "OpenRouter", "kind": "openai_compatible", "base_url": "https://openrouter.ai/api/v1", "model": None,
                   "key_env": "OPENROUTER_API_KEY", "needs_key": True, "about": "Any model OpenRouter offers."},
    "litellm": {"label": "LiteLLM proxy", "kind": "openai_compatible", "base_url": "http://localhost:4000", "model": None,
                "key_env": "LITELLM_API_KEY", "needs_key": False, "about": "Your own gateway in front of many providers."},
    "ollama": {"label": "Ollama or another local server", "kind": "openai_compatible", "base_url": "http://localhost:11434/v1",
               "model": None, "key_env": None, "needs_key": False, "about": "Runs on this machine; nothing leaves it."},
    "custom": {"label": "Other OpenAI-compatible address", "kind": "openai_compatible", "base_url": "", "model": None,
               "key_env": None, "needs_key": False, "about": "Any server that speaks the chat-completions API."},
}


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    kind: str
    base_url: str | None
    model: str
    key_env: str | None = None
    timeout_seconds: float | None = None
    builtin: bool = False  # the default used when dridh.yaml lists no providers

    def to_config(self) -> JevProviderConfig:
        key_env = self.key_env
        if self.builtin and key_env is None:  # writing the default into dridh.yaml keeps its key: name the variable that holds it
            key_env = next((name for name in BUILTIN_KEY_ENVS if os.environ.get(name)), "OPENCODE_PROVIDER_CREDENTIAL")
        return JevProviderConfig(name=self.name, kind=self.kind, base_url=self.base_url or "", model=self.model,
                                 key_env=key_env, timeout_seconds=self.timeout_seconds)

    def api_key(self) -> str | None:
        names = BUILTIN_KEY_ENVS if self.builtin else ((self.key_env,) if self.key_env else ())
        return next((os.environ[name] for name in names if os.environ.get(name)), None)

    def key_status(self) -> str:
        """found | missing | not_needed (no key name is configured; a local server may not want one)."""
        if self.builtin:
            return "found" if self.api_key() else "missing"
        if not self.key_env:
            return "not_needed"
        return "found" if os.environ.get(self.key_env) else "missing"

    def public(self) -> dict[str, Any]:
        return {"name": self.name, "kind": self.kind, "base_url": self.base_url, "model": self.model, "key_env": self.key_env,
                "key": self.key_status(), "builtin": self.builtin}


def preset_list() -> list[dict[str, Any]]:
    """The choices a picker shows, each with whether its key variable is set here (never the key)."""
    out = []
    for preset_id, preset in PRESETS.items():
        key = "not_needed" if not preset["key_env"] else ("found" if os.environ.get(preset["key_env"]) else "missing")
        if preset_id == "opencode":
            key = "found" if any(os.environ.get(name) for name in BUILTIN_KEY_ENVS) else "missing"
        out.append({"id": preset_id, "label": preset["label"], "kind": preset["kind"], "base_url": preset["base_url"], "model": preset["model"],
                    "key_env": preset["key_env"], "key": key, "about": preset["about"]})
    return out


def draft_spec(preset: str, *, base_url: str | None = None, model: str | None = None, key_env: str | None = None, name: str | None = None) -> ProviderSpec:
    """A provider that is not saved yet, built from a preset and the person's changes."""
    chosen = PRESETS.get(preset)
    if chosen is None:
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"Unknown preset '{preset}'.", details=(f"choose from: {', '.join(PRESETS)}",))
    address = base_url or chosen["base_url"]
    if not address:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "A custom provider needs an address.")
    config = JevProviderConfig(name=name or preset, kind=chosen["kind"], base_url=address, model=model or chosen["model"] or "pending",
                               key_env=key_env if key_env is not None else chosen["key_env"])
    return ProviderSpec(config.name, config.kind, config.base_url, config.model, config.key_env, config.timeout_seconds)


def builtin_spec() -> ProviderSpec:
    """OpenCode SystemOne as configured today: DRIDH_JEV_URL, DRIDH_JEV_MODEL, DRIDH_JEV_API_KEY / OPENCODE_PROVIDER_CREDENTIAL."""
    url = os.environ.get("DRIDH_JEV_URL")
    has_key = any(os.environ.get(name) for name in BUILTIN_KEY_ENVS)
    base = url or (DEFAULT_BASE_URL if has_key else None)
    return ProviderSpec(DEFAULT_PROVIDER_NAME, "systemone", base.rstrip("/") if base else None,
                        os.environ.get("DRIDH_JEV_MODEL") or DEFAULT_MODEL, None, None, builtin=True)


def specs(workspace: WorkspaceInfo) -> list[ProviderSpec]:
    try:
        configured = load_config(workspace.root / CONFIG_FILENAME).jev.providers
    except (OSError, ValueError):
        configured = []
    if not configured:
        return [builtin_spec()]
    return [ProviderSpec(p.name, p.kind, p.base_url, p.model, p.key_env, p.timeout_seconds) for p in configured]


def client_for(spec: ProviderSpec, *, opener: Callable[..., Any] | None = None) -> JevClient:
    if spec.builtin:
        return JevClient(base_url=spec.base_url or "", model=spec.model, opener=opener, name=spec.name)
    return JevClient(base_url=spec.base_url or "", model=spec.model, api_key=spec.api_key() or "", timeout_seconds=spec.timeout_seconds,
                     opener=opener, kind=spec.kind, name=spec.name)


class JevChain:
    """Providers in priority order. The first that answers wins; if none does, the deterministic fallback is used and the
    outcome names every provider's failure so a person can see why."""

    def __init__(self, clients: list[JevClient]) -> None:
        self.clients = clients or [JevClient(base_url="")]

    @property
    def model(self) -> str:
        return self.clients[0].model

    @property
    def name(self) -> str:
        return self.clients[0].name

    @property
    def enabled(self) -> bool:
        return any(client.enabled for client in self.clients)

    def evaluate(self, state: str, questions: list[JevQuestion], fallback: Callable[[JevQuestion], Any]) -> JevOutcome:
        failures: list[str] = []
        trail: list[tuple[str, str, str]] = []
        first: JevOutcome | None = None
        for client in self.clients:
            outcome = client.evaluate(state, questions, fallback)
            if outcome.status is not JevStatus.DISABLED:
                trail.append((client.name, client.model, outcome.status.value))
            if outcome.decided_by_jev:
                if failures:
                    outcome = replace(outcome, details=tuple(failures), detail=f"{outcome.detail} ({'; '.join(failures)})")
                return replace(outcome, trail=tuple(trail))
            if outcome.status is not JevStatus.DISABLED:
                failures.append(f"{client.name}: {outcome.status.value.lower()}")
            first = first or outcome
        assert first is not None  # at least one client always exists
        return replace(first, details=tuple(failures), trail=tuple(trail),
                       detail=first.detail + (f" Tried: {'; '.join(failures)}." if len(failures) > 1 else ""))


def build_chain(workspace: WorkspaceInfo, *, opener: Callable[..., Any] | None = None) -> JevChain:
    return JevChain([client_for(spec, opener=opener) for spec in specs(workspace)])


# --- reading the provider: models and a connection test -------------------------------------------------------------

def _get_json(url: str, key: str | None, opener: Callable[..., Any] | None) -> dict[str, Any]:
    headers = {"Accept": "application/json", "User-Agent": "dridh-jev-client/1.0"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with (opener or urllib.request.urlopen)(request, timeout=MODELS_TIMEOUT_SECONDS) as response:
            parsed = json.loads(response.read(5_000_000).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise DridhError(ErrorCode.JEV_UNAVAILABLE, f"The provider answered HTTP {exc.code} to the model list.") from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise DridhError(ErrorCode.JEV_UNAVAILABLE, str(redact(f"The provider could not be reached: {type(exc).__name__}"))) from None
    if not isinstance(parsed, dict):
        raise DridhError(ErrorCode.JEV_UNAVAILABLE, "The provider's model list is not in the expected format.")
    return parsed


def list_models(spec: ProviderSpec, *, opener: Callable[..., Any] | None = None) -> dict[str, Any]:
    """The models a provider offers. SystemOne has no list endpoint, so only its known model is offered (a person may type another)."""
    if spec.kind == "systemone":
        return {"listed": False, "models": [{"id": DEFAULT_MODEL}], "note": "SystemOne does not publish a model list; type a model name if you have another."}
    if not spec.base_url:
        raise DridhError(ErrorCode.CONFIGURATION_ERROR, "Give the provider's address first.")
    document = _get_json(f"{spec.base_url}/models", spec.api_key(), opener)
    models = []
    for item in (document.get("data") or [])[:MAX_MODELS]:
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            entry: dict[str, Any] = {"id": item["id"]}
            if isinstance(item.get("context_length"), int):
                entry["context"] = item["context_length"]
            pricing = item.get("pricing")
            if isinstance(pricing, dict) and isinstance(pricing.get("prompt"), str):
                entry["prompt_price"] = pricing["prompt"]
            models.append(entry)
    models.sort(key=lambda entry: entry["id"])
    return {"listed": True, "models": models, "count": len(models)}


SAMPLE_STATE = "Connection test. This is sample text; no project data is sent. The plan has 3 stories and every story names its use case."
SAMPLE_QUESTIONS = [
    JevQuestion("readiness", "noul", "How complete is this sample plan? Return a probability from 0 to 1."),
    JevQuestion("next_action", "choice", "What should happen next?",
                {"ready": "Move on to the next gate.", "repair": "Fix gaps first.", "human": "A person must decide."}),
]


def probe(spec: ProviderSpec, *, opener: Callable[..., Any] | None = None, timeout: float | None = None) -> dict[str, Any]:
    """One real round trip with sample text only. Never raises; says what happened in words a person can act on.
    ``timeout`` caps each attempt (a health check should not wait the full default)."""
    started = time.monotonic()
    if not spec.base_url:
        return {"ok": False, "status": "NOT_CONFIGURED", "latency_ms": 0, "detail": "No address is set for this provider.", **spec.public()}
    if spec.key_status() == "missing":
        return {"ok": False, "status": "KEY_MISSING", "latency_ms": 0,
                "detail": f"The key is not set. Export {spec.key_env or 'OPENCODE_PROVIDER_CREDENTIAL'} and try again.", **spec.public()}
    client = client_for(spec, opener=opener)
    if timeout is not None:
        client.timeout_seconds = min(client.timeout_seconds, timeout)
    outcome = client.evaluate(SAMPLE_STATE, SAMPLE_QUESTIONS, lambda question: {"type": question.type, "fallback": True})
    return {"ok": outcome.decided_by_jev, "status": outcome.status.value, "latency_ms": int((time.monotonic() - started) * 1000),
            "detail": outcome.detail, "self_reported": outcome.self_reported, **spec.public()}


# --- changing the list (human actions) ------------------------------------------------------------------------------

def describe(exc: ValidationError) -> str:
    """A validation failure in words: the reasons only, without pydantic's boilerplate."""
    return "; ".join(str(item["msg"]).removeprefix("Value error, ") for item in exc.errors()[:3])


def _config_path(workspace: WorkspaceInfo) -> Any:
    return workspace.root / CONFIG_FILENAME


def _save(workspace: WorkspaceInfo, providers: list[JevProviderConfig]) -> None:
    path = _config_path(workspace)
    data = load_config(path).model_dump()
    data["jev"]["providers"] = [provider.model_dump() for provider in providers]
    try:
        validated = DridhConfig.model_validate(data)
    except ValidationError as exc:
        raise DridhError(ErrorCode.CONFIGURATION_ERROR, "That provider setting is not valid.",
                         details=(describe(exc)[:300],)) from None
    save_config(path, validated)


def _current(workspace: WorkspaceInfo) -> list[JevProviderConfig]:
    out = []
    for spec in specs(workspace):
        if not spec.base_url:
            continue
        try:
            out.append(spec.to_config())
        except ValidationError:
            continue  # an environment-supplied default that dridh.yaml would not accept (for example plain http to a remote host)
    return out


def upsert(workspace: WorkspaceInfo, provider: JevProviderConfig, *, first: bool) -> list[ProviderSpec]:
    """Add or replace a provider by name. ``first`` makes it the first choice; otherwise it joins as a fallback (or keeps its place)."""
    others = [p for p in _current(workspace) if p.name != provider.name]
    position = next((i for i, p in enumerate(_current(workspace)) if p.name == provider.name), len(others))
    others.insert(0 if first else min(position, len(others)), provider)
    _save(workspace, others)
    return specs(workspace)


def select(workspace: WorkspaceInfo, name: str, *, model: str | None = None) -> list[ProviderSpec]:
    """Make an already-configured provider the first choice, optionally with another model. Adds no address: safe for an agent."""
    current = _current(workspace)
    chosen = next((p for p in current if p.name == name), None)
    if chosen is None:
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"'{name}' is not a configured Jev provider.",
                         details=(f"configured: {', '.join(p.name for p in current) or 'none'}",),
                         recovery="Add it first with `dridh jev setup` or from the panel's Settings.")
    if model is not None:
        chosen = JevProviderConfig.model_validate({**chosen.model_dump(), "model": model})
    _save(workspace, [chosen] + [p for p in current if p.name != name])
    return specs(workspace)


def remove(workspace: WorkspaceInfo, name: str) -> list[ProviderSpec]:
    current = _current(workspace)
    if name not in {p.name for p in current}:
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"'{name}' is not a configured Jev provider.")
    _save(workspace, [p for p in current if p.name != name])
    return specs(workspace)


# --- status for the panels, the doctor and the Coordinator ----------------------------------------------------------

def recent_health(workspace: WorkspaceInfo, provider: str, limit: int = UNREACHABLE_AFTER) -> list[str]:
    from dridh.state.store import StateStore

    try:
        with StateStore(workspace.state_db, workspace.workspace_id) as store:
            rows = store.read().execute(
                "SELECT status FROM jev_provider_health WHERE workspace_id=? AND provider=? ORDER BY checked_at DESC, rowid DESC LIMIT ?",
                (workspace.workspace_id, provider, limit)).fetchall()
    except Exception:  # noqa: BLE001 - status must never break a panel
        return []
    return [row[0] for row in rows]


def status(workspace: WorkspaceInfo) -> dict[str, Any]:
    """The priority list with each provider's key state and recent health, and whether the person should be asked to choose."""
    listed = specs(workspace)
    providers = []
    for index, spec in enumerate(listed):
        health = recent_health(workspace, spec.name)
        providers.append({**spec.public(), "priority": index + 1,
                          "last": health[0] if health else None,
                          "unreachable": bool(spec.base_url) and len(health) >= UNREACHABLE_AFTER and all(item != "HEALTHY" for item in health)})
    first = providers[0]
    configured = first["base_url"] is not None
    covered = any(p["last"] == "HEALTHY" for p in providers[1:])
    return {"providers": providers, "active": first["name"], "model": first["model"], "configured": configured,
            "needs_choice": bool(first["unreachable"]), "covered_by_fallback": bool(first["unreachable"]) and covered,
            "reason": (f"{first['name']} · {first['model']} did not answer the last {UNREACHABLE_AFTER} times"
                       + (f"; {next(p['name'] for p in providers[1:] if p['last'] == 'HEALTHY')} is answering instead." if first["unreachable"] and covered else ".")
                       if first["unreachable"]
                       else None if configured else "Jev is not set up, so reviews use the fixed fallback.")}


# --- the first health check: set Jev up from what is already on this machine -----------------------------------------

FIRST_RUN_FILE = "jev-first-run.json"  # in the workspace's state folder: the first check runs (and asks) once
LOCAL_SERVERS = {"ollama": "http://127.0.0.1:11434/v1", "litellm": "http://127.0.0.1:4000"}
DETECT_TIMEOUT_SECONDS = 1.5


def detect(*, opener: Callable[..., Any] | None = None) -> list[dict[str, Any]]:
    """What could answer Jev here, without asking anything of the person: a key already in the environment, or a local
    model server already running. Reads names and addresses only; no key is shown or sent anywhere but its provider."""
    found: list[dict[str, Any]] = []
    if any(os.environ.get(name) for name in BUILTIN_KEY_ENVS):
        found.append({"preset": "opencode", "label": PRESETS["opencode"]["label"], "why": "a SystemOne key is set",
                      "ready": True})
    if os.environ.get("OPENROUTER_API_KEY"):
        found.append({"preset": "openrouter", "label": PRESETS["openrouter"]["label"], "why": "OPENROUTER_API_KEY is set",
                      "ready": False})
    for preset, base in LOCAL_SERVERS.items():
        request = urllib.request.Request(f"{base}/models", headers={"Accept": "application/json"})
        try:
            with (opener or urllib.request.urlopen)(request, timeout=DETECT_TIMEOUT_SECONDS) as response:
                document = json.loads(response.read(1_000_000).decode("utf-8"))
        except Exception:  # noqa: BLE001 - nothing listening is the usual answer
            continue
        models = [item["id"] for item in (document.get("data") or []) if isinstance(item, dict) and isinstance(item.get("id"), str)]
        found.append({"preset": preset, "label": PRESETS[preset]["label"], "why": f"running at {base}", "base_url": base,
                      "models": models[:20], "ready": False})
    return found


def _first_run_record(workspace: WorkspaceInfo) -> Any:
    return workspace.root / "state" / FIRST_RUN_FILE


def first_run(workspace: WorkspaceInfo, *, opener: Callable[..., Any] | None = None, again: bool = False) -> dict[str, Any]:
    """At the first health check: if Jev is not set up, find what already works and save it; otherwise say what was found
    so the panel can ask the person, once. A provider with a known model (SystemOne) is tested with sample text and saved
    when it answers; one that needs a model chosen (OpenRouter, a local server) is offered, never chosen for the person.

    Returns ``status``: ``configured`` (already set up, nothing done), ``set_up`` (saved now), ``needs_choice`` (ask the
    person; first time only) or ``asked`` (asked before; the health check keeps the way to set it up)."""
    try:
        listed = load_config(workspace.root / CONFIG_FILENAME).jev.providers
    except (OSError, ValueError):
        listed = []
    if listed:
        return {"status": "configured", "provider": listed[0].name, "model": listed[0].model}
    record = _first_run_record(workspace)
    if record.is_file() and not again:
        try:
            return {**json.loads(record.read_text(encoding="utf-8")), "status": "asked"}
        except (OSError, ValueError):
            pass
    found = detect(opener=opener)
    tried: list[str] = []
    if any(item["preset"] == "opencode" for item in found):
        spec = builtin_spec()
        result = probe(spec, opener=opener)
        if result["ok"]:
            upsert(workspace, spec.to_config(), first=True)
            outcome = {"status": "set_up", "provider": spec.name, "model": spec.model, "latency_ms": result["latency_ms"],
                       "detail": f"{PRESETS['opencode']['label']} · {spec.model} answered with sample text, so Jev uses it."}
            record.write_text(json.dumps(outcome), encoding="utf-8")
            return outcome
        tried.append(f"{PRESETS['opencode']['label']}: {result['detail']}")
    outcome = {"status": "needs_choice", "found": found, "tried": tried,
               "detail": ("Nothing on this machine answered Jev yet: " + "; ".join(tried)) if tried else
                         ("Found: " + "; ".join(f"{item['label']} ({item['why']})" for item in found) + ". Choose one and its model.") if found else
                         "No evaluator was found on this machine. Choose where Jev's advice comes from."}
    record.write_text(json.dumps({k: v for k, v in outcome.items() if k != "status"}), encoding="utf-8")
    return outcome
