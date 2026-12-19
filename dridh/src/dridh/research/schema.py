"""The research tables (RESEARCH.md §3, §5, §6), added by the 20 → 21 migration (and extended by 21 → 22) and by
every new workspace.

Records are immutable: triggers refuse updates and deletes, as for human decisions. What changes over time is kept
as new rows: a new evidence revision (succession is derived: a revision is SUPERSEDED when a later revision of the same
evidence exists), a new freshness check (the latest one is the revision's freshness), a new session event.

The evidence registry is a Dridh capability of its own: evidence rows name the session that captured them, but any
session (and later other agents) may cite or read them.
"""

from __future__ import annotations

SESSION_STATES = ("BRIEFING", "OPEN", "PAUSED", "IN_REVIEW", "APPROVED", "REJECTED", "CLOSED")  # BRIEFING: schema 22
EVIDENCE_TYPES = ("CODE", "WEB", "MCP", "BROWSER")  # MCP and BROWSER: schema 22
BRIEF_DECISIONS = ("AGREED", "CHANGES_ASKED", "CANCELLED")
DECISION_SOURCES = ("CLI", "TUI", "DESKTOP", "CHAT", "AUTO", "TEST")
CHART_RECORDS = ("phases", "events", "positions", "walkthrough", "estimate_detail")
FINDING_TAG_KINDS = ("option", "criterion", "component", "step", "theme")
FINDING_RELATIONS = ("causes", "contradicts", "supports", "supersedes")
SOURCE_TIERS = ("owner", "standard", "third_party", "community", "code", "person")
CLASSIFICATIONS = ("VERIFIED", "CORROBORATED", "INFERRED", "CONTESTED", "UNVERIFIED")
CLAIM_KINDS = ("BEHAVIOUR", "INTENT", "FACT", "ABSENCE")
SUPPORT = ("DIRECT", "PARTIAL", "INDIRECT", "CONTRADICTORY", "NONE")
RELATIONSHIPS = ("same_source", "same_change", "generated_from", "vendored_from", "copied_from", "tests_symbol",
                 "documents_symbol")
FRESHNESS = ("FRESH", "STALE", "UNCHECKED")
PAUSE_REASONS = ("budget", "stopped", "interrupted", "failed", "outcome_unknown", "awaiting_resume")
EXECUTION_OUTCOMES = ("succeeded", "failed", "interrupted", "unknown")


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
    # ------------------------------------------------------------------ sessions (lifecycle in R4)
    f"""CREATE TABLE IF NOT EXISTS research_session (
      id TEXT PRIMARY KEY CHECK (id GLOB 'RS-[0-9][0-9][0-9]*'),
      workspace_id TEXT NOT NULL,
      number INTEGER NOT NULL UNIQUE CHECK (number >= 1),
      question TEXT NOT NULL CHECK (length(trim(question)) > 0),
      mode TEXT NOT NULL,
      folder TEXT NOT NULL UNIQUE,
      state TEXT NOT NULL DEFAULT 'OPEN' CHECK (state IN {_in(SESSION_STATES)}),
      pause_reason TEXT CHECK (pause_reason IS NULL OR pause_reason IN {_in(PAUSE_REASONS)}),
      pause_detail TEXT,
      paused_execution_id INTEGER,
      budget_json TEXT NOT NULL DEFAULT '{{}}',
      model_json TEXT NOT NULL DEFAULT '{{}}',
      created_by TEXT NOT NULL,
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL,
      closed_at TEXT,
      CHECK ((state = 'PAUSED') = (pause_reason IS NOT NULL))
    )""",
    "CREATE TRIGGER IF NOT EXISTS research_session_no_delete BEFORE DELETE ON research_session "
    "BEGIN SELECT RAISE(ABORT,'research sessions are retained'); END",
    "CREATE TRIGGER IF NOT EXISTS research_session_closed_is_final BEFORE UPDATE ON research_session "
    "WHEN OLD.state = 'CLOSED' BEGIN SELECT RAISE(ABORT,'a closed research session is read-only'); END",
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
    # ------------------------------------------------------------------ plans, executions and usage (R4)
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
    """CREATE TABLE IF NOT EXISTS research_binding (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id TEXT NOT NULL REFERENCES research_session(id),
      opencode_session_id TEXT NOT NULL,
      agent TEXT NOT NULL,
      bound_at TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS research_binding_by_opencode ON research_binding(opencode_session_id, id)",
    *_immutable("research_binding", "session bindings"),
    f"""CREATE TABLE IF NOT EXISTS research_execution (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id TEXT NOT NULL REFERENCES research_session(id),
      opencode_session_id TEXT NOT NULL,
      started_event_id TEXT,
      started_seq INTEGER,
      idle_first_state TEXT CHECK (idle_first_state IS NULL OR idle_first_state IN ('value','unset','unavailable')),
      idle_first_value INTEGER,
      busy_first INTEGER,
      active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
      outcome TEXT CHECK (outcome IS NULL OR outcome IN {_in(EXECUTION_OUTCOMES)}),
      outcome_detail TEXT,
      outcome_source TEXT,
      paired_seq INTEGER,
      created_at TEXT NOT NULL,
      settled_at TEXT,
      first_operation_at TEXT
    )""",
    "CREATE TRIGGER IF NOT EXISTS research_execution_no_delete BEFORE DELETE ON research_execution "
    "BEGIN SELECT RAISE(ABORT,'executions are retained'); END",
    """CREATE TABLE IF NOT EXISTS research_signal (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id TEXT,
      opencode_session_id TEXT NOT NULL,
      seq INTEGER,
      event_id TEXT,
      type TEXT NOT NULL,
      source TEXT NOT NULL CHECK (source IN ('live','replay','read','tool','operation','person','runner')),
      continuous_from INTEGER,
      detail_json TEXT NOT NULL DEFAULT '{}',
      conclusion TEXT NOT NULL,
      received_at TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS research_signal_by_session ON research_signal(opencode_session_id, seq)",
    *_immutable("research_signal", "research signals"),
    """CREATE TABLE IF NOT EXISTS research_usage (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id TEXT NOT NULL REFERENCES research_session(id),
      kind TEXT NOT NULL CHECK (kind IN ('tokens','cost_usd','operation','cache_read_tokens')),
      amount REAL NOT NULL CHECK (amount >= 0),
      detail TEXT NOT NULL DEFAULT '',
      recorded_at TEXT NOT NULL
    )""",
    *_immutable("research_usage", "usage records"),
    # ------------------------------------------------------------------ evidence (R1)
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
    f"""CREATE TABLE IF NOT EXISTS research_freshness_check (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      evidence_id TEXT NOT NULL,
      revision INTEGER NOT NULL,
      freshness TEXT NOT NULL CHECK (freshness IN {_in(FRESHNESS)}),
      detail TEXT NOT NULL DEFAULT '',
      checked_at TEXT NOT NULL,
      FOREIGN KEY (evidence_id, revision) REFERENCES research_evidence_revision(evidence_id, revision)
    )""",
    "CREATE INDEX IF NOT EXISTS research_freshness_latest ON research_freshness_check(evidence_id, revision, id)",
    *_immutable("research_freshness_check", "freshness checks"),
    # ------------------------------------------------------------------ facts and relationships (R2)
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
    # ------------------------------------------------------------------ findings and contradictions (R2)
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
      id TEXT NOT NULL CHECK (id GLOB 'F-[0-9][0-9][0-9]*'),
      claim TEXT NOT NULL CHECK (length(trim(claim)) > 0),
      claim_kind TEXT NOT NULL CHECK (claim_kind IN {_in(CLAIM_KINDS)}),
      classification TEXT NOT NULL CHECK (classification IN {_in(CLASSIFICATIONS)}),
      reasoning TEXT,
      why_unverified TEXT,
      contradiction_id TEXT,
      limitations_json TEXT NOT NULL DEFAULT '[]',
      assumptions_json TEXT NOT NULL DEFAULT '[]',
      numbers_json TEXT NOT NULL DEFAULT '[]',
      independence_json TEXT,
      question TEXT,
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
    # A finding is never edited or deleted; the Researcher withdraws a wrong one, with its reason, and records a new one.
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
    # ------------------------------------------------------------------ calculations (R3)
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
    # ------------------------------------------------------------------ dossiers (R5)
    """CREATE TABLE IF NOT EXISTS research_dossier (
      session_id TEXT NOT NULL REFERENCES research_session(id),
      revision INTEGER NOT NULL CHECK (revision >= 1),
      document_revision_id TEXT NOT NULL REFERENCES document_revision(id),
      relative_path TEXT NOT NULL,
      markdown_sha256 TEXT NOT NULL CHECK (length(markdown_sha256) = 64),
      json_sha256 TEXT NOT NULL CHECK (length(json_sha256) = 64),
      dossier_json TEXT NOT NULL,
      plan_revision INTEGER,
      generated_by TEXT NOT NULL,
      generated_at TEXT NOT NULL,
      PRIMARY KEY (session_id, revision)
    )""",
    *_immutable("research_dossier", "dossier revisions"),
    # ------------------------------------------------------------------ Jev's advisory review of a dossier (R12)
    """CREATE TABLE IF NOT EXISTS research_review (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id TEXT NOT NULL REFERENCES research_session(id),
      dossier_revision INTEGER NOT NULL CHECK (dossier_revision >= 1),
      dossier_sha256 TEXT NOT NULL CHECK (length(dossier_sha256) = 64),
      status TEXT NOT NULL CHECK (status IN ('COMPLETED','PARTIAL','UNAVAILABLE','FAILED','SKIPPED')),
      detail TEXT NOT NULL DEFAULT '',
      provider TEXT,
      model TEXT,
      confidence_basis TEXT CHECK (confidence_basis IN ('model_probabilities','self_reported')),
      fallback_used INTEGER NOT NULL DEFAULT 0,
      trigger TEXT NOT NULL CHECK (trigger IN ('automatic','person')),
      items_json TEXT NOT NULL DEFAULT '[]',
      not_reviewed_json TEXT NOT NULL DEFAULT '[]',
      created_by TEXT NOT NULL,
      created_at TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS research_review_by_session ON research_review(session_id, dossier_revision)",
    *_immutable("research_review", "advisory reviews"),
    """CREATE TABLE IF NOT EXISTS research_review_response (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      review_id INTEGER NOT NULL REFERENCES research_review(id),
      item_key TEXT NOT NULL,
      response TEXT NOT NULL CHECK (response IN ('ADDRESSED','DISAGREE')),
      note TEXT NOT NULL CHECK (length(trim(note)) > 0),
      recorded_by TEXT NOT NULL,
      recorded_at TEXT NOT NULL
    )""",
    *_immutable("research_review_response", "responses to an advisory review"),
    # ------------------------------------------------------------------ web research and comparisons (R8)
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
    """CREATE TABLE IF NOT EXISTS research_owner (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      domain TEXT NOT NULL,
      owner TEXT NOT NULL CHECK (length(trim(owner)) > 0),
      basis TEXT NOT NULL CHECK (basis IN ('legal_notice','ownership_list','person')),
      detail TEXT NOT NULL DEFAULT '',
      recorded_by TEXT NOT NULL,
      recorded_at TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS research_owner_by_domain ON research_owner(domain, id)",
    *_immutable("research_owner", "publisher ownership records"),
    """CREATE TABLE IF NOT EXISTS research_confirmation (
      session_id TEXT NOT NULL REFERENCES research_session(id),
      plan_revision INTEGER NOT NULL,
      comparison_sha256 TEXT NOT NULL CHECK (length(comparison_sha256) = 64),
      confirmed_by TEXT NOT NULL,
      confirmed_at TEXT NOT NULL,
      PRIMARY KEY (session_id, plan_revision),
      FOREIGN KEY (session_id, plan_revision) REFERENCES research_plan(session_id, revision)
    )""",
    *_immutable("research_confirmation", "comparison confirmations"),
    """CREATE TABLE IF NOT EXISTS research_comparison_map (
      session_id TEXT NOT NULL REFERENCES research_session(id),
      revision INTEGER NOT NULL CHECK (revision >= 1),
      plan_revision INTEGER NOT NULL,
      cells_json TEXT NOT NULL,
      recorded_by TEXT NOT NULL,
      recorded_at TEXT NOT NULL,
      PRIMARY KEY (session_id, revision)
    )""",
    *_immutable("research_comparison_map", "evidence maps"),
    """CREATE TABLE IF NOT EXISTS research_scorecard (
      session_id TEXT NOT NULL REFERENCES research_session(id),
      revision INTEGER NOT NULL CHECK (revision >= 1),
      plan_revision INTEGER NOT NULL,
      map_revision INTEGER NOT NULL,
      scorecard_json TEXT NOT NULL,
      computed_by TEXT NOT NULL,
      computed_at TEXT NOT NULL,
      PRIMARY KEY (session_id, revision)
    )""",
    *_immutable("research_scorecard", "scorecards"),
    # ------------------------------------------------------------------ hand-off (R10)
    """CREATE TABLE IF NOT EXISTS research_acceptance (
      session_id TEXT NOT NULL REFERENCES research_session(id),
      finding_id TEXT NOT NULL,
      dossier_revision INTEGER NOT NULL,
      markdown_sha256 TEXT NOT NULL,
      accepted_by TEXT NOT NULL,
      accepted_at TEXT NOT NULL,
      PRIMARY KEY (session_id, finding_id, dossier_revision),
      FOREIGN KEY (session_id, finding_id) REFERENCES research_finding(session_id, id),
      FOREIGN KEY (session_id, dossier_revision) REFERENCES research_dossier(session_id, revision)
    )""",
    *_immutable("research_acceptance", "accepted findings"),
    """CREATE TABLE IF NOT EXISTS research_feature_link (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      feature_id TEXT NOT NULL REFERENCES feature(id),
      session_id TEXT NOT NULL REFERENCES research_session(id),
      dossier_revision INTEGER NOT NULL,
      markdown_sha256 TEXT NOT NULL,
      linked_by TEXT NOT NULL,
      linked_at TEXT NOT NULL,
      UNIQUE (feature_id, session_id, dossier_revision),
      FOREIGN KEY (session_id, dossier_revision) REFERENCES research_dossier(session_id, revision)
    )""",
    *_immutable("research_feature_link", "research links"),
    """CREATE TABLE IF NOT EXISTS research_capture_pruned (
      content_sha256 TEXT PRIMARY KEY,
      pruned_by TEXT NOT NULL,
      pruned_at TEXT NOT NULL
    )""",
    *_immutable("research_capture_pruned", "prune records"),
    # ------------------------------------------------------------------ schema 22: the brief, structure for the report
    # The research brief (RESEARCH-GAPS.md item 18): what the Researcher will research, agreed by the person before any
    # evidence is gathered. Each revision is kept; questions carry Dridh's IDs (Q1, Q2, ...).
    """CREATE TABLE IF NOT EXISTS research_brief (
      session_id TEXT NOT NULL REFERENCES research_session(id),
      revision INTEGER NOT NULL CHECK (revision >= 1),
      brief_json TEXT NOT NULL,
      brief_sha256 TEXT NOT NULL CHECK (length(brief_sha256) = 64),
      recorded_by TEXT NOT NULL,
      recorded_at TEXT NOT NULL,
      PRIMARY KEY (session_id, revision)
    )""",
    *_immutable("research_brief", "research briefs"),
    f"""CREATE TABLE IF NOT EXISTS research_brief_decision (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id TEXT NOT NULL REFERENCES research_session(id),
      revision INTEGER NOT NULL,
      brief_sha256 TEXT NOT NULL CHECK (length(brief_sha256) = 64),
      decision TEXT NOT NULL CHECK (decision IN {_in(BRIEF_DECISIONS)}),
      note TEXT,
      decided_by TEXT NOT NULL,
      source TEXT NOT NULL CHECK (source IN {_in(DECISION_SOURCES)}),
      decided_at TEXT NOT NULL,
      FOREIGN KEY (session_id, revision) REFERENCES research_brief(session_id, revision)
    )""",
    *_immutable("research_brief_decision", "brief decisions"),
    # What a finding is about, and how findings relate: they arrange the report (by option, by step of a cause chain).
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
    # One estimate with named scenarios (low, mid, high), each a calculation; a later estimate may supersede one.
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
    # What the report's further charts are drawn from (RESEARCH-REPORT-FORMATS.md, Charts): phases (Gantt and dependency
    # diagram), dated events (timeline), positions on two named axes (quadrant), a walk-through (sequence), and an
    # estimate's parts and years (stacked and cumulative cost). Each record is a revision; the latest one is current.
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
    # What kind of source a capture is, as the Researcher judged it; the latest record wins.
    f"""CREATE TABLE IF NOT EXISTS research_source_tier (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id TEXT NOT NULL REFERENCES research_session(id),
      evidence_id TEXT NOT NULL,
      tier TEXT NOT NULL CHECK (tier IN {_in(SOURCE_TIERS)}),
      recorded_by TEXT NOT NULL,
      recorded_at TEXT NOT NULL
    )""",
    *_immutable("research_source_tier", "source tiers"),
    # The readable report (RESEARCH-REPORT-FORMATS.md): written by the report agent from one dossier revision, composed
    # by Dridh. The decision binds both the dossier and the report the person read.
    """CREATE TABLE IF NOT EXISTS research_report (
      session_id TEXT NOT NULL REFERENCES research_session(id),
      revision INTEGER NOT NULL CHECK (revision >= 1),
      dossier_revision INTEGER NOT NULL,
      dossier_json_sha256 TEXT NOT NULL CHECK (length(dossier_json_sha256) = 64),
      synthesis_json TEXT NOT NULL,
      relative_path TEXT NOT NULL,
      markdown_sha256 TEXT NOT NULL CHECK (length(markdown_sha256) = 64),
      written_by TEXT NOT NULL,
      generated_at TEXT NOT NULL,
      PRIMARY KEY (session_id, revision),
      FOREIGN KEY (session_id, dossier_revision) REFERENCES research_dossier(session_id, revision)
    )""",
    *_immutable("research_report", "research reports"),
    """CREATE TABLE IF NOT EXISTS research_decision_report (
      decision_id TEXT PRIMARY KEY REFERENCES human_decision(id),
      session_id TEXT NOT NULL REFERENCES research_session(id),
      report_revision INTEGER NOT NULL,
      report_sha256 TEXT NOT NULL CHECK (length(report_sha256) = 64),
      FOREIGN KEY (session_id, report_revision) REFERENCES research_report(session_id, revision)
    )""",
    *_immutable("research_decision_report", "decision-report bindings"),
)
# Tables whose definition changed in schema 22 (a CHECK or a column): an upgrade rebuilds them from the statements above.
REBUILT_IN_22 = ("research_session", "research_evidence_revision", "research_discovery")
