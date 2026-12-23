"""`dridh research`: the person's commands for research sessions (RESEARCH.md §3.2, §6, §8, §9).

Stop, resume and close are human-only: refused in an agent session. Approval, rejection, change requests and the
comparison confirmation need a confirmation on an interactive terminal. Agents reach research only through the
restricted ``dridh_research`` tool, never these commands.
"""

from __future__ import annotations

import json
import sys
from typing import Any

import typer

from dridh.state.store import canonical_json

research_app = typer.Typer(help="Research sessions: evidence-first investigation before deciding what to build.",
                           no_args_is_help=True)


def _cli() -> Any:
    from dridh.cli import main

    return main


def _human_only() -> None:
    from dridh.approvals.human_approval import refuse_agent_session

    refuse_agent_session()


def _store(project: str | None):  # type: ignore[no-untyped-def]
    from dridh.state.store import StateStore

    info = _cli()._workspace(project)
    return info, StateStore(info.state_db, info.workspace_id)


def _roots(info: Any) -> dict[str, Any]:
    from dridh.workspace import repositories

    return {repo.name: repo.root for repo in repositories.repositories(info)}


PROJECT = typer.Option(None, "--project", "--workspace", help="The project folder (default: the current one).")
SOURCE = typer.Option(None, "--source", help="Where the evidence comes from (comparison, technology, feasibility): "
                      "web, code or provided; repeat for several.")


@research_app.command("start")
def research_start(question: str = typer.Argument(..., help="What to investigate."),
                   mode: str | None = typer.Option(None, "--mode", help="The kind of research: codebase, problem, comparison, "
                                                   "technology, feasibility, build_vs_buy, market or competitive."),
                   source: list[str] | None = SOURCE,
                   new: bool = typer.Option(False, "--new", help="Open another session even if one is open."),
                   project: str | None = PROJECT) -> None:
    """Open a research session (or list the open ones first). The Researcher then works in OpenCode."""
    from dridh.common.errors import DridhError, ErrorCode
    from dridh.research import disclosure, sessions

    info, store = _store(project)
    if not mode:  # never a silent default: the kind of research decides what the Researcher may use
        modes = sessions.capabilities(info)["modes"]
        raise DridhError(ErrorCode.VALIDATION_FAILED, "Say which kind of research this is.",
                         details=tuple(f"{m['mode']}: {'available' if m['available'] else m['reason']}" for m in modes),
                         recovery='Run it again with --mode, for example --mode comparison --source web.')
    shown = disclosure.disclosure(info)
    with store, store.transaction() as connection:
        result = sessions.start(connection, info, question=question, mode=mode, actor=_cli()._operator(), new=new,
                                model=shown, sources=source or [])
        if result.get("created"):
            sessions._event(connection, result["session_id"], "disclosed", _cli()._operator(), detail={"disclosure": shown})
    _cli()._emit({**result, "disclosure": shown})


@research_app.command("review")
def research_review(session: str = typer.Argument(..., help="RS-NNN"),
                    revision: int | None = typer.Option(None, "--revision", help="A dossier revision (default: the latest)."),
                    project: str | None = PROJECT) -> None:
    """Ask Jev for an advisory review of a dossier revision now (one more than the automatic limit, if you want it).
    The review is advice: it never approves, rejects or blocks. A new revision needs a new review."""
    from dridh.research import disclosure, review, sessions

    info, store = _store(project)
    if not review.enabled(info):
        from dridh.common.errors import DridhError, ErrorCode

        raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, "Assisted review is not available: no Jev provider is configured, "
                         "or research.review.enabled is off.", recovery="Configure one with `dridh jev setup`.")
    shown = disclosure.disclosure(info)
    with store, store.transaction() as connection:  # asking for it is the person's consent to what receives the dossier
        row = sessions.get(connection, session)
        if json.loads(row["model_json"] or "{}").get("fingerprint") != shown["fingerprint"]:
            connection.execute("UPDATE research_session SET model_json=?, updated_at=updated_at WHERE id=?",
                               (canonical_json(shown), session))
            sessions._event(connection, session, "disclosed", _cli()._operator(), detail={"disclosure": shown})
    result = review.run(info, session, revision=revision, trigger="person", actor=_cli()._operator())
    _cli()._emit({**result, "disclosure": shown["recipients"]})


@research_app.command("status")
def research_status(session: str | None = typer.Argument(None, help="RS-NNN; all sessions when omitted."),
                    check: bool = typer.Option(False, "--check", help="Re-check every capture's freshness first."),
                    project: str | None = PROJECT) -> None:
    """A session's state, budget, counts, current step and dossier, the same payload the panels show."""
    from dridh.research import evidence, sessions

    info, store = _store(project)
    with store:
        if check:
            with store.transaction() as connection:
                evidence.check_freshness(connection, info, _roots(info))
        connection = store.read()
        payload = sessions.status(connection, session, info) if session else {"sessions": sessions.list_sessions(connection, info),
                                                                         "capabilities": sessions.capabilities(info)}
    _cli()._emit(payload)


def _lifecycle(action: str, session: str, project: str | None, confirm_close: bool = False) -> None:
    from dridh.research import sessions

    _human_only()
    info, store = _store(project)
    if confirm_close and not (sys.stdin.isatty() and typer.confirm(
            f"Close {session} for good? It becomes read-only and cannot be resumed.", default=False)):
        _cli()._emit({"ok": False, "action": "cancelled", "session_id": session, "reason": "nothing was changed"})
        return
    with store, store.transaction() as connection:
        result = getattr(sessions, action)(connection, session, _cli()._operator())
    _cli()._emit(result)


BY = typer.Option("person", "--by", help="Who decides (recorded with the decision).")
FROM = typer.Option("CLI", "--from", hidden=True, help="Where the decision was made: CLI, TUI or DESKTOP (set by the panels).")


def _brief_decision(decision: str, session: str, by: str, source: str, note: str | None, revision: int | None,
                    project: str | None) -> None:
    from dridh.research import brief

    _human_only()
    if source not in ("CLI", "TUI", "DESKTOP"):
        raise typer.BadParameter("--from is CLI, TUI or DESKTOP")
    info, store = _store(project)
    with store, store.transaction() as connection:
        result = brief.decide(connection, session, decision, actor=f"human:{by}", source=source,
                              expected_revision=revision, note=note)
    _cli()._emit(result)


@research_app.command("brief")
def research_brief(session: str = typer.Argument(...), project: str | None = PROJECT) -> None:
    """Show the research brief: what the Researcher will research, the sub-questions, scope, sources and deliverables."""
    from dridh.research import brief

    info, store = _store(project)
    with store:
        current = brief.current(store.read(), session)
    if current is None:
        _cli()._emit({"session_id": session, "brief": None,
                      "next": "The Researcher has not proposed a brief yet. Ask it in the conversation."})
        return
    _cli()._emit({"session_id": session, "brief": current})


@research_app.command("agree")
def research_agree(session: str = typer.Argument(...), revision: int | None = typer.Option(None, "--revision",
                   help="The brief revision you read (refused if it changed since)."), by: str = BY, source: str = FROM,
                   project: str | None = PROJECT) -> None:
    """Agree the research brief: the Researcher starts gathering evidence."""
    _brief_decision("AGREED", session, by, source, None, revision, project)


@research_app.command("change")
def research_change(session: str = typer.Argument(...), note: str = typer.Option(..., "--note", help="What to change."),
                    revision: int | None = typer.Option(None, "--revision"), by: str = BY, source: str = FROM,
                    project: str | None = PROJECT) -> None:
    """Ask for a change to the brief, before or during the research (add, drop or reorder sub-questions, scope...)."""
    _brief_decision("CHANGES_ASKED", session, by, source, note, revision, project)


@research_app.command("cancel")
def research_cancel(session: str = typer.Argument(...), by: str = BY, source: str = FROM, project: str | None = PROJECT) -> None:
    """Cancel research before it starts: the session closes and nothing is gathered."""
    _brief_decision("CANCELLED", session, by, source, None, None, project)


@research_app.command("stop")
def research_stop(session: str = typer.Argument(...), project: str | None = PROJECT) -> None:
    """Stop a session now: every research operation is refused from this moment, whichever agent sends it."""
    _lifecycle("stop", session, project)


@research_app.command("resume")
def research_resume(session: str = typer.Argument(...), project: str | None = PROJECT) -> None:
    """Reopen a paused session where it stopped, whatever the reason."""
    _lifecycle("resume", session, project)


def _limits_preview(current: dict, updates: dict) -> str:
    """Each limit being raised, from what it is now (a session's budget is keyed total_tokens, the option max_total_tokens)."""
    def now(name: str):  # type: ignore[no-untyped-def]
        return (current.get(name.removeprefix("max_")) or current.get(name) or {}).get("limit")

    return "\n".join(f"  {name}: {now(name)} -> {value}" for name, value in sorted(updates.items()))


@research_app.command("budget")
def research_budget(
    session: str = typer.Argument(..., help="RS-NNN."),
    max_total_tokens: int = typer.Option(None, "--max-total-tokens", help="New model-token limit (raise only)."),
    max_model_cost_usd: float = typer.Option(None, "--max-model-cost-usd", help="New cost limit in USD (raise only)."),
    max_duration_minutes: int = typer.Option(None, "--max-duration-minutes", help="New research-time limit (raise only)."),
    max_turn_minutes: int = typer.Option(None, "--max-turn-minutes", help="New limit for one Researcher turn (raise only)."),
    max_captures: int = typer.Option(None, "--max-captures", help="New capture limit (raise only)."),
    max_operations: int = typer.Option(None, "--max-operations", help="New operation limit (raise only)."),
    project: str | None = PROJECT,
) -> None:
    """Raise a session's limits (never lower them) with your confirmation. A session keeps the budget it was
    created with, so editing dridh.yaml does not change a running one; this does. Then resume it."""
    from dridh.research import sessions

    updates = {"max_total_tokens": max_total_tokens, "max_model_cost_usd": max_model_cost_usd,
               "max_duration_minutes": max_duration_minutes, "max_turn_minutes": max_turn_minutes,
               "max_captures": max_captures, "max_operations": max_operations}
    updates = {name: value for name, value in updates.items() if value is not None}
    if not updates:
        raise typer.BadParameter("Give at least one limit to raise (for example --max-total-tokens 8000000).")
    _human_only()
    info, store = _store(project)
    with store:
        current = sessions.status(store.read(), session)["budget"]
    shown = _limits_preview(current, updates)
    expected = f"raise budget {session} " + " ".join(f"{name}={value}" for name, value in sorted(updates.items()))
    _cli()._confirm(expected, f"{session} keeps the budget it was created with; these limits will be raised:\n{shown}\n"
                              "It is recorded under your name. Continue picks the session up afterwards.")
    with store, store.transaction() as connection:
        result = sessions.extend_budget(connection, session, updates, _cli()._operator())
    _cli()._emit(result)


@research_app.command("continue")
def research_continue(session: str = typer.Argument(..., help="RS-NNN."), project: str | None = PROJECT) -> None:
    """Continue the same session: resume it if paused and within its budget, then ask the Coordinator to hand it
    to the Researcher again. Never a new session."""
    from dridh.research import sessions

    _human_only()
    info, store = _store(project)
    with store:
        current = sessions.status(store.read(), session)
    _cli()._confirm(f"continue {session}", f"{session} is {str(current.get('shown_as') or current['state']).lower()}.\n"
                    "It resumes if it is paused and within its budget, and the Coordinator is told to hand it to the Researcher again: "
                    "the same session, never a new one.")
    with store, store.transaction() as connection:
        result = sessions.continue_session(connection, session, _cli()._operator())
    _cli()._emit(result)


@research_app.command("close")
def research_close(session: str = typer.Argument(...), yes: bool = typer.Option(False, "--yes", "-y"),
                   project: str | None = PROJECT) -> None:
    """End a session for good: read-only afterwards, never resumable."""
    _lifecycle("close", session, project, confirm_close=not yes)


@research_app.command("evidence")
def research_evidence(evidence_id: str = typer.Argument(..., help="EV-NNN, or EV-NNN@revision."),
                      project: str | None = PROJECT) -> None:
    """Show one captured source, re-checked against its hash, with its excerpts, succession and freshness."""
    from dridh.research import evidence

    info, store = _store(project)
    base, _, revision = evidence_id.partition("@")
    with store:
        _cli()._emit(evidence.get(store.read(), info, base, int(revision) if revision else None, with_text=True))


@research_app.command("findings")
def research_findings(session: str = typer.Argument(...), project: str | None = PROJECT) -> None:
    """A session's findings and contradictions."""
    from dridh.research import findings

    _, store = _store(project)
    with store:
        connection = store.read()
        _cli()._emit({"findings": findings.list_findings(connection, session),
                      "contradictions": findings.list_contradictions(connection, session)})


@research_app.command("validate")
def research_validate(session: str = typer.Argument(...), project: str | None = PROJECT) -> None:
    """Mechanical validation (what Dridh can prove); the person's review decides the rest."""
    from dridh.research import evidence, findings

    info, store = _store(project)
    with store, store.transaction() as connection:
        evidence.check_freshness(connection, info, _roots(info))
        report = findings.validate(connection, info, session)
    _cli()._emit(report)
    if not report["ok"]:
        raise typer.Exit(code=1)


@research_app.command("prune")
def research_prune(project: str | None = PROJECT) -> None:
    """Remove captures never cited by any finding whose session closed over 30 days ago. Lists them first and asks."""
    from dridh.research import findings

    _human_only()
    info, store = _store(project)
    with store:
        candidates = findings.prune_candidates(store.read())
    if not candidates:
        _cli()._emit({"removed": [], "reason": "nothing is eligible"})
        return
    listing = "\n".join(f"  {c['content_sha256'][:16]}  {', '.join(c['revisions'])}" for c in candidates)
    _cli()._confirm(f"prune {len(candidates)}", f"These captures were never cited and their sessions closed over 30 days "
                    f"ago. Their stored text is removed; the evidence records stay:\n{listing}")
    with store, store.transaction() as connection:
        removed = findings.prune(connection, info, candidates, _cli()._operator())["removed"]
    findings.remove_pruned(info, removed)
    _cli()._emit({"removed": removed})


def _decide(decision: str, session: str, reviewer: str, reason: str, project: str | None) -> None:
    """Every research decision: human-only, on an interactive terminal, with a confirmation that names the
    session, the dossier revision and its hash. A wrong or outdated confirmation records nothing."""
    from dridh.research import dossier as dossiers

    _human_only()
    info, store = _store(project)
    if decision == "APPROVED":  # refused before anything is typed when the cited evidence is stale
        with store, store.transaction() as connection:
            dossiers.refuse_stale_approval(connection, info, session)
    from dridh.research import report as reports

    with store:
        current = dossiers.latest_dossier(store.read(), session)
        written = reports.latest(store.read(), session, current["revision"]) if current else None
    if current is None or current["status"] != "IN_REVIEW":
        from dridh.common.errors import DridhError, ErrorCode

        raise DridhError(ErrorCode.INVALID_TRANSITION, "There is no dossier revision in review for this session.",
                         details=(session,))
    expected = dossiers.confirmation_text(session, current, decision, written)
    stale = f"\nStale: {'; '.join(current['stale_reasons'])}" if current["stale"] else ""
    read = (f"\nReport revision {written['revision']}\n  {written['path']}\n  SHA-256 {written['markdown_sha256']}" if written
            else "\nNo report was written for this revision; the decision binds the dossier only.")
    _cli()._confirm(expected, f"{session} dossier revision {current['revision']}\n  {current['path']}\n  SHA-256 "
                              f"{current['markdown_sha256']}{stale}{read}")
    with store, store.transaction() as connection:
        result = dossiers.decide(connection, info, session_id=session, decision=decision, reviewer=reviewer,
                                 reason=reason, expected_revision=current["revision"],
                                 expected_sha256=current["markdown_sha256"])
    _cli()._emit({"session_id": session, **result}, "research-decision")


REVIEWER = typer.Option(None, "--reviewer", help="Your name, recorded as attribution (default: the remembered name, then your OS user name).")


def _reviewer(name: str | None) -> str:
    """Who decides: the name given, else the remembered one, else the OS user name. No side effect: the name is
    remembered only after the decision is recorded (`_remember_name`), and an agent session is refused first."""
    from dridh.approvals import decisions

    return decisions.reviewer(name)


def _remember_name(given: str | None, name: str) -> None:
    """Remember the name the person typed, once the decision was recorded - never before (a refused or failed
    decision changes nothing)."""
    if given:
        from dridh.approvals import decisions

        decisions.remember(name)


@research_app.command("approve")
def research_approve(session: str = typer.Argument(...), reviewer: str = REVIEWER,
                     project: str | None = PROJECT) -> None:
    """Approve the dossier revision in review, after one [y/N]. It never changes after."""
    name = _reviewer(reviewer)
    _decide("APPROVED", session, name, "", project)
    _remember_name(reviewer, name)


@research_app.command("reject")
def research_reject(session: str = typer.Argument(...), reviewer: str = REVIEWER,
                    reason: str = typer.Option(..., "--reason", help="Why the research does not stand."),
                    project: str | None = PROJECT) -> None:
    """Reject the dossier revision in review."""
    name = _reviewer(reviewer)
    _decide("REJECTED", session, name, reason, project)
    _remember_name(reviewer, name)


@research_app.command("request-changes")
def research_request_changes(session: str = typer.Argument(...), reviewer: str = REVIEWER,
                             reason: str = typer.Option(..., "--reason", help="What to investigate or correct."),
                             project: str | None = PROJECT) -> None:
    """Send the session back for more work. The revision in review stays exactly as it was; the next is new."""
    name = _reviewer(reviewer)
    _decide("CHANGES_REQUESTED", session, name, reason, project)
    _remember_name(reviewer, name)


@research_app.command("dossier")
def research_dossier(session: str = typer.Argument(...), project: str | None = PROJECT) -> None:
    """Every dossier revision of a session with its status, hash, staleness and decision."""
    from dridh.research import dossier as dossiers

    _, store = _store(project)
    with store:
        _cli()._emit({"session_id": session, "revisions": dossiers.dossier_revisions(store.read(), session)})


@research_app.command("confirm")
def research_confirm(session: str = typer.Argument(...), reviewer: str = REVIEWER, project: str | None = PROJECT) -> None:
    """Confirm the comparison exactly as proposed: options, criteria, rules, weights and assumptions, together.
    Any later change is a new plan revision that needs confirming again."""
    from dridh.research import comparison

    reviewer = _reviewer(reviewer)
    _human_only()
    info, store = _store(project)
    with store:
        definition, revision, digest = comparison.current(store.read(), session)
    summary = comparison.summary_text(definition)
    _cli()._confirm(comparison.confirmation_text(session, revision, digest),
                    f"{session} comparison, plan revision {revision}, SHA-256 {digest}\n{summary}")
    with store, store.transaction() as connection:
        result = comparison.confirm(connection, session, expected_revision=revision, expected_sha256=digest,
                                    reviewer=reviewer)
    _cli()._emit(result)


@research_app.command("owner")
def research_owner(domain: str = typer.Argument(..., help="A domain, e.g. vendor.example"),
                   owner: str = typer.Argument(..., help="The organisation that owns it"),
                   basis: str = typer.Option("person", "--basis", help="person (you confirm it) or legal_notice"),
                   detail: str = typer.Option("", "--detail", help="Where it says so, e.g. the legal notice's URL"),
                   project: str | None = PROJECT) -> None:
    """Record who owns a publisher's domain, so independence between web sources can be established."""
    from dridh.research import web_evidence

    _human_only()
    info, store = _store(project)
    with store, store.transaction() as connection:
        _cli()._emit(web_evidence.record_owner(connection, domain, owner, basis, _cli()._operator(), detail))


FINDINGS = typer.Argument(..., metavar="F-NNN...", help="The findings to accept.")


@research_app.command("accept")
def research_accept(session: str = typer.Argument(...), findings_: list[str] = FINDINGS,
                    reviewer: str = REVIEWER, project: str | None = PROJECT) -> None:
    """Accept findings of the approved dossier for the Ideator and Technical Designer, as proposed context only."""
    from dridh.research import handoff

    _human_only()
    from dridh.approvals.human_approval import form_confirmed

    if not sys.stdin.isatty() and not form_confirmed():  # a person at a terminal, or their answer in a chat form
        from dridh.common.errors import DridhError, ErrorCode

        raise DridhError(ErrorCode.AUTHORIZATION_DENIED, "Accepting findings needs an interactive terminal or the chat's form.")
    info, store = _store(project)
    with store, store.transaction() as connection:
        _cli()._emit(handoff.accept(connection, session, list(findings_), reviewer))


@research_app.command("evidence-view")
def research_evidence_view(session: str = typer.Argument(...), project: str | None = PROJECT) -> None:
    """Each finding with what it cites, each evidence revision with its relationships and state, and a Mermaid graph."""
    from dridh.research import handoff

    info, store = _store(project)
    with store:
        _cli()._emit(handoff.evidence_view(store.read(), info, session))


benchmark_app = typer.Typer(help="The known-answer research corpus: build a case, then score the dossier a Researcher wrote.",
                            no_args_is_help=True)
research_app.add_typer(benchmark_app, name="benchmark")


@benchmark_app.command("list")
def benchmark_list() -> None:
    """The cases in the corpus, with their questions."""
    from dridh.research import benchmark

    _cli()._emit({"corpus": benchmark.CORPUS_VERSION,
                  "cases": [{"id": c["id"], "question": c["question"], "mode": c["mode"], "known_answers": len(c["expected"])}
                            for c in benchmark.cases()]})


@benchmark_app.command("build")
def benchmark_build(case_id: str = typer.Argument(...), into: str = typer.Argument(..., help="An empty folder")) -> None:
    """Write a case's repository into a folder and commit it; then run research on its question there."""
    from pathlib import Path as _Path

    from dridh.research import benchmark

    path = benchmark.build(case_id, _Path(into).expanduser().resolve())
    _cli()._emit({"case": case_id, "path": str(path), "question": benchmark.case(case_id)["question"],
                  "next": f"cd {path} && dridh init --mode existing, then ask the Coordinator to research the question"})


@benchmark_app.command("score")
def benchmark_score(case_id: str = typer.Argument(...), dossier_json: str = typer.Argument(..., help="001-RESEARCH-DOSSIER.json")) -> None:
    """Score a dossier against the case's known answers and traps."""
    import json as _json
    from pathlib import Path as _Path

    from dridh.research import benchmark

    result = benchmark.score(_json.loads(_Path(dossier_json).read_text(encoding="utf-8")), case_id)
    _cli()._emit(result)
    if not result["passed"]:
        raise typer.Exit(code=1)
