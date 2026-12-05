"""What leaves the machine, disclosed before the Researcher (or Jev) receives anything (RESEARCH.md §3.1).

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
PURPOSE = {RESEARCHER: "plans the research, reads captured evidence and writes findings",
           "jev": "advisory review: whether cited excerpts appear to support their claims"}
SCOPE = {RESEARCHER: "the question, the plan, captured code and (from R8) captured web text, findings and calculations",
         "jev": "the dossier text and the excerpts it cites"}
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


def disclosure(workspace: WorkspaceInfo) -> dict[str, Any]:
    """Every recipient: the Researcher, Jev when enabled (including a remote Jev provider), and the search provider."""
    from dridh.research.sessions import capabilities

    recipients = [describe(workspace, RESEARCHER)]
    try:
        from dridh.jev import providers

        jev = providers.status(workspace)
        for item in jev.get("providers", [])[:1] if jev.get("configured") else []:
            url = item.get("base_url")
            where = locality(url)
            recipients.append({"role": "jev", "model": item.get("model"), "provider": item.get("name"), "endpoint": url,
                               "endpoint_locality": where, "upstream": "unknown", "upstream_declared": False,
                               "proxy": None, "label": label(where, "unknown", None), "purpose": PURPOSE["jev"],
                               "evidence_scope": SCOPE["jev"]})
    except Exception:  # noqa: BLE001 - Jev not configured: nothing goes to it
        pass
    caps = capabilities(workspace)
    return {"recipients": recipients, "web": caps["web"], "leaves_the_machine": caps["leaves_the_machine"],
            "fingerprint": json.dumps([(r["role"], r["model"], r["provider"], r["endpoint"]) for r in recipients])}
