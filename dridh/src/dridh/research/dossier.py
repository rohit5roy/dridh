"""The research dossier: one readable file that grows while the research goes on, and that every agent works from.

``docs/dridh/research/NNN-TITLE/001-RESEARCH-DOSSIER.md`` has the person's question in their own words, a table of the questions with how far
each is, and one evidence table per question. Dridh writes it again after every step, so nothing is lost when a chat is shortened, a turn
fails or the computer restarts. The records are in the project's database; the file is made from them. The whole text of each page is beside
the database (never committed), and the file links to it.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import tempfile
import time
from pathlib import Path
from typing import Any

from dridh.common.errors import DridhError
from dridh.research import calculator, comparison, coverage, evidence, findings, flow, plan, remembered, search, sessions, trust
from dridh.research import question as questions
from dridh.workspace.documents_layout import DOCS_ROOT
from dridh.workspace.layout import WorkspaceInfo

FILE_NAME = "001-RESEARCH-DOSSIER.md"
QUOTE_CHARS = 260  # of a quote in the table; the saved source has the rest
TABLE = "| ID | Finding | What it proves | Exact words | Link | Trust | How sure | Notes |\n|----|---------|----------------|-------------|------|-------|----------|-------|"
SURE_WORDS = {"proven": "Proven", "doubted": "Not fully confirmed", "rejected": "Not proven: the words do not say it"}


def folder_path(folder: str) -> str:
    return f"{DOCS_ROOT}/research/{folder}"


def relative_path(connection: sqlite3.Connection, session_id: str) -> str:
    return f"{folder_path(sessions.get(connection, session_id)['folder'])}/{FILE_NAME}"


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


# ------------------------------------------------------------------------------------------------ the whole pages


def texts_dir(workspace: WorkspaceInfo) -> Path:
    return workspace.root / "state" / "research" / "texts"


def _text_file(workspace: WorkspaceInfo, record: dict[str, Any]) -> Path:
    return texts_dir(workspace) / f"{record['evidence_id']}-{record['revision']}-{record['content_sha256'][:12]}.txt"


def remove_texts(workspace: WorkspaceInfo, digests: list[str]) -> None:
    """The readable copies of captures that were pruned."""
    for digest in digests:
        for path in texts_dir(workspace).glob(f"*-{digest[:12]}.txt"):
            path.unlink(missing_ok=True)


EVERY = 10.0  # seconds: how often the file is written at most while steps are at work
_written: dict[tuple[str, str], tuple[float, str]] = {}


def keep_up(workspace: WorkspaceInfo, connection: sqlite3.Connection, session_id: str) -> None:
    """Write the file again when the records changed, at most every few seconds. Agents read the records, never this file, so no agent waits for it."""
    key = (str(workspace.root), session_id)
    last, kept = _written.get(key, (0.0, ""))
    if kept and time.monotonic() - last < EVERY:
        return
    now = remembered.fingerprint(connection)
    if now != kept:
        write(workspace, session_id)
    _written[key] = (time.monotonic(), now)


def write(workspace: WorkspaceInfo, session_id: str) -> str | None:
    """Write the file again from the records. Never raises: a step that was recorded stands also when its file could not be written
    (the next step writes it again). Returns its path, or None."""
    from dridh.state.store import StateStore

    try:
        with StateStore(workspace.state_db, workspace.workspace_id) as store:
            connection = store.read()
            relative = relative_path(connection, session_id)
            for record in evidence.list_evidence(connection, workspace, session_id):
                target = _text_file(workspace, record)
                if record["type"] != "CODE" and not target.exists():
                    atomic_write(target, evidence.read_blob(workspace, record["content_sha256"]))
            text = render(connection, workspace, session_id)
        path = Path(workspace.project_root) / relative
        if not path.is_file() or path.read_text(encoding="utf-8") != text:
            atomic_write(path, text)
        return relative
    except (DridhError, OSError, sqlite3.Error, ValueError):
        return None


# ------------------------------------------------------------------------------------------------- the text


def _line(text: Any, limit: int = 0) -> str:
    flat = " ".join(str(text or "").split())
    return flat[: limit - 1].rstrip() + "…" if limit and len(flat) > limit else flat


def cell(text: Any, limit: int = 0) -> str:
    return _line(text, limit).replace("|", "\\|") or "–"


def title_of(record: dict[str, Any]) -> str:
    source = record["source"]
    if record["type"] == "CODE":
        return f"{source.get('path') or source.get('commit') or ''}{_lines(source.get('lines'))}"
    return _line(source.get("title") or address_of(record) or f"{source.get('server', '')} {source.get('tool', '')}", 100) or record["evidence_id"]


def address_of(record: dict[str, Any]) -> str:
    source = record["source"]
    return str(source.get("final_url") or source.get("url") or (source.get("arguments") or {}).get("url") or "")


def _place(record: dict[str, Any], excerpt: dict[str, Any] | None) -> str:
    """Where the words are: a link for a page, path and lines for code."""
    if record["type"] == "CODE":
        return f"{record['source'].get('path') or record['source'].get('commit') or ''}{_lines((excerpt or {}).get('locator', {}).get('lines') or record['source'].get('lines'))}"
    address = address_of(record)
    return f"[{cell(title_of(record), 60)}]({address})" if address else cell(title_of(record), 60)


def _row(connection: sqlite3.Connection, workspace: WorkspaceInfo, finding: dict[str, Any], records: dict[tuple[str, int], dict[str, Any]]) -> str:
    weighed = coverage.weigh(connection, workspace, finding)
    words, places, trusts = [], [], []
    for item, source in zip(finding["evidence"], weighed["sources"], strict=True):
        record = records.get((item["evidence_id"], item["revision"])) or evidence.get(connection, workspace, item["evidence_id"], item["revision"], verify=False)
        records[(item["evidence_id"], item["revision"])] = record
        excerpt = next((x for x in record["excerpts"] if x["id"] == item["ref"].split("@")[0]), None)
        words.append(f"“{cell((excerpt or {}).get('text'), QUOTE_CHARS)}”")
        places.append(_place(record, excerpt))
        trusts.append(f"{trust.MARKS[source['level']]} {cell(source['why'])}")
    judged = SURE_WORDS.get(weighed["judged"], "")
    sure = "; ".join(x for x in (coverage.SURE[finding["classification"]], judged, "needs " + weighed["missing"] if weighed["missing"] and not judged else "",
                                 f"old: {weighed['old']}" if weighed["old"] else "") if x)
    notes = "; ".join(x for x in (finding["notes"], finding.get("reasoning"), finding.get("why_unverified"), *finding["limitations"]) if x)
    return (f"| {finding['finding_id']} | {cell(finding['claim'])} | {cell(finding['proves'])} | {'<br>'.join(words) or '–'} | {'<br>'.join(places) or '–'} | "
            f"{'<br>'.join(trusts) or '–'} | {cell(sure)} | {cell(notes, 300)} |")


def _words(finding: dict[str, Any], records: dict[tuple[str, int], dict[str, Any]]) -> str:
    """A finding's quotes as they stand in the source, lines and all: the table has room for their beginning only."""
    parts = []
    for item in finding["evidence"]:
        record = records[(item["evidence_id"], item["revision"])]
        excerpt = next((x for x in record["excerpts"] if x["id"] == item["ref"].split("@")[0]), {"text": ""})
        parts.append(f"{finding['finding_id']}, {item['evidence_id']}, {_place(record, excerpt)}:\n~~~\n{excerpt['text'].strip(chr(10))}\n~~~")
    if finding["claim_kind"] == "ABSENCE":
        parts.append(f"{finding['finding_id']} says that something is not there. Where was looked: {_line(finding['scope'])}")
    return "\n".join(parts) or f"{finding['finding_id']}: no words"


def answer_so_far(connection: sqlite3.Connection, session_id: str, question_id: str) -> str:
    done = flow.tasks(connection, session_id, role="investigate", question=question_id, state="DONE")
    said = [t for t in done if t["result"]]
    said = said[max((n for n, t in enumerate(said) if t["told"].startswith(flow.CORRECT)), default=0):]  # a corrected answer takes the place of all before
    last = max((t["attempt"] for t in said), default=0)
    first = last
    while first > 1 and all(flow.share_of(t) for t in said if t["attempt"] == first):  # each spoke only of its own options: what was said before stands beside it
        first -= 1
    return " ".join(t["result"] for t in said if first <= t["attempt"] <= last)


def questions_table(standing: dict[str, dict[str, Any]]) -> str:
    rows = ["| ID | Question | Done when | Status | Evidence | Tries | Still missing |", "|----|----------|-----------|--------|----------|-------|---------------|"]
    for qid, q in standing.items():
        missing = "; ".join(q["missing"]) if q["state"] != "proven" else ""
        rows.append(f"| {qid} | {cell(q['text'])} | {cell(q['done_when'])} | {coverage.WORDS[q['state']]} | {q['findings']} | {q['tries']} | {cell(missing, 400)} |")
    return "\n".join(rows)


def render(connection: sqlite3.Connection, workspace: WorkspaceInfo, session_id: str, question: str | None = None) -> str:
    """The file's text; with ``question``, what the agent of that question needs first: the head and its own part."""
    session, body = sessions.get(connection, session_id), plan.current(connection, session_id)
    said, standing = sessions.words(connection, session_id), flow.standing(connection, workspace, session_id)
    records: dict[tuple[str, int], dict[str, Any]] = {}
    original = said["question"]["words"]
    asked = original
    if question and body and (one := next((q for q in body["questions"] if q["id"] == question), None)):
        original = questions.excerpt(original, questions.served(one))  # one question of a long request: only what belongs to it
    kinds = json.loads(session["kinds_json"])
    out = [f"# Research dossier: {_line((body or {}).get('title') or original, 90)}",
           f"{session_id} · {', '.join(questions.KINDS[k] for k in kinds)} · Dridh writes this file again after every step; a change made here is overwritten.",
           "## Your question (your own words, never changed)", "\n".join("> " + line for line in original.splitlines())]
    if original != asked:
        out.append("(Shortened. The whole request: `research.dossier` without a question.)")
    parts = [p for p in questions.parts_of(kinds) if p.key in said]
    if parts:
        out.append("\n".join(["| What we asked | What you said |", "|---|---|", *(
            f"| {cell(p.asks)} | {cell(said[p.key]['words']) if said[p.key]['known'] else 'Not known: we state what we assume'} |" for p in parts)]))
    changes = [row[0] for row in connection.execute("SELECT words FROM research_words WHERE session_id=? AND part IN ('plan_change','report_change') ORDER BY id", (session_id,))]
    if changes:
        out.append("**You asked for:** " + " · ".join(f"“{_line(c)}”" for c in changes))
    if body is None:
        return "\n\n".join([*out, "The plan is being written."]) + "\n"
    if body["assumptions"]:
        out.append("**We assume:**\n" + "\n".join(f"- {_line(a)}" for a in body["assumptions"]))
    if body.get("left_out") and not question:
        out.append("**No question of the plan covers these parts of the request:** " + " · ".join(_line(h) for h in body["left_out"]))
    out += ["## Questions", questions_table(standing)]
    noted, found = sessions.current_notes(connection, session_id), findings.list_findings(connection, session_id)
    for qid, q in standing.items():
        if question and qid != question:
            continue
        out.append(f"## {qid}: {_line(q['text'])}")
        if q.get("needs"):
            out.append("**What has to be known:** " + " ".join(f"{'✅' if n['met'] else '🔍'} {n['id']} {_line(n['text'])}." for n in coverage.needs(connection, workspace, session_id, q)))
        answer = answer_so_far(connection, session_id, qid)
        if answer:
            out.append(f"**Answer so far:** {_line(answer)}")
        mine = [f for f in found if f["question"] == qid]
        names = _listed(connection, session_id, q)
        out += [names] if names else []
        if mine or not names:
            out.append("\n".join([TABLE, *(_row(connection, workspace, f, records) for f in mine)]) if mine else "No evidence yet.")
        if question and mine:
            out.append("**The exact words, in full:**\n\n" + "\n\n".join(_words(f, records) for f in mine))
        for kind, head in (("lead", "To check next"), ("dead_end", "Looked, nothing found"), ("remark", "Remarks")):
            items = [n for n in noted if n["question"] == qid and n["kind"] == kind]
            if items:
                out.append(f"**{head}:**\n" + "\n".join(f"- {_line(n['text'])}" + (f" ({n['source']})" if n["source"] else "") for n in items))
        wants = flow.concerns(connection, session_id, qid)
        out.append("**Reviewer:** " + ("; ".join(f"{_line(c['what'])} ({_line(c['why'])})" for c in wants) if wants else "no open concerns" if q["reviewed"] else "not reviewed yet"))
    out += _comparison(connection, session_id, body, standing[question] if question else None)
    calculations = [calculator.get_calculation(connection, session_id, r[0]) for r in connection.execute(
        "SELECT id FROM research_calculation WHERE session_id=? ORDER BY id", (session_id,))]
    if calculations:
        out.append("## Calculations (done by Dridh)\n\n| ID | What | Formula | Result |\n|---|---|---|---|\n" + "\n".join(
            f"| {c['calculation_id']} | {cell(c.get('metric'))} | `{cell(c.get('formula'))}` | {cell(_result(c))} |" for c in calculations))
    disputes = findings.list_contradictions(connection, session_id)
    if disputes:
        out.append("## Where sources disagree\n\n" + "\n".join(f"- {c['contradiction_id']}: {_line(c['description'])}" for c in disputes))
    out += _services(connection, session_id)
    if question:
        return "\n\n".join(out).rstrip() + "\n"
    out += _searches(connection, session_id) + _sources(connection, workspace, session_id)
    return "\n\n".join(out).rstrip() + "\n"


def _lines(lines: Any) -> str:
    return "" if not isinstance(lines, list) or len(lines) != 2 else f":{lines[0]}" if lines[0] == lines[1] else f":{lines[0]}-{lines[1]}"


def _result(record: dict[str, Any]) -> str:
    from dridh.research.report import measure

    return measure(record["output"]["value"], record["output"].get("unit"))


def _listed(connection: sqlite3.Connection, session_id: str, q: dict[str, Any]) -> str:
    """What the wide question found: names, with what the scripts counted. What each can do is proven in the next question."""
    names = [c["name"] for c in comparison.candidates(connection, session_id)] if q["aspect"] == "wide" and q["kind"] in questions.WIDE else []
    if not names:
        return ""
    return (f"**{len(names)} names found** (each with its link under *Every option found*): {', '.join(names)}.\n\nCounted by a script: {comparison.quiet_searches(connection, session_id)} "
            f"different searches since the last new name; {comparison.QUIET_SEARCHES} in a row are asked for.")


def _comparison(connection: sqlite3.Connection, session_id: str, body: dict[str, Any], only: dict[str, Any] | None = None) -> list[str]:
    listed, out = comparison.candidates(connection, session_id), []
    every = len(listed)
    if only:  # an agent at one question: hundreds of names it has nothing to do with would only cost it time
        wanted = ("new", "in", "short", "out") if only["kind"] in questions.WIDE else ("in", "short")
        listed = [c for c in listed if c["stage"] in wanted]
    if not listed and not body["criteria"]:
        return out
    out.append("## Comparison")
    if body.get("options_are"):
        out.append(f"**What counts as an option:** {_line(body['options_are'])}")
    if body["must_haves"]:
        out.append("**Must-haves:** " + "; ".join(f"{m['id']} {_line(m['text'])}" for m in body["must_haves"]))
    if listed:
        words = {"new": "not decided yet", "in": "✅ in", "out": "❌ out", "short": "⭐ short list",
                 "later": "not looked at closely: by its description, others fit better", "other": "not looked at closely: something else"}
        head = f"Every option found ({every})" if len(listed) == every else f"Options ({len(listed)} of the {every} found)"
        out.append(f"### {head}\n\n| Option | What it is | Stands | Why | Proof |\n|---|---|---|---|---|\n" + "\n".join(
            f"| {f'[{cell(c['name'])}]({c['url']})' if c['url'] else cell(c['name'])} | {cell(c['line'])} | {words[c['stage']]} | {cell(c['why'])} | {c['finding'] or '–'} |" for c in listed))
    if body["criteria"]:
        based = {"judgement": "Our judgement"}
        out.append("### What counts, and why\n\n| Criterion | Weight | Why this weight | Based on |\n|---|---|---|---|\n" + "\n".join(
            f"| {cell(c['name'])} | {c['weight']} | {cell(c['why'])} | {cell(based.get(c['based_on'], f'Your words: “{c['based_on']}”'))} |" for c in body["criteria"]))
    short, have = [c for c in listed if c["stage"] == "short"], comparison.cells(connection, session_id)
    if short and body["criteria"]:
        def shown(option: str, criterion: str) -> str:
            found = have.get((option, criterion))
            if found is None:
                return "🔍"
            return f"{cell(found['value'])} {found['unit']} ({found['finding']})".replace("  ", " ") if found["state"] == "SUPPORTED" else f"⛔ {cell(found['why'])}"

        out.append("### Option by option\n\n| Criterion | " + " | ".join(cell(o["name"]) for o in short) + " |\n|---|" + "---|" * len(short) + "\n" + "\n".join(
            f"| {cell(c['name'])} | " + " | ".join(shown(o["key"], c["id"]) for o in short) + " |" for c in [*body["criteria"], *({"id": e, "name": text} for e, text in comparison.ESTABLISHED.items() if any(criterion == e for _, criterion in have))]))
    scores = comparison.score(connection, session_id)
    if scores:
        out.append(f"### Scores (computed by Dridh, out of {scores['out_of']})\n\n| Option | From | To | Missing |\n|---|---|---|---|\n" + "\n".join(
            f"| {cell(scores['names'][r['option']])} | {r['total'][0]} | {r['total'][1]} | {cell(', '.join(r['missing']))} |" for r in scores["results"]))
    return out


def _services(connection: sqlite3.Connection, session_id: str) -> list[str]:
    from dridh.research import ready

    trouble = ready.troubles(connection, session_id)
    return ["## What did not work, and what Dridh did\n\n" + "\n".join(f"- {t}" for t in trouble)] if trouble else []


def _searches(connection: sqlite3.Connection, session_id: str) -> list[str]:
    found = search.discoveries(connection, session_id)
    if not found:
        return []
    return [f"## Searches ({len(found)})\n\n" + "\n".join(f"- {d['discovery_id']} “{_line(d['query'])}” · {d['provider']} · {len(d['results'])} results" for d in found)]


def _sources(connection: sqlite3.Connection, workspace: WorkspaceInfo, session_id: str) -> list[str]:
    records = evidence.list_evidence(connection, workspace, session_id)
    if not records:
        return []
    home, rows = Path(workspace.project_root) / Path(relative_path(connection, session_id)).parent, []
    for r in records:
        facts = [str(r["captured_at"])[:10], *(f"by {_line(r['source'][k], 60)}" for k in ("author", "publisher") if r["source"].get(k)),
                 f"published {r['source']['published']}" if r["source"].get("published") else "" if r["type"] == "CODE" else "date not stated",
                 "visible after login" if r["source"].get("needs_login") else ""]
        whole = f"[whole text]({os.path.relpath(_text_file(workspace, r), home)})" if r["type"] != "CODE" else "–"
        rows.append(f"| {r['evidence_id']} | {_place(r, None)} | {cell(', '.join(f for f in facts if f))} | {whole} |")
    return [f"## All sources ({len(records)})\n\n| ID | Source | Read | Text |\n|---|---|---|---|\n" + "\n".join(rows)]


# ------------------------------------------------------------------------------------------------- for agents

PAGE_CHARS = 24_000  # one answer to an agent: a client shortens a longer one


def pages(text: str) -> list[str]:
    out, current = [], ""
    for line in re.split(r"(?<=\n)", text):
        if current and len(current) + len(line) > PAGE_CHARS:
            out.append(current)
            current = ""
        current += line
    return [*out, current] if current or not out else out


def read(connection: sqlite3.Connection, workspace: WorkspaceInfo, session_id: str, question: str | None, page: int) -> dict[str, Any]:
    """`research.dossier`: the whole of it, or the part of one question."""
    if question:
        plan.find(connection, session_id, question)
    parts = pages(render(connection, workspace, session_id, question))
    if not 1 <= page <= len(parts):
        raise DridhError(sessions.ErrorCode.VALIDATION_FAILED, f"There is no page {page}: the dossier has {len(parts)}.")
    return {"session_id": session_id, "path": relative_path(connection, session_id), "page": page, "pages": len(parts), "content": parts[page - 1],
            **({"next": f"Read page {page + 1} too."} if page < len(parts) else {})}
