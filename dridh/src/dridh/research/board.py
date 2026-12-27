"""What Investigators share while they work at the same time: pages already read, and pages that may answer another question.

A page is fetched once; the next one who asks gets the saved copy. Each new page is compared with all open questions, and a good match is told
to the Investigator of that question at its next step. A tip is a pointer: whoever gets it still has to prove the claim with its own quote.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any

from dridh.research import plan
from dridh.research import question as questions
from dridh.state.store import utc_now

_COMMON = set("a an and are as at be been by can could did do does for from had has have how i if in into is it its many much no not of on or our should so "
              "such than that the their them then there these they this those to us use used was we were what when where which who why will with would you "
              "your each every all any one two known find found".split())
_FEW = 3  # words of a question that must be together in one paragraph


def _stem(word: str) -> str:
    for end in ("ing", "ies", "ed", "es", "s"):
        if word.endswith(end) and len(word) - len(end) >= 4:
            return word[: -len(end)]
    return word


def _words(text: str) -> set[str]:
    return {_stem(w) for w in re.findall(r"[a-z0-9][a-z0-9+#.-]*[a-z0-9]", text.casefold()) if len(w) > 2 and w not in _COMMON}


def best_paragraph(text: str, wanted: str) -> tuple[str, float]:
    """The paragraph that has the most of the question's own words, and how many of them (0 to 1)."""
    needed = _words(wanted)
    if not needed:
        return "", 0.0
    best, share = "", 0.0
    for paragraph in text.split("\n"):
        if len(paragraph) < 60:
            continue
        both = needed & _words(paragraph)
        if len(both) >= min(_FEW, len(needed)) and len(both) / len(needed) > share:
            best, share = paragraph, len(both) / len(needed)
    return best, share


def tell(connection: sqlite3.Connection, session_id: str, *, question: str, source: str, words: str, said_by: str) -> bool:
    if connection.execute("SELECT 1 FROM research_finding f JOIN research_finding_evidence e ON e.session_id=f.session_id AND e.finding_id=f.id "
                          "WHERE f.session_id=? AND f.question=? AND e.evidence_id=?", (session_id, question, source)).fetchone():
        return False  # it uses the page already
    return connection.execute("INSERT OR IGNORE INTO research_tip (session_id, question, source, words, said_by, recorded_at) VALUES (?, ?, ?, ?, ?, ?)",
                              (session_id, question, source, questions.short(words, 400), said_by, utc_now())).rowcount > 0


def fits(connection: sqlite3.Connection, session_id: str, text: str, reader: str) -> dict[str, str]:
    """A page was read for one question: the others it seems to answer too, each with the paragraph. A tip for a question that is settled is simply never told,
    so nothing has to be weighed here."""
    out = {}
    for item in plan.questions_of(connection, session_id):
        paragraph, share = best_paragraph(text, f"{item['text']} {item['done_when']}")
        if share >= 0.5 and item["id"] != reader:
            out[item["id"]] = paragraph
    return out


def has_tips(connection: sqlite3.Connection, session_id: str, question: str) -> bool:
    return connection.execute("SELECT 1 FROM research_tip WHERE session_id=? AND question=? AND told_at IS NULL", (session_id, question)).fetchone() is not None


def tips(connection: sqlite3.Connection, session_id: str, question: str) -> list[dict[str, Any]]:
    """The tips for this question that its Investigator has not heard yet; each is told once."""
    rows = connection.execute("SELECT * FROM research_tip WHERE session_id=? AND question=? AND told_at IS NULL ORDER BY id LIMIT 3", (session_id, question)).fetchall()
    for row in rows:
        connection.execute("UPDATE research_tip SET told_at=? WHERE id=?", (utc_now(), row["id"]))
    return [{"source": r["source"], "from": r["said_by"], "words": r["words"]} for r in rows]


def saved_page(connection: sqlite3.Connection, session_id: str, url: str) -> str | None:
    """The page's number when this research read it already."""
    wanted = url.split("#")[0].rstrip("/")
    for row in connection.execute("SELECT evidence_id, json_extract(source_json, '$.url') AS url, json_extract(source_json, '$.final_url') AS final "
                                  "FROM research_evidence_revision WHERE session_id=? AND type='WEB' ORDER BY captured_at DESC", (session_id,)):
        if wanted in {str(row["url"] or "").split("#")[0].rstrip("/"), str(row["final"] or "").split("#")[0].rstrip("/")}:
            return str(row["evidence_id"])
    return None


def same_search(connection: sqlite3.Connection, session_id: str, query: str) -> dict[str, Any] | None:
    from dridh.research import search

    wanted = questions.flat(query).casefold()
    return next((d for d in search.discoveries(connection, session_id) if questions.flat(d["query"]).casefold() == wanted), None)


def tip_from_agent(connection: sqlite3.Connection, session_id: str, question: str, source: str, words: str, said_by: str) -> dict[str, Any]:
    plan.find(connection, session_id, question)
    return {"told": tell(connection, session_id, question=question, source=source.split("@")[0].split(".")[0], words=words, said_by=said_by)}
