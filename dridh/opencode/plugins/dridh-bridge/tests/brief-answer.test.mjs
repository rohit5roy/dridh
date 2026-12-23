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

test("an answer Dridh did not record says why, so the agent never guesses or asks again", async () => {
  const { briefAnswerNote } = await import("../dist/brief-answer.js")
  const note = briefAnswerNote({ session_id: "RS-900", revision: 1, decision: "NOT_RECORDED", state: "OPEN",
    note: "the person chose Cancel research, but the research had already started (OPEN); do not continue it, and tell them they can stop or close it from /dridh-actions" })
  assert.match(note, /Dridh did not record this answer for RS-900: .*do not continue it.*\/dridh-actions/)
})

test("one Report Writer at a time: tapping Write the readable report again never starts a second", async () => {
  const { readFileSync } = await import("node:fs")
  const { withoutAnswers } = await import("../dist/decision-forms.js")
  const decision = { kind: "research.dossier", subject: "RS-900", title: "t", answers: [
    { value: "write-report", label: "Write the readable report" }, { value: "show-sources", label: "Show sources" }] }
  assert.deepEqual(withoutAnswers(decision, ["write-report"]).answers.map((a) => a.value), ["show-sources"])
  const source = readFileSync(new URL("../src/index.ts", import.meta.url), "utf8")
  assert.match(source, /if \(force && !reportRunning\(key\)\) reportsStarted\.delete\(key\)/)  // a tap restarts only a writer that had its time
  assert.equal((source.match(/formFields\(asPosted\(decision\)/g) ?? []).length, 2)              // both places a card is posted
  assert.doesNotMatch(source, /formFields\(decision,/)
})

test("an agent cannot ask the person about a plan that Dridh asks itself; its other questions go through", async () => {
  const { isPlanQuestion } = await import("../dist/brief-answer.js")
  const options = (...labels) => labels.map((label) => ({ label }))
  assert.ok(isPlanQuestion("question", { questions: [{ question: "RS-900, brief revision 1: Job queues", options: options("Yes", "No") }] }))
  assert.ok(isPlanQuestion("question", { questions: [{ question: "Shall we begin?", options: options("Start research (Recommended)", "Cancel research") }] }))
  assert.equal(isPlanQuestion("question", { questions: [{ question: "Which language?", options: options("Python", "Go") }] }), false)
  assert.equal(isPlanQuestion("read", { questions: [{ question: "RS-900, brief revision 1" }] }), false)
  assert.equal(isPlanQuestion("question", undefined), false)
})

test("a Report Writer that stops without a report never leaves the dossier without a way on", async () => {
  const { readFileSync } = await import("node:fs")
  const source = readFileSync(new URL("../src/index.ts", import.meta.url), "utf8")
  assert.match(source, /"session\.execution\.failed", "session\.execution\.interrupted"\][^\n]*reportWriterEnded/)
  assert.match(source, /reportsStarted\.delete\(key\)\n\s+reportsStopped\.add\(key\)/)          // offered again, and not restarted in a loop by itself
  assert.match(source, /!reportsStopped\.has\(key\)\) void startReportWriter/)
})
