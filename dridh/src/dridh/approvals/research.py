"""What research asks of the person in the chat, and recording it: a missing part of their question (one at a time), "Start this research" with the
two models, which model to use, and the finished report. Everything else goes on by itself."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from dridh.approvals.decisions import Answer, Decision
from dridh.common.errors import DridhError, ErrorCode
from dridh.workspace.layout import WorkspaceInfo

PICK_FILE = "models-pick.json"  # the person is choosing models: which one is next
SIZE_WORDS = {"small": "the small model (looks things up and writes findings down)", "strong": "the strong model (plans, checks and writes the report)"}
KINDS = frozenset({"research.question", "research.start", "research.report", "models.pick"})


def _input(key: str, title: str) -> dict[str, Any]:
    return {"key": key, "type": "string", "title": title, "required": True}


def _refused(message: str, *details: str) -> DridhError:
    return DridhError(ErrorCode.INVALID_TRANSITION, message, details=details)


# ------------------------------------------------------------------------------------------------- what waits


def waiting(info: WorkspaceInfo) -> list[Decision]:
    from dridh.research import view
    from dridh.state.store import StateStore

    with StateStore(info.state_db, info.workspace_id) as store:
        connection = store.read()
        listed = view.summaries(connection, info)
        picking = _picking(info, connection, listed)
        if picking is not None:  # the models first: what waits behind it names them
            return [picking]
        makers = {"ASKING": _question, "READY": _start, "REVIEW": _report}
        found = [made for item in reversed(listed) if item["state"] in makers for made in [makers[item["state"]](connection, info, item)] if made is not None]
        first = next((d for d in found if d.kind == "research.question"), None)
        return [d for d in found if d.kind != "research.question" or d is first]  # one question at a time, also over several researches


def _question(connection: sqlite3.Connection, info: WorkspaceInfo, item: dict[str, Any]) -> Decision | None:
    from dridh.research import sessions

    asked = sessions.asked_now(connection, item["session_id"])
    if asked is None:
        return None
    count = connection.execute("SELECT COUNT(*) FROM research_words WHERE session_id=?", (item["session_id"],)).fetchone()[0]
    after = asked["after"]
    return Decision("research.question", item["session_id"], asked["asks"], revision=count,
                    detail=f"**{asked['asks']}**\n\nAbout your question: \u201c{' '.join(item['question'].split())[:180]}\u201d\n\n"
                           + (f"{after} more {'question follows' if after == 1 else 'questions follow'}." if after else "This is the last question."),
                    answers=(*(Answer(f"suggested-{n}", text) for n, text in enumerate(asked["suggestions"], start=1)), Answer("own", "My own answer"), Answer("unknown", "I don't know")),
                    extra={"inputs": {"own": [_input("words", asked["asks"])]}, "about": "your question"})


def _models(info: WorkspaceInfo, chat: str | None = None) -> tuple[list[dict[str, Any]], dict[str, str | None], str | None]:
    """The models OpenCode offers, the two to use (the person's last choice, else a suggestion), and why they cannot be used."""
    from dridh.observability import model_choice

    offered = model_choice.available(info.project_root)
    chosen = model_choice.chosen(info)
    ids = {m["id"] for m in offered}
    use = {size: chosen[size] if chosen[size] in ids else model_choice.suggested(offered, size, chat) for size in ("small", "strong")}
    if not offered:
        return offered, use, "OpenCode offers no model that can use tools. Connect a provider in OpenCode first."
    return offered, use, model_choice.problem(offered, str(use["small"] or ""), str(use["strong"] or ""))


def _start(connection: sqlite3.Connection, info: WorkspaceInfo, item: dict[str, Any]) -> Decision:
    from dridh.approvals import chat_cards
    from dridh.observability import model_choice
    from dridh.research import flow, plan, ready

    body = plan.current(connection, item["session_id"]) or {}
    ran = [t["model"] for t in flow.tasks(connection, item["session_id"], role="plan") if t["model"]]
    offered, use, problem = _models(info, ran[-1] if ran else None)
    known, last = {m["id"]: m for m in offered}, model_choice.chosen(info)
    lines = [problem] if problem else [f"{size.capitalize()} model: {model_choice.label(known[str(use[size])], suggested=last[size] != use[size])}" for size in ("small", "strong")]
    checked, services = ready.latest(connection, item["session_id"]), ready.lines(connection, item["session_id"])
    trouble = any(not c["ok"] for c in checked.values())
    bound = hashlib.sha256(json.dumps([body["sha256"], use, [[k, c["at"]] for k, c in checked.items()]]).encode()).hexdigest()
    return Decision("research.start", item["session_id"], "Start this research?", detail=chat_cards.start_text(item, body, lines, services), revision=body["revision"], sha256=bound,
                    answers=(*(() if problem else (Answer("start", "Start this research"),)), *((Answer("models", "Choose other models"),) if offered else ()),
                             *((Answer("recheck", "I fixed it: check again"),) if trouble else ()), Answer("change", "Change the plan"), Answer("cancel", "Cancel it")),
                    extra={"inputs": {"change": [_input("words", "What should be different?")]}, "use": use, "about": item["title"]})


def _report(connection: sqlite3.Connection, info: WorkspaceInfo, item: dict[str, Any]) -> Decision | None:
    from dridh.approvals import chat_cards
    from dridh.research import evidence, flow

    written = item["report"]
    if written is None:
        return None
    try:
        text = (Path(info.project_root) / written["path"]).read_text(encoding="utf-8")
    except OSError:
        text = ""
    concerns = [f"{c['what']} ({c['why']})" for c in flow.concerns(connection, item["session_id"], "report")]
    changed = evidence.changed_since(connection, info, item["session_id"])
    return Decision("research.report", item["session_id"], "Your research report is ready", detail=chat_cards.report_text(item, text, concerns, changed), revision=written["revision"],
                    sha256=written["markdown_sha256"],
                    answers=(Answer("read-report", "Read the report"), Answer("approve", "Approve it"), Answer("text", "Change how it is written"), Answer("facts", "Look into something again")),
                    extra={"inputs": {"text": [_input("words", "What should be written differently?")], "facts": [_input("words", "What should be looked into?")]}, "about": item["title"],
                           "report": {"exists": True, "revision": written["revision"]}})


# ------------------------------------------------------------------------------------------------- choosing models


def _pick_file(info: WorkspaceInfo) -> Path:
    return Path(info.root) / PICK_FILE


def ask_for_models(info: WorkspaceInfo, sizes: list[str]) -> None:
    """The next forms are the lists of models."""
    from dridh.research.dossier import atomic_write

    atomic_write(_pick_file(info), json.dumps(sizes))


def asks_for_models(info: WorkspaceInfo) -> bool:
    return bool(_asked_for(info))


def _asked_for(info: WorkspaceInfo) -> list[str]:
    try:
        return [size for size in json.loads(_pick_file(info).read_text(encoding="utf-8")) if size in SIZE_WORDS]
    except (OSError, ValueError, TypeError):
        return []


def _gone(info: WorkspaceInfo, connection: sqlite3.Connection, listed: list[dict[str, Any]], offered: set[str]) -> str | None:
    """The size whose model disappeared while a research runs on it. Dridh never swaps one by itself."""
    for item in listed:
        if item["state"] != "RUNNING" or not offered:
            continue
        models = json.loads(connection.execute("SELECT models_json FROM research_session WHERE id=?", (item["session_id"],)).fetchone()[0])
        for size in ("small", "strong"):
            if models.get(size) and models[size] not in offered:
                return size
    return None


def _picking(info: WorkspaceInfo, connection: sqlite3.Connection, listed: list[dict[str, Any]]) -> Decision | None:
    from dridh.observability import model_choice
    from dridh.research.flow import REFUSED_MINUTES

    offered, use, _ = _models(info)
    if not offered:
        return None
    gone, asked = _gone(info, connection, listed, {m["id"] for m in offered}), _asked_for(info)
    size = gone or (asked[0] if asked else None)
    if size is None:
        return None
    now = model_choice.chosen(info)[size]
    known = {m["id"]: m for m in offered}
    shown = offered
    if size == "strong" and use["small"] in known:  # the strong one never costs less than the small one
        floor = model_choice.cost(known[str(use["small"])]) or 0.0
        shown = [m for m in offered if (model_choice.cost(m) or 0.0) >= floor]
    first = [m for m in shown if m["id"] in (now, use[size])]
    ordered = [*first, *(m for m in shown if m not in first)]
    refuses = connection.execute("SELECT json_extract(detail_json, '$.why') FROM research_session_event WHERE event='model_refuses' AND json_extract(detail_json, '$.model')=? AND created_at>? "
                                 "ORDER BY id DESC LIMIT 1", (now, (datetime.now(UTC) - timedelta(hours=3)).isoformat())).fetchone()
    text = f"**Choose {SIZE_WORDS[size]}**\n\n" + (f"{now} is no longer offered by OpenCode, so the research waits for your choice.\n\n" if gone else
                                                  f"{now} has only refused for {REFUSED_MINUTES} minutes: \u201c{refuses[0]}\u201d Choose another one, or the same one to go on waiting.\n\n" if refuses else "") + \
        "The list is what OpenCode offers now. A model marked \u201cmay learn from your data\u201d can keep what it is sent."
    return Decision("models.pick", size, f"Which {size} model?", detail=text, sha256=hashlib.sha256(json.dumps([m["id"] for m in ordered]).encode()).hexdigest(),
                    answers=tuple(Answer(m["id"], f"{m['provider']} \u00b7 {model_choice.label(m, suggested=not now and m['id'] == use[size])}") for m in ordered))


def _picked(info: WorkspaceInfo, connection: sqlite3.Connection, size: str, model: str) -> None:
    """Keep it for the next time, give it to every research that runs, and go on to the other size when that one no longer fits."""
    from dridh.config import dridh_yaml
    from dridh.observability import model_choice

    config = dridh_yaml.load_config(Path(info.root) / dridh_yaml.CONFIG_FILENAME)
    setattr(config.models, size, model)
    dridh_yaml.save_config(Path(info.root) / dridh_yaml.CONFIG_FILENAME, config)
    for row in connection.execute("SELECT id, models_json FROM research_session WHERE state IN ('RUNNING','PAUSED','REVIEW')").fetchall():
        connection.execute("UPDATE research_session SET models_json=? WHERE id=?", (json.dumps({**json.loads(row["models_json"]), size: model}, sort_keys=True), row["id"]))
    left = [s for s in _asked_for(info) if s != size]
    if size == "small" and not left and config.models.strong and model_choice.problem(model_choice.available(info.project_root), model, config.models.strong):
        left = ["strong"]
    if left:
        ask_for_models(info, left)
    else:
        _pick_file(info).unlink(missing_ok=True)


# ------------------------------------------------------------------------------------------------- recording


def recheck(info: WorkspaceInfo, session_id: str) -> None:
    """Try Jev and the search again, with no database open (it takes seconds)."""
    from dridh.research import plan, ready
    from dridh.state.store import StateStore

    with StateStore(info.state_db, info.workspace_id) as store:
        kinds = {s["kind"] for s in (plan.current(store.read(), session_id) or {}).get("sources") or []}
    checked = ready.check(info, kinds)
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        for service, seen in checked.items():
            ready.record(connection, session_id, service, seen["ok"], seen["detail"], did=seen["did"])


def apply(connection: sqlite3.Connection, info: WorkspaceInfo, kind: str, subject: str, answer: str, reviewer: str, now: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    from dridh.config import dridh_yaml
    from dridh.research import plan, report, sessions

    actor, words = f"human:{reviewer}", str(values.get("words") or "").strip()
    if kind == "models.pick":
        _picked(info, connection, subject, answer)
        return {"model": answer, "size": subject}
    if kind == "research.question":
        asked = sessions.asked_now(connection, subject)
        if asked is None:
            raise _refused("The question was answered already.")
        if answer == "own" and not words:
            raise DridhError(ErrorCode.VALIDATION_FAILED, "Write your answer, or choose \u201cI don't know\u201d.")
        said = None if answer == "unknown" else words if answer == "own" else asked["suggestions"][int(answer.removeprefix("suggested-")) - 1]
        return {"research": sessions.answer(connection, subject, asked["part"], said, actor=actor)}
    if kind == "research.start":
        if answer == "start":
            use = now["use"]
            plan.begin(connection, subject, revision=int(now["revision"]), small=use["small"], strong=use["strong"], actor=actor)
            path = Path(info.root) / dridh_yaml.CONFIG_FILENAME
            config = dridh_yaml.load_config(path)
            if (config.models.small, config.models.strong) != (use["small"], use["strong"]):  # the next research starts from this choice
                config.models.small, config.models.strong = use["small"], use["strong"]
                dridh_yaml.save_config(path, config)
            return {"started": subject}
        if answer == "models":
            ask_for_models(info, ["small", "strong"])
            return {"choosing": "models"}
        if answer == "change":
            plan.ask_for_change(connection, subject, words, actor)
            return {"changing": subject}
        if answer == "cancel":
            sessions.close(connection, subject, actor)
            return {"closed": subject}
        return {"checked": subject}
    return {"report": report.decide(connection, info, subject, answer=answer, revision=int(now["revision"]), sha256=str(now["sha256"]), reviewer=reviewer, wanted=words)}
