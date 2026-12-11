"""What leaves the machine, disclosed before the Researcher receives anything (RESEARCH.md §3.1).

Only what actually receives research is disclosed: the Researcher's model, Jev when its advisory review applies (a Jev
provider is configured and ``research.review.enabled`` is on), and, for web research, the search provider.

For each model that will receive research data: the model, its provider, the endpoint and whether it is on this
machine, what the person **declared** about where the model actually runs (upstream) and whether a proxy is involved,
the purpose and the evidence scope. A loopback endpoint proves only where the first hop is: a local proxy may forward
to a remote model, and some local model servers run cloud-hosted models. So the upstream and the proxy are ``unknown``
unless declared in ``dridh.yaml`` (``research.models``), and a declaration is shown as declared, never as verified. An
unqualified "fully local" is never shown.
"""

from __future__ import annotations

import ipaddress
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from dridh.workspace.layout import WorkspaceInfo

RESEARCHER = "dridh/researcher"
REPORTER = "dridh/reporter"
PURPOSE = {RESEARCHER: "plans the research, reads captured evidence and writes findings",
           REPORTER: "writes the readable report from the generated dossier (it adds no facts)",
           "jev": "advisory review of each dossier: whether the cited excerpts support the claims, and whether the "
                  "conclusions follow (advice only; it never approves, rejects or blocks)"}
SCOPE = {RESEARCHER: "the question, the plan, captured code and (from R8) captured web text, findings and calculations",
         REPORTER: "the generated dossier: its findings, cited excerpts, calculations and sources; nothing else from the workspace",
         "jev": "the claims, their classifications, the excerpts cited for them and the dossier's conclusions, in bounded "
                "requests; nothing else from the workspace"}
FULLY_LOCAL = "Declared fully local — not independently verified"


def _provider_endpoint(project_root: Path, provider: str) -> str | None:
    """The provider's base URL from the OpenCode configuration, when one is set (project file first)."""
    from dridh.install.installer import resolve_layout

    candidates = [project_root / "opencode.json", project_root / "opencode.jsonc"]
    try:
        candidates.append(resolve_layout().config_file)
    except Exception:  # noqa: BLE001 - no global configuration is a plain "unknown"
        pass
    for path in candidates:
        try:
            from dridh.install.jsonc import load_jsonc

            data = load_jsonc(Path(path).read_text(encoding="utf-8")).value
        except Exception:  # noqa: BLE001
            continue
        options = ((data.get("provider") or {}).get(provider) or {}).get("options") or {}
        url = options.get("baseURL") or options.get("baseUrl")
        if isinstance(url, str) and url:
            return url
    return None


def locality(url: str | None) -> str:
    """``local`` for a loopback endpoint, ``remote`` for another host, ``unknown`` without an endpoint."""
    if not url:
        return "unknown"
    host = (urlparse(url).hostname or "").strip("[]")
    if host == "localhost":
        return "local"
    try:
        return "local" if ipaddress.ip_address(host).is_loopback else "remote"
    except ValueError:
        return "remote"


def label(endpoint: str, upstream: str, proxy: bool | None) -> str:
    if endpoint == "local" and upstream == "local" and proxy is False:
        return FULLY_LOCAL
    if endpoint == "local":
        parts = ["Local endpoint"]
        parts.append("upstream declared local" if upstream == "local" else "upstream declared remote" if upstream == "remote"
                     else "upstream unknown (it may forward to a remote model)")
        parts.append("proxy declared" if proxy else "no proxy declared" if proxy is False else "proxy unknown")
        return "; ".join(parts)
    if endpoint == "remote":
        return "Remote: the model provider receives this data"
    return "Unknown endpoint: treat as remote"


def _names_model(workspace: WorkspaceInfo, agent: str) -> bool:
    """Whether the project's configuration names a model for this agent (otherwise it inherits the session's)."""
    try:
        from dridh.observability.models import resolve

        return resolve(workspace.project_root, agent)[1] == "agent"
    except Exception:  # noqa: BLE001 - unreadable configuration: assume it inherits
        return False


def describe(workspace: WorkspaceInfo, agent: str, model: str | None = None) -> dict[str, Any]:
    from dridh.observability.models import resolve
    from dridh.research.sessions import research_config

    chosen = model or resolve(workspace.project_root, agent)[0]
    provider = chosen.split("/", 1)[0] if "/" in chosen else "default"
    endpoint_url = _provider_endpoint(Path(workspace.project_root), provider)
    declared = research_config(workspace).models.get(chosen)
    upstream = declared.upstream if declared else "unknown"
    proxy = declared.proxy if declared else None
    where = locality(endpoint_url)
    return {"role": agent, "model": chosen, "provider": provider, "endpoint": endpoint_url or "the provider's service",
            "endpoint_locality": where, "upstream": upstream, "upstream_declared": declared is not None, "proxy": proxy,
            "label": label(where, upstream, proxy), "purpose": PURPOSE.get(agent, ""), "evidence_scope": SCOPE.get(agent, "")}


def disclosure(workspace: WorkspaceInfo, researcher_model: str | None = None) -> dict[str, Any]:
    """Every model that receives research: the Researcher's, and Jev's when its advisory review applies (the search
    provider is in ``web``). ``researcher_model`` is the model OpenCode actually calls for the Researcher, when it has been
    observed; otherwise the configured one."""
    from dridh.research.sessions import capabilities

    recipients = [describe(workspace, RESEARCHER, researcher_model)]
    # The Report Writer runs on the model its profile names, or (like the Researcher) the session's, and receives the
    # dossier once it is generated.
    reporter = describe(workspace, REPORTER, None if _names_model(workspace, REPORTER) else researcher_model)
    recipients.append(reporter)
    try:
        from dridh.jev import providers
        from dridh.research import review

        if review.enabled(workspace):  # Jev receives dossiers only when its review applies
            first = (providers.status(workspace).get("providers") or [{}])[0]
            url = first.get("base_url")
            where = locality(url)
            recipients.append({"role": "jev", "model": first.get("model"), "provider": first.get("name"), "endpoint": url,
                               "endpoint_locality": where, "upstream": "unknown", "upstream_declared": False,
                               "proxy": None, "label": label(where, "unknown", None), "purpose": PURPOSE["jev"],
                               "evidence_scope": SCOPE["jev"]})
    except Exception:  # noqa: BLE001 - an unreadable Jev configuration: nothing goes to Jev
        pass
    caps = capabilities(workspace)
    return {"recipients": recipients, "web": caps["web"], "leaves_the_machine": caps["leaves_the_machine"],
            "observed_model": researcher_model,
            "fingerprint": json.dumps([(r["role"], r["model"], r["provider"], r["endpoint"]) for r in recipients])}


def started_model(agent: str, caller_model: Any) -> str | None:
    """The model the Researcher will run on when ``agent`` starts research from a conversation on ``caller_model``:
    OpenCode gives a subagent the parent session's model unless its profile names one. Disclosing it at the start means
    the Researcher's first call is not stopped as undisclosed; a model chosen later is still disclosed and stopped."""
    from dridh.observability.models import _profile_model

    if agent != "dridh/coordinator" or not isinstance(caller_model, str) or "/" not in caller_model:
        return None
    return None if _profile_model(RESEARCHER) else caller_model


def observe_model(connection: Any, workspace: WorkspaceInfo, opencode_session_id: str, model: str) -> dict[str, Any]:
    """OpenCode is about to call ``model`` for the Researcher in ``opencode_session_id`` (its `model.request` hook).
    The research sessions that conversation can reach are the one bound to it, or, before any binding, every open
    session no conversation is bound to yet. When the model differs from what each was disclosed with, the new
    disclosure is recorded and the call is refused: nothing reaches a model before the person has been shown it."""
    import json

    from dridh.research import executions, sessions
    from dridh.state.store import canonical_json

    bound = executions.bound_session(connection, opencode_session_id)
    targets = [bound] if bound else [r[0] for r in connection.execute(
        "SELECT id FROM research_session s WHERE state='OPEN' AND NOT EXISTS "
        "(SELECT 1 FROM research_binding b WHERE b.session_id=s.id) ORDER BY id")]
    current = disclosure(workspace, model)
    changed = []
    for session_id in targets:
        row = sessions.get(connection, session_id)
        if row["state"] == "CLOSED":
            continue
        if json.loads(row["model_json"] or "{}").get("fingerprint") == current["fingerprint"]:
            continue
        connection.execute("UPDATE research_session SET model_json=?, updated_at=updated_at WHERE id=?",
                           (canonical_json(current), session_id))
        sessions._event(connection, session_id, "disclosed", "opencode:model.request", detail={"disclosure": current})
        changed.append(session_id)
    researcher = current["recipients"][0]
    return {"allowed": not changed, "sessions": changed, "disclosure": current,
            "message": "" if not changed else (
                f"Research {', '.join(changed)} would now be sent to {researcher['model']} ({researcher['label']}), "
                "which was not shown to the person before. Dridh recorded the new disclosure and stopped this call. "
                "Show it to the person; the research continues once they resume it.")}
