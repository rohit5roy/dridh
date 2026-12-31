"""Makes a small research a big one: hundreds of findings, saved pages and options, written straight into the records. What Dridh does with them can
then be counted (tests/integration/test_research_load.py) or timed (research_load.py)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any

from dridh.research import evidence, plan, relationships, web_evidence
from dridh.research.comparison import key_of
from dridh.state.store import utc_now

WORDS = "The software runs on your own servers and keeps every job until it is done."


def enlarge(connection: sqlite3.Connection, workspace: Any, session: str, *, findings: int, pages: int, options: int) -> None:
    """Call inside a transaction. Every finding quotes two pages of different sites, each question has its share of them, and the options are undecided."""
    now, first = utc_now(), connection.execute("SELECT COALESCE(MAX(number), 0) FROM research_evidence").fetchone()[0] + 1
    questions = [q["id"] for q in plan.questions_of(connection, session)]
    for n in range(first, first + pages):
        name = f"EV-{n:03d}"
        filler = " ".join(f"Part {n * 7 + i} tells of case {n * i} and what followed from it." for i in range(60))
        text, url = f"{WORDS}\n{filler}", f"https://site{n}.example/docs"
        digest = hashlib.sha256(text.encode()).hexdigest()
        source = {"url": url, "final_url": url, "title": f"Page {n}", "published": None}
        evidence.write_blob(workspace, text)
        connection.execute("INSERT INTO research_evidence VALUES (?, ?, ?, 'WEB', ?, ?)", (name, workspace.workspace_id, n, f"WEB:{url}", now))
        connection.execute("INSERT INTO research_evidence_revision VALUES (?, 1, 'WEB', ?, ?, ?, ?, 0, 'agent:x', ?)", (name, session, json.dumps(source), digest, len(text.encode()), now))
        connection.execute("INSERT INTO research_excerpt VALUES (?, ?, 1, 1, ?, ?, ?)",
                           (f"{name}.1", name, json.dumps({"start": 0, "end": len(WORDS)}), WORDS, hashlib.sha256(WORDS.encode()).hexdigest()))
        relationships.record(connection, name, 1, session, web_evidence.facts_for(source, text, [f"https://site{n + 1}.example"])) if n % 50 == 0 else connection.execute(
            "INSERT INTO research_evidence_fact VALUES (?, 1, ?)", (name, json.dumps(web_evidence.facts_for(source, text, [f"https://site{n + 1}.example"]))))
    for n in range(1, findings + 1):
        name = f"{questions[n % len(questions)]}-F{1000 + n}"
        connection.execute("INSERT INTO research_finding (session_id, id, question, claim, proves, about, claim_kind, classification, recorded_by, recorded_at) "
                           "VALUES (?, ?, ?, ?, 'It counts for the choice', 'product', 'FACT', 'VERIFIED', 'agent:x', ?)",
                           (session, name, name.split("-")[0], f"Option {n % max(1, options)} Works runs on your own servers.", now))
        for ordinal, page in enumerate((first + n % pages, first + (n + 1) % pages), start=1):
            connection.execute("INSERT INTO research_finding_evidence VALUES (?, ?, ?, ?, 1, ?)", (session, name, ordinal, f"EV-{page:03d}", f"EV-{page:03d}.1"))
    for n in range(options):
        connection.execute("INSERT INTO research_candidate VALUES (?, ?, ?, ?, ?, '', 'agent:x', ?)",
                           (session, key_of(f"Option {n} Works"), f"Option {n} Works", f"https://site{n}.example", "It does the work", now))
