// The person's answer to the research brief, read from OpenCode's question tool (RESEARCH-USE.md: the brief in the chat).
import { test } from "node:test"
import assert from "node:assert/strict"

const { briefAnswerRequest, briefAnswerNote } = await import(new URL("../dist/brief-answer.js", import.meta.url))

const questions = [{ header: "Research brief", question: "RS-001, brief revision 1: Refunds (2 sub-questions). Start the research with this brief?",
  options: [{ label: "Start research" }, { label: "Change the brief" }, { label: "Cancel research" }], multiple: false }]
const call = (over = {}) => ({ tool: "question", status: "completed", agent: "dridh/coordinator", sessionID: "ses_1",
  input: { questions }, result: { output: { answers: [["Start research"]] } }, ...over })

test("a finished question from the Coordinator or the Researcher becomes one hook.brief_answer payload", () => {
  assert.deepEqual(briefAnswerRequest(call()), { agent: "dridh/coordinator", session_id: "ses_1", questions, answers: [["Start research"]] })
  assert.equal(briefAnswerRequest(call({ agent: "dridh/researcher" }))?.agent, "dridh/researcher")
})

test("the answers are read from the tool's metadata first, then its output", () => {
  const both = call({ result: { metadata: { answers: [["Cancel research"]] }, output: { answers: [["Start research"]] } } })
  assert.deepEqual(briefAnswerRequest(both).answers, [["Cancel research"]])
})

test("nothing is sent for another tool, an unfinished call, another agent, or a call without answers", () => {
  for (const over of [{ tool: "bash" }, { status: "error" }, { status: "running" }, { agent: "build" }, { agent: "dridh/reporter" },
    { result: {} }, { input: {} }]) {
    assert.equal(briefAnswerRequest(call(over)), null, JSON.stringify(over))
  }
})

test("the agent is told what Dridh recorded, so it goes on in the same turn", () => {
  assert.match(briefAnswerNote({ session_id: "RS-001", revision: 1, decision: "AGREED", state: "OPEN" }),
    /brief revision 1 agreed; RS-001 is now OPEN: hand it to the Researcher/)
  assert.match(briefAnswerNote({ session_id: "RS-001", revision: 2, decision: "CANCELLED", state: "CLOSED" }), /cancelled; RS-001 is closed/)
  assert.match(briefAnswerNote({ session_id: "RS-001", revision: 1, decision: "CHANGES_ASKED", state: "BRIEFING", note: "add pricing" }),
    /a change was asked \(add pricing\); have the Researcher propose a revised brief/)
})
