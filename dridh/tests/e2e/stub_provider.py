#!/usr/bin/env python3
"""Deterministic OpenAI-compatible provider used as the model boundary of the E2E.

Only the model response is simulated. OpenCode, the Dridh plugin, the bridge, the
Coordinator, the workspace, the ledger, the worker sessions and every tool call
run for real. The role of each request is read from the agent profile text that
OpenCode places in the system message, so the script cannot be confused by the
user's wording.

Usage: stub_provider.py <port> <log.jsonl> <control.json>

The control file is re-read on every request (scenarios may set values in it).
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = int(sys.argv[1])
LOG = Path(sys.argv[2])
CONTROL = Path(sys.argv[3])


GREETER = 'def greet(name):\n    return f"Hello, {name}!"\n'
TEST_GREETER = (
    "import os\nimport sys\n"
    "sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))\n"
    "import unittest\nfrom src.greeter import greet\n\n\n"
    "class GreetTest(unittest.TestCase):\n"
    "    def test_greet(self):\n"
    "        self.assertEqual(greet('Ada'), 'Hello, Ada!')\n\n\n"
    "if __name__ == '__main__':\n    unittest.main()\n"
)

_state: dict = {}

EXECUTE_STEPS = {
    "ping": "return await tools.dridh.bridge({ operation: 'runtime.ping' })",
    "info": "return await tools.dridh.bridge({ operation: 'runtime.info' })",
}


def _text(message: dict) -> str:
    content = message.get("content")
    if isinstance(content, list):
        return " ".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    return str(content or "")


def _control() -> dict:
    try:
        return json.loads(CONTROL.read_text())
    except (OSError, ValueError):
        return {}


def _log(entry: dict) -> None:
    with LOG.open("a") as handle:
        handle.write(json.dumps(entry, sort_keys=True) + "\n")


def _tool_names(request: dict) -> set[str]:
    return {tool["function"]["name"] for tool in request.get("tools", [])}


def _tool_call(name: str, arguments: dict, call_id: str) -> dict:
    return {"tool_calls": [{"id": call_id, "name": name, "arguments": json.dumps(arguments)}]}


def _execute(code: str, call_id: str) -> dict:
    return _tool_call("execute", {"code": code}, call_id)


def _role(system: str) -> str:
    for role in (
        "dridh/coordinator",
        "dridh/researcher",
        "dridh/workers/planner-indexer",
        "dridh/workers/planner-component",
        "dridh/workers/planner-testing",
        "dridh/workers/code-summarizer",
        "dridh/executor",
        "dridh/ideator",
        "dridh/reporter",
    ):
        if f"Role identifier: {role}" in system:
            return role
    return "none"


def _json_after_marker(text: str, marker: str = "APPROVED INPUT (canonical JSON):") -> dict:
    """Parse a marked, multiline JSON object from the Planner worker prompt."""
    position = text.rfind(marker)
    if position < 0:
        raise ValueError(f"the worker prompt is missing {marker!r}")
    decoder = json.JSONDecoder()
    payload = text[position + len(marker):].lstrip()
    value, _end = decoder.raw_decode(payload)
    if not isinstance(value, dict):
        raise ValueError("the worker prompt's canonical payload is not an object")
    return value


def _last_json_object(text: str) -> dict:
    """Parse the canonical Planner payload, not JSON fragments from instructions."""
    for marker in ("APPROVED INPUT (canonical JSON):", "HUMAN CLARIFICATIONS (apply without changing approved requirements):"):
        if marker in text and marker.startswith("APPROVED"):
            return _json_after_marker(text, marker)
    decoder = json.JSONDecoder()
    for line in reversed(text.splitlines()):
        candidate = line.strip()
        if not candidate:
            continue
        for offset, character in enumerate(candidate):
            if character != "{":
                continue
            try:
                value, _end = decoder.raw_decode(candidate[offset:])
            except ValueError:
                continue
            if isinstance(value, dict):
                return value
    raise ValueError("the worker prompt did not contain a canonical JSON object")


def _planner_indexer(user_text: str) -> dict:
    baseline = _last_json_object(user_text)
    mapping: dict[str, set[str]] = {}
    for item in baseline.get("tdd_traceability", []):
        if item.get("flow_id") and item.get("component_id"):
            mapping.setdefault(item["flow_id"], set()).add(item["component_id"])
    components = {item["id"]: item["name"] for item in baseline.get("components", [])}
    flows = baseline.get("flows", [])
    stories = []
    for flow in flows:
        for component_id in sorted(mapping.get(flow["id"], set())):
            key = re.sub(r"[^a-z0-9]+", "-", f"{flow['id']}-{component_id}".lower()).strip("-")
            stories.append({
                "key": key,
                "component_id": component_id,
                "title": f"{flow['subject']} — {components.get(component_id, component_id)}",
                "description": f"Implement the approved {flow['type'].lower()} behaviour: {flow['action']} and verify {flow['result']}.",
                "use_case_ids": [flow["use_case_id"]],
                "flow_ids": [flow["id"]],
                "todos": ["Implement the behaviour inside the approved component boundary.", "Add deterministic unit and integration coverage."],
                "acceptance_criteria": [f"The {flow['id']} journey returns the approved result: {flow['result']}."],
                "definition_of_done": ["Implementation and tests are reviewed.", "The relevant integration test passes against real dependencies."],
                "dependencies": [],
                "dependency_rationale": {},
                "file_ownership": [f"src/order_intake/{key}.py"],
                "resource_ownership": [], "reuse": {"capability": "the story's own new behaviour", "decision": "create", "reason": "No existing symbol implements it."},
                "infrastructure": False,
                "infrastructure_rationale": "",
            })
    return {
        "summary": "Deterministic stub proposal maps every approved flow to its TDD component.",
        "blockers": [],
        "stories": stories,
        "project_structure": {
            "summary": "Preserve the approved Order Service and Notification Service boundaries.",
            "recommendations": ["Keep flow implementation inside its owning component.", "Keep integration tests isolated per run."],
        },
    }


def _planner_component(user_text: str) -> dict:
    payload = _last_json_object(user_text)
    return {
        "summary": "Deterministic component ownership proposals.",
        "blockers": [],
        "components": [
            {
                "component_id": item["id"],
                "summary": f"Owns the approved {item['name']} implementation and integration boundary.",
                "responsibilities": item["definition"],
                "boundaries": f"Do not implement responsibilities owned by another component; canonical definition remains in the approved TDD ({item['id']}).",
                "dependencies": "Use only the dependencies in the approved TDD and story graph; no additional dependencies are introduced.",
            }
            for item in payload.get("components", [])
        ],
    }


def _planner_testing(user_text: str) -> dict:
    payload = _last_json_object(user_text)
    baseline = payload.get("baseline", payload)
    flows = baseline.get("flows", [])
    traceability = baseline.get("tdd_traceability", [])
    flow_ids = {item["id"] for item in flows}
    components = sorted({
        item["component_id"] for item in traceability if item.get("flow_id") in flow_ids
    })
    use_cases = sorted({item["use_case_id"] for item in flows})
    return {
        "summary": "One Testcontainers phase covers all approved success, alternate, exception, boundary and business-rule journeys.",
        "blockers": [],
        "mock_policy": "Do not mock application external dependencies for routine verification; run against Testcontainers-backed real services.",
        "phases": [{
            "key": "order-intake-journeys",
            "test_scope": "End-to-end Order Intake journeys, including payment decline, empty basket and already-shipped cancellation cases.",
            "use_case_ids": use_cases,
            "flow_ids": sorted(flow_ids),
            "component_ids": components,
            "dependency_mode": "TESTCONTAINERS",
            "environment": "Testcontainers PostgreSQL and payment-adapter container; isolated network and per-run test data.",
            "execution_command": "pytest -m integration tests/integration/test_order_intake.py",
            "evidence": ".opencode/dridh/evidence/order-intake-tests.json",
            "service_inventory": "PostgreSQL 16 container; payment-adapter simulator container; Order Service and Notification Service.",
            "parallel_isolation": "Use a unique database/schema per run, unique container network, seeded data and deterministic cleanup.",
            "fallback_rationale": "",
        }],
    }


def _route(text: str) -> re.Match | None:
    """The scripted choices after the first "ROUTE:", decoded as one JSON object wherever it ends: OpenCode or the
    plugin may add text after the person's message (the research context, for one), so it need not end the message."""
    start = text.find("ROUTE:{")
    if start < 0:
        return None
    try:
        _, end = json.JSONDecoder(strict=False).raw_decode(text, start + len("ROUTE:"))
    except ValueError:
        return None
    return re.compile(r"ROUTE:(\{.*\})", re.S).fullmatch(text, start, end)


def decide(request: dict) -> dict:
    messages = request.get("messages", [])
    if _control().get("feature"):  # a whole feature: every background worker answers (feature_script.py)
        import feature_script

        last = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=0)
        said = feature_script.reply(" ".join(_text(m) for m in messages if m.get("role") == "system"), _text(messages[last]) if messages else "",
                                    results=[_text(m) for m in messages[last + 1:] if m.get("role") == "tool"])
        if said is not None:
            return _tool_call(said["tool"], said["arguments"], f"call_feature_{len(messages)}") if "tool" in said else {"content": said["text"]}
    if not request.get("tools"):
        return {"content": "Dridh E2E session"}

    system = " ".join(_text(m) for m in messages if m.get("role") == "system")
    role = _role(system)
    last_index = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=0)
    user_text = _text(messages[last_index]) if messages else ""
    if len(user_text) > 1 and user_text.startswith('"') and user_text.endswith('"'):  # some OpenCode releases send it JSON-quoted
        try:
            user_text = json.loads(user_text, strict=False)
        except ValueError:
            pass
    results = [m for m in messages[last_index + 1 :] if m.get("role") == "tool"]
    step = len(results)
    last_result = _text(results[-1]) if results else ""
    _state["last_result"] = last_result[:300]
    _state["results"] = [_text(r)[:600] for r in results]

    route = _route(user_text)
    packed = re.search(r"ROUTE64:([A-Za-z0-9+/=]+)", user_text)  # a script inside another (a subagent's prompt), base64
    if packed and route is None:  # the Coordinator's own message carries it too, inside its plain ROUTE
        import base64

        route = re.match(r"(.*)", base64.b64decode(packed.group(1)).decode(), re.S)
    if route and role in ("dridh/coordinator", "dridh/ideator", "dridh/researcher"):  # a scenario: the agent's scripted choices
        script = json.loads(route.group(1), strict=False)
        calls, waiting = [], 0.0
        for item in script.get("calls", []):  # a wait is no call of its own: it delays the next call within the turn
            if item.get("tool") == "wait":
                waiting += float(item.get("seconds", 10))
            else:
                calls.append({**item, "_wait": waiting})
                waiting = 0.0
        if step < len(calls):
            call = calls[step]
            if call.get("_wait"):
                time.sleep(call["_wait"])
            if call["tool"] == "subagent":  # OpenCode's own tool: the Coordinator hands work to the Researcher
                return _tool_call("subagent", call["arguments"], f"call_route_{step + 1}")
            if call["tool"] == "hold":  # keep the turn running until it is interrupted (or the time runs out)
                time.sleep(float(call.get("seconds", 60)))
                return {"content": "HOLD_ENDED"}
            arguments = {"operation": call["operation"], "payload": call.get("payload", {})}
            if "execute" in _tool_names(request):  # agents with execute reach Dridh's tools through it
                return _execute(f"return await tools.dridh.{call['tool']}({json.dumps(arguments)})", f"call_route_{step + 1}")
            return _tool_call(f"dridh_{call['tool']}", arguments, f"call_route_{step + 1}")  # the others get them directly
        return {"content": "ROUTE_DONE " + script.get("reply", "")}

    if role == "dridh/workers/planner-indexer":
        return {"content": json.dumps(_planner_indexer(user_text))}
    if role == "dridh/workers/planner-component":
        return {"content": json.dumps(_planner_component(user_text))}
    if role == "dridh/workers/planner-testing":
        return {"content": json.dumps(_planner_testing(user_text))}
    if role == "dridh/workers/code-summarizer":  # one sentence per entity asked for, ids copied
        entities = _json_after_marker(user_text, "INPUT:").get("entities", []) if "INPUT:" in user_text else []
        return {"content": json.dumps({"summaries": [{"id": e["id"], "summary": f"Scripted summary of {e['name']}."} for e in entities]})}

    if role == "dridh/reporter":  # the Report Writer: reads the context and every page of the dossier, then writes what a scenario put in the control file
        session = re.search(r"research session (RS-\d+)", user_text)
        sid = session.group(1) if session else ""
        pages = 1
        if results:
            try:
                pages = int(json.loads(_text(results[0])).get("pages", 1))
            except (ValueError, AttributeError, TypeError):
                pages = 1
        if step == 0:
            return _tool_call("dridh_research", {"operation": "research.report.context", "payload": {"session_id": sid}}, "call_report_context")
        if step <= pages:
            return _tool_call("dridh_research", {"operation": "research.report.context", "payload": {"session_id": sid, "page": step}},
                              f"call_report_page_{step}")
        if step == pages + 1:
            time.sleep(float(_control().get("report_delay", 0)))  # a scenario that photographs the form while the report is still being written
            synthesis = (_control().get("report_synthesis") or {}).get(sid, {})
            return _tool_call("dridh_research", {"operation": "research.report.write", "payload": {"session_id": sid, "synthesis": synthesis}},
                              "call_report_write")
        return {"content": "REPORT_DONE"}

    if role == "dridh/ideator":
        if not results:
            return {"content": json.dumps({"clarifications": ["What format?"], "alternatives": ["JSON", "CSV"], "assumptions": ["UTF-8 encoding"]})}
        return {"content": json.dumps({"status": "DONE", "summary": "Ideation complete", "files_changed": []})}

    if role == "dridh/executor":
        probe_tool = re.search(r"PROBE_TOOL:([a-z_]+)", user_text)
        if probe_tool:
            probe_args = {
                "skill": {"id": "effect"},
                "opencode_worktree_remove": {"directory": (re.search(r"PROBE_WORKTREE:([^\s\"']+)", user_text) or [None, os.environ.get("PROBE_WORKTREE", "/nonexistent-dridh-probe")])[1]},
                "write": {"path": ".opencode/probe-write.txt", "content": "probe"},
            }
            if not results:
                return _tool_call(probe_tool.group(1), probe_args.get(probe_tool.group(1), {}), "call_probe_tool_1")
            return {"content": "PROBE_WORKER_REPLY"}
        if "PROBE_EXECUTE" in user_text:
            if not results:
                return _execute(EXECUTE_STEPS["ping"], "call_probe_exec_1")
            return {"content": "PROBE_WORKER_REPLY"}
        task = "T-002" if "T-002" in user_text else "T-001"
        if not results:
            if task == "T-001":
                return _tool_call("write", {"path": "src/greeter.py", "content": GREETER}, "call_write_1")
            return _tool_call("write", {"path": "tests/test_greeter.py", "content": TEST_GREETER}, "call_write_1")
        files = ["src/greeter.py"] if task == "T-001" else ["tests/test_greeter.py"]
        return {"content": json.dumps({"status": "DONE", "summary": f"{task} written", "files_changed": files})}

    if role == "dridh/coordinator":
        probe_code = re.search(r"PROBE_CODE:(.*)", user_text, re.S)
        if probe_code:
            if not results:
                return _execute(probe_code.group(1).strip(), "call_probe_code_1")
            return {"content": "PROBE_CODE_REPLY"}
        if "PROBE_RUNTIME" in user_text:
            if step == 0:
                return _execute(EXECUTE_STEPS["ping"], "call_probe_ping_1")
            if step == 1:
                return _execute(EXECUTE_STEPS["info"], "call_probe_info_1")
            return {"content": "RUNTIME_PROBE_DONE"}

        if user_text.startswith("Dridh:"):  # Dridh's own line after a decision (the wake line): the Coordinator carries on
            return {"content": "Continuing."}
        return {"content": "NO_SCRIPT_FOR_MESSAGE"}

    return {"content": "NO_SCRIPT_FOR_ROLE"}


def _chunks(model: str, action: dict) -> list[dict]:
    base = {"id": "chatcmpl-e2e", "object": "chat.completion.chunk", "created": 0, "model": model}
    given = _control().get("usage")  # [input, output] tokens of every step, for a scenario that counts them
    used = {"usage": {"prompt_tokens": given[0], "completion_tokens": given[1], "total_tokens": sum(given)}} if given else {}
    if "tool_calls" in action:
        calls = [
            {
                "index": index,
                "id": call["id"],
                "type": "function",
                "function": {"name": call["name"], "arguments": call["arguments"]},
            }
            for index, call in enumerate(action["tool_calls"])
        ]
        return [
            dict(base, choices=[{"index": 0, "delta": {"role": "assistant", "tool_calls": calls}, "finish_reason": None}]),
            dict(base, choices=[{"index": 0, "delta": {}, "finish_reason": "tool_calls"}], **used),
        ]
    return [
        dict(base, choices=[{"index": 0, "delta": {"role": "assistant", "content": action["content"]}, "finish_reason": None}]),
        dict(base, choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}], **used),
    ]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: object) -> None:
        return

    def do_GET(self) -> None:
        body = json.dumps({"object": "list", "data": [{"id": "scripted", "object": "model"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        request = json.loads(raw or b"{}")
        action = decide(request)
        system = " ".join(_text(m) for m in request.get("messages", []) if m.get("role") == "system")
        users = [m for m in request.get("messages", []) if m.get("role") == "user"]
        _log(
            {
                "role": _role(system) if request.get("tools") else "title",
                "model": request.get("model"),
                "tools": sorted(_tool_names(request)),
                "action": "tool_calls" if "tool_calls" in action else "content",
                "tool_names": [call["name"] for call in action.get("tool_calls", [])],
                "user_head": (_text(users[-1]) if users else "")[:160],
                "last_result_head": _state.get("last_result", ""),
                "results": _state.get("results", []),
            }
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for chunk in _chunks(request.get("model", "scripted"), action):
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
