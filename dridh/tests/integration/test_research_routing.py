"""Coordinator routing scenarios, checked on persisted state with the scripted model.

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
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
import research_driver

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
    (root / "orders").mkdir()
    (root / "orders" / "queue.py").write_text(research_driver.QUEUE)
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
    """A research the person started: written up and waiting, or approved, or stopped at once."""
    from dridh.research import sessions

    work = research_driver.running(info_of(project))
    if pause:
        in_process(project, lambda c, info: sessions.stop(c, "RS-001", "human:Sam"))
        return "RS-001"
    work.run()
    if approve:
        work.answer("approve")
    return "RS-001"


QUEUE = "can our queue send the same job twice? we fix it if so"


def starts(question: str = QUEUE, kinds: tuple[str, ...] = ("codebase",), **more) -> dict:
    return research("research.start", question=question, kinds=list(kinds), **more)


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
    route(rig, project, [research("research.capabilities")], reply="Research this first?", said="Jobs sometimes arrive twice.")
    assert sessions_of(project) == [] and features_of(project) == []


def test_a_request_for_research_starts_one_and_the_rest_is_dridhs(rig, project) -> None:
    results = route(rig, project, [starts()], reply="Research RS-001 started.", said=QUEUE)
    assert sessions_of(project) == [("RS-001", "ASKING")] and features_of(project) == []
    assert '"created":true' in results[0] and "Dridh asks" in results[0]  # it is told not to ask the question itself


def test_the_question_is_the_persons_own_whatever_the_coordinator_writes(rig, project) -> None:
    results = route(rig, project, [starts("Investigate the idempotency characteristics of the delivery subsystem")], reply="RS-001.", said=QUEUE)
    kept = in_process(project, lambda c, info: [r[0] for r in c.execute("SELECT words FROM research_words ORDER BY id")])
    assert not any("idempotency" in words.split("ROUTE:")[0] for words in kept), (kept, results)


def test_the_coordinator_cannot_start_an_agent_or_do_its_work(rig, project) -> None:
    results = route(rig, project, [starts(), research("research.plan", title="x", questions=[]),
                                   {"tool": "subagent", "arguments": {"agent": "dridh/investigator", "description": "Look", "prompt": "Look into Q1"}}],
                    reply="Dridh does that.", said=QUEUE)
    assert "not available to dridh/coordinator" in results[1]
    assert in_process(project, lambda c, info: c.execute("SELECT count(*) FROM research_task WHERE starts>0").fetchone()[0]) == 0


def test_research_then_implementation_starts_research_first_and_no_feature(rig, project) -> None:
    route(rig, project, [starts()], reply="Research first; I will ask about the feature with its report.", said=f"{QUEUE}, then build it")
    assert sessions_of(project) == [("RS-001", "ASKING")] and features_of(project) == []


def test_an_approved_report_creates_no_feature(rig, project) -> None:
    researched(project, approve=True)
    route(rig, project, [research("research.status", session_id="RS-001"), bridge("coordinator.status")],
          reply="The report is approved. Start a feature from it?", said="I approved the report.")
    assert features_of(project) == [] and sessions_of(project) == [("RS-001", "APPROVED")]


def test_a_declined_suggestion_starts_nothing(rig, project) -> None:
    route(rig, project, [], reply="Understood; nothing started.", said="No, don't research it.")
    assert sessions_of(project) == [] and features_of(project) == []


def test_the_feature_command_creates_a_feature_without_a_routing_question(rig, project) -> None:
    from dridh.coordinator.lifecycle import FeatureLifecycle

    FeatureLifecycle(info_of(project)).create_feature("Order export", actor="human:Ada")  # what /dridh-feature records
    assert features_of(project) == ["order-export"] and sessions_of(project) == []


def test_the_ideators_own_research_start_is_refused(rig, project) -> None:
    results = route(rig, project, [starts()], agent="dridh/ideator", reply="I will ask the Coordinator to propose research.", said=QUEUE)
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


def test_another_question_while_one_is_open_needs_the_persons_yes(rig, project) -> None:
    route(rig, project, [starts()], reply="Started.", said=QUEUE)
    results = route(rig, project, [starts("which way of storing jobs is best?")], reply="RS-001 is open; a new one?", said="which way of storing jobs is best?")
    assert sessions_of(project) == [("RS-001", "ASKING")] and '"created":false' in results[0] and "RS-001" in results[0]


def test_an_ambiguous_request_creates_nothing(rig, project) -> None:
    route(rig, project, [], reply="Do you want to discuss it, or an evidence-backed investigation?", said="Should we add caching?")
    assert sessions_of(project) == [] and features_of(project) == []


def test_what_research_can_use_here_is_said_before_it_is_offered(rig, project) -> None:
    results = route(rig, project, [research("research.capabilities")], reply="Searching the web does not work here now.", said="Compare vendors.")
    assert sessions_of(project) == [] and '"kinds"' in results[0] and '"web"' in results[0]


def test_an_interest_starts_nothing(rig, project) -> None:
    route(rig, project, [], reply="Rate limiting caps how often a client may call. Research it, or discuss?",
          said="I want to understand rate limiting.")
    assert sessions_of(project) == [] and features_of(project) == []


def test_several_kinds_are_one_research(rig, project) -> None:
    results = route(rig, project, [starts(kinds=("technology", "feasibility"))], reply="Started RS-001.", said=QUEUE)
    kinds = in_process(project, lambda c, info: json.loads(c.execute("SELECT kinds_json FROM research_session").fetchone()[0]))
    assert sessions_of(project) == [("RS-001", "ASKING")] and set(kinds) == {"technology", "feasibility"}, results


def test_an_unknown_kind_is_refused_with_the_known_ones(rig, project) -> None:
    results = route(rig, project, [starts(kinds=("mystery",))], reply="Which kind?", said=QUEUE)
    assert sessions_of(project) == [] and "comparison" in results[0]


def test_a_matching_active_feature_is_continued_not_duplicated(rig, project) -> None:
    route(rig, project, [bridge("coordinator.create_feature", name="Order export")], reply="Created.", said="Start it.")
    results = route(rig, project, [bridge("coordinator.create_feature", name="Order export"), bridge("coordinator.status")],
                    reply="Continuing the existing feature.", said="Let's continue order export.")
    assert features_of(project) == ["order-export"] and "already exists" in results[0]


def test_a_question_about_an_active_features_subject_is_answered_without_resuming(rig, project) -> None:
    route(rig, project, [bridge("coordinator.create_feature", name="Order export")], reply="Created.", said="Start it.")
    route(rig, project, [bridge("coordinator.status")], reply="CSV is a plain-text table format.", said="What is CSV?")
    assert features_of(project) == ["order-export"] and sessions_of(project) == []


def test_a_stopped_research_is_offered_back(rig, project) -> None:
    researched(project, pause=True)
    results = route(rig, project, [starts("look into the queue again")], reply="RS-001 is stopped; go on with it?", said="look into the queue again")
    assert sessions_of(project) == [("RS-001", "PAUSED")] and '"created":false' in results[0]


def test_a_report_that_waits_is_named_before_another_research(rig, project) -> None:
    researched(project)
    results = route(rig, project, [starts("look into the queue again")], reply="The report of RS-001 waits for you.", said="look into the queue again")
    assert sessions_of(project) == [("RS-001", "REVIEW")] and '"created":false' in results[0]


def test_no_research_capability_offers_nothing_and_start_refuses(rig, project) -> None:
    researcher = rig["config"] / "agents" / "dridh" / "researcher.md"
    kept = researcher.read_bytes()
    researcher.unlink()
    try:
        results = route(rig, project, [research("research.capabilities"), starts()], reply="Research is not available here.", said=QUEUE)
    finally:
        researcher.write_bytes(kept)
    assert re.search(r'"available":\s*false', results[0]) and "no researcher agent" in results[1] and sessions_of(project) == []
