// A pending decision as a chat form: one form per decision, a choice capped at one, an outdated reply refused.
import { test } from "node:test"
import assert from "node:assert/strict"

import { Schema } from "effect"
import { Form } from "@opencode/schema/form"

const forms = await import(new URL("../dist/decision-forms.js", import.meta.url))
/** The server's own schema for a form's fields: a list the server would refuse (as it refused the old record shape) fails here. */
const serverAccepts = (fields) => Schema.decodeUnknownSync(Form.Fields)(fields)
const field = (fields, key) => fields.find((item) => item.key === key)
const decision = { kind: "research.plan", subject: "RS-900", title: "The research plan", question: "Start research with this plan?",
  answers: [{ value: "start", label: "Start research with this plan" }, { value: "weights", label: "Use equal weights" }],
  revision: 2, sha256: "a".repeat(64), continues: "Continue RS-900." }

test("the choice is a multiselect capped at one, so one click plus Submit decides", () => {
  const fields = forms.formFields(decision, "Rohit Roy")
  serverAccepts(fields)
  const answer = field(fields, "answer")
  assert.equal(answer.type, "multiselect")
  assert.equal(answer.maxItems, 1)
  assert.equal(answer.minItems, 1)
  assert.equal(answer.required, true)
  assert.deepEqual(answer.options.map((option) => option.value), ["start", "weights", "change-name"])  // and Change my name, a choice of its own
})

test("a known name is not a page of the form: 'Deciding as <name>.' is said under the question, and Change my name is a choice", () => {
  const known = forms.formFields(decision, "Rohit Roy")
  serverAccepts(known)
  assert.equal(field(known, "answer").description, `${decision.question}\nDeciding as Rohit Roy.`)  // the app shows it in place of the title
  assert.equal(forms.decidingAs("Rohit Roy"), "Deciding as Rohit Roy.")
  assert.deepEqual(field(known, "answer").options.at(-1), { value: "change-name", label: "Change my name" })
  // the name field is hidden unless the person chose to change it, so a decision is the choice and Send
  assert.deepEqual(field(known, "name").when, [{ key: "answer", op: "eq", value: "change-name" }])
  assert.equal(field(known, "name").required, true)
  // the first time there is no name: asked on a page of its own, and no Change my name choice
  const first = forms.formFields(decision, "")
  serverAccepts(first)
  assert.equal(field(first, "name").when, undefined)
  assert.equal(field(first, "name").required, true)
  assert.match(field(first, "name").title, /asked once/)
  assert.equal(field(first, "answer").options.some((option) => option.value === "change-name"), false)
})

const dossier = { kind: "research.dossier", subject: "RS-7", title: "The dossier is waiting", question: "What is your decision?",
  answers: [{ value: "approve", label: "Approve the dossier" }, { value: "request-changes", label: "Request changes" }, { value: "reject", label: "Reject it" }],
  revision: 1, sha256: "c".repeat(64), continues: "Carry on after RS-7's decision." }

test("a reason is asked only for Reject and Request changes, and required then", () => {
  const fields = forms.formFields(dossier, "Rohit Roy")
  serverAccepts(fields)
  const reason = field(fields, "reason")
  assert.equal(reason.required, true)
  // visible for Reject and Request changes only: not for Approve, and not for Change my name
  assert.deepEqual(reason.when, [{ key: "answer", op: "neq", value: "approve" }, { key: "answer", op: "neq", value: "change-name" }])
  // a decision with no such answer has no reason field
  assert.equal(field(forms.formFields(decision, "R"), "reason"), undefined)
  assert.equal(field(forms.formFields({ ...decision, answers: [{ value: "yes", label: "Yes" }, { value: "no", label: "No" }] }, "R"), "reason"), undefined)
})

test("a budget form asks for the new limit, only when raising it", () => {
  const budget = { kind: "research.budget", subject: "RS-3", title: "Paused at a limit", question: "Raise the limit?",
    answers: [{ value: "raise", label: "Raise the limit and continue" }, { value: "no", label: "Leave it paused" }], fields: ["limit"] }
  const fields = forms.formFields(budget, "R")
  serverAccepts(fields)
  assert.deepEqual(field(fields, "limit").when, [{ key: "answer", op: "eq", value: "raise" }])
  assert.equal(field(fields, "limit").type, "integer")
})

test("one form per object, revision and hash - not one per poll", () => {
  assert.equal(forms.formKey(decision), forms.formKey({ ...decision }))
  assert.notEqual(forms.formKey(decision), forms.formKey({ ...decision, revision: 3 }))
  assert.notEqual(forms.formKey(decision), forms.formKey({ ...decision, sha256: "b".repeat(64) }))
  assert.deepEqual(forms.formMetadata(decision), { kind: "research.plan", subject: "RS-900", revision: "2", sha256: "a".repeat(64) })
})

test("an answer is read from the form's reply, and an outdated one is refused", () => {
  assert.equal(forms.answerFrom({ answer: { answer: ["start"] } }), "start")
  assert.equal(forms.answerFrom({ answer: { answer: [] } }), null)
  assert.equal(forms.answerFrom(undefined), null)
  assert.equal(forms.isCurrent(forms.formMetadata(decision), decision), true)
  assert.equal(forms.isCurrent({ ...forms.formMetadata(decision), revision: "1" }, decision), false)
  assert.equal(forms.isCurrent({ ...forms.formMetadata(decision), sha256: "b".repeat(64) }, decision), false)
})

test("the Coordinator is woken only when the answer moves work on, in Dridh's own voice", () => {
  assert.equal(forms.wakeText(decision, "start"),
    'Dridh: you answered "Start research with this plan" for RS-900 \u2014 continuing. Continue RS-900.')
  assert.equal(forms.wakeText(dossier, "approve"),
    'Dridh: you answered "Approve the dossier" for RS-7 \u2014 continuing. Carry on after RS-7\'s decision.')
  assert.equal(forms.wakeText(decision, null), null)
  assert.equal(forms.wakeText({ ...decision, continues: undefined }, "start"), null)
})

test("one form, in one session: where the work started, else the latest Coordinator session", () => {
  assert.equal(forms.formSession("ses_work", "ses_coordinator", "dridh/coordinator"), "ses_work")
  assert.equal(forms.formSession("ses_researcher", "ses_coordinator", "dridh/researcher"), "ses_coordinator")
  assert.equal(forms.formSession("ses_researcher", undefined, "dridh/researcher"), "ses_researcher")
  assert.equal(forms.formSession(undefined, "ses_coordinator", "dridh/researcher"), "ses_coordinator")
  assert.equal(forms.formSession(undefined, undefined), undefined)
})


test("the waiting form is found by its metadata, never by position", () => {
  const mine = { id: "frm_mine", metadata: forms.formMetadata(decision) }
  const older = { id: "frm_older", metadata: { ...forms.formMetadata(decision), revision: "1" } }
  assert.equal(forms.findForm([older, mine], decision).id, "frm_mine")
  assert.equal(forms.findForm([older], decision), null)
  assert.equal(forms.findForm([], decision), null)
  assert.equal(forms.findForm(undefined, decision), null)
})


test("the recorded decision comes from the settled form only, never from an event payload", () => {
  // the shape the server returns for an answered form (captured from OpenCode 2.6.4): the reply is under state.answer
  const detail = { id: "frm_1", metadata: forms.formMetadata(decision),
    state: { status: "answered", answer: { answer: ["start"], name: "Rohit Roy" } } }
  assert.deepEqual(forms.decisionFrom(detail, "remembered"),
    { form_id: "frm_1", kind: "research.plan", subject: "RS-900", revision: 2, sha256: "a".repeat(64), answer: "start", reviewer: "Rohit Roy" })
  // no name given: the remembered one
  assert.equal(forms.decisionFrom({ ...detail, state: { status: "answered", answer: { answer: ["start"] } } }, "Remembered Name").reviewer, "Remembered Name")
  // an unanswered form, a missing id and an answer-less reply record nothing
  assert.equal(forms.decisionFrom({ ...detail, state: { status: "waiting" } }, "R"), null)
  assert.equal(forms.decisionFrom({ ...detail, id: undefined }, "R"), null)
  assert.equal(forms.decisionFrom({ ...detail, state: { status: "answered", answer: {} } }, "R"), null)
  assert.equal(forms.decisionFrom(undefined, "R"), null)
})

test("the reason and the limit ride along when they were given", () => {
  const rejected = { id: "frm_2", metadata: forms.formMetadata(dossier),
    state: { status: "answered", answer: { answer: ["reject"], name: "Rohit Roy", reason: "  The conclusion outruns the evidence.  " } } }
  const fields = forms.decisionFrom(rejected, "R")
  assert.equal(fields.reason, "The conclusion outruns the evidence.")
  assert.equal(fields.answer, "reject")
  const raised = { id: "frm_3", metadata: { kind: "research.budget", subject: "RS-3" },
    state: { status: "answered", answer: { answer: ["raise"], name: "Rohit Roy", limit: 8000000 } } }
  assert.equal(forms.decisionFrom(raised, "R").limit, 8000000)
  assert.equal("reason" in forms.decisionFrom({ ...rejected, state: { status: "answered", answer: { answer: ["reject"] } } }, "R"), false)
})

test("the line the chat shows is short enough for a phone: what continues first, the reason in a few words", () => {
  assert.equal(forms.wakeNotice(decision, "start"), "Dridh: continuing RS-900")
  assert.ok(forms.wakeNotice(dossier, "approve").length <= 45)
  assert.equal(forms.wakeNotice({ ...decision, continues: undefined }, "start"), null)
  assert.equal(forms.refusalNotice("BridgeError: The object changed since this form was posted, so nothing was recorded."), "Not recorded: it changed, see the new card")
  assert.equal(forms.refusalNotice("This form was already answered (a replayed form)."), "Not recorded: already answered")
  assert.equal(forms.refusalNotice("That decision is no longer waiting: it was decided or the work moved on."), "Not recorded: already decided")
  assert.ok(forms.refusalNotice("BridgeError: " + "x".repeat(400)).length <= 120)
})

test("Change my name is no decision: the name given comes back so Dridh keeps it and posts the card again", () => {
  const detail = { id: "frm_9", metadata: forms.formMetadata(decision),
    state: { status: "answered", answer: { answer: ["change-name"], name: "R. Roy" } } }
  const taken = forms.decisionFrom(detail, "Rohit Roy")
  assert.equal(taken.answer, "change-name")
  assert.equal(taken.reviewer, "R. Roy")
})
