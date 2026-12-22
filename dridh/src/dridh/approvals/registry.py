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

CHAT, PENDING = "chat", "pending"


@dataclass(frozen=True)
class Action:
    kind: str                      # the decision kind (research.plan, document.use_cases, ...) or an action name
    commands: tuple[str, ...]      # the CLI commands that are this action, as `dridh <group> <command>`
    where: str                     # CHAT or PENDING
    title: str                     # what a person reads
    note: str = ""                 # for PENDING: what is missing


ACTIONS: tuple[Action, ...] = (
    # ---- research (decisions the chat already carries)
    Action("research.plan", ("research agree", "research change"), CHAT, "Agree the research plan, or ask for a change"),
    Action("research.dossier", ("research approve", "research reject", "research request-changes"), CHAT, "Decide on a research dossier"),
    Action("research.budget", ("research budget", "research continue"), CHAT, "Raise a paused limit and continue"),
    Action("research.comparison", ("research confirm",), CHAT, "Confirm a comparison (proposed with the plan: agreeing the plan confirms it)",
           "a comparison defined later, apart from a plan, has no form yet"),
    Action("research.cancel", ("research cancel",), PENDING, "Cancel research", "no form yet"),
    Action("research.stop", ("research stop", "research resume", "research close"), PENDING, "Stop, resume or close a session", "no form yet"),
    Action("research.prune", ("research prune",), PENDING, "Prune old research files", "no form yet"),
    Action("research.owner", ("research owner",), PENDING, "Name the owner of a research domain", "no form yet"),
    Action("research.accept", ("research accept",), PENDING, "Accept findings for hand-off", "no form yet"),
    # ---- documents: the card, the checklist on one page, then Approve, Request changes or Reject
    Action("document.use_cases", ("ideator approve",), CHAT, "Approve the use cases"),
    Action("document.design", ("designer approve",), CHAT, "Approve the technical design"),
    Action("document.plan", ("planner approve",), CHAT, "Approve the plan"),
    Action("document.review", ("reviews approve", "reviews reject", "reviews checklist"), CHAT, "Tick a review's checklist, then approve or reject"),
    Action("document.extras", ("reviews comment", "planning evidence-list", "planner review"), PENDING,
           "Comment on a review, list planning evidence, run the plan's pre-review", "no form yet"),
    # ---- execution and delivery
    Action("execute.run", ("execute start", "execute pause", "execute resume", "execute stop"), CHAT,
           "Start a run (it waits for you when the plan is approved); pause, resume or stop it from /dridh-actions"),
    Action("execute.lot", ("execute review", "execute discard"), CHAT,
           "Review a lot (it waits for you, with each story's evidence); discard a story's work from /dridh-actions"),
    Action("deliver.run", ("deliver run", "deliver merge"), CHAT, "Deliver a run and merge its pull requests in order, from /dridh-actions"),
    Action("feature.complete", ("feature complete",), CHAT, "Complete a feature (it waits for you in delivery review)"),
    # ---- automation, ledger, quality
    Action("automation.signoff", ("automation signoff", "automation dependency", "automation pause", "automation resume", "automation stop"),
           PENDING, "Sign off, or pause and resume automation", "no form yet"),
    Action("ledger.decision", ("ledger approve", "ledger reject"), PENDING, "Approve or reject a deviation", "no form yet"),
    Action("quality.exception", ("quality accept",), PENDING, "Accept an engineering exception", "no form yet"),
    # ---- workspace and repositories
    Action("workspace.recreate", ("workspace recreate", "workspace relocate", "recovery migration"), PENDING,
           "Recreate or move a workspace, or migrate it", "no form yet"),
    Action("repo.change", ("repo add", "repo clone"), PENDING, "Add or clone a repository", "no form yet"),
    # ---- Jev, search, updates, settings
    Action("jev.setup", ("jev setup", "jev add", "jev use", "jev remove"), PENDING, "Choose, add or switch the evaluator", "no form yet"),
    Action("jev.key", ("jev key",), CHAT, "Set the evaluator's key, on OpenCode's own key screen (never a chat form)"),
    Action("search.setup", ("searxng install", "searxng start", "searxng stop", "searxng watch"), PENDING, "Prepare, start or stop web search", "no form yet"),
    Action("update.run", ("update", "update off", "update on", "update rollback"), PENDING, "Update Dridh, switch updates off or on, or roll back", "no form yet"),
    Action("settings.edit", ("config edit",), PENDING, "Change a setting", "no form yet"),
)

# Commands that need no entry, each for one reason.
EXEMPT: dict[str, str] = {
    "install": "runs before the plugin exists: the one step that needs a shell",
    "upgrade": "bootstrap: replaces Dridh itself, before the plugin it would run in",
    "bridge": "internal: the plugin's own process, never typed by a person",
    "start": "internal: starts Dridh's services for the plugin",
    "ideator start": "starts a session and reads the OS user name; it decides nothing (the agent runs it)",
}


def commands() -> dict[str, Action]:
    """Every command the registry knows, mapped to its action."""
    return {command: action for action in ACTIONS for command in action.commands}


def not_yet() -> list[str]:
    """The commands a person still needs a terminal for."""
    return sorted(command for action in ACTIONS if action.where == PENDING for command in action.commands)
