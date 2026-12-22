"""A generic Report Writer synthesis for a seeded dossier, shared by the chat journey and the integration tests."""

from __future__ import annotations

from pathlib import Path


def report_synthesis(project: Path, sid: str) -> dict:
    """What a scripted Report Writer sends for a seeded dossier: every part its kind needs, each sentence citing the finding, written
    from the dossier's own context (the Report Writer sees nothing else)."""
    from dridh.research import report
    from dridh.state.store import StateStore
    from dridh.workspace.layout import open_workspace

    info = open_workspace(project)
    with StateStore(info.state_db, info.workspace_id) as store:
        context = report.context(store.read(), sid)
    findings: list = []
    with StateStore(info.state_db, info.workspace_id) as store:  # read the dossier the way the Report Writer does: page by page
        for number in range(1, context["pages"] + 1):
            findings.extend(report.context(store.read(), sid, page=number)["content"].get("findings", []))
    cite = f"[{findings[0]['finding_id']}]"
    parts: dict[str, dict] = {}
    for part in context["parts"]:
        if part["written_by"] == "agent":
            parts[part["id"]] = {"paragraphs": [f"The runner keeps its jobs in a plain list {cite}."]}
        elif part["required"] and not part.get("has_data"):
            parts[part["id"]] = {"state": "not_available", "why": "Nothing was recorded for it."}
    return {"dossier_revision": context["dossier_revision"], "title": "A tiny job runner keeps jobs in memory",
            "answer": {"text": f"Yes: enqueue() appends the job to a list {cite}.", "sure": "high", "why_sure": f"The code shows it directly {cite}.",
                       "would_change": "A change to enqueue()."},
            "actions": [{"text": "Persist jobs if they must survive a restart."}], "key_numbers": [], "parts": parts,
            "deliverables": [{"for": d["id"], "title": "The answer", "body": f"The queue is a plain list {cite}."}
                             for d in context["deliverables_promised"]],
            "open_points": []}
