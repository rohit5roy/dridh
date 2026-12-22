"""Schema v19: who decided what, kept on separate paths (post-approval automation).

* ``human_decision``: every decision a person makes through Dridh's interactive approval service. The reviewer name is
  the attribution typed during that interaction, not an authenticated identity. The database itself refuses a system
  actor, the reserved ``DRIDH-AUTO`` name in any letter case, and any decision type outside the human list.
* ``system_decision``: decisions Dridh's own automation records after its deterministic policy passed. Only
  ``dridh.automation.system_approval`` writes them; the table accepts nothing but ``SYSTEM``/``DRIDH-AUTO``, the four
  system decision types and the provenance marker derived from the type. ``provenance_marker`` is a label, not a
  cryptographic signature.
* Automation runtime state: supervisor jobs and their leases, the event outbox (including run lifecycle events such
  as ``EXECUTION_STARTED``), durable notifications, model qualifications, risk decisions and repair fingerprints.

Both decision tables are append-only. Every insert is also written to the hash-chained ``audit_event`` stream, which
makes ordinary edits detectable; it is not tamper-proof against someone controlling the same OS account.
"""

from __future__ import annotations

HUMAN_DECISION_TYPES = (
    "HUMAN_APPROVAL",            # the Use Case and Technical Design approvals only
    "HUMAN_REVIEW",              # disposition of an escalated risk, test-quality or ambiguity item
    "PLANNER_APPROVAL",          # manual mode
    "EXECUTION_START_APPROVAL",  # manual mode
    "LOT_REVIEW_APPROVAL",       # manual mode
    "MERGE_APPROVAL",
    "DEPLOY_APPROVAL",
    "DEPENDENCY_APPROVAL",
    "EXCEPTION_APPROVAL",
    "FEATURE_COMPLETION",
    "QUALIFICATION_SIGNOFF",
    "RESEARCH_DECISION",         # a Research Dossier revision: approve, reject or request changes (schema 21)
)
SYSTEM_DECISION_TYPES = ("PLAN_EXECUTION_READY", "LOT_RELEASE", "AUTOMATION_HOLD", "AUTOMATION_BLOCK")
HUMAN_SOURCES = ("CLI", "TUI", "DESKTOP", "TEST", "CHAT")  # CHAT: answered on a decision form in the session's chat (schema 27)
SYSTEM_ACTOR_NAME = "DRIDH-AUTO"
SYSTEM_SOURCE_MODULE = "dridh.automation.system_approval"
JOB_STATES = ("QUEUED", "CLAIMED", "RUNNING", "PAUSED", "SUCCEEDED", "FAILED", "CANCELLED", "OUTCOME_UNKNOWN")
QUALIFICATION_STATES = ("PASSED_PENDING_SIGNOFF", "QUALIFIED", "FAILED", "INVALIDATED")
RISK_OUTCOMES = ("AUTO_ELIGIBLE", "HUMAN_REVIEW", "BLOCKED")


def _in(values: tuple[str, ...]) -> str:
    return "(" + ",".join(f"'{value}'" for value in values) + ")"


DECISION_STATEMENTS: tuple[str, ...] = (
    # One row per answered decision form: its id is the form's, so a replayed form is refused for every kind.
    """CREATE TABLE IF NOT EXISTS approval_form_use (
      form_id TEXT PRIMARY KEY,
      workspace_id TEXT NOT NULL,
      kind TEXT NOT NULL,
      subject TEXT NOT NULL,
      answer TEXT NOT NULL,
      reviewer TEXT NOT NULL,
      recorded_at TEXT NOT NULL
    )""",
    # An action a person chose in a chat form (start a run, merge, update, ...): one row per answered form. The form handler
    # queues it; a runner process claims it once (queued -> running) and runs the same command the CLI has, then keeps the
    # result for the card the chat shows. Nothing here can be queued by an agent: only approval.record writes rows.
    """CREATE TABLE IF NOT EXISTS approval_action_job (
      id TEXT PRIMARY KEY,
      workspace_id TEXT NOT NULL,
      form_id TEXT NOT NULL UNIQUE,
      kind TEXT NOT NULL,
      subject TEXT NOT NULL,
      answer TEXT NOT NULL,
      argv_json TEXT NOT NULL,
      reviewer TEXT NOT NULL,
      title TEXT NOT NULL,
      status TEXT NOT NULL CHECK (status IN ('QUEUED','RUNNING','DONE','FAILED')),
      result_json TEXT,
      created_at TEXT NOT NULL,
      started_at TEXT,
      finished_at TEXT
    )""",
    f"""CREATE TABLE IF NOT EXISTS human_decision (
      id TEXT PRIMARY KEY,
      workspace_id TEXT NOT NULL,
      decision_type TEXT NOT NULL CHECK (decision_type IN {_in(HUMAN_DECISION_TYPES)}),
      decision TEXT NOT NULL CHECK (decision IN ('APPROVED','REJECTED','CHANGES_REQUESTED')),
      actor_type TEXT NOT NULL CHECK (actor_type = 'HUMAN'),
      actor_name TEXT NOT NULL CHECK (length(trim(actor_name)) > 0
        AND lower(trim(actor_name)) <> 'dridh-auto' AND lower(trim(actor_name)) NOT LIKE 'dridh-auto/%'),
      source TEXT NOT NULL CHECK (source IN {_in(HUMAN_SOURCES)}),
      feature_id TEXT,
      subject_kind TEXT NOT NULL,
      subject_id TEXT NOT NULL,
      revision_id TEXT,
      content_sha256 TEXT,
      reason TEXT NOT NULL DEFAULT '',
      created_at TEXT NOT NULL,
      CHECK (decision_type <> 'HUMAN_APPROVAL' OR (subject_kind IN ('USE_CASE','TECHNICAL_DESIGN')
             AND revision_id IS NOT NULL AND content_sha256 IS NOT NULL)),
      CHECK (decision_type <> 'RESEARCH_DECISION' OR (subject_kind = 'RESEARCH_DOSSIER'
             AND revision_id IS NOT NULL AND content_sha256 IS NOT NULL))
    )""",
    "CREATE INDEX IF NOT EXISTS human_decision_subject ON human_decision(workspace_id, subject_kind, subject_id)",
    "CREATE TRIGGER IF NOT EXISTS human_decision_no_update BEFORE UPDATE ON human_decision BEGIN SELECT RAISE(ABORT,'human decisions are immutable'); END",
    "CREATE TRIGGER IF NOT EXISTS human_decision_no_delete BEFORE DELETE ON human_decision BEGIN SELECT RAISE(ABORT,'human decisions are immutable'); END",
    f"""CREATE TABLE IF NOT EXISTS system_decision (
      id TEXT PRIMARY KEY,
      workspace_id TEXT NOT NULL,
      decision_type TEXT NOT NULL CHECK (decision_type IN {_in(SYSTEM_DECISION_TYPES)}),
      actor_type TEXT NOT NULL CHECK (actor_type = 'SYSTEM'),
      actor_name TEXT NOT NULL CHECK (actor_name = '{SYSTEM_ACTOR_NAME}'),
      provenance_marker TEXT NOT NULL CHECK (provenance_marker = '{SYSTEM_ACTOR_NAME}/SYSTEM/' || decision_type),
      source_module TEXT NOT NULL CHECK (source_module = '{SYSTEM_SOURCE_MODULE}'),
      feature_id TEXT NOT NULL,
      subject_kind TEXT NOT NULL,
      subject_id TEXT NOT NULL,
      policy_version TEXT NOT NULL CHECK (length(policy_version) > 0),
      contract_digest TEXT NOT NULL CHECK (length(contract_digest) = 64),
      evidence_digest TEXT NOT NULL CHECK (length(evidence_digest) = 64),
      evidence_json TEXT NOT NULL,
      idempotency_key TEXT NOT NULL,
      outcome TEXT NOT NULL,
      created_at TEXT NOT NULL,
      UNIQUE (workspace_id, idempotency_key)
    )""",
    "CREATE TRIGGER IF NOT EXISTS system_decision_no_update BEFORE UPDATE ON system_decision BEGIN SELECT RAISE(ABORT,'system decisions are immutable'); END",
    "CREATE TRIGGER IF NOT EXISTS system_decision_no_delete BEFORE DELETE ON system_decision BEGIN SELECT RAISE(ABORT,'system decisions are immutable'); END",
    f"""CREATE TABLE IF NOT EXISTS automation_job (
      id TEXT PRIMARY KEY,
      workspace_id TEXT NOT NULL,
      feature_id TEXT NOT NULL,
      kind TEXT NOT NULL,
      idempotency_key TEXT NOT NULL,
      status TEXT NOT NULL CHECK (status IN {_in(JOB_STATES)}),
      attempt INTEGER NOT NULL DEFAULT 0 CHECK (attempt >= 0),
      max_attempts INTEGER NOT NULL DEFAULT 3 CHECK (max_attempts >= 1),
      lease_owner TEXT,
      lease_expires_at TEXT,
      payload TEXT NOT NULL DEFAULT '{{}}',
      last_error TEXT,
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL,
      UNIQUE (workspace_id, idempotency_key)
    )""",
    "CREATE INDEX IF NOT EXISTS automation_job_status ON automation_job(workspace_id, status)",
    """CREATE TABLE IF NOT EXISTS automation_event (
      seq INTEGER PRIMARY KEY AUTOINCREMENT,
      event_id TEXT NOT NULL UNIQUE,
      workspace_id TEXT NOT NULL,
      feature_id TEXT,
      kind TEXT NOT NULL,
      idempotency_key TEXT,
      payload TEXT NOT NULL,
      created_at TEXT NOT NULL,
      handled_at TEXT,
      UNIQUE (workspace_id, idempotency_key)
    )""",
    """CREATE TABLE IF NOT EXISTS notification (
      id TEXT PRIMARY KEY,
      workspace_id TEXT NOT NULL,
      feature_id TEXT,
      severity TEXT NOT NULL CHECK (severity IN ('INFO','ACTION_REQUIRED','WARNING','ERROR')),
      kind TEXT NOT NULL,
      title TEXT NOT NULL,
      message TEXT NOT NULL,
      details TEXT NOT NULL DEFAULT '{}',
      idempotency_key TEXT,
      created_at TEXT NOT NULL,
      acknowledged_at TEXT,
      os_delivery TEXT NOT NULL DEFAULT 'PENDING' CHECK (os_delivery IN ('PENDING','DELIVERED','UNAVAILABLE','FAILED')),
      os_attempts INTEGER NOT NULL DEFAULT 0,
      UNIQUE (workspace_id, idempotency_key)
    )""",
    f"""CREATE TABLE IF NOT EXISTS automation_qualification (
      id TEXT PRIMARY KEY,
      workspace_id TEXT NOT NULL,
      kind TEXT NOT NULL CHECK (kind = 'LOCAL'),
      status TEXT NOT NULL CHECK (status IN {_in(QUALIFICATION_STATES)}),
      fingerprint TEXT NOT NULL,
      fingerprint_json TEXT NOT NULL,
      report_digest TEXT NOT NULL,
      report_json TEXT NOT NULL,
      signoff_decision_id TEXT REFERENCES human_decision(id),
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL,
      CHECK (status <> 'QUALIFIED' OR signoff_decision_id IS NOT NULL)
    )""",
    f"""CREATE TABLE IF NOT EXISTS risk_decision (
      id TEXT PRIMARY KEY,
      workspace_id TEXT NOT NULL,
      feature_id TEXT NOT NULL,
      subject_kind TEXT NOT NULL,
      subject_id TEXT NOT NULL,
      policy_version TEXT NOT NULL,
      outcome TEXT NOT NULL CHECK (outcome IN {_in(RISK_OUTCOMES)}),
      matched_rules TEXT NOT NULL,
      evidence_json TEXT NOT NULL,
      created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS repair_fingerprint (
      id TEXT PRIMARY KEY,
      workspace_id TEXT NOT NULL,
      run_id TEXT NOT NULL,
      story_id TEXT NOT NULL,
      attempt INTEGER NOT NULL,
      fingerprint TEXT NOT NULL,
      diff_digest TEXT NOT NULL,
      verdict TEXT NOT NULL CHECK (verdict IN ('CONTINUE','REPEATED_FAILURE','NO_PROGRESS','PASSED','INFRASTRUCTURE')),
      created_at TEXT NOT NULL,
      UNIQUE (workspace_id, run_id, story_id, attempt)
    )""",
)
