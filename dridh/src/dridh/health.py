"""Is Dridh ready to work here? One report, shown wherever Dridh becomes active.

The same checks feed ``dridh health``, the bridge's ``runtime.health`` (the Coordinator calls it at the start of a
session and tells the person), the panels (a status card and a toast when something needs attention) and the context
every Dridh agent receives. Each check says what it found and what to do about it.

Quick mode (the panels, the hook) reads local state only and costs a few milliseconds. Full mode (``dridh health``) also
runs git, Docker and OpenCode. ``live`` sends Jev's first provider one tiny sample question (no project data, a few
seconds at most). Nothing here calls an agent model, so it never costs tokens: a model's credentials are checked, not
the model.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
from typing import Any

from dridh.workspace.layout import WorkspaceInfo

OK, WARN, FAIL, INFO = "ok", "warn", "fail", "info"
LIVE_PROBE_SECONDS = 3.0


def _check(check_id: str, label: str, state: str, detail: str, fix: str = "") -> dict[str, str]:
    return {"id": check_id, "label": label, "state": state, "detail": detail, "fix": fix}


def _guard(check_id: str, label: str, work: Any) -> dict[str, str]:
    """A check that cannot be completed is reported, never raised: health must not break what it is looking at."""
    try:
        return work()
    except Exception as exc:  # noqa: BLE001
        return _check(check_id, label, WARN, f"Could not be checked ({type(exc).__name__}).")


def _workspace(info: WorkspaceInfo, full: bool) -> dict[str, str]:
    if full:
        from dridh.diagnostics import check_workspace

        result = check_workspace(info.project_root)
        if result is not None:
            state = {"PASS": OK, "WARN": WARN}.get(result.status, FAIL)
            return _check("workspace", "Workspace", state, result.detail, result.remedy)
    from dridh.state.store import StateStore

    with StateStore(info.state_db, info.workspace_id) as store:
        version = store.read().execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    return _check("workspace", "Workspace", OK, f"State database opens (schema {version[0] if version else '?'}).")


def _a_model_answered() -> bool:
    """Whether OpenCode's own records hold a model's reply (read-only; only that there is one, never what it says)."""
    import sqlite3
    from pathlib import Path

    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "opencode" / "opencode.db"
    try:
        with contextlib.closing(sqlite3.connect(f"{data.as_uri()}?mode=ro", uri=True, timeout=1)) as connection:
            return connection.execute("SELECT 1 FROM session_message WHERE type='assistant' LIMIT 1").fetchone() is not None
    except (sqlite3.Error, ValueError):
        return False


def _models(info: WorkspaceInfo) -> dict[str, str]:
    from dridh.diagnostics import check_credentials
    from dridh.ui.state import _models_headline

    found = check_credentials(os.environ)
    headline = _models_headline(info)
    if found.status == "PASS":
        return _check("models", "Agent models", OK, f"{headline or 'Models configured.'} Credentials found; the model itself is not called by this check.")
    configured = f"{headline.removeprefix('Models: ')}. " if headline else ""
    if _a_model_answered():  # OpenCode has sign-ins that Dridh cannot see (Claude Agent, a provider's own plugin)
        return _check("models", "Agent models", OK, f"{configured}A model has answered in OpenCode, so a sign-in works.")
    return _check("models", "Agent models", WARN, f"{configured}No provider credential or OpenCode login was found.",
                  found.remedy or "Log in to a model provider in OpenCode, or export its key before starting OpenCode.")


def _jev(info: WorkspaceInfo, live: bool) -> dict[str, str]:
    from dridh.jev import providers
    from dridh.jev.client import DEFAULT_TIMEOUT_SECONDS

    state = providers.status(info)
    first = state["providers"][0]
    name = f"{first['name']} · {first['model']}"
    if not state["configured"]:
        return _check("jev", "Jev evaluator", INFO, "Not set up: reviews use the fixed fallback, without Jev's advice.", "Choose an evaluator: /dridh-evaluator in the terminal panel, Evaluator (Jev) → Change… in the desktop app, or “The evaluator (Jev)” in /dridh-actions (the free OpenCode SystemOne model needs no key).")
    if first["key"] == "missing":
        return _check("jev", "Jev evaluator", WARN, f"{name}: this model needs a key and none was found ({first['key_hint']}).", "Save the key on OpenCode's key screen (Integrations, then “Dridh: Jev evaluator”) or Set key… in the panel, or choose the free model, which needs none.")
    if live:
        spec = providers.specs(info)[0]
        result = providers.probe(spec, timeout=LIVE_PROBE_SECONDS)
        if result["ok"]:
            return _check("jev", "Jev evaluator", OK, f"{name} answered in {result['latency_ms'] / 1000:.1f} s.")
        waits = spec.timeout_seconds if spec.timeout_seconds is not None else DEFAULT_TIMEOUT_SECONDS
        if result.get("status") == "TIMEOUT" and waits > LIVE_PROBE_SECONDS:
            # Slow is not broken: the quick check waits only a few seconds; a review waits as long as configured.
            return _check("jev", "Jev evaluator", INFO, f"{name} did not answer within this quick check's {LIVE_PROBE_SECONDS:g} s; "
                          f"a review waits up to {waits:g} s.", "dridh jev check waits as long as a review does.")
        return _check("jev", "Jev evaluator", WARN, f"{name} did not answer: {result['detail']}", "Choose another: /dridh-evaluator in the terminal panel, Evaluator (Jev) → Change… in the desktop app, or “The evaluator (Jev)” in /dridh-actions. If the key was refused, save the right one on OpenCode's key screen (Integrations, then “Dridh: Jev evaluator”). Reviews still work without Jev.")
    if state["needs_choice"]:
        return _check("jev", "Jev evaluator", WARN, state["reason"] or f"{name} has not been answering.", "Choose another: /dridh-evaluator in the terminal panel, Evaluator (Jev) → Change… in the desktop app, or “The evaluator (Jev)” in /dridh-actions.")
    last = first.get("last")
    return _check("jev", "Jev evaluator", OK, f"{name}" + (" · answered last time." if last == "HEALTHY" else " · not used yet."))


def _research(info: WorkspaceInfo, live: bool) -> dict[str, str]:
    """Which research this project can do: codebase research always; web research needs a search provider, which a live
    check asks one tiny question (no project data)."""
    from dridh.common.errors import DridhError
    from dridh.research import search, searxng_local, sessions

    providers, why = sessions.search_providers(info)
    if not providers:  # information, not a fault: codebase research works; the fix says how to add web search
        return _check("research", "Research", INFO, f"Codebase research only: {why}.",
                      "Start Docker, or choose “Prepare it without Docker” in /dridh-actions; or add a provider under research.search in "
                      "dridh.yaml (SearXNG, Brave, Tavily or Exa).")
    first = providers[0]
    managed = searxng_local.is_managed(first)
    names = "Dridh's own SearXNG" if managed else ", ".join(f"{p.name} ({p.kind})" for p in providers)
    if live:
        try:
            ready = searxng_local.resolve(first)
        except DridhError as exc:
            return _check("research", "Research", WARN, f"Web research via {names}: {exc.message}", exc.recovery or "")
        result = search.probe(ready, timeout=max(LIVE_PROBE_SECONDS, 15.0) if managed else LIVE_PROBE_SECONDS)
        return _check("research", "Research", OK if result["ok"] else WARN,
                      f"Web research via {names}: {result['detail']}", result["fix"])
    if managed:
        state = searxng_local.status()
        when = "running" if state["running"] else "starts when a search needs it" if state["prepared"] else \
            "the first web search fetches it; “Prepare it (with Docker)” in /dridh-actions prepares it now"
        return _check("research", "Research", OK, f"Codebase and web research via Dridh's own SearXNG ({state['how']}; {when}).")
    return _check("research", "Research", OK, f"Codebase and web research via {names}.")


def _rendering() -> dict[str, str]:
    """glow renders documents and dossiers in the terminal panel; without it they show as raw Markdown."""
    from dridh.install import glow

    found = glow.find()
    if found:
        return _check("rendering", "Document rendering", OK, f"glow: {found}")
    return _check("rendering", "Document rendering", WARN, "glow was not found: the terminal panel shows documents as raw Markdown.",
                  "Run dridh install again: it installs glow when it is missing.")


def _code(info: WorkspaceInfo) -> dict[str, str]:
    if info.mode != "existing":
        return _check("code", "Code index", INFO, "New codebase: there is nothing to index yet.")
    from dridh.code_reacher.search import CodeSearch
    from dridh.ui.state import _code_index

    status = CodeSearch(info).status(check_changes=False)
    files = (status.get("files") or {}).get("total", 0)
    if not status.get("indexed"):
        return _check("code", "Code index", WARN, "The code is not indexed, so discovery and design cannot look at it yet.", "Index it: /dridh-index (or dridh index). It can take a few minutes on a large repository.")
    index = _code_index(info)
    if index["code_changed"]:
        return _check("code", "Code index", WARN, f"{files} files indexed, but files have changed since.", "Update it: /dridh-index (only changed files are re-parsed).")
    if index["vectors_stale"]:
        return _check("code", "Code index", WARN, f"{files} files indexed; the search vectors are out of date after an upgrade.", "Update it: /dridh-index.")
    if index.get("search_degraded"):
        return _check("code", "Code index", INFO, f"{files} files indexed. Meaning-based search is using its simple fallback (no embedding model found).", "Run the installer again to unpack the model.")
    return _check("code", "Code index", OK, f"{files} files indexed and up to date.")


def _repositories(info: WorkspaceInfo) -> dict[str, str]:
    from dridh.ui.state import _repositories_summary

    listed = _repositories_summary(info)
    if not listed or len(listed) < 2:
        return _check("repositories", "Repositories", INFO, "Only this project.")
    missing = [r["name"] for r in listed if r.get("state") != "ready"]
    if missing:
        return _check("repositories", "Repositories", WARN, f"Not ready: {', '.join(missing)}.", "Clone or move them: /dridh-repo-clone or dridh repo move.")
    return _check("repositories", "Repositories", OK, f"{len(listed)} repositories, all on this computer.")


def _automation(info: WorkspaceInfo) -> dict[str, str]:
    from dridh.ui.state import _automation_summary

    automation = _automation_summary(info)
    if automation["mode"] == "manual":
        return _check("automation", "Automation", INFO, "Manual: every step waits for you.")
    if automation.get("qualified"):
        return _check("automation", "Automation", OK, "Post-approval automation is active.")
    return _check("automation", "Automation", WARN, automation["summary"], "dridh automation status")


def _docker(info: WorkspaceInfo, *, needed: bool) -> dict[str, str]:
    from dridh.executor.containers import docker_available

    available, detail = asyncio.run(docker_available())
    if available:
        return _check("docker", "Docker", OK, f"Daemon {detail}.")
    return _check("docker", "Docker", FAIL if needed else WARN, f"{detail[:1].upper()}{detail[1:]}." if detail else "Docker is not reachable.",
                  "Start Docker." + (" Automation and container tests need it." if needed else " Needed for container tests."))


def _git() -> dict[str, str]:
    from dridh.diagnostics import _run, check_git

    result = check_git(_run)
    return _check("git", "Git", OK if result.status == "PASS" else WARN if result.status == "WARN" else FAIL, result.detail, result.remedy)


def _opencode() -> dict[str, str]:
    from dridh.diagnostics import _run, check_opencode

    result = check_opencode(os.environ, _run)
    return _check("opencode", "OpenCode", OK if result.status == "PASS" else FAIL, result.detail, result.remedy)


def _updates() -> dict[str, str]:
    from dridh.updates import health_check

    state, detail, fix = health_check()
    return _check("updates", "Updates", state, detail, fix)


def health(info: WorkspaceInfo, *, full: bool = False, live: bool = False) -> dict[str, Any]:
    from dridh.config.dridh_yaml import CONFIG_FILENAME, load_config

    try:
        config = load_config(info.root / CONFIG_FILENAME)
        docker_needed = config.execution.containers.mode == "docker" or config.workflow.automation.mode == "post_approval"
    except (OSError, ValueError):
        docker_needed = False

    checks = [
        _guard("workspace", "Workspace", lambda: _workspace(info, full)),
        _guard("code", "Code index", lambda: _code(info)),
        _guard("models", "Agent models", lambda: _models(info)),
        _guard("jev", "Jev evaluator", lambda: _jev(info, live)),
        _guard("research", "Research", lambda: _research(info, live)),
        _guard("rendering", "Document rendering", _rendering),
        _guard("repositories", "Repositories", lambda: _repositories(info)),
        _guard("automation", "Automation", lambda: _automation(info)),
        _guard("updates", "Updates", _updates),
    ]
    if full or docker_needed:
        checks.append(_guard("docker", "Docker", lambda: _docker(info, needed=docker_needed)))
    if full:
        checks += [_guard("git", "Git", _git), _guard("opencode", "OpenCode", _opencode)]

    problems = [f"{c['label']}: {c['detail']}" for c in checks if c["state"] in (WARN, FAIL)]
    code = next(c for c in checks if c["id"] == "code")
    workspace_ok = next(c for c in checks if c["id"] == "workspace")["state"] == OK
    discovery_ready = workspace_ok and code["state"] in (OK, INFO)
    if not problems:
        summary = "Dridh is ready."
    else:
        summary = f"{len(problems)} thing{'s' if len(problems) != 1 else ''} need{'s' if len(problems) == 1 else ''} attention."
    return {"healthy": all(c["state"] != FAIL for c in checks), "summary": summary, "problems": problems, "checks": checks,
            "discovery_ready": discovery_ready, "live": live, "full": full}
