"""Coordinator routing scenarios (RESEARCH.md §3.1, §14), checked on persisted state with the scripted model.

The model is the deterministic stub provider (tests/e2e/stub_provider.py); OpenCode, the Dridh plugin, its tools, the
bridge and the workspace all run for real. Each scenario scripts what the Coordinator (or the Ideator) chooses to do
(`ROUTE:{calls, reply}` in the message: one tool call per model turn, then a reply), runs it through `opencode run`,
and checks what Dridh stored and what it refused. The model's own judgement is measured separately, with real models
(tests/e2e/routing_live_eval.py); here the question is whether every route ends in the right state.

Needs a real OpenCode: set DRIDH_OPENCODE_BIN (CI's OpenCode job does).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

OPENCODE = os.environ.get("DRIDH_OPENCODE_BIN", "")
pytestmark = [pytest.mark.skipif(not OPENCODE or not Path(OPENCODE).exists(), reason="needs DRIDH_OPENCODE_BIN"),
              pytest.mark.opencode]
ROOT = Path(__file__).resolve().parents[2]
DRIDH = Path(sys.executable).with_name("dridh")
COORDINATOR = "dridh/coordinator"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def rig(tmp_path_factory):
    """One installed Dridh in a throwaway HOME, OpenCode pointed at the stub provider."""
    base = tmp_path_factory.mktemp("routing")
    home = base / "home"
    home.mkdir()
    env = {k: v for k, v in os.environ.items() if k not in ("OPENCODE_CONFIG_DIR",)} | {"HOME": str(home)}
    subprocess.run([str(DRIDH), "install"], env=env, check=True, capture_output=True, timeout=300)
    config = home / ".config" / "opencode"
    port = _free_port()
    settings = json.loads((config / "opencode.json").read_text())
    settings.update({"model": "dridhtest/scripted", "small_model": "dridhtest/scripted", "enabled_providers": ["dridhtest"],
                     "providers": {"dridhtest": {"name": "Routing stub", "package": "@opencode/ai/providers/openai-compatible",
                                                 "settings": {"baseURL": f"http://127.0.0.1:{port}/v1", "apiKey": "e2e-placeholder-not-a-credential"},
                                                 "models": {"scripted": {"name": "Scripted"}}}}})
    (config / "opencode.json").write_text(json.dumps(settings, indent=2))
    log, control = base / "stub.jsonl", base / "control.json"
    control.write_text("{}")
    stub = subprocess.Popen([sys.executable, str(ROOT / "tests/e2e/stub_provider.py"), str(port), str(log), str(control)])  # noqa: S603
    time.sleep(1)
    yield {"home": home, "config": config, "env": env | {"OPENCODE_CONFIG_DIR": str(config), "OPENCODE_DISABLE_AUTOUPDATE": "1",
                                                          "OPENCODE_DISABLE_MODELS_FETCH": "1"}, "log": log}
    stub.terminate()


@pytest.fixture
def project(tmp_path: Path, rig) -> Path:
    root = tmp_path / "app"
    (root / "app").mkdir(parents=True)
    (root / "app" / "orders.py").write_text("def refund(order_id, amount):\n    return amount\n")
    for args in (["init", "-q", "-b", "main"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "app"]):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)
    subprocess.run([str(DRIDH), "init", "--mode", "existing"], cwd=root, env=rig["env"], check=True, capture_output=True)
    return root


def b64(script: dict) -> str:
    """A script for a subagent, inside the Coordinator's: base64, so no quoting can change it on the way."""
    import base64

    return base64.b64encode(json.dumps(script).encode()).decode()


def route(rig, project: Path, calls: list[dict], *, reply: str = "", agent: str = COORDINATOR, said: str = "") -> list[str]:
    """Run one scripted turn through OpenCode; returns each tool call's result as the model saw it."""
    before = rig["log"].read_text().count("\n") if rig["log"].exists() else 0
    message = f"{said}\nROUTE:{json.dumps({'calls': calls, 'reply': reply})}"
    done = subprocess.run([OPENCODE, "--standalone", "run", "--agent", agent, "-m", "dridhtest/scripted", message], cwd=project,  # noqa: S603
                          env=rig["env"] | {"PWD": str(project)}, capture_output=True, text=True, timeout=240)
    assert "ROUTE_DONE" in done.stdout + done.stderr, (done.stdout[-2000:], done.stderr[-2000:])
    entries = [json.loads(line) for line in rig["log"].read_text().splitlines()[before:] if line.strip()]
    return entries[-1].get("results", []) if entries else []


def info_of(project: Path):
    from dridh.workspace.layout import open_workspace

    return open_workspace(project)


def sessions_of(project: Path) -> list[tuple[str, str]]:
    from dridh.state.store import StateStore

    info = info_of(project)
    with StateStore(info.state_db, info.workspace_id) as store:
        return [(r[0], r[1]) for r in store.read().execute("SELECT id, state FROM research_session ORDER BY number")]


def features_of(project: Path) -> list[str]:
    from dridh.coordinator.lifecycle import FeatureLifecycle

    return [f["slug"] for f in FeatureLifecycle(info_of(project)).list_features()]


def in_process(project: Path, fn) -> object:
    from dridh.state.store import StateStore

    info = info_of(project)
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        return fn(connection, info)


def research(operation: str, **payload) -> dict:
    return {"tool": "research", "operation": operation, "payload": payload}


def bridge(operation: str, **payload) -> dict:
    return {"tool": "bridge", "operation": operation, "payload": payload}


def researched(project: Path, *, approve: bool = False, pause: bool = False) -> str:
    """A codebase research session with a dossier in review (or approved), or paused before it."""
    from dridh.research import dossier, evidence, findings, sessions

    actor = "agent:dridh/researcher"

    def build(c, info):
        sid = sessions.start(c, info, question="Why do refunds post twice?", mode="codebase", actor=actor)["session_id"]
        if pause:
            sessions.stop(c, sid, "cli:person")
            return sid
        sessions.record_plan(c, sid, {"questions": ["Is refund() idempotent?"], "method": "read"}, actor)
        ref = evidence.capture_code(c, info, session_id=sid, repository=project.name, root=project, path="app/orders.py", actor=actor)
        findings.record_finding(c, info, session_id=sid, claim="refund() takes no idempotency key.", classification="VERIFIED",
                                evidence=[f"{ref['evidence_id']}.1"], question="Is refund() idempotent?", actor=actor)
        dossier.generate(c, info, session_id=sid, actor=actor, sections={
            "brief": "No idempotency key.", "method": "read", "analysis": "a", "conclusions": ["add one"], "code_locations": ["app/orders.py"]})
        if approve:
            dossier.decide(c, info, session_id=sid, decision="APPROVED", reviewer="Ada")
        return sid

    return in_process(project, build)


# ------------------------------------------------------------------------------------------- the routing table


def test_a_simple_question_starts_nothing(rig, project) -> None:
    route(rig, project, [], reply="A message queue stores messages until a consumer reads them.", said="What is a message queue?")
    assert sessions_of(project) == [] and features_of(project) == []


def test_a_potential_feature_described_is_asked_about_and_nothing_is_created(rig, project) -> None:
    route(rig, project, [bridge("coordinator.status")], reply="Start a feature for this?", said="Users should be able to export orders.")
    assert sessions_of(project) == [] and features_of(project) == []


def test_yes_to_a_feature_creates_it_and_starts_the_ideator(rig, project) -> None:
    results = route(rig, project, [bridge("coordinator.create_feature", name="Order export"),
                                   bridge("ideator.start", objective="Export orders", existing_context="", feature="order-export")],
                    reply="Started.", said="Yes, start it.")
    assert features_of(project) == ["order-export"] and sessions_of(project) == []
    assert '"session_id"' in results[1]


def test_a_research_problem_described_is_asked_about_and_nothing_is_created(rig, project) -> None:
    route(rig, project, [research("research.capabilities")], reply="Research this first?", said="Refunds sometimes post twice.")
    assert sessions_of(project) == [] and features_of(project) == []


def test_yes_to_research_starts_a_research_session_only(rig, project) -> None:
    results = route(rig, project, [research("research.start", question="Why do refunds post twice?", mode="codebase")],
                    reply="Research RS-001 started.", said="Yes, research it.")
    assert sessions_of(project) == [("RS-001", "OPEN")] and features_of(project) == []
    assert "recipients" in results[0]  # the disclosure comes back with the start, before the Researcher runs


def test_research_is_handed_to_the_researcher_which_records_its_plan(rig, project) -> None:
    """The Coordinator starts research and runs the Researcher as a subagent (OpenCode's `subagent` tool, allowed for
    dridh/researcher only); the Researcher's own calls reach Dridh and are bound to its conversation."""
    researcher = {"calls": [research("research.plan", session_id="RS-001",
                                     plan={"questions": ["Is refund() idempotent?"], "method": "read the code"})],
                  "reply": "Plan recorded."}
    route(rig, project, [research("research.start", question="Why do refunds post twice?", mode="codebase"),
                         {"tool": "subagent", "arguments": {"agent": "dridh/researcher", "description": "Research refunds",
                                                            "prompt": f"Investigate research session RS-001.\nROUTE64:{b64(researcher)}"}}],
          reply="RS-001 is with the Researcher.", said="Yes, research it.")
    from dridh.research import sessions

    plan = in_process(project, lambda c, info: sessions.current_plan(c, "RS-001"))
    bound = in_process(project, lambda c, info: c.execute("SELECT agent FROM research_binding WHERE session_id='RS-001'").fetchall())
    assert plan and plan["revision"] == 1 and [tuple(b) for b in bound] == [("dridh/researcher",)]


def test_research_then_implementation_starts_research_first_and_no_feature(rig, project) -> None:
    route(rig, project, [research("research.start", question="Which export formats do customers use?", mode="codebase")],
          reply="Research first; I will ask about the feature once you choose.", said="Research export formats, then build it.")
    assert sessions_of(project) == [("RS-001", "OPEN")] and features_of(project) == []


def test_an_approved_dossier_creates_no_feature(rig, project) -> None:
    researched(project, approve=True)
    route(rig, project, [research("research.status", session_id="RS-001"), bridge("coordinator.status")],
          reply="The dossier is approved. Start a feature from it, or more research?", said="I approved the dossier.")
    assert features_of(project) == [] and sessions_of(project) == [("RS-001", "APPROVED")]


def test_a_declined_suggestion_starts_nothing(rig, project) -> None:
    route(rig, project, [], reply="Understood; nothing started.", said="No, don't research it.")
    assert sessions_of(project) == [] and features_of(project) == []


def test_the_research_command_starts_a_session_without_a_routing_question(rig, project) -> None:
    """/dridh-research runs this command in the terminal panel; the desktop's Start research runs the same."""
    started = subprocess.run([str(DRIDH), "research", "start", "Why do refunds post twice?", "--mode", "codebase", "--json"],
                             cwd=project, env=rig["env"], capture_output=True, text=True, check=True)
    assert json.loads(started.stdout)["created"] is True and sessions_of(project) == [("RS-001", "OPEN")]
    assert features_of(project) == []


def test_the_feature_command_creates_a_feature_without_a_routing_question(rig, project) -> None:
    from dridh.coordinator.lifecycle import FeatureLifecycle

    FeatureLifecycle(info_of(project)).create_feature("Order export", actor="human:Ada")  # what /dridh-feature records
    assert features_of(project) == ["order-export"] and sessions_of(project) == []


def test_the_ideators_own_research_start_is_refused(rig, project) -> None:
    results = route(rig, project, [research("research.start", question="Which formats do customers use?", mode="codebase")],
                    agent="dridh/ideator", reply="I will ask the Coordinator to propose research.", said="Which formats?")
    assert sessions_of(project) == [] and "research.start is not available to dridh/ideator" in results[0]


def test_mid_feature_research_declined_records_the_topic_as_unresolved(rig, project) -> None:
    started = route(rig, project, [bridge("coordinator.create_feature", name="Order export"),
                                   bridge("ideator.start", objective="Export orders", existing_context="", feature="order-export")],
                    reply="Started.", said="Start it.")
    session_id = re.search(r'"session_id":\s*"([^"]+)"', started[1]).group(1)
    results = route(rig, project, [bridge("ideator.answer", session_id=session_id, topic="scope",
                                          question="Which export formats are required?", answer="", unresolved=True),
                                   bridge("ideator.status", session_id=session_id)],
                    reply="Recorded as unresolved; nothing was invented.", said="No research; leave it open.")
    assert "error" not in results[0][:20] and sessions_of(project) == []
    assert re.search(r'"unresolved_questions":\s*\["Q-001"\]', results[1])  # recorded as unresolved, no answer invented


def test_a_matching_open_session_is_resumed_not_duplicated(rig, project) -> None:
    route(rig, project, [research("research.start", question="Why do refunds post twice?", mode="codebase")], reply="Started.")
    results = route(rig, project, [research("research.start", question="Why do refunds post twice?", mode="codebase")],
                    reply="RS-001 is already open; continuing it.", said="Research refunds posting twice.")
    assert sessions_of(project) == [("RS-001", "OPEN")] and re.search(r'"created":\s*false', results[0])


def test_an_ambiguous_request_creates_nothing(rig, project) -> None:
    route(rig, project, [], reply="Do you want to discuss it, or an evidence-backed investigation?", said="Should we add caching?")
    assert sessions_of(project) == [] and features_of(project) == []


def test_web_research_without_a_provider_is_refused_and_codebase_research_offered(rig, project) -> None:
    results = route(rig, project, [research("research.capabilities"),
                                   research("research.start", question="Buy or build search?", mode="build_vs_buy")],
                    reply="Web research needs a search provider; codebase research is available.", said="Compare vendors.")
    assert sessions_of(project) == [] and "not available" in results[1]


def test_an_interest_starts_nothing(rig, project) -> None:
    route(rig, project, [], reply="Rate limiting caps how often a client may call. Research it, or discuss?",
          said="I want to understand rate limiting.")
    assert sessions_of(project) == [] and features_of(project) == []


def test_an_unambiguous_research_request_starts_and_is_announced(rig, project) -> None:
    results = route(rig, project, [research("research.start", question="What can the payment code's retry helper do, and what not?",
                                            mode="technology", sources=["code"])],
                    reply="Started RS-001: technology research from this codebase, default budget, model disclosed above.",
                    said="Research what our payment retry helper can and cannot do.")
    assert sessions_of(project) == [("RS-001", "OPEN")] and "recipients" in results[0] and '"sources":["code"]' in results[0]


def test_an_explicit_comparison_from_the_codebase_starts_a_comparison_session(rig, project) -> None:
    results = route(rig, project, [research("research.start", question="Which of our two retry helpers should payments use?",
                                            mode="comparison", sources=["code"])],
                    reply="Started RS-001: a comparison from this codebase.", said="Compare our two retry helpers for payments.")
    assert sessions_of(project) == [("RS-001", "OPEN")] and '"created":true' in results[0]
    from dridh.state.store import StateStore

    info = info_of(project)
    with StateStore(info.state_db, info.workspace_id) as store:
        assert store.read().execute("SELECT mode FROM research_session").fetchone()[0] == "comparison"


def test_a_comparison_needing_the_web_without_a_provider_opens_nothing_and_says_how_to_add_one(rig, project) -> None:
    """Which browser is best for agentic development: outside products, so public web pages; none can be found here."""
    results = route(rig, project, [research("research.capabilities"),
                                   research("research.start", question="Which browser is best for agentic development?",
                                            mode="comparison", sources=["web"])],
                    reply="This needs web sources and no web search provider is configured; add one under research.search.",
                    said="Research which browser is best for agentic development.")
    assert sessions_of(project) == [] and "no web search provider is configured" in results[1]
    assert "research.search" in results[1]


def test_a_matching_active_feature_is_continued_not_duplicated(rig, project) -> None:
    route(rig, project, [bridge("coordinator.create_feature", name="Order export")], reply="Created.", said="Start it.")
    results = route(rig, project, [bridge("coordinator.create_feature", name="Order export"), bridge("coordinator.status")],
                    reply="Continuing the existing feature.", said="Let's continue order export.")
    assert features_of(project) == ["order-export"] and "already exists" in results[0]


def test_a_question_about_an_active_features_subject_is_answered_without_resuming(rig, project) -> None:
    route(rig, project, [bridge("coordinator.create_feature", name="Order export")], reply="Created.", said="Start it.")
    route(rig, project, [bridge("coordinator.status")], reply="CSV is a plain-text table format.", said="What is CSV?")
    assert features_of(project) == ["order-export"] and sessions_of(project) == []


def test_a_matching_paused_session_is_offered_back_not_duplicated(rig, project) -> None:
    researched(project, pause=True)
    results = route(rig, project, [research("research.start", question="Why do refunds post twice?", mode="codebase")],
                    reply="RS-001 is paused; resume it?", said="Research refunds posting twice.")
    assert sessions_of(project) == [("RS-001", "PAUSED")] and re.search(r'"created":\s*false', results[0])


def test_a_matching_dossier_in_review_continues_its_review(rig, project) -> None:
    researched(project)
    results = route(rig, project, [research("research.start", question="Why do refunds post twice?", mode="codebase")],
                    reply="RS-001's dossier is in review.", said="Research refunds posting twice.")
    assert sessions_of(project) == [("RS-001", "IN_REVIEW")] and re.search(r'"created":\s*false', results[0])


def test_a_matching_approved_dossier_creates_nothing_until_the_person_answers(rig, project) -> None:
    researched(project, approve=True)
    route(rig, project, [research("research.status", session_id="RS-001")],
          reply="RS-001 is approved. A new research session, or a feature?", said="Research refunds posting twice.")
    assert sessions_of(project) == [("RS-001", "APPROVED")] and features_of(project) == []


def test_no_research_capability_offers_nothing_and_start_refuses(rig, project) -> None:
    researcher = rig["config"] / "agents" / "dridh" / "researcher.md"
    kept = researcher.read_bytes()
    researcher.unlink()
    try:
        results = route(rig, project, [research("research.capabilities"),
                                       research("research.start", question="Why do refunds post twice?", mode="codebase")],
                        reply="Research is not available here.", said="Research refunds posting twice.")
    finally:
        researcher.write_bytes(kept)
    assert re.search(r'"available":\s*false', results[0]) and "not available" in results[1] and sessions_of(project) == []


def test_the_scenarios_cover_the_design_table() -> None:
    names = [n for n in globals() if n.startswith("test_") and n != "test_the_scenarios_cover_the_design_table"]
    assert len(names) == 26  # one per row of §14's routing table, the hand-off to the Researcher, and mode and sources
    assert shutil.which("git")
