"""Human-readable output for CLI commands.

JSON stays the contract for scripts, agents and the OpenCode plugin: it is printed whenever stdout is not a terminal,
when `--json` is given (before or after the command) or when DRIDH_OUTPUT=json. In a terminal, commands print the
text rendering below instead. DRIDH_OUTPUT=text forces text (for example in a pager).
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from typing import Any

_FORCED_JSON = False


def force_json() -> None:
    global _FORCED_JSON
    _FORCED_JSON = True


def wants_json() -> bool:
    if _FORCED_JSON:
        return True
    choice = os.environ.get("DRIDH_OUTPUT", "").strip().lower()
    if choice == "json":
        return True
    if choice == "text":
        return False
    return not sys.stdout.isatty()


def to_json(document: Any) -> str:
    return json.dumps(document, indent=2, sort_keys=True, default=str)


# ------------------------------------------------------------------ generic

_HIDDEN = {"workspace_id"}


def _label(key: str) -> str:
    return key.replace("_", " ")


def _scalar(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def _is_scalar(value: Any) -> bool:
    return value is None or isinstance(value, str | int | float | bool)


def _row(item: dict[str, Any]) -> str:
    return ", ".join(f"{_label(k)}: {_scalar(v)}" for k, v in item.items() if _is_scalar(v) and k not in _HIDDEN)


def generic(document: Any, indent: int = 0) -> list[str]:
    pad = "  " * indent
    lines: list[str] = []
    if isinstance(document, dict):
        for key in sorted(document):
            if key in _HIDDEN:
                continue
            value = document[key]
            if _is_scalar(value):
                lines.append(f"{pad}{_label(key)}: {_scalar(value)}")
            elif not value:
                lines.append(f"{pad}{_label(key)}: none")
            else:
                lines.append(f"{pad}{_label(key)}:")
                lines.extend(generic(value, indent + 1))
    elif isinstance(document, list):
        for item in document:
            if _is_scalar(item):
                lines.append(f"{pad}- {_scalar(item)}")
            elif isinstance(item, dict) and all(_is_scalar(v) for v in item.values()):
                lines.append(f"{pad}- {_row(item)}")
            else:
                lines.append(f"{pad}-")
                lines.extend(generic(item, indent + 1))
    else:
        lines.append(f"{pad}{_scalar(document)}")
    return lines


# ------------------------------------------------------------------ specific views


def _feature_status(doc: dict[str, Any]) -> list[str]:
    feature = doc.get("feature") or {}
    lines = [f"Feature: {feature.get('name')} ({feature.get('slug')})",
             f"Stage: {feature.get('stage')}  Status: {feature.get('status')}"]
    if feature.get("blocked_reason"):
        lines.append(f"Blocked: {feature['blocked_reason']}")
    nxt = doc.get("next_stage")
    if nxt:
        lines.append(f"Next stage: {nxt} ({'ready to advance' if doc.get('ready_to_advance') else 'not ready'})")
    for blocker in doc.get("blockers") or []:
        lines.append(f"  blocker: {blocker if isinstance(blocker, str) else _row(blocker) if isinstance(blocker, dict) else blocker}")
    if doc.get("stale"):
        lines.append(f"Stale approval: {doc['stale'] if _is_scalar(doc['stale']) else _row(doc['stale'])}")
    sessions = {k.removesuffix("_session_id"): v for k, v in (doc.get("sessions") or {}).items() if v}
    if sessions:
        lines.append("Sessions: " + ", ".join(f"{k} {v}" for k, v in sessions.items()))
    actions = doc.get("next_actions") or []
    if actions:
        lines.append("Next actions: " + ", ".join(actions))
    return lines


def _feature_list(doc: dict[str, Any]) -> list[str]:
    features = doc.get("features") or []
    if not features:
        return ["No features yet. Create one with: dridh feature create \"<name>\""]
    width = max(len(str(f.get("slug", ""))) for f in features)
    return [f"{str(f.get('slug', '')).ljust(width)}  {str(f.get('stage', '')).ljust(18)}  {f.get('status', '')}  {f.get('name', '')}" for f in features]


def _execute_status(doc: dict[str, Any]) -> list[str]:
    run = doc.get("run") or {}
    lines = [f"Run {run.get('id')}: {run.get('status')}" + (f" ({run['status_reason']})" if run.get("status_reason") else "")]
    counts = doc.get("stories") or {}
    lines.append(f"Stories: {doc.get('total', 0)} total; " + (", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "none"))
    for lot in doc.get("lots") or []:
        lines.append(f"  lot {lot.get('lot_no', lot.get('id'))} [{lot.get('kind', '')}] {lot.get('status')}" + (f" verdict {lot['verdict']}" if lot.get("verdict") else ""))
    if doc.get("jev_flagged_stories"):
        lines.append("Jev flagged (advisory): " + ", ".join(doc["jev_flagged_stories"]))
    attempts = doc.get("attempts") or []
    if attempts:
        lines.append("Attempts:")
        for a in attempts:
            sha = (a.get("commit_sha") or "")[:12]
            lines.append(f"  {a.get('story_id')} #{a.get('attempt_no')} {a.get('kind')} {a.get('status')}" + (f" {sha}" if sha else ""))
    return lines


def _deliver_status(doc: dict[str, Any]) -> list[str]:
    lines = [f"Delivery for run {doc.get('run_id')}"]
    for story in doc.get("stories") or []:
        gates = "  ".join(f"{k}={v}" for k, v in (story.get("gates") or {}).items())
        lines.append(f"  {story.get('story_id')}  {story.get('status')}  {gates}")
    return lines


_REPOSITORY_STATE = {"ready": "ready", "missing": "missing on this machine", "not_git": "not a Git repository",
                     "different_remote": "a different remote"}


def _repositories(doc: dict[str, Any]) -> list[str]:
    lines = []
    for item in doc.get("repositories") or []:
        role = "anchor, keeps the documents" if item.get("anchor") else f"targets {item.get('base_branch')}"
        lines.append(f"{item['name']:<20} {_REPOSITORY_STATE.get(item.get('state'), item.get('state'))}  ({role})")
        lines.append(f"{'':<20} {item.get('path')}" + (f"  {item['url']}" if item.get("url") else ""))
        if item.get("state") == "missing":
            hint = (f"clone it with `dridh repo clone {item['name']}` (proposed folder: {item.get('proposed_location')})"
                    if item.get("can_clone") else f"record its folder with `dridh repo move {item['name']} <folder>`")
            lines.append(f"{'':<20} {hint}")
        elif item.get("reason"):
            lines.append(f"{'':<20} {item['reason']}")
    if not doc.get("multi_repository"):
        lines.append("Only this project is listed. Add another with `dridh repo add <name> <folder or URL>`.")
    return lines


def _jev_status(doc: dict[str, Any]) -> list[str]:
    lines = ["Jev, the advisory evaluator. The first provider that answers is used; if none does, a fixed fallback is."]
    for item in doc["providers"]:
        key = item.get("key_label") or {"found": "key found", "missing": "key missing", "not_needed": "no key needed"}.get(item["key"], item["key"])
        health = f"{item.get('check') or 'not run'} (check)" if item.get("check") else (item.get("last") or "not used yet")
        lines.append(f"  {item['priority']}. {item['name']:<12} {item['kind']:<18} {item['model']:<28} {key:<34} last: {health}")
        if item.get("base_url"):
            lines.append(f"     {item['base_url']}")
    if not doc.get("configured"):
        lines.append("Not set up: reviews use the fixed fallback. Set one up with `dridh jev setup`.")
    elif doc.get("needs_choice"):
        lines.append(f"! {doc['reason']} Test with `dridh jev check`; choose another with `dridh jev setup` or `dridh jev use <name>`.")
    else:
        lines.append("Change with `dridh jev setup`; test with `dridh jev check`.")
    return lines


_HEALTH_MARK = {"ok": "✓", "warn": "⚠", "fail": "✗", "info": "·"}


def _health(doc: dict[str, Any]) -> list[str]:
    lines = [f"Dridh health: {doc['summary']}"]
    for item in doc["checks"]:
        lines.append(f"  {_HEALTH_MARK.get(item['state'], '?')} {item['label']:<15} {item['detail']}")
        if item["state"] in ("warn", "fail") and item.get("fix"):
            lines.append(f"    {'':<15} → {item['fix']}")
    if doc.get("live") is False:
        lines.append("Add --live to also test Jev with a tiny sample question.")
    return lines


def _workspace_diagnose(doc: dict[str, Any]) -> list[str]:
    lines = [f"Workspace: {doc['verdict']}", f"  {doc['why']}", f"  project root:     {doc['project_root']}",
             f"  recorded root:    {doc.get('recorded_root') or '-'}",
             f"  descriptor/database schema: {doc.get('descriptor_schema') or '-'} / {doc.get('database_schema') or '-'} "
             f"(this Dridh: {doc['supported_schema']}, upgrades from {doc['migratable_from']})",
             f"  workspace ID:     {doc.get('workspace_id') or '-'}", f"  integrity:        {doc.get('integrity') or '-'}"]
    for problem in doc.get("problems") or []:
        lines.append(f"  ! {problem}")
    lines.append(f"Next: {doc['next']}" if doc.get("next") else "Nothing to do.")
    return lines


def _workspace_change(doc: dict[str, Any]) -> list[str]:
    if doc.get("relocated"):
        return [f"Moved the workspace {doc['workspace_id']} to {doc['to']} (from {doc['from']}).",
                f"Backup: {doc['backup']}", "The same project: " + ("yes, the Git history matches." if doc["verified_same_project"] else "not verified.")]
    return [f"Rebuilt the workspace at {doc['project_root']} (new ID {doc['workspace_id']}).",
            f"Verified backup: {doc['backup']}", f"Old workspace, kept (moved, not deleted): {doc['archive']}"]


def _jev_check(doc: dict[str, Any]) -> list[str]:
    lines = []
    for item in doc["results"]:
        mark = "OK  " if item["ok"] else "FAIL"
        timing = f" {item['latency_ms'] / 1000:.1f} s" if item.get("latency_ms") else ""
        lines.append(f"{mark} {item['name']:<12} {item['model']:<28}{timing}  {item['detail']}")
    return lines


def _searxng_first_run(doc: dict[str, Any]) -> list[str]:
    lines = [doc.get("detail") or ""]
    if doc.get("status") in ("failed", "off") and doc.get("fix") and doc["fix"] not in lines[0]:
        lines.append(f"What to do: {doc['fix']}")
    return lines


def _searxng(doc: dict[str, Any]) -> list[str]:
    if doc.get("detail"):
        return [doc["detail"]]
    how = {"docker": "in Docker", "native": "natively"}.get(doc.get("how") or "", "nowhere yet")
    lines = [f"Dridh's SearXNG runs {how}; {'ready' if doc.get('prepared') else 'not prepared'}, "
             f"{'running at ' + doc['url'] if doc.get('running') else 'not running'}. Engines: {', '.join(doc.get('engines') or [])}."]
    if not doc.get("how"):
        lines.append("Start Docker, or run `dridh searxng install --native`.")
    elif not doc.get("prepared"):
        lines.append("Run `dridh searxng install` to prepare it (the first web search would otherwise wait for it).")
    return lines


def _jev_first_run(doc: dict[str, Any]) -> list[str]:
    status = doc.get("status")
    if status == "configured":
        return [f"Jev is set up: {doc['provider']} · {doc['model']}. Nothing was changed."]
    if status == "set_up":
        return [doc["detail"]]
    lines = [doc.get("detail") or "Jev is not set up."]
    for item in doc.get("found") or []:
        lines.append(f"  found: {item['label']} ({item['why']})")
    lines.append("Choose where Jev's advice comes from: `dridh jev setup`, /dridh-evaluator in the terminal panel, or Evaluator (Jev) → "
                 "Change… in the desktop app. Until then reviews use the fixed fallback.")
    return lines


_UPDATE_TEXT = {
    "updated": "Updated Dridh {from} → {version}. OpenCode switches to it within a few seconds. If a panel still looks old, type /reload or restart OpenCode.",
    "rolled_back": "Put back Dridh {version} (was {from}). {reason}.",
    "up_to_date": "Dridh {version} is the newest release.",
    "waiting_for_you": "Dridh {latest} is out, but {reason}. Nothing was installed; run `dridh update` when your current work is done.",
    "held_back": "Dridh {version}: {reason}.",
    "busy": "Not now: {reason}.",
    "offline": "Dridh {version}: {reason}.",
    "off": "Dridh {version}: {reason}.",
    "skipped": "Dridh {version}: {reason}.",
    "failed": "The update failed: {reason}.",
    "nothing_to_undo": "Nothing to undo: {reason}.",
    "cancelled": "Cancelled: {reason}.",
}


def _update(doc: dict[str, Any]) -> list[str]:
    template = _UPDATE_TEXT.get(doc.get("action", ""), "{action}")
    values = {"from": "", "latest": "", "reason": "", "version": "", **doc}
    return [template.format(**values)]


def _update_status(doc: dict[str, Any]) -> list[str]:
    lines = [f"Dridh {doc['version']}"]
    lines.append("  Updates:      " + ("automatic (safe releases install by themselves)" if doc["automatic"] else f"not automatic: {doc['off_reason']}"))
    if doc.get("updated_at"):
        lines.append(f"  Last update:  {doc['updated_at'][:10]}" + (f" (from {doc['previous']}; `dridh update rollback` puts it back)" if doc.get("previous") else ""))
    if doc.get("last_check"):
        lines.append(f"  Last check:   {doc['last_check'][:16].replace('T', ' ')} UTC, newest release {doc.get('latest') or '?'}")
    if doc.get("pending"):
        lines.append(f"  Waiting:      {doc['pending']['version']}: {doc['pending']['reason']}. Run `dridh update` when ready.")
    if doc.get("held_back"):
        lines.append(f"  Held back:    {doc['held_back']} (rolled back; `dridh update` installs it again)")
    if doc.get("last_error"):
        lines.append(f"  Last failure: {doc['last_error']['version']}: {doc['last_error']['error']}")
    return lines


def _research_decision(doc: dict[str, Any]) -> list[str]:
    """A research decision in one sentence (from the UX review: the full record, IDs and hashes, read as a wall of
    text). `--json` and `dridh research status` keep every field."""
    decision = doc["decision"]
    verb = {"APPROVED": "Approved", "CHANGES_REQUESTED": "Requested changes to", "REJECTED": "Rejected"}[decision["decision"]]
    reason = f": {str(decision['reason']).rstrip('.')}" if decision.get("reason") else ""  # one full stop, not two
    lines = [f"{verb} research {doc['session_id']}, dossier revision {doc['revision']}, as {decision['by']}{reason}."]
    if decision["decision"] == "APPROVED":
        lines.append("Approving research never approves a requirement or a design; a feature is started separately.")
    elif decision["decision"] == "CHANGES_REQUESTED":
        lines.append(f"{doc['session_id']} is open again: the Researcher revises it and generates a new revision for you.")
    return lines


VIEWS: dict[str, Callable[[dict[str, Any]], list[str]]] = {
    "research-decision": _research_decision,
    "update": _update,
    "update-status": _update_status,
    "health": _health,
    "jev-status": _jev_status,
    "jev-check": _jev_check,
    "workspace-diagnose": _workspace_diagnose,
    "workspace-change": _workspace_change,
    "jev-first-run": _jev_first_run,
    "searxng": _searxng,
    "searxng-first-run": _searxng_first_run,
    "repositories": _repositories,
    "feature-status": _feature_status,
    "feature-list": _feature_list,
    "execute-status": _execute_status,
    "deliver-status": _deliver_status,
}


def render(document: Any, view: str | None = None) -> str:
    if view in VIEWS and isinstance(document, dict):
        try:
            return "\n".join(VIEWS[view](document))
        except (KeyError, TypeError, AttributeError):
            pass  # an unexpected shape falls back to the generic rendering rather than failing the command
    return "\n".join(generic(document))


def render_error(error: dict[str, Any]) -> str:
    lines = [f"Error ({error.get('code', 'ERROR')}): {error.get('message', '')}"]
    for detail in error.get("details") or []:
        lines.append(f"  - {detail}")
    if error.get("recovery"):
        lines.append(f"What to do: {error['recovery']}")
    return "\n".join(lines)
