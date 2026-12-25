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

test("the choice is a single-choice field, so choosing an answer submits it (a multiselect only toggles in the terminal)", () => {
  const fields = forms.formFields(decision, "Rohit Roy")
  serverAccepts(fields)
  const answer = field(fields, "answer")
  assert.equal(answer.type, "string")
  assert.equal(answer.custom, undefined)  // only the choices offered
  assert.equal(fields.length, 1)          // the terminal submits on Enter only when the choice is the whole form
  assert.equal(answer.required, true)
  assert.deepEqual(answer.options.map((option) => option.value), ["start", "weights", "change-name"])  // and Change my name, a choice of its own
})

test("a known name is not a page of the form: 'Deciding as <name>.' is said with the question, and Change my name is a choice", () => {
  const known = forms.formFields(decision, "Rohit Roy")
  serverAccepts(known)
  assert.deepEqual(known.map((item) => item.key), ["answer"])  // the choice alone: a decision is the choice and Send
  assert.equal(field(known, "answer").description, "Start research with this plan?\n\nDeciding as Rohit Roy.")  // the app shows it in place of the title
  assert.equal(forms.decidingAs("Rohit Roy"), "Deciding as Rohit Roy.")
  assert.deepEqual(field(known, "answer").options.at(-1), { value: "change-name", label: "Change my name" })
  // the first time there is no name: asked on a page of its own, and no Change my name choice
  const first = forms.formFields(decision, "")
  serverAccepts(first)
  assert.deepEqual(first.map((item) => item.key), ["answer", "name"])
  assert.equal(field(first, "name").when, undefined)  // the app ignores `when` when it pages: no hidden-field tricks
  assert.equal(field(first, "name").required, true)
  assert.match(field(first, "name").title, /asked once/)
  assert.equal(field(first, "answer").options.some((option) => option.value === "change-name"), false)
})

const dossier = { kind: "research.dossier", subject: "RS-7", title: "The dossier is waiting", question: "What is your decision?",
  answers: [{ value: "approve", label: "Approve the dossier" }, { value: "request-changes", label: "Request changes" }, { value: "reject", label: "Reject it" }],
  revision: 1, sha256: "c".repeat(64), continues: "Carry on after RS-7's decision." }

const budget = { kind: "research.budget", subject: "RS-3", title: "Paused at a limit", question: "Raise the limit?",
  answers: [{ value: "raise", label: "Raise the limit and continue" }, { value: "no", label: "Leave it paused" }], fields: ["limit"] }

test("what only some answers need is asked in a short form of its own, never as a field of the decision form", () => {
  for (const [item, answer, kind] of [[dossier, "reject", "reason"], [dossier, "request-changes", "reason"], [budget, "raise", "limit"],
                                      [decision, "change-name", "name"]]) {
    assert.equal(forms.followupFor(item, answer), kind, `${item.kind} ${answer}`)
    const fields = forms.followupFields(kind, item, answer)
    serverAccepts(fields)
    assert.equal(fields.length, 1)  // one field: the person answers it and Sends
    assert.equal(fields[0].required, true)
    assert.equal(fields[0].when, undefined)
  }
  assert.equal(forms.followupFor(dossier, "approve"), null)  // approving needs nothing more
  assert.equal(forms.followupFor(budget, "no"), null)
  assert.equal(forms.followupFor(decision, "start"), null)
  assert.equal(forms.followupFor({ ...budget, fields: [] }, "raise"), null)
  assert.equal(field(forms.followupFields("limit", budget, "raise"), "limit").type, "integer")
  assert.equal(field(forms.followupFields("reason", dossier, "reject"), "reason").title, "Why are you rejecting it? (a reason is needed)")
  assert.equal(field(forms.followupFields("reason", dossier, "request-changes"), "reason").title, "What should change? (a reason is needed)")
  assert.deepEqual(forms.followupMetadata(dossier, "reason", "reject"),
    { kind: "research.dossier", subject: "RS-7", revision: "1", sha256: "c".repeat(64), followup: "reason", answer: "reject" })
})

test("a choice that needs a follow-up records nothing yet; a complete answer, or a follow-up's, is recorded", () => {
  const settled = (metadata, answer) => ({ id: "frm_1", metadata, state: { status: "answered", answer } })
  assert.deepEqual(forms.settledAnswer(settled(forms.formMetadata(dossier), { answer: ["reject"] }), dossier), { step: "followup", kind: "reason", answer: "reject" })
  assert.deepEqual(forms.settledAnswer(settled(forms.formMetadata(dossier), { answer: ["approve"] }), dossier), { step: "record" })
  assert.deepEqual(forms.settledAnswer(settled(forms.followupMetadata(dossier, "reason", "reject"), { reason: "Thin." }), dossier), { step: "record" })
  assert.equal(forms.settledAnswer({ id: "frm_1", metadata: {}, state: { status: "waiting" } }, dossier), null)
  // the follow-up carries the answer in its metadata and the one thing it asked in its reply
  const taken = forms.decisionFrom(settled(forms.followupMetadata(dossier, "reason", "reject"), { reason: "  The conclusion outruns the evidence.  " }), "Rohit Roy")
  assert.equal(taken.answer, "reject")
  assert.equal(taken.reason, "The conclusion outruns the evidence.")
  assert.equal(taken.reviewer, "Rohit Roy")
  assert.equal(taken.form_id, "frm_1")
  const raised = forms.decisionFrom(settled(forms.followupMetadata(budget, "limit", "raise"), { limit: 8000000 }), "R")
  assert.equal(raised.limit, 8000000)
  const renamed = forms.decisionFrom(settled(forms.followupMetadata(decision, "name", "change-name"), { name: "R. Roy" }), "Rohit Roy")
  assert.deepEqual([renamed.answer, renamed.reviewer], ["change-name", "R. Roy"])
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

test("the line the chat shows is short enough for a phone: what continues first, the reason in a few words", () => {
  assert.equal(forms.wakeNotice(decision, "start"), "Dridh: continuing RS-900")
  assert.ok(forms.wakeNotice(dossier, "approve").length <= 45)
  assert.equal(forms.wakeNotice({ ...decision, continues: undefined }, "start"), null)
  assert.equal(forms.refusalNotice("BridgeError: The object changed since this form was posted, so nothing was recorded."), "Your answer wasn't recorded: it changed.")
  assert.equal(forms.refusalNotice("This form was already answered (a replayed form)."), "Your answer wasn't recorded: it was already answered.")
  assert.equal(forms.refusalNotice("That decision is no longer waiting: it was decided or the work moved on."), "Your answer wasn't recorded: it was already decided.")
  assert.ok(forms.refusalNotice("BridgeError: " + "x".repeat(400)).length <= 160)
})


test("the form says what is being decided: Dridh's own summary, then who is deciding, and a note when an answer was not recorded", () => {
  const detailed = { ...decision, detail: "**Which job queues?**\n\nQuestions:\n- Which are maintained?\n\nIn scope: app" }
  const known = field(forms.formFields(detailed, "Rohit Roy"), "answer")
  assert.equal(known.description, forms.plain(detailed.detail) + "\n\nDeciding as Rohit Roy.")
  assert.match(forms.formFields(detailed, "")[0].description, /Which job queues/)  // the first time too: the summary is shown, then the name page
  const noted = field(forms.formFields(detailed, "Rohit Roy", "Your answer wasn't recorded: it changed."), "answer")
  assert.ok(noted.description.startsWith("Your answer wasn't recorded: it changed.\n\n"))  // the note comes first
  serverAccepts(forms.formFields(detailed, "Rohit Roy", "note"))
})

test("raising a limit shows where it is, suggests a next one and refuses one that is not higher: tokens, cost or time", () => {
  const tokens = { ...budget, limit: { name: "max_total_tokens", label: "token", current: 4000000, suggested: 8000000 } }
  const fields = forms.followupFields("limit", tokens, "raise")
  serverAccepts(fields)
  assert.equal(fields[0].title, "New token limit (now 4,000,000; must be higher, e.g. 8,000,000)")
  assert.equal(fields[0].type, "integer")
  assert.equal(fields[0].minimum, 4000001)  // the server refuses 4,000,000 and below
  assert.equal(fields[0].default, undefined)  // empty: what is typed is added to a filled-in number (800 and 500 became 800500)
  assert.equal(fields[0].maximum, 40000000)  // a limit only goes up, so a digit too many is refused
  const cost = { ...budget, limit: { name: "max_model_cost_usd", label: "cost in USD", current: 5, suggested: 10, decimal: true } }
  const money = forms.followupFields("limit", cost, "raise")
  serverAccepts(money)
  assert.equal(money[0].type, "number")
  assert.equal(money[0].title, "New cost in USD limit (now 5; must be higher, e.g. 10)")
  assert.equal(money[0].minimum, 5.01)
  const time = { ...budget, limit: { name: "max_duration_minutes", label: "time in minutes", current: 120, suggested: 240 } }
  assert.equal(forms.followupFields("limit", time, "raise")[0].title, "New time in minutes limit (now 120; must be higher, e.g. 240)")
})

test("the answers that only show a card are followed by a card, never recorded", () => {
  for (const answer of forms.SHOW_ANSWERS) assert.equal(forms.followupFor({ ...dossier, answers: [...dossier.answers] }, answer), "show")
  const detail = { id: "frm_s", metadata: forms.formMetadata(dossier), state: { status: "answered", answer: { answer: ["next-section"] } } }
  assert.deepEqual(forms.settledAnswer(detail, dossier), { step: "followup", kind: "show", answer: "next-section" })
})

test("a phone notification says what waits and its name: plan ready, research paused, dossier ready, document waiting", () => {
  assert.deepEqual(forms.noticeFor(decision), { title: "Plan ready", body: "RS-900: The research plan" })
  assert.equal(forms.noticeFor(budget).title, "Research paused")
  assert.equal(forms.noticeFor(dossier).title, "Dossier ready")
  assert.equal(forms.noticeFor({ ...decision, kind: "document.use_cases", subject: "docs/use-cases.md", title: "The use cases are waiting for you" }).title, "Document waiting")
  for (const item of [decision, budget, dossier]) assert.doesNotMatch(JSON.stringify(forms.noticeFor(item)), /key|token|password|secret/i)
})

test("a document's checklist is ticked on one page: the open items as a multiselect, and ticking is no decision", () => {
  const document = { kind: "document.design", subject: "designer-1", title: "The technical design is waiting for you", question: "The technical design is waiting for you",
    answers: [{ value: "tick-checklist", label: "Tick the checklist" }, { value: "request-changes", label: "Request changes" }, { value: "reject", label: "Reject it" }],
    checklist: ["Contracts are documented.", "Data ownership is addressed."], revision: "rev-1", sha256: "d".repeat(64) }
  assert.equal(forms.followupFor(document, "tick-checklist"), "ticks")
  const fields = forms.followupFields("ticks", document, "tick-checklist")
  serverAccepts(fields)
  assert.equal(fields.length, 1)
  assert.deepEqual(fields[0].options.map((option) => option.value), document.checklist)
  assert.equal(fields[0].type, "multiselect")
  const detail = { id: "frm_t", metadata: forms.followupMetadata(document, "ticks", "tick-checklist"),
    state: { status: "answered", answer: { ticked: ["Contracts are documented."] } } }
  assert.deepEqual(forms.decisionFrom(detail, "R").ticked, ["Contracts are documented."])
  assert.equal(forms.decisionFrom(detail, "R").revision, "rev-1")  // a document's revision is an identifier, not a number: kept, not dropped
  assert.equal(forms.decisionFrom(detail, "R").answer, "tick-checklist")
  assert.equal(forms.followupFor(document, "reject"), "reason")  // rejecting or asking for changes needs a reason, like a dossier
})

test("a decision with no revision (a paused limit) carries none: a null is not the text 'null'", () => {
  const paused = { ...budget, revision: null, sha256: null }
  assert.deepEqual(forms.formMetadata(paused), { kind: "research.budget", subject: "RS-3" })
  const detail = { id: "frm_b", metadata: forms.followupMetadata(paused, "limit", "raise"), state: { status: "answered", answer: { limit: 8000000 } } }
  assert.equal("revision" in forms.decisionFrom(detail, "R"), false)
})

test("a long text never pushes the choices off the screen: it is cut above them, and all of it is read page by page", () => {
  const lines = Array.from({ length: 40 }, (_, i) => `- item ${i + 1}: ${"word ".repeat(30).trim()}`)
  const long = { ...decision, detail: `**Heading**\n\n${lines.join("\n")}` }
  const [answer] = forms.formFields(long, "Rohit Roy")
  serverAccepts([answer])
  assert.ok(forms.rowsOf(answer.description) + answer.options.length <= forms.FORM_ROWS, `${forms.rowsOf(answer.description)} rows`)
  assert.ok(answer.options.some((option) => option.value === "show-all"))
  assert.equal(forms.followupFor(long, "show-all"), "show")
  const pages = forms.pagesOf(forms.plain(long.detail))
  assert.ok(pages.every((page) => forms.rowsOf(page) <= forms.PAGE_LINES))
  for (const line of lines) assert.ok(pages.some((page) => page.includes(line)), line)  // nothing is lost
  const words = Array.from({ length: 900 }, (_, i) => `w${i}`).join(" ")  // one paragraph longer than a page
  assert.equal(forms.pagesOf(words).join(" ").split(/\s+/).length, 900)
  assert.ok(!forms.formFields(decision, "Rohit Roy")[0].options.some((option) => option.value === "show-all"))
})

test("no form offers one choice as a multiselect, and a closed form is handled", async () => {
  const { readFileSync } = await import("node:fs")
  for (const path of ["../src/index.ts", "../src/decision-forms.ts", "../../../../src/dridh/approvals/actions.py"]) {
    const source = readFileSync(new URL(path, import.meta.url), "utf8")
    assert.doesNotMatch(source, /"multiselect"[^}\]]{0,200}max_?Items[:=] ?1\b/i, path)
  }
  assert.match(readFileSync(new URL("../src/index.ts", import.meta.url), "utf8"), /"form\.cancelled"[^\n]*formDismissed/)
})

test("a decision's follow-up form is never taken for the decision's own form", () => {
  const metadata = forms.formMetadata(decision)
  assert.equal(forms.findForm([{ id: "frm_1", metadata: { ...metadata, followup: "reason" } }], decision), null)
  assert.equal(forms.findForm([{ id: "frm_2", metadata }], { ...decision }).id, "frm_2")
  const document = { ...decision, revision: "abc-def" }  // a document's revision is no number
  assert.equal(forms.findForm([{ id: "frm_3", metadata: forms.formMetadata(document) }], document).id, "frm_3")
})

test("a form with many answers and a note still fits: the text gives way, not the choices", () => {
  const many = { ...decision, detail: Array.from({ length: 30 }, (_, i) => `- finding ${i}`).join("\n"),
    answers: Array.from({ length: 6 }, (_, i) => ({ value: `a${i}`, label: `Answer ${i}` })) }
  for (const note of ["", "The readable report was not finished. You can have it written again."]) {
    const [answer] = forms.formFields(many, "Rohit Roy", note)
    assert.equal(answer.options.length, 8)  // the six, "Show all of it" and "Change my name"
    assert.ok(forms.rowsOf(answer.description) + answer.options.length <= forms.FORM_ROWS)
  }
})

test("a long list of choices is chosen by area, then in parts, and every choice can be reached", () => {
  const all = [...["Research", "Reports", "Search"].flatMap((area) => Array.from({ length: 14 }, (_, i) => ({ value: `${area}.${i}`, label: `${area} · Setting ${i}` }))),
    { value: "not-now", label: "Not now" }]
  const first = forms.choicesFor(all, forms.CHOICE_ROWS)
  assert.deepEqual(first.map((choice) => choice.label), ["Research (14)", "Reports (14)", "Search (14)", "Not now"])
  const reached = new Set()
  const seen = new Set()
  const walk = (choices) => {
    assert.ok(choices.length <= forms.CHOICE_ROWS)
    for (const choice of choices) {
      const view = forms.viewOf(choice.value)
      if (!view) reached.add(choice.value)
      else if (!seen.has(choice.value)) { seen.add(choice.value); walk(forms.choicesFor(all, forms.CHOICE_ROWS, view)) }
    }
  }
  walk(first)
  assert.equal(reached.size, all.length)
  assert.equal(forms.viewOf("approve"), null)
})

test("a long checklist is split into parts that fit, and their answers are put together again", () => {
  const checklist = Array.from({ length: 10 }, (_, i) => `Item ${i}: data ownership, persistence, keys, indexes and retention are addressed or not applicable.`)
  const document = { kind: "document.design", subject: "d-1", title: "T", question: "Q", answers: [], checklist, revision: "rev-1" }
  const fields = forms.followupFields("ticks", document, "tick-checklist")
  serverAccepts(fields)
  assert.deepEqual(fields.map((field) => field.key), ["ticked", "ticked-2"])
  assert.deepEqual(fields.flatMap((field) => field.options.map((option) => option.value)), checklist)
  const detail = { id: "frm_t", metadata: forms.followupMetadata(document, "ticks", "tick-checklist"),
    state: { status: "answered", answer: { ticked: checklist.slice(0, 2), "ticked-2": checklist.slice(8) } } }
  assert.deepEqual(forms.decisionFrom(detail, "R").ticked, [...checklist.slice(0, 2), ...checklist.slice(8)])
})

test("a decision made somewhere else takes its form out of the chat, and nothing else", () => {
  const other = { ...decision, subject: "RS-9" }
  const newer = { ...decision, revision: Number(decision.revision ?? 1) + 1 }
  const open = new Map([["made", { decision }], ["reason", { decision, followup: true }], ["waits", { decision: other }], ["card", { decision, card: true }],
    ["menu", { decision, menu: [] }], ["action", { decision: { ...decision, offer: true } }]])
  assert.deepEqual(forms.settledForms(open, [other]), ["made", "reason"])
  assert.deepEqual(forms.settledForms(open, [other, newer]), [])                    // an outdated answer is still told apart
  assert.deepEqual(forms.settledForms(open, [other, newer], true), ["made", "reason"])  // until the new revision's form replaces it
})

test("Enter on a decision never approves, starts or merges: the first choice commits to nothing", () => {
  const first = (answers, more = {}) => forms.formFields({ ...decision, kind: "x", ...more, answers: answers.map((value) => ({ value, label: value })) }, "Rohit")[0].options[0].value
  assert.equal(first(["approve", "request-changes", "reject"]), "request-changes")               // it asks for a reason first
  assert.equal(first(["approve", "next-section", "request-changes"]), "next-section")
  assert.equal(first(["start", "change", "show-plan", "cancel"]), "show-plan")
  assert.equal(first(["complete", "not-now"]), "not-now")
  assert.equal(first(["approved", "rework"], { inputs: { rework: [{ key: "reason", type: "string" }] } }), "rework")
  assert.equal(first(["approve", "reject"], { detail: "A long text.\n".repeat(60) }), "show-all")
  assert.equal(first(["tick-checklist", "request-changes"]), "tick-checklist")
})

test("a refusal is never cut inside a word, and a changed source is said in plain words", () => {
  assert.equal(forms.refusalNotice("Approval is blocked while cited evidence is stale. Request changes so the Researcher re-captures it."),
    "Your answer wasn't recorded: a source has changed.")
  const long = forms.refusalNotice("something went wrong here ".repeat(30))
  assert.ok(long.length <= 241 && /(something|went|wrong|here)\u2026$/.test(long), long)
})

test("requesting changes suggests what to ask for when Dridh knows it; rejecting does not", () => {
  const blocked = { ...dossier, suggested_reason: "Read the changed source again." }
  assert.equal(forms.followupFields("reason", blocked, "request-changes")[0].default, "Read the changed source again.")
  assert.equal(forms.followupFields("reason", blocked, "reject")[0].default, undefined)
})

test("a line that introduces the next ones is never the last of a page: the findings go with their heading", () => {
  const text = ["Answer: Pilot Queue A.", "", "Readable report: written (revision 1). 8 findings, 8 verified.", "", "Top findings:", "- Queue A delivers exactly once (F-001; EV-001)", "- A vendor maintains it (F-008; EV-004)"].join("\n")
  const pages = forms.pagesOf(text, 5)
  assert.ok(!pages[0].includes("Top findings"), pages[0])
  assert.ok(pages[0].endsWith("8 findings, 8 verified."))
  assert.ok(pages[1].startsWith("Top findings:\n- Queue A"))
  for (const page of pages) assert.ok(forms.rowsOf(page) <= 5)
  assert.equal(pages.join("\n").replace(/\n+/g, "\n"), text.replace(/\n+/g, "\n"))  // nothing is left out
  assert.deepEqual(forms.pagesOf("One:\n" + "x".repeat(130), 2).map(forms.rowsOf), [1, 2])  // a lead alone on its page is not moved for ever
})
