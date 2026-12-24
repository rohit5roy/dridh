"""What a model answers while Dridh builds a small feature: every background worker, from the use cases to the last story.

Only the model is scripted. The stories are chosen so that the things that go wrong between stories do go wrong: two of them
write the same file differently, so the third cannot be built, and the program cannot be put together, before somebody resolves
the conflict; and the test of one holds only until it meets the other.
"""

from __future__ import annotations

import json
import re

from dridh.risk.flags import RISK_FLAGS

PROPOSAL = {
    "title": "Order intake", "problem_statement": "Orders arrive by email and get lost.", "scope": "Accept an order and say what happened to it.",
    "out_of_scope": ["Shipping"], "assumptions": ["Orders are typed by staff."], "constraints": ["Everything runs on one computer."], "priority": "HIGH",
    "actors": [{"name": "Clerk", "type": "USER", "status": "NEW", "description": "Types in orders."}],
    "use_cases": [{"title": "Submit an order", "primary_actor": "Clerk", "trigger": "A customer calls.", "category": "Core",
                   "objective": "The order is recorded or refused with a reason.", "priority": "HIGH", "flows": [
                       {"type": "SUCCESS", "subject": "Order", "actor": "Clerk", "action": "submits a valid order", "result": "the order is recorded", "priority": "HIGH"},
                       {"type": "EXCEPTION", "subject": "Order", "actor": "Clerk", "action": "submits an order without a customer", "result": "it is refused", "priority": "HIGH",
                        "origin_step": 1},
                       {"type": "BUSINESS_RULE", "subject": "Order", "actor": "Clerk", "action": "submits a large order", "result": "at most 50 items are accepted",
                        "priority": "HIGH", "origin_step": 1}]}],
    "journey": [{"use_case": 1, "relation": "STARTED_BY", "actor": "Clerk", "condition": "when a customer calls"}]}
FLOWS = ["SF-01.1", "EF-01.1", "BR-01.1"]
DESIGN = {
    "sections": {
        "design_summary": "One Python module accepts or refuses an order.", "system_context": "A clerk calls it.",
        "data_model": "| Record | Field | Type |\n|---|---|---|\n| Order | customer | string |\n| Order | items | integer |",
        "api_design": "N/A: a Python function only.", "events": "N/A: nothing is published.", "quality_approach": "Each flow has a test of its own."},
    "components": [{"key": "intake", "name": "Order Intake", "status": "NEW", "responsibility": "Accept or refuse an order.", "owner": "The shop",
                    "inputs_outputs": "An order in; accepted or a reason out.", "dependencies": "None.", "use_case_ids": ["UC-01"], "flow_ids": FLOWS}],
    "decisions": [{"key": "plain", "title": "Plain functions, no framework", "context": "The feature is small.", "decision": "Use plain functions.",
                   "alternatives": "A web framework.", "rationale": "Nothing else is needed.", "consequences": "No server to run.", "reversibility": "Easy.",
                   "evidence": "The approved use cases.", "component_keys": ["intake"], "related_ids": ["UC-01"]}],
    "risks": [{"title": "Orders typed twice", "description": "A clerk may submit twice.", "mitigation": "Show the last order."}],
    "traceability": [{"uc_id": "UC-01", "flow_ids": FLOWS, "component_keys": ["intake"], "decision_keys": ["plain"], "api_event": "N/A"}],
    "risk_controls": [{"flag": flag, "value": "NO", "rationale": "Not part of this small feature."} for flag in RISK_FLAGS],
    "business_rules": [{"flow_id": "BR-01.1", "how_met": "Order Intake counts the items before it records anything.", "example": "51 items are refused; 50 items are accepted"}]}

PYPROJECT = '[project]\nname = "orders"\nversion = "0.1.0"\n\n[tool.pytest.ini_options]\npythonpath = ["."]\n'
ACCEPT = 'def accept(customer, items):\n    return {"customer": customer, "items": items}\n'
REFUSE = 'def refuse(customer, items):\n    return "" if customer else "A customer is needed."\n'
LIMIT = 'LIMIT = 50\n\n\ndef too_many(items):\n    return items > LIMIT\n'
# Two stories write this file, each its own way: the conflict that stopped a real run.
SHARED = {"accept": '"""What the tests share."""\n\nCUSTOMER = "Asha"\n', "refuse": '"""Shared by the tests."""\n\nNOBODY = ""\n'}
MERGED = '"""What the tests share."""\n\nCUSTOMER = "Asha"\nNOBODY = ""\n'

# story key -> title, flows, what it needs, the files it owns, the files it writes
STORIES = {
    "setup": ("Set up the project", [], [], ["pyproject.toml", "src/**"], {"pyproject.toml": PYPROJECT, "src/__init__.py": "",
              "tests/test_setup.py": "def test_the_project_is_there():\n    import src  # noqa: F401\n"}),
    "accept": ("Record a valid order", ["SF-01.1"], ["setup"], ["src/accept.py"], {"src/accept.py": ACCEPT, "tests/shared.py": SHARED["accept"],
               "tests/test_accept.py": "from src.accept import accept\nfrom tests.shared import CUSTOMER\n\n\ndef test_sf_01_1_a_valid_order_is_recorded():\n"
                                       "    assert accept(CUSTOMER, 3) == {\"customer\": \"Asha\", \"items\": 3}\n"}),
    "refuse": ("Refuse an order without a customer", ["EF-01.1"], ["setup"], ["src/refuse.py"], {"src/refuse.py": REFUSE, "tests/shared.py": SHARED["refuse"],
               "tests/test_refuse.py": "from src.refuse import refuse\nfrom tests.shared import NOBODY\n\n\ndef test_ef_01_1_no_customer_is_refused():\n"
                                       "    assert refuse(NOBODY, 3) == \"A customer is needed.\"\n"}),
    "limit": ("Limit an order to 50 items", ["BR-01.1"], ["accept", "refuse"], ["src/limit.py"], {"src/limit.py": LIMIT,
              "tests/test_limit.py": "from src.limit import too_many\n\n\ndef test_br_01_1_at_most_50_items():\n    assert too_many(51) and not too_many(50)\n"}),
}


def _plan() -> dict:
    return {"summary": "Four small stories.", "blockers": [], "project_structure": {"summary": "src and tests.", "recommendations": []}, "stories": [{
        "key": key, "component_id": "CMP-01", "title": title, "description": f"{title}.", "use_case_ids": ["UC-01"] if flows else [], "flow_ids": flows,
        "todos": [title], "acceptance_criteria": [f"{title}: its test passes."], "definition_of_done": ["The tests pass."], "dependencies": needs,
        "dependency_rationale": {need: "It builds on it." for need in needs}, "file_ownership": owned, "resource_ownership": [],
        "reuse": {"capability": title, "decision": "create", "reason": "Nothing exists yet."}, "infrastructure": not flows,
        "infrastructure_rationale": "" if flows else "Every story needs the project."} for key, (title, flows, needs, owned, _) in STORIES.items()]}


COMPONENTS = {"summary": "One component.", "blockers": [], "components": [{
    "component_id": "CMP-01", "summary": "Accepts or refuses orders.", "responsibilities": "Orders.", "boundaries": "Nothing else.", "dependencies": "None."}]}
TESTING = {"summary": "One phase.", "blockers": [], "mock_policy": "Do not mock application external dependencies; use real containers.", "phases": [{
    "key": "orders", "test_scope": "Every flow.", "use_case_ids": ["UC-01"], "flow_ids": FLOWS, "component_ids": ["CMP-01"], "dependency_mode": "TESTCONTAINERS",
    "environment": "Plain Python; nothing outside is needed.", "execution_command": "python3 -m pytest -q", "evidence": "The test output.",
    "service_inventory": "None.", "parallel_isolation": "Each run has its own folder.", "fallback_rationale": ""}]}

WORKERS = {
    "dridh/workers/ideator-inquirer": {"summary": "A clerk submits orders.", "key_facts": ["At most 50 items."], "gaps": [], "unresolved": []},
    "dridh/workers/ideator-doc-generator": PROPOSAL,
    "dridh/workers/ideator-handoff": {"summary": "Ready to read.", "concerns": []},
    "dridh/workers/designer-inquirer": {"summary": "Small and clear.", "key_facts": [], "gaps": [], "recommended_questions": []},
    "dridh/workers/designer-doc-generator": DESIGN,
    "dridh/workers/designer-handoff": {"summary": "It follows the use cases.", "concerns": [], "open_blockers": [], "conflicts": []},
    "dridh/workers/planner-indexer": _plan(),
    "dridh/workers/planner-component": COMPONENTS,
    "dridh/workers/planner-testing": TESTING,
}


def _write(files: list[tuple[str, str]], results: list[str], done: dict) -> dict:
    """One file per turn, read first when the tool wants that, then the report."""
    if len(results) < len(files):
        path, content = files[len(results)]
        return {"tool": "write", "arguments": {"path": path, "content": content}}
    return {"text": json.dumps(done)}


def reply(system: str, prompt: str, *, results: list[str]) -> dict | None:
    for role, answer in WORKERS.items():
        if f"Role identifier: {role}" in system or f"You are {role}" in system:
            return {"text": json.dumps(answer)}
    if "Role identifier: dridh/executor" not in system:
        return None
    if "Git left conflict markers" in prompt:
        if not results:  # OpenCode lets an agent change only a file it has read
            return {"tool": "read", "arguments": {"path": "tests/shared.py"}}
        return _write([("", ""), ("tests/shared.py", MERGED)], results, {"status": "DONE", "summary": "Both values kept.", "files_changed": ["tests/shared.py"]})
    title = re.search(r"^Title: (.+)$", prompt, re.M)
    story = next((item for item in STORIES.values() if title and item[0] == title.group(1).strip()), None)
    if story is None:
        return {"text": json.dumps({"status": "BLOCKED", "summary": "No such story in the script.", "files_changed": []})}
    done = {"status": "DONE", "summary": f"{story[0]}: built with its test.", "files_changed": list(story[4])}
    if story[1]:
        done["flows"] = [{"id": flow, "status": "IMPLEMENTED", "note": ""} for flow in story[1]]
    return _write(list(story[4].items()), results, done)
