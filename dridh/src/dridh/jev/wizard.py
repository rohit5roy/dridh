"""The guided Jev setup: pick a provider, pick a model, test it, save it. One flow for the terminal.

``IO`` is two functions so the same steps can be tested without a terminal. Nothing is saved until the person confirms,
and the key is never asked for: only the NAME of the environment variable that holds it.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from dridh.common.errors import DridhError, ErrorCode
from dridh.config.dridh_yaml import JevProviderConfig
from dridh.jev import providers
from dridh.jev.client import ENDPOINT_PATH, normalise_address
from dridh.workspace.layout import WorkspaceInfo

SHOWN_MODELS = 15


@dataclass
class IO:
    say: Callable[[str], None]
    ask: Callable[[str, str | None], str]  # (prompt, default) -> answer


def _key_label(spec: providers.ProviderSpec) -> str:
    return {"found": "key found", "missing": f"key missing ({spec.key_hint()})", "not_needed": "no key needed",
            "optional": "no key set (optional for a local server)", "refused": "key refused"}[spec.key_status()]


def _choose_preset(io: IO) -> str:
    ids = list(providers.PRESETS)
    io.say("Where should Jev's advice come from?\n")
    default = "1"
    for number, preset_id in enumerate(ids, 1):
        preset = providers.PRESETS[preset_id]
        probe_spec = providers.ProviderSpec(preset_id, preset["kind"], preset["base_url"] or None, preset["model"] or "-", preset["key_env"])
        label = _key_label(probe_spec) if preset["key_env"] else "no key needed"
        io.say(f"  {number}. {preset['label']:<34} {label}\n     {preset['about']}")
        if default == "1" and preset_id != "opencode" and probe_spec.key_status() == "found":
            default = str(number)
    answer = io.ask("\nChoose a number", default)
    if not answer.isdigit() or not 1 <= int(answer) <= len(ids):
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"'{answer}' is not one of 1-{len(ids)}.")
    return ids[int(answer) - 1]


def _ask_valid(io: IO, prompt: str, default: str | None, build: Callable[[str], Any]) -> Any:
    for _ in range(3):
        value = io.ask(prompt, default)
        try:
            return build(value)
        except ValidationError as exc:
            io.say(f"  {providers.describe(exc)[:200]}")
    raise DridhError(ErrorCode.VALIDATION_FAILED, "Too many invalid answers; nothing was saved.")


def _choose_model(io: IO, spec: providers.ProviderSpec, suggestion: str | None) -> str:
    try:
        listing = providers.list_models(spec)
    except DridhError as exc:
        io.say(f"\nCould not list models ({exc.message}). Type the model name you want.")
        return io.ask("Model", suggestion)
    models = [entry["id"] for entry in listing["models"]]
    if not listing["listed"]:
        io.say(f"\n{listing['note']}")
        return io.ask("Model", suggestion or models[0])
    io.say(f"\n{len(models)} models available.")
    while True:
        word = io.ask("Filter by part of a name (Enter shows the first ones)", "").strip().lower()
        matches = [m for m in models if word in m.lower()]
        if not matches:
            io.say("  No model matches that.")
            continue
        for number, model in enumerate(matches[:SHOWN_MODELS], 1):
            io.say(f"  {number:>2}. {model}")
        if len(matches) > SHOWN_MODELS:
            io.say(f"  ... and {len(matches) - SHOWN_MODELS} more: type a longer filter.")
        answer = io.ask("Number, or a full model name (Enter to filter again)", "").strip()
        if answer.isdigit() and 1 <= int(answer) <= min(len(matches), SHOWN_MODELS):
            return matches[int(answer) - 1]
        if answer in models:
            return answer


def run(workspace: WorkspaceInfo, io: IO, *, opener: Callable[..., Any] | None = None) -> dict[str, Any]:
    preset_id = _choose_preset(io)
    preset = providers.PRESETS[preset_id]
    name = re.sub(r"[^a-z0-9_-]", "-", preset_id)
    kind = preset["kind"]  # "auto" for another address: the test below finds out whether it is a decision or a chat model
    check_kind = "openai_compatible" if kind == "auto" else kind

    def address(value: str) -> str:
        cleaned, notes = normalise_address(value, check_kind)
        for note in notes:
            io.say(f"  {note}")
        return JevProviderConfig(name=name, kind=check_kind, base_url=cleaned or value, model="x").base_url

    base_url = _ask_valid(io, "\nAddress", preset["base_url"] or None, address)
    path = None
    if kind in ("systemone", "auto"):  # a decision model may answer at its own path under the address
        default_path = preset.get("path") or ENDPOINT_PATH
        path = _ask_valid(io, "Path where a decision model answers (Enter for the usual one)", default_path,
                          lambda value: JevProviderConfig(name=name, kind="systemone", base_url=base_url, model="x", path=value).path)
        if path == ENDPOINT_PATH:
            path = None
    key_env = None
    if kind in ("openai_compatible", "auto") or preset["key_env"]:
        suggestion = preset["key_env"]
        answer = io.ask("Name of the environment variable that holds the key (never the key itself; Enter for none)" if not suggestion else
                        "Name of the environment variable that holds the key (never the key itself)", suggestion or "")
        key_env = answer.strip() or None
        if key_env:
            JevProviderConfig(name=name, kind=check_kind, base_url=base_url, model="x", key_env=key_env)  # validates the NAME
    draft = providers.ProviderSpec(name, check_kind if kind == "auto" else kind, base_url, preset["model"] or "-", key_env)
    if key_env and draft.key_status() == "missing":
        io.say(f"\n  {key_env} is not set in this terminal. Export it and the test below will pass; the setting is saved either way.")

    model = _choose_model(io, draft, preset["model"])
    spec = providers.ProviderSpec(name, kind, base_url, model, key_env, path=path)
    JevProviderConfig(name=name, kind=check_kind, base_url=base_url, model=model, key_env=key_env)

    io.say("\nTesting with sample text only (nothing from your project is sent)...")
    result = providers.probe(spec, opener=opener)
    if result.get("detected_kind"):
        from dataclasses import replace as _replace

        spec = _replace(spec, kind=result["detected_kind"])
    if result["ok"]:
        io.say(f"  OK: answered in {result['latency_ms'] / 1000:.1f} s." + (" It is a chat model: its answers are its own statement, so they are advice only." if result.get("self_reported") else " It is a decision model."))
    else:
        io.say(f"  Not working yet: {result['detail']}")
        if io.ask("Save it anyway? (y/N)", "n").strip().lower() not in {"y", "yes"}:
            return {"saved": False, "reason": "not saved: the test failed", "test": result}
        if spec.kind == "auto":
            answer = io.ask("Is it a decision model (typed answers with probabilities) or a chat model? (decision/chat)", "chat")
            from dataclasses import replace as _replace

            spec = _replace(spec, kind="systemone" if answer.strip().lower().startswith("d") else "openai_compatible")

    current = [p for p in providers.specs(workspace) if p.base_url and p.chosen]
    first_default = "1"
    io.say("\nHow should it be used?\n  1. Make it the first choice" + (f" ({current[0].name} becomes the fallback)" if current and current[0].name != name else "") +
           "\n  2. Add it as a fallback only" + (f" ({current[0].name} stays first)" if current else ""))
    first = io.ask("Choose", first_default).strip() != "2"
    saved = providers.upsert(workspace, spec.to_config(), first=first)
    return {"saved": True, "test": result, "providers": [p.public() for p in saved]}
