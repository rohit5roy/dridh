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
                 "key_env": "OPENCODE_PROVIDER_CREDENTIAL",
                 "about": "Typed answers with real probabilities. The model Dridh's thresholds were tuned on."},
    # OpenRouter's decision models (output modality "decisions") speak SystemOne's format at /api/v1/decisions; several are free,
    # and all need an OpenRouter key.
    "openrouter-decision": {"label": "OpenRouter decision models", "kind": "systemone", "base_url": "https://openrouter.ai", "path": "/api/v1/decisions",
                            "model": "perplexity/pplx-decider-v1.3:free", "key_env": "OPENROUTER_API_KEY",
                            "about": "Typed answers with real probabilities from OpenRouter's decision models; some are free (a key is still needed)."},
    "openrouter": {"label": "OpenRouter", "kind": "openai_compatible", "base_url": "https://openrouter.ai/api/v1", "model": None,
                   "key_env": "OPENROUTER_API_KEY", "about": "Any model OpenRouter offers."},
    # A gateway can front a decision model (SystemOne) as well as chat models: the decision path is tried first.
    "litellm": {"label": "LiteLLM proxy", "kind": "auto", "base_url": "http://localhost:4000", "model": None,
                "key_env": "LITELLM_API_KEY",
                "about": "Your own gateway in front of many providers. Dridh tries the SystemOne decision path first."},
    "ollama": {"label": "Ollama or another local server", "kind": "openai_compatible", "base_url": "http://localhost:11434/v1",
               "model": None, "key_env": None, "about": "Runs on this machine; nothing leaves it."},
    # OpenCode Go (the paid plan) serves its decision models under its own path, with OpenCode's API key.
    "opencode-go": {"label": "OpenCode Go decision models", "kind": "systemone", "base_url": DEFAULT_BASE_URL, "path": "/zen/go/v1/systemone",
                    "model": "jev-1.16", "key_env": "OPENCODE_API_KEY",
                    "about": "Typed answers with real probabilities, from your OpenCode Go plan (paid; its key is needed)."},
    "custom": {"label": "Another address (decision or chat model)", "kind": "auto", "base_url": "", "model": None,
               "key_env": None,
               "about": "Any decision-model server, or any server that speaks the chat-completions API. Dridh tests which it is."},
}

# Whether a preset's models need a key: ONE table, read by every status, check and dialog. ``default`` is for models not
# listed; ``optional_suffixes`` are model-name endings that work with no key (SystemOne's free model answers without one
# and refuses a key that is wrong). "required": no call without a key; "optional": a key may be given, none is fine.
KEY_POLICY: dict[str, dict[str, Any]] = {
    "opencode": {"default": "required", "optional_suffixes": ("-free",)},
    "opencode-go": {"default": "required", "optional_suffixes": ()},
    "openrouter": {"default": "required", "optional_suffixes": ()},
    "openrouter-decision": {"default": "required", "optional_suffixes": ()},
    "litellm": {"default": "optional", "optional_suffixes": ()},
    "ollama": {"default": "optional", "optional_suffixes": ()},
    "custom": {"default": "optional", "optional_suffixes": ()},
}
OPENCODE_HOSTS = ("opencode.ai",)


def preset_of(name: str, base_url: str | None, builtin: bool = False, path: str | None = None) -> str:
    """Which preset's key policy applies: the built-in provider and anything on opencode.ai is OpenCode SystemOne; a
    provider named like a preset follows that preset; anything else is a custom address."""
    from urllib.parse import urlsplit

    if builtin:
        return "opencode"
    host = (urlsplit(base_url or "").hostname or "").lower()
    if any(host == known or host.endswith(f".{known}") for known in OPENCODE_HOSTS):
        return "opencode-go" if "/zen/go/" in (path or "") else "opencode"
    if host == "openrouter.ai":
        return "openrouter-decision" if "decisions" in (path or "") or name == "openrouter-decision" else "openrouter"
    return name if name in KEY_POLICY else "custom"


def key_requirement(preset: str, model: str | None) -> str:
    """``required`` or ``optional`` for this model under this preset's policy."""
    policy = KEY_POLICY.get(preset, KEY_POLICY["custom"])
    if model and any(model.endswith(suffix) for suffix in policy["optional_suffixes"]):
        return "optional"
    return str(policy["default"])


@dataclass(frozen=True)
class ResolvedKey:
    """A key and where it came from. ``source`` is ``reference`` (an explicit {env:}/{file:} or key in dridh.yaml),
    ``saved`` (the person's own settings file), ``env:NAME`` or ``none``. ``value`` never leaves this process: it is not
    in any status, log or message; only ``source`` is shown."""

    value: str | None
    source: str

    def __repr__(self) -> str:  # a repr in a log or traceback must not show the key
        return f"ResolvedKey(source={self.source!r})"


SOURCE_WORDS = {"reference": "set in dridh.yaml", "saved": "saved in your Dridh settings", "none": "no key"}


def source_words(source: str) -> str:
    return f"from {source[4:]}" if source.startswith("env:") else SOURCE_WORDS.get(source, source)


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
    key_saved: bool = False  # api_key_ref is the key the person saved for this provider name (jev.keys)

    def to_config(self) -> JevProviderConfig:
        key_env = self.key_env
        if self.builtin and key_env is None:  # writing the default into dridh.yaml keeps its key: name the variable that holds it
            source = self.resolve_key().source
            key_env = source[4:] if source.startswith("env:") else None  # a saved key or no key needs no variable
        project_key = self.api_key_ref if self.key_from == "project" else None
        return JevProviderConfig(name=self.name, kind=self.kind, base_url=self.base_url or "", model=self.model,
                                 path=self.path if self.kind == "systemone" else None, key_env=key_env, api_key=project_key, timeout_seconds=self.timeout_seconds)

    def resolve_key(self) -> ResolvedKey:
        """THE credential resolver: every status, check, probe, health line and request reads a key only here. Order: the
        provider's explicit reference, the key saved under its name, its key_env (the built-in one: BUILTIN_KEY_ENVS), none."""
        if self.refused:
            return ResolvedKey(None, "none")
        if self.api_key_ref:
            value = resolve_secret(self.api_key_ref)
            if value:
                return ResolvedKey(value, "saved" if self.key_saved else "reference")
        names = BUILTIN_KEY_ENVS if self.builtin else ((self.key_env,) if self.key_env else ())
        for name in names:
            if os.environ.get(name):
                return ResolvedKey(os.environ[name], f"env:{name}")
        return ResolvedKey(None, "none")

    def api_key(self) -> str | None:
        return self.resolve_key().value

    @property
    def chosen(self) -> bool:
        """Whether the person has made this provider the evaluator. A configured provider is chosen. The built-in default is
        chosen only by a key they gave it or an address they set (DRIDH_JEV_URL): with neither, nothing from a project is
        sent to opencode.ai until they choose it, though a connection test with sample text may still try it."""
        return not self.builtin or bool(self.api_key()) or bool(os.environ.get("DRIDH_JEV_URL"))

    @property
    def preset(self) -> str:
        return preset_of(self.name, self.base_url, self.builtin, self.path)

    @property
    def key_requirement(self) -> str:
        return key_requirement(self.preset, self.model)

    @property
    def local(self) -> bool:
        from urllib.parse import urlsplit

        return (urlsplit(self.base_url or "").hostname or "") in LOOPBACK_HOSTS

    def key_status(self) -> str:
        """found | missing | optional (no key given, none required) | not_needed | refused."""
        if self.refused:
            return "refused"
        if self.api_key():
            return "found"
        if self.key_requirement == "required" and self.preset in ("opencode", "openrouter", "openrouter-decision"):
            return "missing"
        if self.key_requirement == "optional" and self.preset == "opencode":
            return "optional"
        named = self.key_env or self.api_key_ref
        if not named:
            return "not_needed"
        return "optional" if self.local else "missing"

    def key_hint(self) -> str:
        """Where the key comes from, in words, never the key."""
        if self.refused:
            return self.refused
        source = self.resolve_key().source
        if source != "none":
            return f"key: {source_words(source)}"
        if self.key_requirement == "optional" and self.preset == "opencode":
            return "no key needed for this model"
        names = BUILTIN_KEY_ENVS if self.builtin else ((self.key_env,) if self.key_env else ())
        return ("no key found; set it on OpenCode's key screen (Integrations, then “Dridh: Jev evaluator”)" + (f" or the variable {names[0]}" if names else ""))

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
                "key_source": self.resolve_key().source, "key_requirement": self.key_requirement,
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
                  "Move it to {user} on OpenCode's key screen (Integrations, then “Dridh: Jev evaluator”), or write it as {{env:NAME}}.")


def preset_list() -> list[dict[str, Any]]:
    """The choices a picker shows, each with whether a key is saved or set here (never the key) and whether the
    preset's default model needs one."""
    saved = load_user_config().jev.keys
    out = []
    for preset_id, preset in PRESETS.items():
        key_env = preset["key_env"]
        names = BUILTIN_KEY_ENVS if preset_id == "opencode" else ((key_env,) if key_env else ())
        holder = next((name for name in names if os.environ.get(name)), None)
        if preset_id == "opencode":  # the name that holds a key here, so the picker proposes the one that works
            key_env = holder or key_env
        requirement = key_requirement(preset_id, preset["model"])
        key = ("found" if (saved.get(preset_id) or holder) else "optional" if preset_id == "opencode" and requirement == "optional"
               else "not_needed" if not key_env else "missing")
        out.append({"id": preset_id, "label": preset["label"], "kind": preset["kind"], "base_url": preset["base_url"],
                    "path": (preset.get("path") or ENDPOINT_PATH) if preset["kind"] in ("systemone", "auto") else None, "model": preset["model"],
                    "key_env": key_env, "key": key, "key_saved": bool(saved.get(preset_id)), "key_requirement": requirement,
                    "no_key_choice": preset_id == "opencode", "about": preset["about"]})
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
    path = decision_path(path or chosen.get("path"))
    address, _notes = normalise_address(base_url or chosen["base_url"], "openai_compatible" if chosen_kind == "auto" else chosen_kind, path)
    if not address:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "A custom provider needs an address.")
    config = JevProviderConfig(name=name or preset, kind="systemone" if chosen_kind == "auto" else chosen_kind, base_url=address,
                               path=path, model=model or chosen["model"] or "pending",
                               key_env=(key_env or None) if key_env is not None else chosen["key_env"])
    return ProviderSpec(config.name, chosen_kind, config.base_url, config.model, config.key_env, config.timeout_seconds, path=config.path)


def builtin_spec() -> ProviderSpec:
    """OpenCode SystemOne as configured today: DRIDH_JEV_URL, DRIDH_JEV_PATH, DRIDH_JEV_MODEL. It always has its address;
    whether it has a key is the resolver's business (a free model needs none, so it is on with no key)."""
    url = os.environ.get("DRIDH_JEV_URL") or DEFAULT_BASE_URL
    saved = load_user_config().jev.keys.get(DEFAULT_PROVIDER_NAME)
    return ProviderSpec(DEFAULT_PROVIDER_NAME, "systemone", url.rstrip("/"),
                        os.environ.get("DRIDH_JEV_MODEL") or DEFAULT_MODEL, None, None, builtin=True,
                        path=decision_path(os.environ.get("DRIDH_JEV_PATH")), api_key_ref=saved,
                        key_from="user" if saved else None, key_saved=bool(saved))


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
        saved = False
        if not ref and p.name in user.keys:  # the key the person saved for this provider, whatever key_env says
            ref, key_from, saved = user.keys[p.name], "user", True
        out.append(ProviderSpec(p.name, p.kind, p.base_url, p.model, p.key_env, p.timeout_seconds, path=p.path, api_key_ref=ref,
                                key_from=key_from, refused=refused, key_saved=saved))
    return out


def client_for(spec: ProviderSpec, *, opener: Callable[..., Any] | None = None, evaluating: bool = False) -> JevClient:
    """The client for a provider. With ``evaluating`` (a real evaluation, not a connection test) a provider the person has
    not chosen stays off."""
    if evaluating and not spec.chosen:
        return JevClient(base_url="", model=spec.model, name=spec.name, api_key="")
    kind = "systemone" if spec.kind == "auto" else spec.kind
    resolved = spec.resolve_key()  # an empty key sends no Authorization header at all
    return JevClient(base_url=spec.base_url or "", model=spec.model, api_key=resolved.value or "", timeout_seconds=spec.timeout_seconds,
                     opener=opener, kind=kind, name=spec.name, path=spec.path if kind == "systemone" else None,
                     key_source=resolved.source)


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
    return JevChain([client_for(spec, opener=opener, evaluating=True) for spec in specs(workspace)])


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
    from urllib.parse import urlsplit

    if spec.kind == "systemone" and (urlsplit(spec.base_url or "").hostname or "") == "openrouter.ai":
        return _openrouter_decision_models(spec, opener)
    if spec.kind == "systemone" and "/zen/go/" in (spec.path or ""):
        return {"listed": False, "models": [{"id": PRESETS["opencode-go"]["model"], "free": False}],
                "note": "OpenCode Go does not publish a list of its decision models; type another name if your plan has one."}
    if spec.kind == "systemone":
        return {"listed": False, "models": [{"id": DEFAULT_MODEL, "free": True}], "note": "SystemOne does not publish a model list; type a model name if you have another."}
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
                entry["prompt_price"], entry["free"] = pricing["prompt"], pricing["prompt"] == "0"
            models.append(entry)
    models.sort(key=lambda entry: entry["id"])
    return {"listed": True, "models": models, "count": len(models)}


# Decision models whose input contract is narrower than Jev's questions (checked live against OpenRouter): Dridh's questions
# include "choice" and its state is text, and these refuse that. Listed so the picker can say so before a test fails.
DECISION_LIMITS = {
    "langchain/raven-1": "takes the state as chat messages; Dridh sends text, so it is refused",
    "respan/span-01-lite": "answers noul and predicate questions only; Jev asks a choice question, so it is refused",
}


def _openrouter_decision_models(spec: ProviderSpec, opener: Callable[..., Any] | None) -> dict[str, Any]:
    """OpenRouter's decision models: the models whose output modality is "decisions", free ones first."""
    document = _get_json("https://openrouter.ai/api/v1/models?output_modalities=decisions", spec.api_key(), opener)
    models = []
    for item in (document.get("data") or [])[:MAX_MODELS]:
        modality = (item.get("architecture") or {}).get("output_modalities") or []
        if not (isinstance(item, dict) and isinstance(item.get("id"), str) and "decisions" in modality):
            continue
        pricing = item.get("pricing") or {}
        entry: dict[str, Any] = {"id": item["id"], "name": item.get("name"), "free": pricing.get("prompt") == "0"}
        if isinstance(item.get("context_length"), int):
            entry["context"] = item["context_length"]
        if isinstance(pricing.get("prompt"), str):
            entry["prompt_price"] = pricing["prompt"]
        limit = next((text for prefix, text in DECISION_LIMITS.items() if item["id"].removeprefix("~").startswith(prefix)), None)
        if limit:
            entry["limit"] = limit
        models.append(entry)
    models.sort(key=lambda entry: (not entry["free"], "limit" in entry, entry["id"]))
    return {"listed": True, "models": models, "count": len(models), "note": "Free models first. OpenRouter needs a key for these too."}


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
    key = spec.key_status()
    if key == "refused":
        return {"ok": False, "status": "KEY_REFUSED", "latency_ms": 0, "detail": spec.refused, **spec.public()}
    if key == "missing":
        return {"ok": False, "status": "KEY_MISSING", "latency_ms": 0,
                "detail": f"{spec.model} needs a key and none was found ({spec.key_hint()}). Save one on OpenCode's key screen (Integrations, then “Dridh: Jev evaluator”), "
                          "use the panel's Set key…, or choose a free model, which needs none.",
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
                         recovery=f"Save the key in {user_config_path()} on OpenCode's key screen (Integrations, then “Dridh: Jev evaluator”), or use {{env:NAME}}.")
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
        if not spec.base_url or not spec.chosen:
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
                         recovery="Add it first with “The evaluator (Jev)” in /dridh-actions or from the panel's Settings.")
    if model is not None:
        chosen = JevProviderConfig.model_validate({**chosen.model_dump(), "model": model})
    _save(workspace, [chosen] + [p for p in current if p.name != name])
    return specs(workspace)


def set_key(name: str, reference: str, *, from_opencode: bool = False) -> Path:
    """Save a provider's key in the person's own file (readable only by them), by provider name. ``reference`` is the
    key itself, {env:NAME} or {file:path}. ``from_opencode`` marks a key handed over from OpenCode's key screen, so that
    disconnecting it there removes this copy too. Returns the file's path; the key is never returned or printed."""
    JevProviderConfig.model_validate({"name": name, "kind": "systemone", "base_url": "https://example.invalid", "model": "m",
                                      "api_key": reference})
    current = load_user_config()
    keys = {**current.jev.keys, name: reference.strip()}
    marked = sorted({*current.jev.from_opencode, name} if from_opencode else set(current.jev.from_opencode) - {name})
    # Update in place: rebuilding the config from one section would drop the others (the remembered name).
    return save_user_config(current.model_copy(update={"jev": current.jev.model_copy(update={"keys": keys, "from_opencode": marked})}))


def clear_key(name: str) -> Path:
    current = load_user_config()
    keys = {k: v for k, v in current.jev.keys.items() if k != name}
    marked = [k for k in current.jev.from_opencode if k != name]
    return save_user_config(current.model_copy(update={"jev": current.jev.model_copy(update={"keys": keys, "from_opencode": marked})}))


def clear_opencode_keys() -> list[str]:
    """Remove every saved key that came from OpenCode's key screen (it was disconnected there). Keys the person saved
    themselves stay. Returns the provider names cleared."""
    current = load_user_config()
    names = [name for name in current.jev.from_opencode if name in current.jev.keys]
    for name in names:
        clear_key(name)
    if current.jev.from_opencode and not names:  # stale marks with no key: tidy them
        save_user_config(current.model_copy(update={"jev": current.jev.model_copy(update={"from_opencode": []})}))
    return names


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


def recent_error(workspace: WorkspaceInfo, provider: str) -> str | None:
    """The error code of the provider's latest recorded answer (None when it answered or nothing was recorded)."""
    from dridh.state.store import StateStore

    try:
        with StateStore(workspace.state_db, workspace.workspace_id) as store:
            row = store.read().execute(
                "SELECT error_code FROM jev_provider_health WHERE workspace_id=? AND provider=? ORDER BY checked_at DESC, rowid DESC LIMIT 1",
                (workspace.workspace_id, provider)).fetchone()
    except Exception:  # noqa: BLE001 - status must never break a panel
        return None
    return row[0] if row else None


def record_probe(workspace: WorkspaceInfo, spec: ProviderSpec, result: dict[str, Any]) -> None:
    """Record a connection test in the provider's health, so status shows "ok" after a pass and a refused key after a 401.
    Records the status and error code only: no key, no text from the service."""
    import uuid

    from dridh.state.execution import JevRepository
    from dridh.state.store import StateStore

    ok = bool(result.get("ok"))
    code = None if ok else str(result.get("status") or "PROVIDER_FAILURE")
    health = "HEALTHY" if ok else ("UNAVAILABLE" if code in ("UNAVAILABLE", "TIMEOUT", "QUOTA_EXHAUSTED") else "DEGRADED")
    try:
        with StateStore(workspace.state_db, workspace.workspace_id) as store, store.transaction() as conn:
            JevRepository(conn, workspace.workspace_id).provider_health(
                health_id=str(uuid.uuid4()), provider=spec.name, model=spec.model, status=health,
                latency_ms=int(result.get("latency_ms") or 0) or None, error_code=code, metadata={"source": "check"})
    except Exception:  # noqa: BLE001 - a status record must never fail a check
        return


def key_label(item: dict[str, Any]) -> str:
    """One line about the key for a status row, in words (never the key): shared by the CLI and both panels' data."""
    state = item.get("key")
    source = item.get("key_source") or "none"
    if state == "found":
        return f"key: {source_words(source)}"
    if state == "needs_key":
        return "the proxy needs a key" if item.get("kind") != "systemone" or item.get("preset") != "opencode" else "needs a key"
    if state == "optional":
        return item.get("key_note") or "no key needed"
    if state == "missing":
        return "key missing"
    if state == "refused":
        return "key refused"
    return "no key needed"


def status(workspace: WorkspaceInfo) -> dict[str, Any]:
    """The priority list with each provider's key state and recent health, and whether the person should be asked to choose."""
    listed = specs(workspace)
    providers = []
    for index, spec in enumerate(listed):
        health = recent_health(workspace, spec.name)
        entry = {**spec.public(), "priority": index + 1, "last": health[0] if health else None, "preset": spec.preset}
        error = recent_error(workspace, spec.name)
        entry["last_error"] = error
        if error == "KEY_REFUSED" and entry["key"] in ("optional", "not_needed", "missing", "found"):
            # the service itself said so: a local address is not "optional" any more
            entry["key"] = "needs_key" if entry["key"] != "found" else "found"
            entry["key_note"] = "the proxy needs a key; use Set key…" if entry["key"] == "needs_key" else "the service refused this key"
        elif entry["key"] == "optional" and spec.local and spec.preset != "opencode":
            entry["key_note"] = "optional until tested"
        elif entry["key"] == "optional":
            entry["key_note"] = "no key needed for this model"
        entry["key_label"] = key_label(entry)
        entry["check"] = ("not run" if not health else "passed" if health[0] == "HEALTHY" else "refused" if error == "KEY_REFUSED"
                          else "unreachable" if health[0] == "UNAVAILABLE" else "failed")
        providers.append({**entry,
                          "unreachable": bool(spec.base_url) and spec.chosen and len(health) >= UNREACHABLE_AFTER and all(item != "HEALTHY" for item in health)})
    first = providers[0]
    configured = first["base_url"] is not None and listed[0].chosen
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


FREE_CHOICE_LABEL = "OpenCode SystemOne, free model, no key"
FREE_CHOICE_WHY = "requests go to opencode.ai; no key is needed"


def detect(*, opener: Callable[..., Any] | None = None) -> list[dict[str, Any]]:
    """What could answer Jev here, without asking anything of the person: a key already in the environment, or a local
    model server already running. Reads names and addresses only; no key is shown or sent anywhere but its provider."""
    found: list[dict[str, Any]] = []
    if any(os.environ.get(name) for name in BUILTIN_KEY_ENVS) or load_user_config().jev.keys.get("opencode"):
        found.append({"preset": "opencode", "label": PRESETS["opencode"]["label"], "why": "a SystemOne key is set",
                      "ready": True})
    else:  # the free model needs no key; it is offered, never chosen for the person (requests go to opencode.ai)
        found.append({"preset": "opencode", "label": FREE_CHOICE_LABEL, "why": FREE_CHOICE_WHY, "ready": False, "free": True,
                      "model": DEFAULT_MODEL})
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
    if any(item["preset"] == "opencode" and item.get("ready") for item in found):  # only with a key the person already has
        spec = builtin_spec()
        result = probe(spec, opener=opener)
        if result["ok"]:
            upsert(workspace, spec.to_config(), first=True)
            outcome = {"status": "set_up", "provider": spec.name, "model": spec.model, "latency_ms": result["latency_ms"],
                       "detail": f"{PRESETS['opencode']['label']} · {spec.model} answered with sample text, so Jev uses it."}
            record.write_text(json.dumps(outcome), encoding="utf-8")
            return outcome
        tried.append(f"{PRESETS['opencode']['label']}: {result['detail']}")
    real = [item for item in found if not item.get("free")]
    free_note = (f" Or use {FREE_CHOICE_LABEL.lower().replace('opencode systemone', 'OpenCode SystemOne')}: {FREE_CHOICE_WHY}."
                 if any(item.get("free") for item in found) else "")
    outcome = {"status": "needs_choice", "found": found, "tried": tried,
               "detail": ("Nothing on this machine answered Jev yet: " + "; ".join(tried) + free_note) if tried else
                         ("Found: " + "; ".join(f"{item['label']} ({item['why']})" for item in real) + ". Choose one and its model." + free_note) if real else
                         "No evaluator was found on this machine. Choose where Jev's advice comes from." + free_note}
    record.write_text(json.dumps({k: v for k, v in outcome.items() if k != "status"}), encoding="utf-8")
    return outcome
