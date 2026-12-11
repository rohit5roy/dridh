"""Jev providers: which evaluator answers, in what order, and how a person changes that.

``dridh.yaml`` holds a priority list under ``jev.providers``. A provider's key is given the way OpenCode's config
allows: ``api_key`` as the key itself, ``{env:NAME}`` or ``{file:path}``, or ``key_env`` naming a variable. A key itself
is refused in a file Git tracks; the person's own ``~/.config/dridh/dridh.yaml`` holds keys by provider name (``jev.keys``)
and providers used when a project lists none. With neither, the built-in default is used: OpenCode SystemOne,
configured by the DRIDH_JEV_* environment variables exactly as before.

Each provider is a **decision model** (``systemone``: typed answers with real probabilities) or a **chat model**
(``openai_compatible``: the model's own stated answers, advice only).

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
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from dridh.common.errors import DridhError, ErrorCode
from dridh.common.redaction import redact
from dridh.config.dridh_yaml import (
    CONFIG_FILENAME,
    DridhConfig,
    JevProviderConfig,
    UserConfig,
    decision_path,
    load_config,
    load_user_config,
    save_config,
    save_user_config,
    secret_kind,
    user_config_path,
)
from dridh.jev.client import (
    BUILTIN_KEY_ENVS,
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    DEFAULT_PROVIDER_NAME,
    ENDPOINT_PATH,
    JevClient,
    JevOutcome,
    JevQuestion,
    JevStatus,
    normalise_address,
)
from dridh.workspace.layout import WorkspaceInfo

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
    # A gateway can front a decision model (SystemOne) as well as chat models: the decision path is tried first.
    "litellm": {"label": "LiteLLM proxy", "kind": "auto", "base_url": "http://localhost:4000", "model": None,
                "key_env": "LITELLM_API_KEY", "needs_key": False,
                "about": "Your own gateway in front of many providers. Dridh tries the SystemOne decision path first."},
    "ollama": {"label": "Ollama or another local server", "kind": "openai_compatible", "base_url": "http://localhost:11434/v1",
               "model": None, "key_env": None, "needs_key": False, "about": "Runs on this machine; nothing leaves it."},
    "custom": {"label": "Another address (decision or chat model)", "kind": "auto", "base_url": "", "model": None,
               "key_env": None, "needs_key": False,
               "about": "Any decision-model server, or any server that speaks the chat-completions API. Dridh tests which it is."},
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
    api_key_ref: str | None = None  # the key itself, {env:NAME} or {file:path}; never shown
    key_from: str | None = None  # where the key reference was found: "project", "user" or None
    refused: str | None = None  # why the key is not used (a key itself in a file Git tracks)
    path: str | None = None  # where a decision model answers under base_url; None is SystemOne's path

    def to_config(self) -> JevProviderConfig:
        key_env = self.key_env
        if self.builtin and key_env is None:  # writing the default into dridh.yaml keeps its key: name the variable that holds it
            key_env = next((name for name in BUILTIN_KEY_ENVS if os.environ.get(name)), "OPENCODE_PROVIDER_CREDENTIAL")
        project_key = self.api_key_ref if self.key_from == "project" else None
        return JevProviderConfig(name=self.name, kind=self.kind, base_url=self.base_url or "", model=self.model,
                                 path=self.path if self.kind == "systemone" else None, key_env=key_env, api_key=project_key, timeout_seconds=self.timeout_seconds)

    def api_key(self) -> str | None:
        if self.refused:
            return None
        if self.api_key_ref:
            return resolve_secret(self.api_key_ref)
        names = BUILTIN_KEY_ENVS if self.builtin else ((self.key_env,) if self.key_env else ())
        return next((os.environ[name] for name in names if os.environ.get(name)), None)

    @property
    def local(self) -> bool:
        from urllib.parse import urlsplit

        return (urlsplit(self.base_url or "").hostname or "") in LOOPBACK_HOSTS

    def key_status(self) -> str:
        """found | missing | optional (a local server: a key is not required) | not_needed | refused."""
        if self.refused:
            return "refused"
        named = self.builtin or self.key_env or self.api_key_ref
        if not named:
            return "not_needed"
        if self.api_key():
            return "found"
        return "optional" if self.local else "missing"

    def key_hint(self) -> str:
        """Where the key comes from, in words, never the key."""
        if self.refused:
            return self.refused
        kind = secret_kind(self.api_key_ref)
        where = {"project": "dridh.yaml", "user": str(user_config_path())}.get(self.key_from or "", "")
        if kind == "env":
            return f"from the environment variable {self.api_key_ref[5:-1]} ({where})"
        if kind == "file":
            return f"from the file {self.api_key_ref[6:-1]} ({where})"
        if kind == "literal":
            return f"saved in {where}"
        if self.key_env:
            return f"from the environment variable {self.key_env}"
        if self.builtin:
            return "from DRIDH_JEV_API_KEY or OPENCODE_PROVIDER_CREDENTIAL"
        return "no key"

    @property
    def kind_label(self) -> str:
        return {"systemone": "decision model", "openai_compatible": "chat model", "auto": "not tested yet"}.get(self.kind, self.kind)

    def endpoint(self) -> str | None:
        if not self.base_url or self.kind == "auto":
            return None
        return client_for(self).endpoint

    def public(self) -> dict[str, Any]:
        return {"name": self.name, "kind": self.kind, "kind_label": self.kind_label, "base_url": self.base_url,
                "path": (self.path or ENDPOINT_PATH) if self.kind in ("systemone", "auto") else None, "endpoint": self.endpoint(), "model": self.model, "key_env": self.key_env, "key": self.key_status(),
                "key_hint": self.key_hint(), "builtin": self.builtin, "advice_only": self.kind == "openai_compatible"}


LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "host.docker.internal"}


def resolve_secret(reference: str | None) -> str | None:
    """The key a reference stands for: {env:NAME} reads the variable, {file:path} the file's first line, anything else is
    the key itself. Missing means None, never an exception."""
    kind = secret_kind(reference)
    if kind is None or reference is None:
        return None
    value = reference.strip()
    if kind == "env":
        return os.environ.get(value[5:-1]) or None
    if kind == "file":
        try:
            text = Path(os.path.expanduser(value[6:-1])).read_text(encoding="utf-8").strip()
        except OSError:
            return None
        return text.splitlines()[0].strip() if text else None
    return value


def tracked_by_git(path: Path) -> bool:
    """Whether Git tracks this file (so a key in it would be committed). False when Git is absent or it is not a repo."""
    import subprocess

    try:
        result = subprocess.run(["git", "ls-files", "--error-unmatch", path.name], cwd=path.parent, capture_output=True,  # noqa: S607
                                timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


LITERAL_IN_GIT = ("A key itself is not used from dridh.yaml while Git tracks that file, so it is never committed. "
                  "Move it to {user} with `dridh jev key {name}`, or write it as {{env:NAME}}.")


def preset_list() -> list[dict[str, Any]]:
    """The choices a picker shows, each with whether its key variable is set here (never the key)."""
    out = []
    for preset_id, preset in PRESETS.items():
        key_env = preset["key_env"]
        key = "not_needed" if not key_env else ("found" if os.environ.get(key_env) else "missing")
        if preset_id == "opencode":  # the name that holds a key here, so the picker proposes the one that works
            key_env = next((name for name in BUILTIN_KEY_ENVS if os.environ.get(name)), key_env)
            key = "found" if os.environ.get(key_env) else "missing"
        out.append({"id": preset_id, "label": preset["label"], "kind": preset["kind"], "base_url": preset["base_url"],
                    "path": ENDPOINT_PATH if preset["kind"] in ("systemone", "auto") else None, "model": preset["model"],
                    "key_env": key_env, "key": key, "about": preset["about"]})
    return out


def draft_spec(preset: str, *, base_url: str | None = None, model: str | None = None, key_env: str | None = None,
               name: str | None = None, kind: str | None = None, path: str | None = None) -> ProviderSpec:
    """A provider that is not saved yet, built from a preset and the person's changes. ``kind`` (``systemone``,
    ``openai_compatible`` or ``auto``) overrides the preset's: a decision model may live at any address, and at any
    ``path`` under it (SystemOne's when not given)."""
    chosen = PRESETS.get(preset)
    if chosen is None:
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"Unknown preset '{preset}'.", details=(f"choose from: {', '.join(PRESETS)}",))
    chosen_kind = kind or chosen["kind"]
    if chosen_kind not in ("systemone", "openai_compatible", "auto"):
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"Unknown kind '{chosen_kind}'.", details=("choose decision, chat or auto",))
    if path and chosen_kind == "openai_compatible":
        raise DridhError(ErrorCode.VALIDATION_FAILED, "A path is for decision models.",
                         details=("a chat model is always called at /chat/completions under its address",))
    path = decision_path(path)
    address, _notes = normalise_address(base_url or chosen["base_url"], "openai_compatible" if chosen_kind == "auto" else chosen_kind, path)
    if not address:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "A custom provider needs an address.")
    config = JevProviderConfig(name=name or preset, kind="systemone" if chosen_kind == "auto" else chosen_kind, base_url=address,
                               path=path, model=model or chosen["model"] or "pending",
                               key_env=key_env if key_env is not None else chosen["key_env"])
    return ProviderSpec(config.name, chosen_kind, config.base_url, config.model, config.key_env, config.timeout_seconds, path=config.path)


def builtin_spec() -> ProviderSpec:
    """OpenCode SystemOne as configured today: DRIDH_JEV_URL, DRIDH_JEV_PATH, DRIDH_JEV_MODEL, and a key from BUILTIN_KEY_ENVS."""
    url = os.environ.get("DRIDH_JEV_URL")
    has_key = any(os.environ.get(name) for name in BUILTIN_KEY_ENVS)
    base = url or (DEFAULT_BASE_URL if has_key else None)
    return ProviderSpec(DEFAULT_PROVIDER_NAME, "systemone", base.rstrip("/") if base else None,
                        os.environ.get("DRIDH_JEV_MODEL") or DEFAULT_MODEL, None, None, builtin=True,
                        path=decision_path(os.environ.get("DRIDH_JEV_PATH")))


def specs(workspace: WorkspaceInfo) -> list[ProviderSpec]:
    """The providers in priority order: the project's list, else the person's own list, else the built-in default. A
    provider with no key in the project takes the key the person saved under its name in their own file."""
    path = workspace.root / CONFIG_FILENAME
    try:
        configured = load_config(path).jev.providers
    except (OSError, ValueError):
        configured = []
    user = load_user_config().jev
    source = "project"
    if not configured:
        configured, source = user.providers, "user"
    if not configured:
        return [builtin_spec()]
    tracked: bool | None = None
    out = []
    for p in configured:
        ref, key_from, refused = p.api_key, (source if p.api_key else None), None
        if ref and source == "project" and secret_kind(ref) == "literal":
            tracked = tracked_by_git(path) if tracked is None else tracked
            if tracked:
                refused = LITERAL_IN_GIT.format(user=user_config_path(), name=p.name)
        if not ref and not p.key_env and p.name in user.keys:
            ref, key_from = user.keys[p.name], "user"
        out.append(ProviderSpec(p.name, p.kind, p.base_url, p.model, p.key_env, p.timeout_seconds, path=p.path, api_key_ref=ref,
                                key_from=key_from, refused=refused))
    return out


def client_for(spec: ProviderSpec, *, opener: Callable[..., Any] | None = None) -> JevClient:
    if spec.builtin:
        return JevClient(base_url=spec.base_url or "", model=spec.model, opener=opener, name=spec.name, path=spec.path)
    kind = "systemone" if spec.kind == "auto" else spec.kind
    return JevClient(base_url=spec.base_url or "", model=spec.model, api_key=spec.api_key() or "", timeout_seconds=spec.timeout_seconds,
                     opener=opener, kind=kind, name=spec.name, path=spec.path if kind == "systemone" else None)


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
        raise DridhError(ErrorCode.JEV_UNAVAILABLE, f"{url} answered HTTP {exc.code} to the model list.",
                         recovery="Check the address and the key; you can also type the model name.") from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", None)
        why = type(reason).__name__ if reason is not None and not isinstance(reason, str) else str(reason or type(exc).__name__)
        raise DridhError(ErrorCode.JEV_UNAVAILABLE, str(redact(f"Nothing answered at {url} ({why})."))[:300],
                         recovery="Check the address, and that the server is running and reachable from here; you can also "
                                  "type the model name.") from None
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
    if not spec.base_url and spec.builtin:  # the built-in SystemOne has its address; what it lacks is a key
        return {"ok": False, "status": "KEY_MISSING", "latency_ms": 0,
                "detail": f"OpenCode SystemOne needs a key: set one of {', '.join(BUILTIN_KEY_ENVS)}.", **spec.public()}
    if not spec.base_url:
        return {"ok": False, "status": "NOT_CONFIGURED", "latency_ms": 0, "detail": "No address is set for this provider.", **spec.public()}
    key = spec.key_status()
    if key == "refused":
        return {"ok": False, "status": "KEY_REFUSED", "latency_ms": 0, "detail": spec.refused, **spec.public()}
    if key == "missing":
        return {"ok": False, "status": "KEY_MISSING", "latency_ms": 0,
                "detail": f"The key is not set ({spec.key_hint()}). Set it with `dridh jev key {spec.name}` or in the panel.",
                **spec.public()}
    if spec.kind == "auto":  # a decision model is tried first; a chat model only when the decision API does not answer
        tried = []
        result = {}
        for kind in ("systemone", "openai_compatible"):
            candidate = replace(spec, kind=kind)
            result = probe(candidate, opener=opener, timeout=timeout)
            if result["ok"]:
                return {**result, "detected_kind": kind, "tried": tried,
                        "detail": result["detail"] + (" It is a decision model: typed answers with probabilities." if kind == "systemone"
                                                      else " It is a chat model: its answers are advice only.")}
            tried.append(f"as a {candidate.kind_label}: {result['detail']}")
        return {"ok": False, "status": result.get("status", "PROVIDER_FAILURE"),  # the chat attempt's own status
                "latency_ms": int((time.monotonic() - started) * 1000),
                "detail": "It answered neither as a decision model nor as a chat model. " + " ".join(tried), "tried": tried,
                "self_reported": result.get("self_reported", False), **spec.public()}
    client = client_for(spec, opener=opener)
    if timeout is not None:
        client.timeout_seconds = min(client.timeout_seconds, timeout)
    outcome = client.evaluate(SAMPLE_STATE, SAMPLE_QUESTIONS, lambda question: {"type": question.type, "fallback": True})
    return {"ok": outcome.decided_by_jev, "status": outcome.status.value, "latency_ms": int((time.monotonic() - started) * 1000),
            "detail": outcome.detail, "self_reported": outcome.self_reported, "address_notes": client.address_notes,
            **spec.public()}


# --- changing the list (human actions) ------------------------------------------------------------------------------

def describe(exc: ValidationError) -> str:
    """A validation failure in words: the reasons only, without pydantic's boilerplate."""
    return "; ".join(str(item["msg"]).removeprefix("Value error, ") for item in exc.errors()[:3])


def _config_path(workspace: WorkspaceInfo) -> Any:
    return workspace.root / CONFIG_FILENAME


def _save(workspace: WorkspaceInfo, providers: list[JevProviderConfig]) -> None:
    path = _config_path(workspace)
    literal = [p.name for p in providers if secret_kind(p.api_key) == "literal"]
    if literal and tracked_by_git(path):
        raise DridhError(ErrorCode.CONFIGURATION_ERROR, "A key itself cannot be saved in dridh.yaml while Git tracks it.",
                         details=(f"providers: {', '.join(literal)}",),
                         recovery=f"Save the key in {user_config_path()} with `dridh jev key <name>`, or use {{env:NAME}}.")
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


def set_key(name: str, reference: str) -> Path:
    """Save a provider's key in the person's own file (readable only by them), by provider name. ``reference`` is the
    key itself, {env:NAME} or {file:path}. Returns the file's path; the key is never returned or printed."""
    JevProviderConfig.model_validate({"name": name, "kind": "systemone", "base_url": "https://example.invalid", "model": "m",
                                      "api_key": reference})
    current = load_user_config()
    keys = {**current.jev.keys, name: reference.strip()}
    return save_user_config(UserConfig.model_validate({"jev": {**current.jev.model_dump(), "keys": keys}}))


def clear_key(name: str) -> Path:
    current = load_user_config()
    keys = {k: v for k, v in current.jev.keys.items() if k != name}
    return save_user_config(UserConfig.model_validate({"jev": {**current.jev.model_dump(), "keys": keys}}))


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
