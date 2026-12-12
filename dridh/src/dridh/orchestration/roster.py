"""The shipped agent roster, the Executor's result contract and story path ownership."""

from __future__ import annotations

import re
from dataclasses import dataclass

from dridh.common.errors import DridhError, ErrorCode
from dridh.orchestration.output import extract_json_object


@dataclass(frozen=True)
class AgentProfile:
    id: str
    role: str
    mode: str
    purpose: str


ROSTER: tuple[AgentProfile, ...] = (
    AgentProfile("dridh/coordinator", "Coordinator", "primary", "Drives a feature through the lifecycle with bridge operations and reports progress."),
    AgentProfile("dridh/planner", "Planner", "subagent", "Coordinates approved-design decomposition, central/component/test plans and the validated story DAG."),
    AgentProfile("dridh/ideator", "Ideator", "subagent", "Guides resumable requirements discovery and coordinates the Use Case review gate."),
    AgentProfile("dridh/workers/ideator-inquirer", "Ideator Inquirer", "subagent", "Summarises captured requirements and identifies unresolved discovery gaps."),
    AgentProfile("dridh/workers/ideator-doc-generator", "Ideator Document Generator", "subagent", "Proposes a structured Use Case model from the persisted discovery record."),
    AgentProfile("dridh/workers/ideator-handoff", "Ideator Handoff", "subagent", "Checks semantic coverage and prepares the human review handoff."),
    AgentProfile("dridh/technical-designer", "Technical Designer", "subagent", "Runs approved-baseline technical inquiry, generates TDDs and prepares human review."),
    AgentProfile("dridh/workers/designer-inquirer", "Technical Inquirer", "subagent", "Analyses approved Use Cases and evidence, identifies technical gaps and structures inquiry."),
    AgentProfile("dridh/workers/designer-doc-generator", "TDD Document Generator", "subagent", "Proposes TDD sections, components, feature decisions and full Use Case/flow traceability."),
    AgentProfile("dridh/workers/designer-handoff", "Designer Handoff", "subagent", "Checks TDD coverage and prepares the human review checklist."),
    AgentProfile("dridh/workers/planner-indexer", "Central Plan Indexer", "subagent", "Maps approved Use Cases and TDD components into a traceable story DAG."),
    AgentProfile("dridh/workers/planner-component", "Component Planner", "subagent", "Produces component boundaries, story ownership and component-level plan details."),
    AgentProfile("dridh/workers/planner-testing", "Testing Planner", "subagent", "Produces Table 15 test phases using real dependencies and justified fallback modes only."),
    AgentProfile("dridh/workers/code-summarizer", "Code Summarizer", "subagent", "Writes one-sentence summaries of code with few doc comments for the code index; run only by `dridh code summarize`."),
    AgentProfile("dridh/researcher", "Researcher", "subagent", "Investigates a question with evidence Dridh captures, records checked findings and writes a Research Dossier; read-only."),
    AgentProfile("dridh/reporter", "Report Writer", "subagent", "Writes the readable research report from one recorded dossier revision; adds no facts, sees only the dossier."),
    AgentProfile("dridh/executor", "Executor", "subagent", "Implements one story of a human-approved plan inside its own worktree. Started only by the run controller, never by an agent."),
)
PROFILES = {profile.id: profile for profile in ROSTER}
COORDINATOR = "dridh/coordinator"
PLANNER = "dridh/planner"
WORKER_RESULT_STATUSES = frozenset({"DONE", "BLOCKED"})


@dataclass(frozen=True)
class WorkerResult:
    status: str
    summary: str
    files_changed: tuple[str, ...]


def parse_worker_result(text: str) -> WorkerResult:
    document = extract_json_object(text)
    if document is None:
        raise DridhError(
            ErrorCode.WORKER_FAILED,
            "The worker reply contains no result object.",
            recovery="Retry the task. The worker must reply with the documented JSON result.",
        )
    status = document.get("status")
    if status not in WORKER_RESULT_STATUSES:
        raise DridhError(ErrorCode.WORKER_FAILED, "The worker result has an invalid status.", details=(str(status),))
    summary = document.get("summary")
    files = document.get("files_changed", [])
    if not isinstance(summary, str) or not isinstance(files, list) or not all(isinstance(item, str) for item in files):
        raise DridhError(ErrorCode.WORKER_FAILED, "The worker result fields have the wrong types.")
    return WorkerResult(status=str(status), summary=summary[:500], files_changed=tuple(files))


def _relative(path: str) -> str:
    """Drop leading "./" segments only. ``lstrip("./")`` would also eat the dot of ``.github`` or ``.gitignore``."""
    text = path.replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text.lstrip("/")


_GLOB = re.compile(r"[*?]")


def glob_regex(pattern: str) -> re.Pattern[str]:
    """A project-relative glob as a regular expression: ``**`` spans directories, ``*`` and ``?`` stay within one, every
    other character is literal (so a path such as ``app/[id]/page.tsx`` matches itself). A match also owns everything
    under it, as a directory entry does."""
    out, index = [], 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            out.append("(?:.*/)?")
            index += 3
        elif pattern.startswith("**", index):
            out.append(".*")
            index += 2
        elif pattern[index] == "*":
            out.append("[^/]*")
            index += 1
        elif pattern[index] == "?":
            out.append("[^/]")
            index += 1
        else:
            out.append(re.escape(pattern[index]))
            index += 1
    return re.compile("".join(out) + "(?:/.*)?")


def owns(entry: str, path: str) -> bool:
    """Whether the ownership ``entry`` (a path, a directory or a glob) covers the changed ``path``."""
    prefix = _relative(entry).rstrip("/")
    normalised = _relative(path)
    if normalised == prefix or normalised.startswith(prefix + "/"):
        return True
    return bool(_GLOB.search(prefix)) and glob_regex(prefix).fullmatch(normalised) is not None


def paths_within(allowed: tuple[str, ...], changed: tuple[str, ...]) -> list[str]:
    """Return the changed paths that no allowed entry (path, directory or glob) covers."""

    return [item for item in changed if not any(owns(entry, item) for entry in allowed)]
