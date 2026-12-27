"""Research sessions: from the person's question to a report they approved (docs/architecture/RESEARCH.md).

========  ==================================================================================
ASKING    something the question must say is missing; the person is asked, one part at a time
PLANNING  the Researcher writes the plan
READY     the plan waits for the person: "Start this research"
RUNNING   agents work; Dridh decides who is next (flow.py)
PAUSED    the person stopped it
REVIEW    the report passed the Reviewer and waits for the person
APPROVED  the person approved the report
CLOSED    ended by the person, read-only
========  ==================================================================================

Nothing limits a session's time, tokens or cost. It ends because each question has three tries (flow.py).
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.common.redaction import redact
from dridh.config.dridh_yaml import ResearchConfig
from dridh.research import question as questions
from dridh.state.store import append_ledger, canonical_json, utc_now
from dridh.workspace.layout import WorkspaceInfo

ACTIVE = ("ASKING", "PLANNING", "READY", "RUNNING", "PAUSED", "REVIEW")
WEB_SETUP = ("Start Docker (Dridh then runs its own SearXNG for web search), or choose “Prepare it without Docker” in /dridh-actions; or "
             "list a search provider under research.search.providers in dridh.yaml.")


def _error(message: str, *details: str, code: ErrorCode = ErrorCode.VALIDATION_FAILED, recovery: str | None = None) -> DridhError:
    return DridhError(code, message, details=details, recovery=recovery)


def slug(text: str) -> str:
    words = re.sub(r"[^A-Za-z0-9]+", " ", text).strip().upper().split()
    return "-".join(words[:6])[:48] or "RESEARCH"


def research_config(workspace: WorkspaceInfo) -> ResearchConfig:
    from dridh.config.dridh_yaml import load_config

    path = workspace.root / "dridh.yaml"
    return load_config(path).research if path.is_file() else ResearchConfig()


# ------------------------------------------------------------------------------------------------ what is possible here


def agents_installed() -> tuple[bool, str]:
    """An OpenCode configuration that Dridh installed but that lacks a research agent can research nothing."""
    try:
        from dridh.install.installer import resolve_layout

        layout = resolve_layout()
    except Exception:  # noqa: BLE001 - no resolvable configuration: nothing installed to check
        return True, ""
    if not layout.manifest.is_file():
        return True, ""
    for name in ("researcher", "investigator", "reviewer", "reporter"):
        if not any((folder / f"{name}.md").is_file() for folder in (layout.agents_dir, layout.agents_dir / "dridh")):
            return False, f"the installed Dridh has no {name} agent; update Dridh from /dridh-actions"
    return True, ""


def search_providers(workspace: WorkspaceInfo) -> tuple[list[Any], str]:
    """The search providers in effect, and why there are none when there are none. A provider listed in dridh.yaml
    always wins; with none listed, Dridh's own SearXNG (research.search.dridh_searxng, on by default) when it can run here."""
    from dridh.research import searxng_local

    config = research_config(workspace)
    if config.search.providers:
        return list(config.search.providers), ""
    if not config.search.dridh_searxng:
        return [], "research.search.dridh_searxng is false in dridh.yaml and no search provider is listed"
    ok, why = searxng_local.available()
    return ([searxng_local.provider()], "") if ok else ([], why)


def capabilities(workspace: WorkspaceInfo) -> dict[str, Any]:
    """What can be researched here. Read-only, no network."""
    config = research_config(workspace)
    search, no_web = search_providers(workspace)
    installed, why = agents_installed()
    return {"available": installed, "reason": why, "kinds": questions.KINDS,
            "web": {"available": bool(search), "reason": no_web, "fallback": config.search.fallback, "proxy": bool(config.web.proxy.url),
                    "providers": [{"name": p.name, "kind": p.kind, "dridh_runs_it": p.base_url == "dridh://searxng"} for p in search]}}


# ----------------------------------------------------------------------------------------------- the session


def get(connection: sqlite3.Connection, session_id: str) -> sqlite3.Row:
    row = connection.execute("SELECT * FROM research_session WHERE id=?", (session_id,)).fetchone()
    if row is None:
        raise _error("No such research session.", session_id)
    return row


def kinds(connection: sqlite3.Connection, session_id: str) -> list[str]:
    return list(json.loads(get(connection, session_id)["kinds_json"]))


def happened(connection: sqlite3.Connection, session_id: str, event: str, task_id: int) -> bool:
    """Whether this event was written down for this task."""
    return connection.execute("SELECT 1 FROM research_session_event WHERE session_id=? AND event=? AND json_extract(detail_json, '$.task')=?",
                              (session_id, event, task_id)).fetchone() is not None


def _event(connection: sqlite3.Connection, session_id: str, event: str, actor: str, *, from_state: str | None = None,
           to_state: str | None = None, detail: dict[str, Any] | None = None) -> None:
    connection.execute("INSERT INTO research_session_event (session_id, event, from_state, to_state, actor, detail_json, created_at) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?)", (session_id, event, from_state, to_state, actor, canonical_json(detail or {}), utc_now()))


def move(connection: sqlite3.Connection, session_id: str, to: str, actor: str, *, allowed: tuple[str, ...], why: str = "") -> None:
    row = get(connection, session_id)
    if row["state"] not in allowed:
        raise _error(f"Research {session_id} is {row['state'].lower()}, so this is not possible now.", code=ErrorCode.INVALID_TRANSITION)
    connection.execute("UPDATE research_session SET state=?, updated_at=?, closed_at=? WHERE id=?",
                       (to, utc_now(), utc_now() if to == "CLOSED" else None, session_id))
    _event(connection, session_id, to.lower(), actor, from_state=row["state"], to_state=to, detail={"why": why} if why else None)
    append_ledger(connection, f"RESEARCH_{to}", actor, {"session_id": session_id, **({"why": why} if why else {})})


# ---------------------------------------------------------------------------------- the person's question, in their words


def words(connection: sqlite3.Connection, session_id: str) -> dict[str, dict[str, Any]]:
    """What the person said, by part (the latest answer to a part counts); ``question`` is their first message, unchanged."""
    out: dict[str, dict[str, Any]] = {}
    for row in connection.execute("SELECT * FROM research_words WHERE session_id=? ORDER BY id", (session_id,)):
        if row["part"] == "question" and "question" in out:
            continue
        out[row["part"]] = {"words": row["words"], "said_in": row["said_in"], "known": bool(row["known"])}
    return out


def original(connection: sqlite3.Connection, session_id: str) -> str:
    return str(words(connection, session_id)["question"]["words"])


def everything_said(connection: sqlite3.Connection, session_id: str) -> list[str]:
    return [row[0] for row in connection.execute("SELECT words FROM research_words WHERE session_id=? AND known=1 ORDER BY id", (session_id,))]


def _say(connection: sqlite3.Connection, session_id: str, part: str, text: str, said_in: str, known: bool = True) -> None:
    connection.execute("INSERT INTO research_words (session_id, part, words, said_in, known, recorded_at) VALUES (?, ?, ?, ?, ?, ?)",
                       (session_id, part, str(redact(text)), said_in, int(known), utc_now()))


def still_missing(connection: sqlite3.Connection, session_id: str) -> list[questions.Part]:
    return questions.missing(kinds(connection, session_id), set(words(connection, session_id)))


def start(connection: sqlite3.Connection, workspace: WorkspaceInfo, *, messages: list[str], question: str, given_kinds: list[Any],
          parts: dict[str, Any] | None = None, suggestions: dict[str, Any] | None = None, actor: str, chat: str | None = None,
          new: bool = False, said_in: str = "question") -> dict[str, Any]:
    """`research.start`. ``messages`` are the person's own messages, from OpenCode, never from an agent. ``question`` is copied from
    one of them: that whole message is kept as the question. ``parts`` points at the person's words for what a question must say."""
    chosen = questions.kinds_of(given_kinds)
    # A long message reaches an agent shortened, so a copy that begins like it is enough, and without a copy it is their latest message.
    whole = (questions.said(question, messages) or (questions.said(question[:200], messages) if len(question) > 200 else None)) if question.strip() else (messages or [None])[-1]
    question = question.strip() or " ".join(str(whole or "").split())[:200]
    if whole is None:
        raise _error("The question is the person's own message, not yours.", f"these words are in none of their messages: {questions.flat(question)[:200]}",
                     recovery="Copy the sentence that asks for the research exactly as they wrote it.")
    installed, why = agents_installed()
    if not installed:
        raise _error("Research is not possible here yet.", why, code=ErrorCode.DEPENDENCY_UNAVAILABLE)
    going = [r for r in connection.execute("SELECT * FROM research_session WHERE state IN ('ASKING','PLANNING','READY','RUNNING','PAUSED','REVIEW') ORDER BY number")]
    alike = [r for r in going if original(connection, r["id"]) == str(redact(whole))]
    same = next((r["id"] for r in alike if r["state"] != "PAUSED"), None)
    if same is None and alike and not new:  # the person stopped it: whether it goes on or begins anew is theirs to say
        stopped = alike[-1]["id"]
        return {"created": False, "session_id": stopped, "state": "PAUSED", "stopped": True, "next": f"The person stopped {stopped}, which has this very question. Ask them once, with the question tool: go on with "
                f"{stopped}, or begin again from the start? To go on, they resume it in /dridh-actions. To begin again, call research.start once more with new: true; {stopped} stays as it is."}
    if same is not None:  # the same message is the same research, whatever the agent says: what it now points at is added
        settled = settle(connection, same, parts or {}, suggestions or {}, messages=messages, actor=actor)
        return {**settled, "created": False, "next": settled.get("next") or "It is under way already. Say so in one line, and end your turn."}
    if going and not new:
        return {"created": False, "open": [{"session_id": r["id"], "question": original(connection, r["id"]), "state": r["state"]} for r in going],
                "next": "Is it one of these? Then offer to go on with it. Start another with new: true only for a different question."}
    number = connection.execute("SELECT COALESCE(MAX(number), 0) + 1 FROM research_session").fetchone()[0]
    session_id, now = f"RS-{number:03d}", utc_now()
    connection.execute("INSERT INTO research_session (id, workspace_id, number, folder, state, kinds_json, chat, created_by, created_at, updated_at) "
                       "VALUES (?, ?, ?, ?, 'ASKING', ?, ?, ?, ?, ?)", (session_id, workspace.workspace_id, number, _folder(workspace, number, question),
                                                                       canonical_json(chosen), chat, actor, now, now))
    _event(connection, session_id, "opened", actor, to_state="ASKING", detail={"kinds": chosen})
    append_ledger(connection, "RESEARCH_OPENED", actor, {"session_id": session_id, "kinds": chosen})
    _say(connection, session_id, "question", whole, said_in)
    return settle(connection, session_id, parts or {}, suggestions or {}, messages=messages, actor=actor)


def _folder(workspace: WorkspaceInfo, number: int, question: str) -> str:
    """The research's own folder. Folders of research from before stay as they are, so their numbers are stepped over."""
    base = workspace.project_root / "docs" / "dridh" / "research"
    taken = {int(p.name[:3]) for p in base.glob("[0-9][0-9][0-9]-*")} if base.is_dir() else set()
    while number in taken:
        number = max(taken) + 1
    return f"{number:03d}-{slug(question)}"


def settle(connection: sqlite3.Connection, session_id: str, parts: dict[str, Any], suggestions: dict[str, Any], *,
           messages: list[str] | None = None, actor: str) -> dict[str, Any]:
    """Take what the person said for each part, and keep the suggested answers for what they did not say. Everything said: the plan
    is next. An agent's own words for a part are refused: they are not the person's."""
    if get(connection, session_id)["state"] != "ASKING":
        return {"session_id": session_id, "state": get(connection, session_id)["state"], "missing": []}
    theirs = [*(messages or []), *everything_said(connection, session_id)]
    allowed, wrong = {part.key: part for part in questions.parts_of(kinds(connection, session_id))}, []
    for key, quote in parts.items():
        if key not in allowed:
            wrong.append(f"{key}: not a part of this question ({', '.join(allowed)})")
        elif not questions.said_in_pieces(str(quote), theirs):
            wrong.append(f"{key}: these are not the person's words: {questions.flat(str(quote))[:120]}")
    if wrong:
        raise _error("A part counts only with the person's own words for it.", *wrong,
                     recovery="Copy their words exactly, or leave the part out: Dridh then asks them.")
    have = words(connection, session_id)
    for key, quote in parts.items():
        if key not in have:
            _say(connection, session_id, key, questions.flat(str(quote)), "question")
    offered = {key: [questions.flat(str(item))[:160] for item in (value if isinstance(value, list) else [value]) if str(item).strip()][:4]
               for key, value in suggestions.items() if key in allowed}
    if offered:
        _event(connection, session_id, "suggested", actor, detail={"suggestions": offered})
    return _next_part(connection, session_id, actor)


def _next_part(connection: sqlite3.Connection, session_id: str, actor: str) -> dict[str, Any]:
    left = still_missing(connection, session_id)
    if left:
        return {"created": True, "session_id": session_id, "state": "ASKING", "missing": [{"part": p.key, "asks": p.asks} for p in left],
                "next": "Dridh asks the person the first of these in the chat by itself. Say in one line that a question follows, and end your turn."}
    from dridh.research import flow

    move(connection, session_id, "PLANNING", actor, allowed=("ASKING",))
    flow.add(connection, session_id, "plan")
    return {"created": True, "session_id": session_id, "state": "PLANNING", "missing": [],
            "next": "The question is complete. Dridh starts the Researcher itself; the plan comes to the person in the chat. Say so in one line, and end your turn."}


def asked_now(connection: sqlite3.Connection, session_id: str) -> dict[str, Any] | None:
    """The one part the person is asked next, with the answers suggested for it."""
    if get(connection, session_id)["state"] != "ASKING":
        return None
    left = still_missing(connection, session_id)
    if not left:
        return None
    offered: dict[str, list[str]] = {}
    for row in connection.execute("SELECT detail_json FROM research_session_event WHERE session_id=? AND event='suggested' ORDER BY id", (session_id,)):
        offered.update(json.loads(row[0])["suggestions"])
    return {"part": left[0].key, "asks": left[0].asks, "suggestions": offered.get(left[0].key, []), "after": len(left) - 1}


def answer(connection: sqlite3.Connection, session_id: str, part: str, text: str | None, *, said_in: str = "form", actor: str) -> dict[str, Any]:
    """What the person answered to one part, in their words; None is "I don't know", which becomes a stated assumption."""
    if part not in {p.key for p in still_missing(connection, session_id)}:
        raise _error("That part was answered already.", part, code=ErrorCode.INVALID_TRANSITION)
    known = bool(text and text.strip())
    _say(connection, session_id, part, str(text).strip() if known else "", said_in, known)
    append_ledger(connection, "RESEARCH_QUESTION_ANSWERED", actor, {"session_id": session_id, "part": part, "known": known})
    return _next_part(connection, session_id, actor)


# ------------------------------------------------------------------------------------------------ what the person decides


def stop(connection: sqlite3.Connection, session_id: str, actor: str) -> None:
    from dridh.research import flow

    move(connection, session_id, "PAUSED", actor, allowed=("PLANNING", "RUNNING"))
    flow.release(connection, session_id, "the person stopped the research")


def resume(connection: sqlite3.Connection, session_id: str, actor: str) -> None:
    if get(connection, session_id)["state"] in ("PLANNING", "RUNNING"):
        return  # it goes on already
    from dridh.research import plan

    move(connection, session_id, "RUNNING" if plan.started(connection, session_id) else "PLANNING", actor, allowed=("PAUSED",))


def write_up(connection: sqlite3.Connection, session_id: str, actor: str) -> None:
    """The person wants the report now: open questions are left as they are, and the report says so."""
    from dridh.research import flow

    resume(connection, session_id, actor)
    if get(connection, session_id)["state"] != "RUNNING":
        raise _error("There is nothing to write up yet.", session_id, code=ErrorCode.INVALID_TRANSITION)
    _event(connection, session_id, "write_up", actor)
    flow.release(connection, session_id, "the person asked for the report now")


def write_up_asked(connection: sqlite3.Connection, session_id: str) -> bool:
    row = connection.execute("SELECT event FROM research_session_event WHERE session_id=? AND event IN ('write_up','changes_asked') ORDER BY id DESC LIMIT 1",
                             (session_id,)).fetchone()
    return row is not None and row["event"] == "write_up"


def close(connection: sqlite3.Connection, session_id: str, actor: str) -> None:
    from dridh.research import flow

    flow.release(connection, session_id, "the person closed the research")
    move(connection, session_id, "CLOSED", actor, allowed=(*ACTIVE, "APPROVED"))


# ---------------------------------------------------------------------------------------------------------- notes and usage


def note(connection: sqlite3.Connection, session_id: str, kind: str, text: str, actor: str, *, question: str = "", source: str = "", task: int = 0) -> None:
    """A lead (to check next), a dead end (looked, nothing found) or a remark, kept with its question at once."""
    _event(connection, session_id, "note", actor, detail={"kind": kind, "text": str(redact(questions.flat(text))), "question": question, "source": source, **({"task": task} if task else {})})


def notes(connection: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    return [json.loads(row[0]) for row in connection.execute(
        "SELECT detail_json FROM research_session_event WHERE session_id=? AND event='note' ORDER BY id", (session_id,))]


MISSING = "Still missing: "  # how what an Investigator leaves open at its end is noted


def current_notes(connection: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    """The notes that still say how things are. What was missing after an earlier turn is answered or said again by a later one; nobody can delete a note, so an old one
    would be read, and asked to be removed, for ever. Investigators who shared a step each keep theirs until the next one."""
    from dridh.research import flow

    last: dict[str, set[int]] = {}
    for task in flow.tasks(connection, session_id, state="DONE"):
        if task["role"] in flow.LOOKING:
            shared = bool(flow.share_of(task))
            before = last.get(task["question"], set())
            last[task["question"]] = {*before, task["id"]} if shared and before and all(flow.share_of(flow.task(connection, t)) for t in before) else {task["id"]}
    listed = notes(connection, session_id)
    newest = {n["question"]: n for n in listed if n["text"].startswith(MISSING) and not n.get("task")}  # noted before it was kept by whom
    return [n for n in listed if not n["text"].startswith(MISSING) or (n["task"] in last.get(n["question"], ()) if n.get("task") else newest[n["question"]] is n and not any(
        m.get("task") and m["question"] == n["question"] for m in listed))]


def usage(connection: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    """Runs, tokens and cost by agent and model: shown, never a limit."""
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for task in connection.execute("SELECT * FROM research_task WHERE session_id=? AND starts>0 ORDER BY id", (session_id,)):
        entry = out.setdefault((task["role"], task["model"]), {"role": task["role"], "model": task["model"] or "OpenCode's choice", "runs": 0, "tokens": 0, "cost_usd": 0.0})
        entry["runs"] += 1
        for row in connection.execute("SELECT kind, SUM(amount) FROM research_usage WHERE task_id=? GROUP BY kind", (task["id"],)):
            if row[0] in entry:
                entry[row[0]] = round(entry[row[0]] + row[1], 6) if row[0] == "cost_usd" else int(entry[row[0]] + row[1])
    return list(out.values())
