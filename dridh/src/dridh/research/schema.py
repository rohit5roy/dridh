"""The research tables (docs/architecture/RESEARCH.md), new in schema 29: research before 0.24 is not carried over.

Records are immutable: triggers refuse updates and deletes, as for human decisions. What changes over time is kept as new rows: a new
evidence revision, a new session event. A task and a session move through states.
"""

from __future__ import annotations

SESSION_STATES = ("ASKING", "PLANNING", "READY", "RUNNING", "PAUSED", "REVIEW", "APPROVED", "CLOSED")
ROLES = ("plan", "investigate", "review", "write", "review-report", "second", "challenge")
TASK_STATES = ("READY", "RUNNING", "DONE", "FAILED", "CANCELLED")
EVIDENCE_TYPES = ("CODE", "WEB", "MCP", "BROWSER")
CHART_RECORDS = ("phases", "events", "positions", "walkthrough", "estimate_detail")
FINDING_TAG_KINDS = ("option", "criterion", "component", "step", "theme")
FINDING_RELATIONS = ("causes", "contradicts", "supports", "supersedes")
CLASSIFICATIONS = ("VERIFIED", "CORROBORATED", "INFERRED", "CONTESTED", "UNVERIFIED")
CLAIM_KINDS = ("BEHAVIOUR", "INTENT", "FACT", "ABSENCE")
# What a claim is about: it decides which source is first-hand for it (trust.py).
ABOUT = ("product", "quality", "opinion", "code", "rule", "market", "other")
SUPPORT = ("DIRECT", "PARTIAL", "INDIRECT", "CONTRADICTORY", "NONE")
RELATIONSHIPS = ("same_source", "same_change", "generated_from", "vendored_from", "copied_from", "tests_symbol",
                 "documents_symbol")
SITE_FACTS = ("owner", "official", "kind", "age", "rank", "sponsored")


def _in(values: tuple[str, ...]) -> str:
    return "(" + ",".join(f"'{value}'" for value in values) + ")"


def _immutable(table: str, what: str) -> tuple[str, str]:
    return (
        f"CREATE TRIGGER IF NOT EXISTS {table}_no_update BEFORE UPDATE ON {table} "
        f"BEGIN SELECT RAISE(ABORT,'{what} are immutable'); END",
        f"CREATE TRIGGER IF NOT EXISTS {table}_no_delete BEFORE DELETE ON {table} "
        f"BEGIN SELECT RAISE(ABORT,'{what} are immutable'); END",
    )


RESEARCH_STATEMENTS: tuple[str, ...] = (
    f"""CREATE TABLE IF NOT EXISTS research_session (
      id TEXT PRIMARY KEY CHECK (id GLOB 'RS-[0-9][0-9][0-9]*'),
      workspace_id TEXT NOT NULL,
      number INTEGER NOT NULL UNIQUE CHECK (number >= 1),
      folder TEXT NOT NULL UNIQUE,
      state TEXT NOT NULL CHECK (state IN {_in(SESSION_STATES)}),
      kinds_json TEXT NOT NULL DEFAULT '[]',
      models_json TEXT NOT NULL DEFAULT '{{}}',
      chat TEXT,
      created_by TEXT NOT NULL,
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL,
      closed_at TEXT
    )""",
    "CREATE TRIGGER IF NOT EXISTS research_session_no_delete BEFORE DELETE ON research_session "
    "BEGIN SELECT RAISE(ABORT,'research sessions are retained'); END",
    "CREATE TRIGGER IF NOT EXISTS research_session_closed_is_final BEFORE UPDATE ON research_session "
    "WHEN OLD.state = 'CLOSED' BEGIN SELECT RAISE(ABORT,'a closed research session is read-only'); END",
    # The person's own words: the question as they typed it (part 'question'), and what they answered to each part that was missing.
    """CREATE TABLE IF NOT EXISTS research_words (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id TEXT NOT NULL REFERENCES research_session(id),
      part TEXT NOT NULL,
      words TEXT NOT NULL,
      said_in TEXT NOT NULL CHECK (said_in IN ('question','form','chat','command')),
      known INTEGER NOT NULL DEFAULT 1 CHECK (known IN (0, 1)),
      recorded_at TEXT NOT NULL
    )""",
    *_immutable("research_words", "words of the person"),
    """CREATE TABLE IF NOT EXISTS research_session_event (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id TEXT NOT NULL REFERENCES research_session(id),
      event TEXT NOT NULL,
      from_state TEXT,
      to_state TEXT,
      reason TEXT,
      actor TEXT NOT NULL,
      detail_json TEXT NOT NULL DEFAULT '{}',
      created_at TEXT NOT NULL
    )""",
    *_immutable("research_session_event", "research session events"),
    """CREATE TABLE IF NOT EXISTS research_plan (
      session_id TEXT NOT NULL REFERENCES research_session(id),
      revision INTEGER NOT NULL CHECK (revision >= 1),
      plan_json TEXT NOT NULL,
      plan_sha256 TEXT NOT NULL CHECK (length(plan_sha256) = 64),
      recorded_by TEXT NOT NULL,
      recorded_at TEXT NOT NULL,
      PRIMARY KEY (session_id, revision)
    )""",
    *_immutable("research_plan", "plan revisions"),
    # One piece of work for one agent, started by Dridh. ``attempt`` is the try of its question (or the round of the report).
    f"""CREATE TABLE IF NOT EXISTS research_task (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id TEXT NOT NULL REFERENCES research_session(id),
      role TEXT NOT NULL CHECK (role IN {_in(ROLES)}),
      question TEXT NOT NULL DEFAULT '',
      attempt INTEGER NOT NULL DEFAULT 1 CHECK (attempt >= 1),
      size TEXT NOT NULL CHECK (size IN ('small','strong','chat')),
      model TEXT NOT NULL DEFAULT '',
      state TEXT NOT NULL DEFAULT 'READY' CHECK (state IN {_in(TASK_STATES)}),
      opencode_session_id TEXT,
      told TEXT NOT NULL DEFAULT '',
      result TEXT NOT NULL DEFAULT '',
      starts INTEGER NOT NULL DEFAULT 0,
      owner TEXT NOT NULL DEFAULT '',
      seen_at TEXT,
      not_before TEXT,
      created_at TEXT NOT NULL,
      started_at TEXT,
      ended_at TEXT
    )""",
    "CREATE INDEX IF NOT EXISTS research_task_by_opencode ON research_task(opencode_session_id)",
    "CREATE TRIGGER IF NOT EXISTS research_task_no_delete BEFORE DELETE ON research_task "
    "BEGIN SELECT RAISE(ABORT,'research tasks are retained'); END",
    """CREATE TABLE IF NOT EXISTS research_usage (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id TEXT NOT NULL REFERENCES research_session(id),
      task_id INTEGER REFERENCES research_task(id),
      kind TEXT NOT NULL CHECK (kind IN ('tokens','cost_usd','cache_read_tokens')),
      amount REAL NOT NULL CHECK (amount >= 0),
      recorded_at TEXT NOT NULL
    )""",
    *_immutable("research_usage", "usage records"),
    """CREATE TABLE IF NOT EXISTS research_evidence (
      id TEXT PRIMARY KEY CHECK (id GLOB 'EV-[0-9][0-9][0-9]*'),
      workspace_id TEXT NOT NULL,
      number INTEGER NOT NULL UNIQUE CHECK (number >= 1),
      type TEXT NOT NULL,
      source_key TEXT NOT NULL UNIQUE,
      created_at TEXT NOT NULL
    )""",
    *_immutable("research_evidence", "evidence identities"),
    f"""CREATE TABLE IF NOT EXISTS research_evidence_revision (
      evidence_id TEXT NOT NULL REFERENCES research_evidence(id),
      revision INTEGER NOT NULL CHECK (revision >= 1),
      type TEXT NOT NULL CHECK (type IN {_in(EVIDENCE_TYPES)}),
      session_id TEXT NOT NULL REFERENCES research_session(id),
      source_json TEXT NOT NULL,
      content_sha256 TEXT NOT NULL CHECK (length(content_sha256) = 64 AND content_sha256 NOT GLOB '*[^0-9a-f]*'),
      byte_size INTEGER NOT NULL CHECK (byte_size >= 0),
      uncommitted INTEGER NOT NULL DEFAULT 0 CHECK (uncommitted IN (0, 1)),
      captured_by TEXT NOT NULL,
      captured_at TEXT NOT NULL,
      PRIMARY KEY (evidence_id, revision)
    )""",
    *_immutable("research_evidence_revision", "evidence revisions"),
    """CREATE TABLE IF NOT EXISTS research_excerpt (
      id TEXT NOT NULL,
      evidence_id TEXT NOT NULL,
      revision INTEGER NOT NULL,
      ordinal INTEGER NOT NULL CHECK (ordinal >= 1),
      locator_json TEXT NOT NULL,
      text TEXT NOT NULL CHECK (length(text) > 0),
      sha256 TEXT NOT NULL CHECK (length(sha256) = 64),
      PRIMARY KEY (evidence_id, revision, ordinal),
      FOREIGN KEY (evidence_id, revision) REFERENCES research_evidence_revision(evidence_id, revision)
    )""",
    "CREATE INDEX IF NOT EXISTS research_excerpt_id ON research_excerpt(id, revision)",
    *_immutable("research_excerpt", "evidence excerpts"),
    """CREATE TABLE IF NOT EXISTS research_evidence_fact (
      evidence_id TEXT NOT NULL,
      revision INTEGER NOT NULL,
      facts_json TEXT NOT NULL,
      PRIMARY KEY (evidence_id, revision),
      FOREIGN KEY (evidence_id, revision) REFERENCES research_evidence_revision(evidence_id, revision)
    )""",
    *_immutable("research_evidence_fact", "evidence facts"),
    f"""CREATE TABLE IF NOT EXISTS research_relationship (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      evidence_id TEXT NOT NULL,
      revision INTEGER NOT NULL,
      other_evidence_id TEXT NOT NULL,
      other_revision INTEGER NOT NULL,
      kind TEXT NOT NULL CHECK (kind IN {_in(RELATIONSHIPS)}),
      detail TEXT NOT NULL,
      detected_at TEXT NOT NULL,
      UNIQUE (evidence_id, revision, other_evidence_id, other_revision, kind),
      FOREIGN KEY (evidence_id, revision) REFERENCES research_evidence_revision(evidence_id, revision),
      FOREIGN KEY (other_evidence_id, other_revision) REFERENCES research_evidence_revision(evidence_id, revision)
    )""",
    *_immutable("research_relationship", "evidence relationships"),
    """CREATE TABLE IF NOT EXISTS research_contradiction (
      session_id TEXT NOT NULL REFERENCES research_session(id),
      id TEXT NOT NULL CHECK (id GLOB 'C-[0-9][0-9][0-9]*'),
      description TEXT NOT NULL CHECK (length(trim(description)) > 0),
      sides_json TEXT NOT NULL,
      recorded_by TEXT NOT NULL,
      recorded_at TEXT NOT NULL,
      PRIMARY KEY (session_id, id)
    )""",
    *_immutable("research_contradiction", "contradiction records"),
    f"""CREATE TABLE IF NOT EXISTS research_finding (
      session_id TEXT NOT NULL REFERENCES research_session(id),
      id TEXT NOT NULL CHECK (id GLOB 'Q[0-9]*-F[0-9]*'),
      question TEXT NOT NULL,
      claim TEXT NOT NULL CHECK (length(trim(claim)) > 0),
      proves TEXT NOT NULL CHECK (length(trim(proves)) > 0),
      about TEXT NOT NULL CHECK (about IN {_in(ABOUT)}),
      notes TEXT NOT NULL DEFAULT '',
      claim_kind TEXT NOT NULL CHECK (claim_kind IN {_in(CLAIM_KINDS)}),
      classification TEXT NOT NULL CHECK (classification IN {_in(CLASSIFICATIONS)}),
      reasoning TEXT,
      why_unverified TEXT,
      contradiction_id TEXT,
      limitations_json TEXT NOT NULL DEFAULT '[]',
      assumptions_json TEXT NOT NULL DEFAULT '[]',
      numbers_json TEXT NOT NULL DEFAULT '[]',
      independence_json TEXT,
      support TEXT NOT NULL DEFAULT 'DIRECT' CHECK (support IN {_in(SUPPORT)}),
      scope TEXT,
      recorded_by TEXT NOT NULL,
      recorded_at TEXT NOT NULL,
      PRIMARY KEY (session_id, id),
      FOREIGN KEY (session_id, contradiction_id) REFERENCES research_contradiction(session_id, id),
      CHECK (claim_kind <> 'ABSENCE' OR length(trim(coalesce(scope, ''))) > 0),
      CHECK (classification <> 'INFERRED' OR length(trim(coalesce(reasoning, ''))) > 0),
      CHECK (classification <> 'UNVERIFIED' OR length(trim(coalesce(why_unverified, ''))) > 0),
      CHECK (classification <> 'CONTESTED' OR contradiction_id IS NOT NULL),
      CHECK (classification <> 'CORROBORATED' OR independence_json IS NOT NULL)
    )""",
    *_immutable("research_finding", "findings"),
    """CREATE TABLE IF NOT EXISTS research_finding_withdrawal (
      session_id TEXT NOT NULL,
      finding_id TEXT NOT NULL,
      reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
      withdrawn_by TEXT NOT NULL,
      withdrawn_at TEXT NOT NULL,
      PRIMARY KEY (session_id, finding_id),
      FOREIGN KEY (session_id, finding_id) REFERENCES research_finding(session_id, id)
    )""",
    *_immutable("research_finding_withdrawal", "finding withdrawals"),
    """CREATE TABLE IF NOT EXISTS research_finding_evidence (
      session_id TEXT NOT NULL,
      finding_id TEXT NOT NULL,
      ordinal INTEGER NOT NULL CHECK (ordinal >= 1),
      evidence_id TEXT NOT NULL,
      revision INTEGER NOT NULL,
      excerpt_id TEXT NOT NULL,
      PRIMARY KEY (session_id, finding_id, ordinal),
      FOREIGN KEY (session_id, finding_id) REFERENCES research_finding(session_id, id),
      FOREIGN KEY (evidence_id, revision) REFERENCES research_evidence_revision(evidence_id, revision)
    )""",
    "CREATE INDEX IF NOT EXISTS research_finding_evidence_by_source ON research_finding_evidence(evidence_id, revision)",
    *_immutable("research_finding_evidence", "finding citations"),
    """CREATE TABLE IF NOT EXISTS research_calculation (
      session_id TEXT NOT NULL REFERENCES research_session(id),
      id TEXT NOT NULL CHECK (id GLOB 'CAL-[0-9][0-9][0-9]*'),
      record_json TEXT NOT NULL,
      uses_assumption INTEGER NOT NULL CHECK (uses_assumption IN (0, 1)),
      engine_version TEXT NOT NULL,
      recorded_by TEXT NOT NULL,
      recorded_at TEXT NOT NULL,
      PRIMARY KEY (session_id, id)
    )""",
    *_immutable("research_calculation", "calculations"),
    """CREATE TABLE IF NOT EXISTS research_discovery (
      session_id TEXT NOT NULL REFERENCES research_session(id),
      id TEXT NOT NULL CHECK (id GLOB 'D-[0-9][0-9][0-9]*'),
      query TEXT NOT NULL,
      provider TEXT NOT NULL,
      filters_json TEXT NOT NULL DEFAULT '{}',
      results_json TEXT NOT NULL,
      fallback_used INTEGER NOT NULL CHECK (fallback_used IN (0, 1)),
      searched_by TEXT NOT NULL,
      searched_at TEXT NOT NULL,
      diagnostics_json TEXT NOT NULL DEFAULT '{}',
      PRIMARY KEY (session_id, id)
    )""",
    *_immutable("research_discovery", "discovery records"),
    """CREATE TABLE IF NOT EXISTS research_capture_pruned (
      content_sha256 TEXT PRIMARY KEY,
      pruned_by TEXT NOT NULL,
      pruned_at TEXT NOT NULL
    )""",
    *_immutable("research_capture_pruned", "prune records"),
    f"""CREATE TABLE IF NOT EXISTS research_finding_tag (
      session_id TEXT NOT NULL REFERENCES research_session(id),
      finding_id TEXT NOT NULL,
      kind TEXT NOT NULL CHECK (kind IN {_in(FINDING_TAG_KINDS)}),
      value TEXT NOT NULL CHECK (length(trim(value)) > 0),
      PRIMARY KEY (session_id, finding_id, kind, value)
    )""",
    *_immutable("research_finding_tag", "finding tags"),
    f"""CREATE TABLE IF NOT EXISTS research_finding_link (
      session_id TEXT NOT NULL REFERENCES research_session(id),
      from_finding TEXT NOT NULL,
      to_finding TEXT NOT NULL CHECK (to_finding <> from_finding),
      relation TEXT NOT NULL CHECK (relation IN {_in(FINDING_RELATIONS)}),
      recorded_by TEXT NOT NULL,
      recorded_at TEXT NOT NULL,
      PRIMARY KEY (session_id, from_finding, to_finding, relation)
    )""",
    *_immutable("research_finding_link", "finding links"),
    """CREATE TABLE IF NOT EXISTS research_estimate (
      session_id TEXT NOT NULL REFERENCES research_session(id),
      id TEXT NOT NULL CHECK (id GLOB 'EST-[0-9][0-9][0-9]*'),
      metric TEXT NOT NULL CHECK (length(trim(metric)) > 0),
      unit TEXT NOT NULL,
      scenarios_json TEXT NOT NULL,
      supersedes TEXT,
      reason TEXT,
      recorded_by TEXT NOT NULL,
      recorded_at TEXT NOT NULL,
      PRIMARY KEY (session_id, id)
    )""",
    *_immutable("research_estimate", "estimates"),
    f"""CREATE TABLE IF NOT EXISTS research_chart_record (
      session_id TEXT NOT NULL REFERENCES research_session(id),
      kind TEXT NOT NULL CHECK (kind IN {_in(CHART_RECORDS)}),
      subject TEXT NOT NULL DEFAULT '',
      revision INTEGER NOT NULL CHECK (revision >= 1),
      data_json TEXT NOT NULL,
      recorded_by TEXT NOT NULL,
      recorded_at TEXT NOT NULL,
      PRIMARY KEY (session_id, kind, subject, revision)
    )""",
    *_immutable("research_chart_record", "chart records"),
    # Every option that was found, also those ruled out, with the reason (the long list).
    """CREATE TABLE IF NOT EXISTS research_candidate (
      session_id TEXT NOT NULL REFERENCES research_session(id),
      key TEXT NOT NULL CHECK (length(trim(key)) > 0),
      name TEXT NOT NULL CHECK (length(trim(name)) > 0),
      url TEXT NOT NULL DEFAULT '',
      line TEXT NOT NULL DEFAULT '',
      found_in TEXT NOT NULL DEFAULT '',
      recorded_by TEXT NOT NULL,
      recorded_at TEXT NOT NULL,
      PRIMARY KEY (session_id, key)
    )""",
    *_immutable("research_candidate", "candidates"),
    """CREATE TABLE IF NOT EXISTS research_candidate_verdict (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id TEXT NOT NULL,
      key TEXT NOT NULL,
      stage TEXT NOT NULL CHECK (stage IN ('out','in','short')),
      why TEXT NOT NULL CHECK (length(trim(why)) > 0),
      finding TEXT NOT NULL DEFAULT '',
      recorded_at TEXT NOT NULL,
      FOREIGN KEY (session_id, key) REFERENCES research_candidate(session_id, key)
    )""",
    *_immutable("research_candidate_verdict", "candidate verdicts"),
    # One cell of the comparison: an option (a candidate's key) and a criterion. The latest one counts.
    """CREATE TABLE IF NOT EXISTS research_cell (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id TEXT NOT NULL,
      option TEXT NOT NULL,
      criterion TEXT NOT NULL,
      state TEXT NOT NULL CHECK (state IN ('SUPPORTED','MISSING')),
      value TEXT NOT NULL DEFAULT '',
      unit TEXT NOT NULL DEFAULT '',
      finding TEXT NOT NULL DEFAULT '',
      why TEXT NOT NULL DEFAULT '',
      recorded_at TEXT NOT NULL,
      FOREIGN KEY (session_id, option) REFERENCES research_candidate(session_id, key)
    )""",
    *_immutable("research_cell", "comparison cells"),
    # What is known about a site, for every research of the project: each fact with where it is from; the latest one counts.
    f"""CREATE TABLE IF NOT EXISTS research_site_fact (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      domain TEXT NOT NULL,
      fact TEXT NOT NULL CHECK (fact IN {_in(SITE_FACTS)}),
      value TEXT NOT NULL,
      basis TEXT NOT NULL,
      detail TEXT NOT NULL DEFAULT '',
      recorded_at TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS research_site_fact_by_domain ON research_site_fact(domain, fact, id)",
    *_immutable("research_site_fact", "facts about a site"),
    # A claim of the site that another, independent source confirmed (+1) or proved wrong (-1).
    """CREATE TABLE IF NOT EXISTS research_site_record (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      domain TEXT NOT NULL,
      change INTEGER NOT NULL CHECK (change IN (-1, 1)),
      why TEXT NOT NULL,
      subject TEXT NOT NULL,
      recorded_at TEXT NOT NULL,
      UNIQUE (domain, subject)
    )""",
    *_immutable("research_site_record", "the record of a site"),
    # A page that may answer another question: said to the Investigator of that question at its next step.
    """CREATE TABLE IF NOT EXISTS research_tip (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id TEXT NOT NULL REFERENCES research_session(id),
      question TEXT NOT NULL,
      source TEXT NOT NULL,
      words TEXT NOT NULL,
      said_by TEXT NOT NULL,
      told_at TEXT,
      recorded_at TEXT NOT NULL,
      UNIQUE (session_id, question, source)
    )""",
    # What the Reviewer and Jev each say about a finding: whether its quote proves its claim.
    """CREATE TABLE IF NOT EXISTS research_verdict (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id TEXT NOT NULL,
      finding_id TEXT NOT NULL,
      judge TEXT NOT NULL CHECK (judge IN ('reviewer','jev')),
      proven INTEGER NOT NULL CHECK (proven IN (0, 1)),
      probability REAL,
      why TEXT NOT NULL DEFAULT '',
      by_model TEXT NOT NULL DEFAULT '',
      recorded_at TEXT NOT NULL,
      FOREIGN KEY (session_id, finding_id) REFERENCES research_finding(session_id, id)
    )""",
    *_immutable("research_verdict", "verdicts"),
    # What the Reviewer wants solved, in a question or in the report.
    """CREATE TABLE IF NOT EXISTS research_concern (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id TEXT NOT NULL REFERENCES research_session(id),
      place TEXT NOT NULL CHECK (length(trim(place)) > 0),
      what TEXT NOT NULL CHECK (length(trim(what)) > 0),
      why TEXT NOT NULL CHECK (length(trim(why)) > 0),
      task_id INTEGER NOT NULL REFERENCES research_task(id),
      solved_by INTEGER REFERENCES research_task(id),
      recorded_at TEXT NOT NULL
    )""",
    # What Dridh found when it checked Jev, the search service and the browser, and what it did about it.
    """CREATE TABLE IF NOT EXISTS research_service_check (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id TEXT NOT NULL REFERENCES research_session(id),
      service TEXT NOT NULL CHECK (service IN ('jev','search','browser')),
      ok INTEGER NOT NULL CHECK (ok IN (0, 1)),
      detail TEXT NOT NULL,
      did TEXT NOT NULL DEFAULT '',
      checked_at TEXT NOT NULL
    )""",
    *_immutable("research_service_check", "service checks"),
    """CREATE TABLE IF NOT EXISTS research_report (
      session_id TEXT NOT NULL REFERENCES research_session(id),
      revision INTEGER NOT NULL CHECK (revision >= 1),
      records_sha256 TEXT NOT NULL CHECK (length(records_sha256) = 64),
      records_json TEXT NOT NULL,
      synthesis_json TEXT NOT NULL,
      relative_path TEXT NOT NULL,
      markdown_sha256 TEXT NOT NULL CHECK (length(markdown_sha256) = 64),
      written_by TEXT NOT NULL,
      generated_at TEXT NOT NULL,
      PRIMARY KEY (session_id, revision)
    )""",
    *_immutable("research_report", "research reports"),
    """CREATE TABLE IF NOT EXISTS research_decision (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id TEXT NOT NULL,
      report_revision INTEGER NOT NULL,
      report_sha256 TEXT NOT NULL,
      decision TEXT NOT NULL CHECK (decision IN ('APPROVED','CHANGES')),
      wanted TEXT NOT NULL DEFAULT '',
      decided_by TEXT NOT NULL,
      decided_at TEXT NOT NULL,
      FOREIGN KEY (session_id, report_revision) REFERENCES research_report(session_id, revision)
    )""",
    *_immutable("research_decision", "decisions on a report"),
    # Findings of a finished research that a person chose for a feature.
    """CREATE TABLE IF NOT EXISTS research_acceptance (
      session_id TEXT NOT NULL,
      finding_id TEXT NOT NULL,
      report_revision INTEGER NOT NULL,
      accepted_by TEXT NOT NULL,
      accepted_at TEXT NOT NULL,
      PRIMARY KEY (session_id, finding_id, report_revision),
      FOREIGN KEY (session_id, finding_id) REFERENCES research_finding(session_id, id)
    )""",
    *_immutable("research_acceptance", "accepted findings"),
    """CREATE TABLE IF NOT EXISTS research_feature_link (
      feature_id TEXT NOT NULL REFERENCES feature(id),
      session_id TEXT NOT NULL REFERENCES research_session(id),
      report_revision INTEGER NOT NULL,
      markdown_sha256 TEXT NOT NULL,
      linked_by TEXT NOT NULL,
      linked_at TEXT NOT NULL,
      PRIMARY KEY (feature_id, session_id, report_revision)
    )""",
    *_immutable("research_feature_link", "research links"),
)
