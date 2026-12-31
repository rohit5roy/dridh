"""``dridh research``: the person's commands. Everything here is also on a form or a card in OpenCode; agents never reach these commands.

Research itself starts in the chat: Dridh takes the question from the person's own message.
"""

from __future__ import annotations

import os
import sys
from typing import Any

import typer

research_app = typer.Typer(help="Research: your question, one dossier, one report.", no_args_is_help=True)
models_app = typer.Typer(help="The small and the strong model that Dridh's agents use.", no_args_is_help=True)

PROJECT = typer.Option(None, "--project", "--workspace", help="The project folder (default: the current one).")
REVIEWER = typer.Option(None, "--reviewer", help="Your name (asked once, then remembered).")
SESSION = typer.Argument(..., help="RS-NNN.")
FINDINGS = typer.Argument(..., metavar="Q1-F1...", help="The findings to use.")


def _cli() -> Any:
    from dridh.cli import main

    return main


def _person(what: str) -> None:
    """Only a person decides: at a terminal, or with their answer in a chat form."""
    from dridh.approvals.human_approval import form_confirmed, refuse_agent_session
    from dridh.common.errors import DridhError, ErrorCode

    refuse_agent_session()
    if not sys.stdin.isatty() and not form_confirmed():
        raise DridhError(ErrorCode.AUTHORIZATION_DENIED, f"{what} needs an interactive terminal, or the form in your chat.")


def _store(project: str | None) -> Any:
    from dridh.state.store import StateStore

    info = _cli()._workspace(project)
    return info, StateStore(info.state_db, info.workspace_id)


def _reviewer(name: str | None) -> str:
    from dridh.approvals import decisions

    chosen = (name or "").strip() or decisions.reviewer_name()
    if not os.environ.get("DRIDH_AGENT_SESSION"):  # an agent's process decides nothing, so it changes no name either
        decisions.remember(chosen)
    return chosen


def _change(project: str | None, work: Any) -> None:
    """One step by the person, then the dossier again."""
    from dridh.research import dossier

    info, store = _store(project)
    with store, store.transaction() as connection:
        session_id, result = work(connection, info)
    dossier.write(info, session_id)
    _cli()._emit(result)


@research_app.command("status")
def research_status(session: str | None = typer.Argument(None, help="RS-NNN; all when omitted."), project: str | None = PROJECT) -> None:
    """Every research, or one in full."""
    from dridh.research import view

    info, store = _store(project)
    with store:
        connection = store.read()
        _cli()._emit(view.build(connection, info, session) if session else {"researches": view.summaries(connection, info)})


@research_app.command("dossier")
def research_dossier(session: str = SESSION, project: str | None = PROJECT) -> None:
    """Print the dossier: everything found so far."""
    from dridh.research import dossier

    info, store = _store(project)
    with store:
        typer.echo(dossier.render(store.read(), info, session))


@research_app.command("report")
def research_report(session: str = SESSION, project: str | None = PROJECT) -> None:
    """Print the finished report."""
    from dridh.research import report

    info, store = _store(project)
    with store:
        typer.echo(report.read(store.read(), info, session)["report"])


@research_app.command("answer")
def research_answer(session: str = SESSION, words: str | None = typer.Argument(None, help="Your answer; leave it out for \"I don't know\"."), project: str | None = PROJECT) -> None:
    """Answer what Dridh asks about your question, one part at a time."""
    from dridh.common.errors import DridhError, ErrorCode
    from dridh.research import sessions

    _person("An answer")

    def work(connection: Any, info: Any) -> tuple[str, Any]:
        asked = sessions.asked_now(connection, session)
        if asked is None:
            raise DridhError(ErrorCode.INVALID_TRANSITION, "Nothing is asked about this research now.")
        return session, {"asked": asked["asks"], **sessions.answer(connection, session, asked["part"], words, said_in="terminal", actor=_cli()._operator())}

    _change(project, work)


@research_app.command("begin")
def research_begin(session: str = SESSION, project: str | None = PROJECT) -> None:
    """Start this research with the two models shown (dridh models list)."""
    from dridh.approvals import research as forms

    _person("Starting research")

    def work(connection: Any, info: Any) -> tuple[str, Any]:
        from dridh.common.errors import DridhError, ErrorCode
        from dridh.research import plan, view

        item = view.summary(connection, info, session)
        if item["state"] != "READY":
            raise DridhError(ErrorCode.INVALID_TRANSITION, f"{session} cannot be started: {item['says']}.")
        decision = forms._start(connection, info, item)
        use = decision.extra["use"]
        if "start" not in decision.answer_values:
            raise DridhError(ErrorCode.VALIDATION_FAILED, "Choose the two models first.", details=(decision.detail.splitlines()[0],), recovery="dridh models list, then dridh models set.")
        typer.echo(decision.detail, err=True)
        _cli()._confirm(f"start {session}", f"It starts with {use['small']} (small) and {use['strong']} (strong).")
        plan.begin(connection, session, revision=int(decision.revision or 0), small=use["small"], strong=use["strong"], actor=_cli()._operator())
        return session, {"started": session, "models": use}

    _change(project, work)


@research_app.command("change")
def research_change(session: str = SESSION, words: str = typer.Argument(..., help="What should be different."), project: str | None = PROJECT) -> None:
    """Have the plan changed."""
    from dridh.research import plan

    _person("Changing a plan")
    _change(project, lambda connection, info: (session, (plan.ask_for_change(connection, session, words, _cli()._operator()), {"changing": session})[1]))


def _step(name: str, session: str, project: str | None) -> None:
    from dridh.research import sessions, view

    _person("This")

    def work(connection: Any, info: Any) -> tuple[str, Any]:
        getattr(sessions, name)(connection, session, _cli()._operator())
        return session, {k: v for k, v in view.summary(connection, info, session).items() if k in ("session_id", "state", "says", "conversations")}

    _change(project, work)


@research_app.command("stop")
def research_stop(session: str = SESSION, project: str | None = PROJECT) -> None:
    """Stop it now. Everything found stays."""
    _step("stop", session, project)


@research_app.command("resume")
def research_resume(session: str = SESSION, project: str | None = PROJECT) -> None:
    """Go on where it stopped."""
    _step("resume", session, project)


@research_app.command("write-up")
def research_write_up(session: str = SESSION, project: str | None = PROJECT) -> None:
    """Have the report written now, with what was found; it says what is still open."""
    _step("write_up", session, project)


@research_app.command("close")
def research_close(session: str = SESSION, yes: bool = typer.Option(False, "--yes", "-y"), project: str | None = PROJECT) -> None:
    """End it for good. Its files stay."""
    if not yes:
        _cli()._confirm(f"close {session}", "It cannot go on afterwards; its files stay.")
    _step("close", session, project)


def _decide(session: str, answer: str, words: str, reviewer: str | None, project: str | None) -> None:
    from dridh.common.errors import DridhError, ErrorCode
    from dridh.research import report

    _person("A decision on a report")
    name = _reviewer(reviewer)

    def work(connection: Any, info: Any) -> tuple[str, Any]:
        written = report.latest(connection, session)
        if written is None:
            raise DridhError(ErrorCode.INVALID_TRANSITION, "There is no report yet.", details=(session,))
        if answer == "approve":
            _cli()._confirm(f"approve {session}", f"Report: {written['path']} (revision {written['revision']})")
        return session, report.decide(connection, info, session, answer=answer, revision=written["revision"], sha256=written["markdown_sha256"], reviewer=name, wanted=words)

    _change(project, work)


@research_app.command("approve")
def research_approve(session: str = SESSION, reviewer: str | None = REVIEWER, project: str | None = PROJECT) -> None:
    """Approve the finished report."""
    _decide(session, "approve", "", reviewer, project)


@research_app.command("request-changes")
def research_request_changes(session: str = SESSION, words: str = typer.Argument(..., help="What should change."),
                             facts: bool = typer.Option(False, "--facts", help="Look into it again, instead of writing it differently."),
                             reviewer: str | None = REVIEWER, project: str | None = PROJECT) -> None:
    """Have the report written differently, or something looked into again."""
    _decide(session, "facts" if facts else "text", words, reviewer, project)


@research_app.command("accept")
def research_accept(session: str = SESSION, findings_: list[str] = FINDINGS, reviewer: str | None = REVIEWER, project: str | None = PROJECT) -> None:
    """Use findings of an approved report for a feature, as proposed context only."""
    from dridh.research import handoff

    _person("Accepting findings")
    name = _reviewer(reviewer)
    _change(project, lambda connection, info: (session, handoff.accept(connection, session, list(findings_), name)))


@research_app.command("evidence")
def research_evidence(evidence_id: str = typer.Argument(..., help="EV-NNN."), project: str | None = PROJECT) -> None:
    """Show a saved source with its text."""
    from dridh.research import evidence

    info, store = _store(project)
    with store:
        _cli()._emit(evidence.get(store.read(), info, evidence_id, with_text=True))


@research_app.command("prune")
def research_prune(project: str | None = PROJECT) -> None:
    """Remove saved pages no finding ever used, of research closed over 30 days ago. Lists them first and asks."""
    from dridh.approvals.human_approval import refuse_agent_session
    from dridh.research import findings

    refuse_agent_session()
    info, store = _store(project)
    with store:
        candidates = findings.prune_candidates(store.read())
    if not candidates:
        _cli()._emit({"removed": [], "reason": "nothing is eligible"})
        return
    listing = "\n".join(f"  {c['content_sha256'][:16]}  {', '.join(c['revisions'])}" for c in candidates)
    _cli()._confirm(f"prune {len(candidates)}", f"No finding ever used these pages, and their research closed over 30 days ago. Their text is removed; the records stay:\n{listing}")
    with store, store.transaction() as connection:
        removed = findings.prune(connection, info, candidates, _cli()._operator())["removed"]
    findings.remove_pruned(info, removed)
    _cli()._emit({"removed": removed})


benchmark_app = typer.Typer(help="Cases with known answers: build one, research it, then score what was found.", no_args_is_help=True)
research_app.add_typer(benchmark_app, name="benchmark")


@benchmark_app.command("list")
def benchmark_list() -> None:
    """The cases, with their questions."""
    from dridh.research import benchmark

    _cli()._emit({"corpus": benchmark.CORPUS_VERSION, "cases": [{"id": c["id"], "question": c["question"], "kind": c["mode"], "known_answers": len(c["expected"])} for c in benchmark.cases()]})


@benchmark_app.command("build")
def benchmark_build(case_id: str = typer.Argument(...), into: str = typer.Argument(..., help="An empty folder")) -> None:
    """Write a case's repository into an empty folder."""
    from pathlib import Path

    from dridh.research import benchmark

    _cli()._emit({"built": str(benchmark.build(case_id, Path(into))), "question": benchmark.case(case_id)["question"]})


@benchmark_app.command("score")
def benchmark_score(case_id: str = typer.Argument(...), session: str = SESSION, project: str | None = PROJECT) -> None:
    """Score what a research found against the case's known answers."""
    from dridh.research import benchmark, report

    info, store = _store(project)
    with store:
        _cli()._emit(benchmark.score(report.records(store.read(), info, session), case_id))


# ------------------------------------------------------------------------------------------------- models


@models_app.command("list")
def models_list(project: str | None = PROJECT) -> None:
    """What OpenCode offers now, cheapest first, and the two that are chosen."""
    from dridh.observability import model_choice

    info = _cli()._workspace(project)
    _cli()._emit({"chosen": model_choice.chosen(info), "offered": [{"id": m["id"], "says": model_choice.label(m)} for m in model_choice.available(info.project_root)]})


@models_app.command("choose")
def models_choose(size: str = typer.Argument(..., help="small or strong."), project: str | None = PROJECT) -> None:
    """Ask for the model on a form in the chat, from the list OpenCode offers now."""
    from dridh.approvals import research as forms
    from dridh.common.errors import DridhError, ErrorCode

    _person("Choosing a model")
    if size not in forms.SIZE_WORDS:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "The model is small or strong.", details=(size,))
    info, store = _store(project)
    forms.ask_for_models(info, [size])
    with store, store.transaction():  # the panels and the chat learn of it like of any other change
        pass
    _cli()._emit({"said": f"Choose {forms.SIZE_WORDS[size].split(' (')[0]} on the next form.", "choosing": size})


@models_app.command("set")
def models_set(size: str = typer.Argument(..., help="small or strong."), model: str = typer.Argument(..., help="provider/model, as dridh models list shows it."), project: str | None = PROJECT) -> None:
    """Use this model from now on."""
    from dridh.approvals import research as forms
    from dridh.common.errors import DridhError, ErrorCode
    from dridh.observability import model_choice

    _person("Choosing a model")
    info, store = _store(project)
    if size not in forms.SIZE_WORDS or model not in {m["id"] for m in model_choice.available(info.project_root)}:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "OpenCode does not offer that model now.", details=(f"{size}: {model}",), recovery="dridh models list shows the ones it does.")
    with store, store.transaction() as connection:
        forms._picked(info, connection, size, model)
    _cli()._emit({"chosen": model_choice.chosen(info)})
