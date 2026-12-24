"""Every action only a person may take, in one place.

Each entry names the kind of decision or action, the command-line commands that are the same action (the CLI stays as an
alternative, and goes through the same domain functions), and where a person can do it inside OpenCode today: ``chat`` (a
form Dridh posts, which works in every app including the phone's), or ``pending`` (not yet: the command is still the only way,
and the coverage test lists it so it cannot be forgotten). The panels and the chat read this list; the coverage test
(tests/unit/test_action_registry.py) fails when a command that needs a person has no entry here.

Exempt, each for one reason: ``install`` and ``upgrade`` run before the plugin exists, ``bridge`` and ``start`` are internal.
"""

from __future__ import annotations

from dataclasses import dataclass

CHAT, PENDING, AGENT = "chat", "pending", "agent"


@dataclass(frozen=True)
class Action:
    kind: str                      # the decision kind (research.plan, document.use_cases, ...) or an action name
    commands: tuple[str, ...]      # the CLI commands that are this action, as `dridh <group> <command>`
    where: str                     # CHAT, PENDING, or AGENT (read-only: the agents read it with their tools, nothing to decide)
    title: str                     # what a person reads
    note: str = ""                 # for PENDING: what is missing


ACTIONS: tuple[Action, ...] = (
    # ---- research (decisions the chat already carries)
    Action("research.plan", ("research agree", "research change"), CHAT, "Agree the research plan, or ask for a change"),
    Action("research.dossier", ("research approve", "research reject", "research request-changes"), CHAT, "Decide on a research dossier"),
    Action("research.budget", ("research budget", "research continue"), CHAT, "Raise a paused limit and continue"),
    Action("research.comparison", ("research confirm",), CHAT, "Confirm a comparison (one proposed with the plan is confirmed by agreeing the plan)"),
    Action("research.cancel", ("research cancel",), CHAT, "Cancel research before it starts (on the plan's form)"),
    Action("research.stop", ("research stop", "research resume", "research close"), CHAT, "Stop, resume or close a session (/dridh-actions)"),
    Action("research.prune", ("research prune",), CHAT, "Remove old captures never cited (/dridh-actions, when there are any)"),
    Action("research.owner", ("research owner",), CHAT, "Record who owns a web domain (/dridh-actions)"),
    Action("research.accept", ("research accept",), CHAT, "Accept findings of an approved dossier for a feature (/dridh-actions)"),
    # ---- documents: the card, the checklist on one page, then Approve, Request changes or Reject
    Action("document.use_cases", ("ideator approve",), CHAT, "Approve the use cases"),
    Action("document.design", ("designer approve",), CHAT, "Approve the technical design"),
    Action("document.plan", ("planner approve",), CHAT, "Approve the plan"),
    Action("document.review", ("reviews approve", "reviews reject", "reviews checklist"), CHAT, "Tick a review's checklist, then approve or reject"),
    Action("document.comment", ("reviews comment",), CHAT, "Comment on a review (\"Add a comment\" on the document's form)"),
    Action("document.open_review", ("planner review",), CHAT, "Open the plan's review (it waits for you once the plan is generated)"),
    Action("planning.evidence", ("planning evidence-list",), AGENT,
           "List recorded test evidence: read-only; the lot's card shows each story's evidence and the agents read it with their tools"),
    # ---- execution and delivery
    Action("execute.run", ("execute start", "execute pause", "execute resume", "execute stop"), CHAT,
           "Start a run (it waits for you when the plan is approved); pause, resume or stop it from /dridh-actions"),
    Action("execute.lot", ("execute review", "execute discard"), CHAT,
           "Review a lot (it waits for you, with each story's evidence); discard a story's work from /dridh-actions"),
    Action("execute.combine", ("execute combine",), CHAT, "Put the finished stories together and test them as one program (it waits for you when that failed)"),
    Action("feature.handover", ("execute hand-over",), CHAT, "Put the finished program in your folder (it waits for you in delivery review)"),
    Action("deliver.run", ("deliver run", "deliver merge"), CHAT, "Deliver a run and merge its pull requests in order, from /dridh-actions"),
    Action("feature.complete", ("feature complete",), CHAT, "Complete a feature (it waits for you in delivery review)"),
    # ---- automation, ledger, quality
    Action("automation.signoff", ("automation signoff", "automation dependency"), CHAT,
           "Sign off a passing qualification, or decide a dependency change (each waits for you)"),
    Action("automation.control", ("automation pause", "automation resume", "automation stop"), CHAT,
           "Pause, resume or stop automation for a feature (/dridh-actions)"),
    Action("ledger.decision", ("ledger approve", "ledger reject"), CHAT, "Approve or reject a deviation (each waits for you)"),
    Action("quality.exception", ("quality accept",), CHAT, "Accept an engineering finding until a date (/dridh-actions)"),
    # ---- workspace and repositories
    Action("workspace.recreate", ("workspace recreate", "workspace relocate", "recovery migration"), CHAT,
           "Rebuild or move a workspace, or finish an interrupted upgrade (it waits for you when the workspace cannot open)"),
    Action("repo.change", ("repo add", "repo clone"), CHAT, "List another repository, or clone a missing one (/dridh-actions)"),
    # ---- Jev, search, updates, settings
    Action("jev.setup", ("jev setup", "jev add", "jev use", "jev remove"), CHAT,
           "Add, switch or remove the evaluator (/dridh-actions; its key on OpenCode's key screen)"),
    Action("jev.key", ("jev key",), CHAT, "Set the evaluator's key, on OpenCode's own key screen (never a chat form)"),
    Action("search.setup", ("searxng install", "searxng start", "searxng stop"), CHAT, "Prepare, start or stop web search (/dridh-actions)"),
    Action("update.run", ("update", "update off", "update on", "update rollback"), CHAT,
           "Update Dridh, switch automatic updates off or on, or roll back (/dridh-actions; then /reload)"),
    Action("settings.edit", ("config edit", "config set"), CHAT,
           "Change a setting (/dridh-actions: checked by the same rules as the file; never a key)"),
)

# Commands that need no entry, each for one reason.
EXEMPT: dict[str, str] = {
    "install": "runs before the plugin exists: the one step that needs a shell",
    "upgrade": "bootstrap: replaces Dridh itself, before the plugin it would run in",
    "bridge": "internal: the plugin's own process, never typed by a person",
    "start": "internal: starts Dridh's services for the plugin",
    "ideator start": "starts a session and reads the OS user name; it decides nothing (the agent runs it)",
    "searxng watch": "internal: Dridh runs it beside its SearXNG, to stop it once idle",
}


def commands() -> dict[str, Action]:
    """Every command the registry knows, mapped to its action."""
    return {command: action for action in ACTIONS for command in action.commands}


def not_yet() -> list[str]:
    """The commands a person still needs a terminal for."""
    return sorted(command for action in ACTIONS if action.where == PENDING for command in action.commands)
