"""Actions a person takes, as chat decisions: everything the command line asks a person for, inside OpenCode.

Two sorts:

* **waiting**: Dridh needs the person now (a lot to review, a run to start, a feature to complete). It is posted in the chat by
  itself, like the research and document decisions.
* **offers**: something the person may choose at any time (pause a running run, merge, update Dridh). `/dridh-actions` lists
  them; choosing one posts its decision form.

Either way the answer is recorded by the form handler (approval.record, with its secret, never an agent), queued as a job
(``approvals.jobs``) and run once by the same command the CLI has, with its "Proceed? [y/N]" already answered by the form.
Each action names the command line it runs, so the CLI and the chat can never do different things.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from dridh.approvals.decisions import Answer, Decision

ActionList = Callable[[Any, dict[str, Any]], list[Decision]]


@dataclass(frozen=True)
class Spec:
    kind: str
    waiting: ActionList | None = None    # decisions Dridh posts by itself
    offers: ActionList | None = None     # what /dridh-actions lists
    long: bool = False                   # runs for minutes (a run, a delivery): a progress card, then a result card


def _input(key: str, kind: str, title: str, **extra: Any) -> dict[str, Any]:
    """One field of a follow-up form (the chat asks it on a page of its own after the choice). The apps show a field's
    explanation in place of its title, so an explanation always starts with the title: the page still says what it asks."""
    if extra.get("description") and not str(extra["description"]).startswith(title):
        extra["description"] = f"{title.rstrip('?:.')}: {extra['description']}"
    return {"key": key, "type": kind, "title": title, "required": True, **extra}


def _reason(title: str) -> list[dict[str, Any]]:
    return [_input("reason", "string", title)]


def _feature(state: dict[str, Any]) -> dict[str, Any] | None:
    return state.get("feature") if isinstance(state.get("feature"), dict) else None


def _runs(state: dict[str, Any]) -> list[dict[str, Any]]:
    return [run for run in state.get("runs") or [] if isinstance(run, dict)]


def _active(state: dict[str, Any]) -> dict[str, Any] | None:
    return next((run for run in reversed(_runs(state)) if run.get("status") in ("RUNNING", "PAUSED")), None)


# --------------------------------------------------------------------------------------------- execution and delivery

def _run_waiting(info: Any, state: dict[str, Any]) -> list[Decision]:
    feature = _feature(state)
    action = state.get("human_action") or {}
    if not feature or feature.get("stage") != "EXECUTION":
        return []
    if action.get("kind") == "execute":  # the plan is approved and no run is active
        from dridh.executor.controller import ExecutionController

        controller = ExecutionController(info)
        missing = controller.first_commit_missing()
        first, label = "", "Start the run"
        if missing:  # every story is built on a commit: said here, not found out when each of them fails
            plan = controller.first_commit_plan()
            label = "Make the first commit and start"
            first = (f"This project has no Git commit yet, and the stories are built on one. Dridh commits the approved documents ({len(plan['files'])} "
                     f"file{'' if len(plan['files']) == 1 else 's'}) as your first commit, under your name.")
            if plan["left_out"]:
                first += (f" Your other files are not committed, so the agents will not see them: {', '.join(plan['left_out'][:5])}"
                          + (f" and {len(plan['left_out']) - 5} more" if len(plan["left_out"]) > 5 else "") + ". Commit them first if they belong to this.")
        return [Decision("execute.run", feature["slug"], f"Start the run for {feature['name']}",
                         detail="\n\n".join(part for part in (first, f"Feature: {feature['name']}", "Executor agents edit only story worktrees; "
                                             "nothing is pushed. The run stops at each checkpoint lot for your verdict.") if part),
                         answers=(Answer("start", label), Answer("not-now", "Not now")),
                         extra={"argv": {"start": ["execute", "start", feature["slug"], "--confirmed-by", "{reviewer}", *(["--first-commit"] if missing else [])]},
                                "long": ["start"]})]
    if action.get("kind") == "combine":
        return [_combine_decision(info, feature, str(action["run_id"]))]
    return []


def _combine_decision(info: Any, feature: dict[str, Any], run_id: str) -> Decision:
    """The stories are built; together they were not tested, or do not work together yet."""
    from dridh.executor.combine import COMBINED, latest

    record = latest(info, COMBINED, run_id)
    said = (f"{record.get('problem') or 'The tests of the whole program fail.'}\n\nTrying again lets an agent repair it once more. What there is so far is on "
            f"the branch {record['branch']}." if record else "Each story passed its own tests. Now they are put together on one branch, and every test runs there.")
    return Decision("execute.combine", run_id, f"{feature['name']}: " + ("the stories do not work together yet" if record else "put the stories together"),
                    detail=said, answers=(Answer("combine", "Try again" if record else "Put them together and test"), Answer("not-now", "Not now")),
                    extra={"argv": {"combine": ["execute", "combine", run_id]}, "long": ["combine"]})


def _run_offers(info: Any, state: dict[str, Any]) -> list[Decision]:
    run = _active(state)
    if run is None:
        return []
    controls = list(run.get("controls") or [])
    labels = {"pause": "Pause the run", "resume": "Resume the run", "stop": "Stop the run for good"}
    answers = tuple(Answer(control, labels[control]) for control in controls if control in labels)
    if not answers:
        return []
    short = run["id"][:8]
    argv = {"pause": ["execute", "pause", run["id"]], "stop": ["execute", "stop", run["id"]],
            "resume": ["execute", "resume", run["id"]]}
    return [Decision("execute.control", run["id"], f"Run {short}: {str(run.get('badge') or run.get('status')).lower()}",
                     detail=f"**Run {short}**\n\n{run.get('explanation') or ''}\n\n{run.get('next') or ''}".strip(),
                     answers=answers, extra={"argv": argv, "long": ["resume"]})]


def _lot_waiting(info: Any, state: dict[str, Any]) -> list[Decision]:
    action = state.get("human_action") or {}
    if action.get("kind") != "lot":
        return []
    run_id, ordinal = str(action["run_id"]), int(action["lot"])
    run = next((item for item in _runs(state) if item.get("id") == run_id), {})
    lot = next((item for item in run.get("lots") or [] if item.get("ordinal") == ordinal), {})
    evidence = _lot_evidence(info, run_id, ordinal)
    failed = lot.get("kind") == "STARVATION"  # stories that could not be built: there is nothing to approve
    detail = ((evidence or f"Stories: {', '.join(lot.get('story_ids') or [])}. Their tests and gates are in the Dridh panel.")
              + ("\n\nNothing else can start without them. Your note goes to the agent, and the run continues." if failed
                 else "\n\nThe verdict applies to the whole lot; the run then continues."))
    rework = Answer("rework", "Try them again, with a note" if failed else "Send it back for rework")
    return [Decision("execute.lot", f"{run_id}#{ordinal}", f"Lot {ordinal}: {len(lot.get('story_ids') or [])} could not be built" if failed
                     else f"Lot {ordinal} is waiting for your verdict", detail=detail,
                     answers=(rework, Answer("not-now", "Not now")) if failed else (Answer("approved", "Approve the lot"), rework),
                     extra={"argv": {"approved": ["execute", "review", run_id, str(ordinal), "--verdict", "approved", "--reviewer", "{reviewer}"],
                                     "rework": ["execute", "review", run_id, str(ordinal), "--verdict", "rework", "--reviewer", "{reviewer}",
                                                "--notes", "{reason}"]},
                            "then": {"approved": ["execute", "resume", run_id], "rework": ["execute", "resume", run_id]},
                            "inputs": {"rework": _reason("What must change? (needed for rework)")},
                            "long": ["approved", "rework"]})]


def _lot_evidence(info: Any, run_id: str, ordinal: int) -> str:
    """Each story: what it is, what its tests said, or why it failed. From Dridh's records."""
    try:
        from dridh.ui.state import lot_view

        view = lot_view(info, run_id, ordinal)
    except Exception:  # noqa: BLE001 - the card still says where to look
        return ""
    lines = []
    for story in view.get("stories") or []:
        name = f"{story.get('story_id')}" + (f" {story['title']}" if story.get("title") else "")
        if story.get("findings"):
            tries = story.get("attempts") or 1
            lines.append(f"- {name}: failed after {tries} {'try' if tries == 1 else 'tries'}. {' '.join(' '.join(str(item) for item in story['findings'][:3]).split())[:300]}")
            continue
        said = story.get("said") or str(story.get("status") or "").lower()
        warned = len(story.get("warnings") or [])
        lines.append(f"- {name}: {said}, {len(story.get('changed_files') or [])} files" + (f", {warned} to look at" if warned else ""))
        lines += [f"  Look at: {' '.join(str(item).split())[:260]}" for item in (story.get("warnings") or [])[:3]]
        if story.get("summary"):
            lines.append(f"  {' '.join(str(story['summary']).split())[:200]}")
    return "\n".join(lines)


def _discard_offers(info: Any, state: dict[str, Any]) -> list[Decision]:
    run = next((item for item in reversed(_runs(state)) if item.get("status") in ("PAUSED", "STOPPED")), None)
    if run is None:
        return []
    from dridh.state.store import StateStore

    with StateStore(info.state_db, info.workspace_id) as store:  # a finished story cannot be discarded, so it is not offered
        open_ones = {row[0] for row in store.read().execute("SELECT story_id FROM story WHERE workspace_id=? AND status NOT IN ('COMPLETED','IN_PROGRESS')",
                                                            (info.workspace_id,))}
    stories = sorted({story for lot in run.get("lots") or [] for story in lot.get("story_ids") or []} & open_ones)
    if not stories:
        return []
    return [Decision("execute.discard", run["id"], f"Discard a story's work in run {run['id'][:8]}",
                     detail="**Discard a story's worktree and branch** so it can start again. Its attempts stay on record.",
                     answers=(Answer("discard", "Choose the story to discard"), Answer("not-now", "Not now")),
                     extra={"argv": {"discard": ["execute", "discard", run["id"], "{story}", "--reviewer", "{reviewer}"]},
                            "inputs": {"discard": [_input("story", "string", "Which story?",
                                                          options=[{"value": story, "label": story} for story in stories])]}})]


def _delivery_offers(info: Any, state: dict[str, Any]) -> list[Decision]:
    delivery = state.get("delivery") or {}
    runs = _runs(state)
    found: list[Decision] = []
    if delivery and runs and runs[-1].get("status") == "COMPLETED":
        run_id = runs[-1]["id"]
        found.append(Decision("deliver.run", run_id, f"Deliver run {run_id[:8]}",
                              detail="**Deliver the approved stories**\n\nDridh pushes each story branch, opens its pull request and waits "
                                     "for the checks (a failing check may get a bounded repair). Nothing is force-pushed and nothing is merged.",
                              answers=(Answer("deliver", "Deliver now"), Answer("not-now", "Not now")),
                              extra={"argv": {"deliver": ["deliver", "run", run_id]}, "long": ["deliver"]}))
    if delivery.get("merge_enabled") and delivery.get("to_merge"):
        run_id = str(delivery["run_id"])
        found.append(Decision("deliver.merge", run_id, f"Merge {delivery['to_merge']} pull request(s) of run {run_id[:8]}",
                              detail=f"**Merge in dependency order**\n\n{delivery['to_merge']} pull request(s) merge on GitHub with "
                                     f"'{delivery.get('merge_method')}', each after the ones it depends on and only with its checks green; the "
                                     "documents pull request merges last. The first problem stops it; nothing is reverted or force-pushed.",
                              answers=(Answer("merge", "Merge them in order"), Answer("not-now", "Not now")),
                              extra={"argv": {"merge": ["deliver", "merge", run_id, "--reviewer", "{reviewer}"]}, "long": ["merge"]}))
    return found


def _delivery_review(info: Any, state: dict[str, Any]) -> list[Decision]:
    """What is left in delivery review, in order: the program in the person's folder first, then completing the feature. The first
    one waits; completing without taking the program is in /dridh-actions."""
    feature = _feature(state)
    if not feature or feature.get("stage") != "DELIVERY_REVIEW":
        return []
    from dridh.executor.combine import view

    program = view(info, feature["id"])
    record = (program or {}).get("record") or {}
    tests = "; ".join(str((item.get("tests") or {}).get("said") or "") for item in record.get("repositories") or [] if item.get("tests"))
    where = ""
    found: list[Decision] = []
    if program and program["handed_over"]:
        where = "The program is in your folder, on the branch " + ", ".join(sorted({item["branch"] for item in program["handed_over"]["repositories"]})) + "."
    elif program and program["passed"]:
        where = f"The program is on the branch {record['branch']}. It is not in your folder yet."
        found.append(Decision("feature.handover", feature["slug"], f"Put {feature['name']} in your folder",
                              detail=f"It is built, and all stories work together ({tests or 'every test passes'}).\n\nThis merges them into the branch you have checked out. Your own "
                                     "uncommitted changes are never overwritten, and nothing is pushed.",
                              answers=(Answer("put", "Put the program in my folder"), Answer("not-now", "Not now")),
                              extra={"argv": {"put": ["execute", "hand-over", program["run_id"], "--reviewer", "{reviewer}"]}}))
    found.append(Decision("feature.complete", feature["slug"], f"Complete {feature['name']}",
                          detail="\n\n".join(part for part in (where, f"Completing {feature['name']} is recorded under your name.") if part),
                          answers=(Answer("complete", "Complete the feature"), Answer("not-now", "Not now")),
                          extra={"argv": {"complete": ["feature", "complete", feature["slug"], "--reviewer", "{reviewer}"]}}))
    return found


# --------------------------------------------------------------------------------------------- research and reviews

def _sessions(state: dict[str, Any]) -> list[dict[str, Any]]:
    return [item for item in (state.get("research") or {}).get("sessions") or [] if isinstance(item, dict)]


def _research_offers(info: Any, state: dict[str, Any]) -> list[Decision]:
    """Stop, resume or close a research session. Resuming hands it back to the Researcher. One that reached a limit cannot
    go on until the limit is raised, which has its own form."""
    found = []
    for session in _sessions(state):
        sid, current = str(session.get("session_id")), str(session.get("state") or "")
        answers, argv = [], {}
        if current == "OPEN":
            answers.append(Answer("stop", "Stop it now"))
            argv["stop"] = ["research", "stop", sid]
        reached = (session.get("budget_shown") or {}).get("cause") == "limit reached"
        if current == "PAUSED" and not reached:
            answers.append(Answer("resume", "Resume it where it stopped"))
            argv["resume"] = ["research", "continue", sid]
        if current == "OPEN" and not session.get("running"):  # open with nobody at work: the last turn failed or ended early
            answers.insert(0, Answer("resume", "Continue it now"))
            argv["resume"] = ["research", "continue", sid]
        if current in ("BRIEFING", "OPEN", "PAUSED"):
            answers.append(Answer("close", "Close it for good"))
            argv["close"] = ["research", "close", sid, "--yes"]
        if answers:
            verbs = " or ".join(a.label.split()[0].lower() for a in answers)
            found.append(Decision("research.control", sid, f"{verbs[0].upper()}{verbs[1:]} research {sid}",
                                  detail=f"**{sid}**\n\n{session.get('question') or session.get('title') or ''}\n\n"
                                         + ("It stopped at a limit: raise it on its own form in this chat (/dridh-decisions shows it).\n\n"
                                            if current == "PAUSED" and reached else "")
                                         + "Closing is final: the session becomes read-only and cannot be resumed.",
                                  answers=(*answers, Answer(NOT_NOW, "Not now")),
                                  extra={"argv": argv, "continues": f"Continue {sid}: hand the same session to the Researcher now."}))
    return found


def _prune_offers(info: Any, state: dict[str, Any]) -> list[Decision]:
    from dridh.research import findings
    from dridh.state.store import StateStore

    with StateStore(info.state_db, info.workspace_id) as store:
        candidates = findings.prune_candidates(store.read())
    if not candidates:
        return []
    return [Decision("research.prune", "captures", f"Remove {len(candidates)} old capture(s) never cited",
                     detail=f"**Remove old captures**\n\n{len(candidates)} capture(s) were never cited by a finding, and their sessions "
                            "closed over 30 days ago. Their stored text is removed; the evidence records stay.",
                     answers=(Answer("prune", "Remove them"), Answer(NOT_NOW, "Not now")), extra={"argv": {"prune": ["research", "prune"]}})]


def _owner_offers(info: Any, state: dict[str, Any]) -> list[Decision]:
    if not _sessions(state):
        return []
    return [Decision("research.owner", "domain", "Record who owns a web domain",
                     detail="**Who owns a publisher's domain**\n\nSo Dridh can tell independent web sources apart: two sites run by the "
                            "same organisation do not corroborate each other.",
                     answers=(Answer("record", "Record an owner"), Answer(NOT_NOW, "Not now")),
                     extra={"argv": {"record": ["research", "owner", "{domain}", "{owner}", "--basis", "{basis}", "--detail", "{detail?}"]},
                            "inputs": {"record": [_input("domain", "string", "The domain, e.g. vendor.example"),
                                                  _input("owner", "string", "The organisation that owns it"),
                                                  _input("basis", "string", "How do you know?",
                                                         options=[{"value": "person", "label": "I confirm it myself"},
                                                                  {"value": "legal_notice", "label": "Its legal notice says so"}]),
                                                  {**_input("detail", "string", "Where it says so, e.g. the legal notice's address (optional)"),
                                                   "required": False}]}})]


def _accept_offers(info: Any, state: dict[str, Any]) -> list[Decision]:
    """Accept findings of an approved dossier as proposed context for a feature (the person still confirms each answer there)."""
    found = []
    for session in _sessions(state):
        dossier = session.get("dossier") or {}
        if dossier.get("status") != "APPROVED" or not dossier.get("revision"):
            continue
        try:
            from dridh.research import dossier as dossiers
            from dridh.state.store import StateStore

            with StateStore(info.state_db, info.workspace_id) as store:
                body = dossiers.dossier_json(store.read(), session["session_id"], int(dossier["revision"]))
        except Exception:  # noqa: BLE001
            continue
        options = [{"value": str(item["finding_id"]), "label": f"{item['finding_id']}: {str(item.get('claim') or '')[:70]}"}
                   for item in body.get("findings") or [] if item.get("finding_id") and not item.get("withdrawn")]
        if not options:
            continue
        sid = session["session_id"]
        found.append(Decision("research.accept", sid, f"Accept findings of {sid} for a feature",
                              detail=f"**Accept findings of {sid}**\n\nAccepted findings become proposed context for the Ideator and the "
                                     "Technical Designer; you still confirm each answer there.",
                              answers=(Answer("accept", "Choose the findings"), Answer(NOT_NOW, "Not now")),
                              extra={"argv": {"accept": ["research", "accept", sid, "{findings*}", "--reviewer", "{reviewer}"]},
                                     "inputs": {"accept": [_input("findings", "multiselect", "Which findings?", minItems=1,
                                                                  maxItems=len(options), options=options)]}}))
    return found


def _plan_review_waiting(info: Any, state: dict[str, Any]) -> list[Decision]:
    """The plan is generated and its review not opened yet: opening it is one click (then its checklist and approval follow)."""
    feature = _feature(state)
    plan = ((state.get("documents") or {}).get("plan") or {}) if feature else {}
    if not plan or plan.get("review") is not None or not plan.get("session_id") or not plan.get("document"):
        return []
    sid = str(plan["session_id"])
    return [Decision("document.open_review", sid, "The plan is ready for review",
                     detail=f"**The plan is ready for review**\n\nDocument: {plan.get('document')}\n\nOpening the review shows its checklist; "
                            "you tick it and approve the plan in the form that follows.",
                     answers=(Answer("open", "Open the review"), Answer(NOT_NOW, "Not now")),
                     extra={"argv": {"open": ["planner", "review", sid]}})]


# --------------------------------------------------------------------------------------------- search, updates, settings

def _search_offers(info: Any, state: dict[str, Any]) -> list[Decision]:
    item = next((entry for entry in (state.get("status") or {}).get("items") or [] if entry.get("id") == "search"), {})
    return [Decision("search.setup", "searxng", "Dridh's web search",
                     detail=f"**Dridh's web search (SearXNG)**\n\n{item.get('reason') or ''}\n\nPreparing downloads it once (with Docker, or "
                            "natively without it); it then starts by itself for each web search and stops after 30 idle minutes.".strip(),
                     answers=(Answer("prepare", "Prepare it (with Docker)"), Answer("prepare-native", "Prepare it without Docker"),
                              Answer("start", "Start it now"), Answer("stop", "Stop it"), Answer(NOT_NOW, "Not now")),
                     extra={"argv": {"prepare": ["searxng", "install"], "prepare-native": ["searxng", "install", "--native"],
                                     "start": ["searxng", "start"], "stop": ["searxng", "stop"]},
                            "long": ["prepare", "prepare-native", "start"]})]


def _update_offers(info: Any, state: dict[str, Any]) -> list[Decision]:
    from dridh import updates

    now = updates.status()
    answers = [Answer("update", "Update Dridh now (a safe release only)"),
               Answer("update-anyway", "Update even if it must migrate my projects (backed up first)")]
    argv: dict[str, list[str]] = {"update": ["update"], "update-anyway": ["update", "--yes"]}
    if now.get("automatic"):
        answers.append(Answer("off", "Stop automatic updates"))
        argv["off"] = ["update", "off"]
    else:
        answers.append(Answer("on", "Turn automatic updates back on"))
        argv["on"] = ["update", "on"]
    if now.get("previous") and now["previous"] != now.get("version"):
        answers.append(Answer("rollback", f"Go back to {now['previous']}"))
        argv["rollback"] = ["update", "rollback", "--yes"]
    # an older release than this one is no update (a release candidate is ahead of the last release)
    latest = f" The last check found {now['latest']}." if now.get("latest") and updates.newer(str(now["latest"]), str(now.get("version"))) else ""
    return [Decision("update.run", "dridh", f"Dridh {now.get('version')}: updates",
                     detail=f"**Dridh {now.get('version')}**\n\nUpdates are {'automatic' if now.get('automatic') else 'off'}.{latest} An update "
                            "replaces Dridh's own program; your projects are migrated only after a verified backup. Open "
                            "OpenCode windows switch to it within a few seconds.",
                     answers=(*answers, Answer(NOT_NOW, "Not now")), extra={"argv": argv, "long": ["update", "update-anyway", "rollback"]})]


def shown_value(value: Any) -> str:
    """A setting's value as a person reads it: On/Off, "not set", a list as words."""
    if value is True:
        return "On"
    if value is False:
        return "Off"
    if value is None or value == "":
        return "not set"
    if isinstance(value, list):
        return ", ".join(str(item) for item in value) or "none"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _setting_field(key: str, now: Any, spec: dict[str, Any]) -> list[dict[str, Any]]:
    """The one field a setting needs, in its own kind: On/Off, its choices, a number with its range, or words."""
    from dridh.config.setting_help import HELP

    explained = HELP[key]
    said = f"{explained.name}: {explained.purpose} Now: {shown_value(now)}."
    kinds = {item.get("type") for item in spec.get("anyOf", [])} | {spec.get("type")}
    if "boolean" in kinds:
        field = _input("value", "string", explained.name,
                       options=[{"value": "true", "label": "On"}, {"value": "false", "label": "Off"}])
    elif spec.get("enum"):
        field = _input("value", "string", explained.name,
                       options=[{"value": str(choice), "label": str(choice)} for choice in spec["enum"]])
    elif kinds & {"integer", "number"} and "array" not in kinds:
        bounds = {name: spec[name] for name in ("minimum", "maximum") if name in spec}
        if "exclusiveMinimum" in spec and "minimum" not in bounds:
            bounds["minimum"] = spec["exclusiveMinimum"]
        field = _input("value", "integer" if "integer" in kinds else "number", explained.name, **bounds)
        low, high = spec.get("minimum"), spec.get("maximum")
        allowed = (f"Allowed: {shown_value(low)} to {shown_value(high)}." if low is not None and high is not None
                   else f"At least {shown_value(low)}." if low is not None
                   else f"More than {shown_value(spec['exclusiveMinimum'])}, up to {shown_value(high)}." if "exclusiveMinimum" in spec and high is not None
                   else "")
        if allowed and not (high is not None and shown_value(high) in explained.purpose):  # the explanation gives it already
            said += f" {allowed}"
    elif "array" in kinds:
        field = _input("value", "string", explained.name)
        said += " Separate several with commas."
    else:
        field = _input("value", "string", explained.name)
        if "null" in kinds:
            said += " Type null to clear it."
    field["description"] = said
    scope = _input("scope", "string", "For which projects?",
                   options=[{"value": "project", "label": "This project only"}, {"value": "user", "label": "All my projects"}])
    return [field, scope]


def _settings_offers(info: Any, state: dict[str, Any]) -> list[Decision]:
    """Change one setting: chosen by what it is for (never its key), then asked for in its own kind of field, with what it
    does and its value now. Only the settings in config/setting_help.py are offered: never a key or the workspace itself."""
    from dridh.cli.main import _dotted, _settings_schema
    from dridh.config.dridh_yaml import CONFIG_FILENAME, load_config
    from dridh.config.setting_help import HELP

    values = _dotted(load_config(info.root / CONFIG_FILENAME).model_dump(mode="json"))
    specs = _settings_schema()
    keys = [key for key in HELP if key in specs]
    answers = [Answer(key, f"{HELP[key].area} · {HELP[key].name} (now {shown_value(values.get(key))[:30]})") for key in keys]
    return [Decision("settings.edit", "settings", "Change a setting",
                     detail="**Change a setting**\n\nChoose what to change. Its own question follows, saying what it does and its value now. "
                            "The new value is checked by the same rules as the settings file, and the previous file is kept as .bak. "
                            "Keys are never a setting: they are set on OpenCode's own key screen.",
                     answers=(*answers, Answer(NOT_NOW, "Not now")),
                     extra={"argv": {key: ["config", "set", key, "--scope", "{scope}", "--", "{value}"] for key in keys},
                            "inputs": {key: _setting_field(key, values.get(key), specs[key]) for key in keys}})]


# --------------------------------------------------------------------------------------------- the evaluator (Jev)

def _jev_offers(info: Any, state: dict[str, Any]) -> list[Decision]:
    from dridh.jev import providers

    now = providers.status(info)
    named = [str(item.get("name")) for item in now.get("providers") or [] if item.get("name") and not item.get("builtin")]
    presets = [{"value": item["id"], "label": item.get("label") or item["id"]} for item in providers.preset_list()]
    answers, argv, inputs = [Answer("add", "Add or replace an evaluator")], {}, {}
    argv["add"] = ["jev", "add", "--preset", "{preset}", "--model", "{model}", "--base-url", "{base_url?}", "--kind", "{kind}"]
    inputs["add"] = [_input("preset", "string", "Where does its advice come from?", options=presets),
                     _input("model", "string", "The model's name",
                            description="As the service lists it, for example jev-1.13-free for OpenCode's free model."),
                     {**_input("base_url", "string", "The service's web address (optional)",
                               description="Needed for a custom service, for example http://localhost:4000 for a LiteLLM proxy. "
                                           "Leave it empty for the others."), "required": False},
                     _input("kind", "string", "What kind of model is it?",
                            description="A decision model gives typed answers with how sure it is; a chat model's answers are "
                                        "advice only. Not sure: let Dridh test it.", options=[
                         {"value": "auto", "label": "Test which it is"}, {"value": "decision", "label": "Decision model (typed answers)"},
                         {"value": "chat", "label": "Chat model (advice only)"}])]
    if len(named) > 1:
        answers.append(Answer("use", "Use another evaluator first"))
        argv["use"] = ["jev", "use", "{provider}"]
        inputs["use"] = [_input("provider", "string", "Which evaluator should Jev use?",
                                options=[{"value": name, "label": name} for name in named])]
    if named:
        answers.append(Answer("remove", "Remove an evaluator"))
        argv["remove"] = ["jev", "remove", "{provider}"]
        inputs["remove"] = [_input("provider", "string", "Which evaluator should be removed?",
                                   options=[{"value": name, "label": name} for name in named])]
    active = f"Now: {now.get('active')} ({now.get('model')})." if now.get("active") else "No evaluator is set up yet."
    return [Decision("jev.setup", "jev", "The evaluator (Jev)",
                     detail=f"**The evaluator (Jev)**\n\n{active} It is tested with sample text before it is saved. Its key is set on "
                            "OpenCode's own key screen (Integrations, then \"Dridh: Jev evaluator\"), never in a form.",
                     answers=(*answers, Answer(NOT_NOW, "Not now")), extra={"argv": argv, "inputs": inputs, "long": ["add"]})]


# --------------------------------------------------------------------------------------------- deviations, automation, exceptions

def _cut(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


def _ledger_waiting(info: Any, state: dict[str, Any]) -> list[Decision]:
    action = state.get("human_action") or {}
    if action.get("kind") != "deviations":
        return []
    rows: dict[str, list[str]] = {}
    try:
        from dridh.document_contracts.markdown import parse_tables, plain
        from dridh.ledger.drafts import ledger_file

        content = ledger_file(info).read_text(encoding="utf-8")
        rows = {plain(row.cells[0]): [plain(cell) for cell in row.cells] for table in parse_tables(content) for row in table.rows if row.cells}
    except Exception:  # noqa: BLE001 - the decision still waits; its detail is shorter
        rows = {}
    found = []
    for ledger_id in action.get("ledger_ids") or []:
        cells = rows.get(ledger_id) or []
        # each line item under the name a person reads it by (the ledger's own columns, said plainly)
        named = ("Use case flow", "What happened", "Story", "What was approved", "What was built instead", "Why")
        columns = list(zip(named, cells[1:7], strict=False))
        what = "\n".join(f"- **{label}:** {_cut(cell, 130 if label == 'What was approved' else 300)}" for label, cell in [*columns[3:5], *columns[:3], *columns[5:]] if cell and cell not in ("-", "—"))
        found.append(Decision("ledger.decision", ledger_id, f"Deviation {ledger_id}",
                              detail=f"{what or 'From the approved use cases.'}\n\nApproving accepts it for this feature (with your name in "
                                     "the ledger); rejecting sends it back to be built.",
                              answers=(Answer("approve", "Approve it"), Answer("reject", "Reject it"), Answer(NOT_NOW, "Not now")),
                              extra={"then": {"approve": ["feature", "sync", str((_feature(state) or {}).get("slug"))]} if _feature(state) else {},
                                     "argv": {"approve": ["ledger", "approve", ledger_id, "--reviewer", "{reviewer}"],
                                              "reject": ["ledger", "reject", ledger_id, "--reviewer", "{reviewer}", "--reason", "{reason}"]},
                                     "inputs": {"reject": _reason("Why is it rejected?")}}))
    return found


def _automation_waiting(info: Any, state: dict[str, Any]) -> list[Decision]:
    import json

    from dridh.automation import dependencies
    from dridh.state.store import StateStore

    found = []
    with StateStore(info.state_db, info.workspace_id) as store:
        connection = store.read()
        for row in connection.execute("SELECT id, kind, report_digest, created_at FROM automation_qualification WHERE workspace_id=? "
                                      "AND status='PASSED_PENDING_SIGNOFF' ORDER BY created_at", (info.workspace_id,)):
            found.append(Decision("automation.signoff", row["id"], "A qualification report passed",
                                  detail=f"**Sign off the qualification**\n\nThe qualification is the pilot that tries Dridh's automation with your "
                                         f"own models on sample projects. Report {row['id'][:8]} passed every check (SHA-256 "
                                         f"{row['report_digest'][:12]}). Signing it off lets post-approval automation move approved work forward "
                                         "by itself; merging and completing stay yours.",
                                  answers=(Answer("signoff", "Sign it off"), Answer(NOT_NOW, "Not now")),
                                  extra={"argv": {"signoff": ["automation", "signoff", row["id"], "--reviewer", "{reviewer}"]}}))
        seen = set()
        for row in connection.execute("SELECT payload FROM automation_event WHERE workspace_id=? AND kind='DEPENDENCY_REVIEW_REQUIRED' "
                                      "ORDER BY seq DESC", (info.workspace_id,)):
            item = json.loads(row["payload"])
            key = (item["run_id"], item["story_id"])
            if key in seen:
                continue
            seen.add(key)
            from dridh.approvals.human_approval import latest_human_decision

            decided = latest_human_decision(connection, info.workspace_id, decision_type="DEPENDENCY_APPROVAL",
                                            subject_kind=dependencies.SUBJECT_KIND, subject_id=dependencies.subject_id(*key))
            if decided and decided["content_sha256"] == item["diff_sha256"]:
                continue
            diff = str(item.get("diff") or "")[:1500]
            found.append(Decision("automation.dependency", f"{key[0]}:{key[1]}", f"Dependency change in {key[1]}",
                                  detail=f"**Dependency change in {key[1]}**\n\nFiles: {', '.join(item['paths'][:5])}\n\n```diff\n{diff}\n```",
                                  answers=(Answer("approve", "Approve it"), Answer("reject", "Reject it"), Answer(NOT_NOW, "Not now")),
                                  extra={"argv": {"approve": ["automation", "dependency", key[0], key[1], "--reviewer", "{reviewer}"],
                                                  "reject": ["automation", "dependency", key[0], key[1], "--reviewer", "{reviewer}", "--reject"]}}))
    return found


def _automation_offers(info: Any, state: dict[str, Any]) -> list[Decision]:
    feature = _feature(state)
    if not feature or (state.get("automation") or {}).get("mode") != "post_approval":
        return []
    from dridh.automation.supervisor import AutomationSupervisor

    slug = str(feature.get("slug") or feature.get("id"))
    control = AutomationSupervisor(info).feature_control(str(feature.get("id")))
    if control == "STOPPED":
        return []
    answers, argv = [], {}
    if control == "PAUSED":
        answers.append(Answer("resume", "Resume automation"))
        argv["resume"] = ["automation", "resume", slug]
    else:
        answers.append(Answer("pause", "Pause automation"))
        argv["pause"] = ["automation", "pause", slug]
    answers.append(Answer("stop", "Stop automation for good (and its active run)"))
    argv["stop"] = ["automation", "stop", slug]
    return [Decision("automation.control", slug, f"Automation for {slug}",
                     detail=f"**Automation for {slug}**\n\nPausing lets running work finish its current step; stopping is final for this "
                            "feature (its history and approvals are kept, and you continue it by hand).",
                     answers=(*answers, Answer(NOT_NOW, "Not now")), extra={"argv": argv})]


def _quality_offers(info: Any, state: dict[str, Any]) -> list[Decision]:
    import json
    import re
    from datetime import date, timedelta

    from dridh.state.store import StateStore

    findings: dict[str, str] = {}
    with StateStore(info.state_db, info.workspace_id) as store:
        for row in store.read().execute("SELECT evidence_json FROM story_attempt WHERE workspace_id=? ORDER BY started_at DESC LIMIT 50",
                                        (info.workspace_id,)):
            for check in (json.loads(row["evidence_json"] or "{}").get("engineering") or {}).values():
                for item in (check or {}).get("findings") or []:
                    text = str(item)
                    if re.match(r"^ENG-[0-9a-f]{10}\b", text):
                        findings.setdefault(text[:14], text[:90])
    if not findings:
        return []
    soon = (date.today() + timedelta(days=30)).isoformat()
    return [Decision("quality.exception", "findings", "Accept an engineering finding until a date",
                     detail="**Accept an engineering finding**\n\nOther people see the exception on the finding, with your name, the reason "
                            "and the date; after the date, the finding fails again.",
                     answers=(Answer("accept", "Choose the finding"), Answer(NOT_NOW, "Not now")),
                     extra={"argv": {"accept": ["quality", "accept", "{finding}", "--reviewer", "{reviewer}", "--reason", "{reason}",
                                                "--scope", "{scope}", "--expires", "{expires}"]},
                            "inputs": {"accept": [
                                _input("finding", "string", "Which finding?",
                                       options=[{"value": key, "label": label} for key, label in list(findings.items())[:40]]),
                                *_reason("Why is it accepted?"),
                                _input("scope", "string", "What does it cover?",
                                       options=[{"value": "feature", "label": "Any story of the feature"}, {"value": "story", "label": "This story only"}]),
                                _input("expires", "string", f"Until when? (YYYY-MM-DD, for example {soon})")]}})]


def _repo_offers(info: Any, state: dict[str, Any]) -> list[Decision]:
    from dridh.workspace import repositories as repos

    described = repos.describe(info)
    missing = [item for item in described.get("repositories") or [] if item.get("state") == "missing" and item.get("can_clone")]
    answers, argv, inputs = [Answer("add", "List another repository")], {}, {}
    argv["add"] = ["repo", "add", "{name}", "{source}", "--into", "{into?}", "--base-branch", "{base_branch?}"]
    inputs["add"] = [_input("name", "string", "A short name (lowercase letters, digits, hyphens), e.g. payments"),
                     _input("source", "string", "Its folder on this computer, or its URL to clone it"),
                     {**_input("into", "string", "For a URL: the folder to clone into (empty: beside this project, under its name)"), "required": False},
                     {**_input("base_branch", "string", "The branch its pull requests target (empty: its default branch)"), "required": False}]
    for item in missing[:5]:
        value = f"clone-{item['name']}"
        answers.append(Answer(value, f"Clone {item['name']} (missing here) into {item.get('proposed_location')}"))
        argv[value] = ["repo", "clone", str(item["name"]), "--into", str(item["proposed_location"])]
    return [Decision("repo.change", "repositories", "Repositories this project may change",
                     detail="**Repositories**\n\n" + ("\n".join(f"- {item.get('name')}: {item.get('state')}" for item in (described.get("repositories") or [])[:10])
                                                       or "Only this project's own repository is listed."),
                     answers=(*answers, Answer(NOT_NOW, "Not now")), extra={"argv": argv, "inputs": inputs, "long": ["add", *[a.value for a in answers[1:]]]})]


SPECS: tuple[Spec, ...] = (
    Spec("execute.run", waiting=_run_waiting),
    Spec("execute.control", offers=_run_offers),
    Spec("execute.lot", waiting=_lot_waiting),
    Spec("execute.discard", offers=_discard_offers),
    Spec("deliver", offers=_delivery_offers),
    Spec("feature.complete", waiting=lambda info, state: _delivery_review(info, state)[:1], offers=lambda info, state: _delivery_review(info, state)[1:]),
    Spec("research.control", offers=_research_offers),
    Spec("research.prune", offers=_prune_offers),
    Spec("research.owner", offers=_owner_offers),
    Spec("research.accept", offers=_accept_offers),
    Spec("document.open_review", waiting=_plan_review_waiting),
    Spec("search.setup", offers=_search_offers),
    Spec("update.run", offers=_update_offers),
    Spec("settings.edit", offers=_settings_offers),
    Spec("jev.setup", offers=_jev_offers),
    Spec("ledger.decision", waiting=_ledger_waiting),
    Spec("automation.signoff", waiting=_automation_waiting),
    Spec("automation.control", offers=_automation_offers),
    Spec("quality.exception", offers=_quality_offers),
    Spec("repo.change", offers=_repo_offers),
)

# Answers that decide to do nothing: recorded as the person's "not now", no job.
NOT_NOW = "not-now"


def kinds() -> set[str]:
    """Every decision kind an action can have (deliver.run and deliver.merge share one spec)."""
    return {"execute.run", "execute.combine", "execute.control", "execute.lot", "execute.discard", "feature.handover", "deliver.run", "deliver.merge", "feature.complete",
            "research.control", "research.prune", "research.owner", "research.accept", "document.open_review",
            "search.setup", "update.run", "settings.edit", "jev.setup", "ledger.decision", "automation.signoff",
            "automation.dependency", "automation.control", "quality.exception", "repo.change"}


def waiting(info: Any, state: dict[str, Any]) -> list[Decision]:
    found: list[Decision] = []
    for spec in SPECS:
        if spec.waiting:
            try:
                found.extend(spec.waiting(info, state))
            except Exception as error:  # noqa: BLE001 - one action that cannot be read must not hide the others
                import logging

                logging.getLogger(__name__).warning("action %s could not be read: %s", spec.kind, error)
    return found


def offers(info: Any, state: dict[str, Any]) -> list[Decision]:
    found: list[Decision] = []
    for spec in SPECS:
        if spec.offers:
            try:
                found.extend(spec.offers(info, state))
            except Exception as error:  # noqa: BLE001
                import logging

                logging.getLogger(__name__).warning("action %s could not be read: %s", spec.kind, error)
    return found


def command_for(now: dict[str, Any], answer: str, values: dict[str, Any], reviewer: str) -> tuple[list[str], list[str] | None, bool]:
    """The command line this answer runs (and the one after it, e.g. resume after a lot is approved), with the person's
    name and their follow-up answers put in. Raises when a needed value is missing."""
    from dridh.common.errors import DridhError, ErrorCode

    argv_by_answer = now.get("argv") or {}
    if answer not in argv_by_answer:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "That answer runs nothing.", details=(answer,))
    # Only the follow-up fields this answer asks for are read, each checked against its own spec: a value outside the
    # offered options is refused, and nothing typed can become an option of the command (each value is one argument).
    asked = {str(field.get("key")): field for field in ((now.get("inputs") or {}).get(answer) or [])}
    filled: dict[str, str] = {"reviewer": reviewer}
    for key, field in asked.items():
        value = _one((values or {}).get(key))
        if isinstance(value, list):  # several choices (findings): each is checked where the command takes the list
            continue
        text = "" if value is None else str(value).strip()
        options = [str(option.get("value")) for option in field.get("options") or []]
        if not text and field.get("required") is False:
            filled[key] = ""
            continue
        if options and text not in options:
            raise DridhError(ErrorCode.VALIDATION_FAILED, f"That is not one of the choices for {key}.", details=(text[:80],))
        if field.get("type") in ("integer", "number") and text:
            try:
                number = float(text)
            except ValueError:
                raise DridhError(ErrorCode.VALIDATION_FAILED, f"{key} must be a number.") from None
            if field.get("minimum") is not None and number < float(field["minimum"]):
                raise DridhError(ErrorCode.VALIDATION_FAILED, f"{key} must be at least {field['minimum']}.")
        filled[key] = text

    def fill(argv: list[str]) -> list[str]:
        out: list[str] = []
        positional_only = False  # after "--" every word is an argument, so a value may start with "-" (a negative number)
        for index, word in enumerate(argv):
            if word == "--":
                positional_only = True
            if not (word.startswith("{") and word.endswith("}")):
                out.append(word)
                continue
            name, optional, many = word[1:-1].rstrip("?*"), word.endswith("?}"), word.endswith("*}")
            after_option = bool(index and argv[index - 1].startswith("--") and argv[index - 1] != "--")  # an option's value, not "--" itself
            raw = (values or {}).get(name) if many else filled.get(name)
            items = [str(item).strip() for item in (raw if isinstance(raw, list) else [raw]) if str(item or "").strip()] if many else []
            value = str(raw or "").strip() if not many else ""
            if many:
                if not items:
                    raise DridhError(ErrorCode.VALIDATION_FAILED, f"The form needs at least one {name}.")
                spec = asked.get(name) or {}
                allowed = [str(option.get("value")) for option in spec.get("options") or []]
                if allowed and any(item not in allowed for item in items):
                    raise DridhError(ErrorCode.VALIDATION_FAILED, f"That is not one of the choices for {name}.")
                if any(item.startswith("-") for item in items):
                    raise DridhError(ErrorCode.VALIDATION_FAILED, f"{name} cannot start with '-'.")
                out.extend(items)
                continue
            if not value:
                if optional:
                    if after_option:
                        out.pop()  # the option goes with its empty value
                    continue
                raise DridhError(ErrorCode.VALIDATION_FAILED, f"The form needs a value for {name}.")
            if after_option:  # an option's value: joined to it, so it is never read as another option
                out[-1] = f"{out[-1]}={value}"
                continue
            if value.startswith("-") and not positional_only:  # an argument on its own is never an option of the command
                raise DridhError(ErrorCode.VALIDATION_FAILED, f"{name} cannot start with '-'.")
            out.append(value)
        return out

    then = (now.get("then") or {}).get(answer)
    return fill(list(argv_by_answer[answer])), (fill(list(then)) if then else None), answer in set(now.get("long") or [])


def _one(value: Any) -> Any:
    return value[0] if isinstance(value, list) and len(value) == 1 else value
