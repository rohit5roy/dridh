// The decision forms as a person meets them: the plugin's setup runs against a stand-in OpenCode, the bridge is a stand-in too
// (fake-approvals.mjs). Each test is something that went wrong in a real run.
import { test } from "node:test"
import assert from "node:assert/strict"
import { existsSync, mkdtempSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join, resolve } from "node:path"
import { fileURLToPath } from "node:url"
import { changeState, readState } from "./fake-state.mjs"

const root = resolve(fileURLToPath(new URL("..", import.meta.url)))
process.env.DRIDH_NO_AUTO_UPDATE = "1"
process.env.DRIDH_JOB_POLL_MS = "50"
const plugin = await import(new URL("../dist/index.js", import.meta.url))
const COORDINATOR = "dridh/coordinator"
const DOCUMENT = { kind: "document.design", subject: "designer-1", title: "The technical design is waiting for you", question: "The technical design is waiting for you",
  about: "the technical design of Orders", revision: "rev-1", sha256: "a".repeat(64), continues: "Carry on after the technical design decision.",
  answers: [{ value: "approve", label: "Approve it" }, { value: "request-changes", label: "Request changes" }, { value: "reject", label: "Reject it" }] }
const LOT = { kind: "execute.lot", subject: "run#1", title: "Lot 1 is waiting for your verdict", question: "Lot 1 is waiting for your verdict",
  answers: [{ value: "approved", label: "Approve the lot" }, { value: "rework", label: "Send it back for rework" }], long: ["approved"],
  inputs: { rework: [{ key: "reason", type: "string", title: "What must change?" }] } }
const until = async (test, what) => {
  for (let i = 0; i < 200; i++) { const found = await test(); if (found) return found; await new Promise((r) => setTimeout(r, 50)) }
  assert.fail(`did not happen in 10 s: ${what}`)
}

async function opencode(state, { sessions = [], worker = false, quick } = {}) {
  const folder = mkdtempSync(join(tmpdir(), "dridh-forms-"))
  const file = join(folder, "state.json")
  writeFileSync(file, JSON.stringify(state))
  process.env.DRIDH_BIN = join(root, "tests", "fake-approvals.mjs")
  process.env.FAKE_STATE = file
  if (worker) process.env.DRIDH_WORKER = "1"; else delete process.env.DRIDH_WORKER
  const made = new Map(); const woken = []; const waiting = []; let wake
  const say = (event) => { waiting.push(event); wake?.() }
  let count = 0
  const hook = async () => ({ dispose: async () => {} })
  const commands = new Map()
  const ctx = {
    app: { version: "2.6.7" }, location: { directory: folder },
    tool: { transform: async (build) => { build({ namespace: () => {}, add: () => {} }); return { dispose: async () => {} } }, hook },
    command: { transform: async (build) => { build({ add: (command) => commands.set(command.name, command) }) }, reload: async () => {} },
    session: { hook, list: async () => ({ data: sessions }), get: async () => ({ data: {} }), synthetic: async (input) => { woken.push(input) },
      form: {
        create: async (input) => { const id = `frm_${++count}`; made.set(id, { id, ...input, open: true })
          const now = quick?.(made.get(id))  // answered before the plugin is told the form's number
          if (now) { if (now === "close") close(made.get(id)); else answer(made.get(id), now); await new Promise((r) => setTimeout(r, 30)) }
          return { id } },
        list: async ({ sessionID }) => [...made.values()].filter((form) => form.open && form.sessionID === sessionID),
        get: async ({ formID }) => made.get(formID), cancel: async ({ formID }) => { made.get(formID).open = false },
      } },
    permission: { hook },
    event: { subscribe: () => ({ async *[Symbol.asyncIterator]() { for (;;) { while (waiting.length) yield waiting.shift(); await new Promise((r) => { wake = r }) } } }) },
  }
  const stop = await plugin.default.setup(ctx)
  const open = () => [...made.values()].filter((form) => form.open)
  const answer = (form, values) => {
    form.open = false
    form.state = { status: "answered", answer: values }
    say({ type: "form.replied", data: { sessionID: form.sessionID, id: form.id } })
  }
  const close = (form) => { form.open = false; say({ type: "form.cancelled", data: { sessionID: form.sessionID, id: form.id } }) }
  const read = () => readState(file)
  return { folder, open, made, woken, answer, close, read, stop, commands, write: (more) => changeState(file, (state) => { Object.assign(state, more) }),
    form: (match, what) => until(() => open().find(match), what) }
}
const chat = [{ id: "ses_c", agent: COORDINATOR }]
const isDecision = (kind) => (form) => form.metadata.kind === kind && !form.metadata.followup

test("after a restart the decision that waited is asked again, without anyone writing in the chat", async () => {
  const app = await opencode({ decisions: [DOCUMENT], reviewer: "Rohit" }, { sessions: [{ id: "ses_other", agent: "build" }, ...chat] })
  try {
    const form = await app.form(isDecision("document.design"), "the form")
    assert.equal(form.sessionID, "ses_c")
  } finally { await app.stop() }
})

test("an answer is recorded even when Dridh no longer knows the secret: it registers again, once", async () => {
  const app = await opencode({ decisions: [DOCUMENT], reviewer: "Rohit", forgetSecrets: true }, { sessions: chat })
  try {
    app.answer(await app.form(isDecision("document.design"), "the form"), { answer: "approve" })
    await until(() => app.read().recorded?.length, "the decision to be recorded")
    assert.equal(app.read().recorded[0].answer, "approve")
    assert.equal(app.read().calls.filter((call) => call.operation === "approval.secret").length, 2)
  } finally { await app.stop() }
})

test("an OpenCode that Dridh started for an agent registers nothing, asks nothing and writes no file", async () => {
  const app = await opencode({ decisions: [DOCUMENT], reviewer: "Rohit" }, { sessions: chat, worker: true })
  try {
    await new Promise((r) => setTimeout(r, 2500))
    assert.equal(app.made.size, 0)
    assert.ok(!(app.read().calls ?? []).some((call) => call.operation.startsWith("approval.")))
    assert.ok(!existsSync(join(app.folder, ".opencode", "dridh", "mcp-live.alive")))
  } finally { await app.stop(); delete process.env.DRIDH_WORKER }
})

test("the name is asked once, also when the first answer only shows something", async () => {
  const plan = { ...DOCUMENT, kind: "research.report", subject: "RS-1", answers: [{ value: "approve", label: "Approve" }, { value: "read-report", label: "Read the report" }] }
  const app = await opencode({ decisions: [plan] }, { sessions: chat })
  try {
    const first = await app.form(isDecision("research.report"), "the form")
    assert.deepEqual(first.fields.map((field) => field.key), ["answer", "name"])
    app.answer(first, { answer: "read-report", name: "Asha" })
    app.answer(await app.form((form) => form.metadata.kind === "card.report-text", "the report"), { answer: "ok" })
    const again = await app.form(isDecision("research.report"), "the decision again")
    assert.deepEqual(again.fields.map((field) => field.key), ["answer"])
    assert.equal(app.read().reviewer, "Asha")  // and kept for the next start
    app.answer(again, { answer: "approve" })
    await until(() => app.read().recorded?.length, "the decision to be recorded")
    assert.equal(app.read().recorded[0].reviewer, "Asha")
  } finally { await app.stop() }
})

test("the next question comes right after an answer, without waiting for any agent", async () => {
  const ask = (n) => ({ ...DOCUMENT, kind: "research.question", subject: "RS-1", revision: n, title: `Question ${n}`, question: `Question ${n}`, answers: [{ value: "unknown", label: "I don't know" }] })
  const app = await opencode({ decisions: [ask(1)], reviewer: "Asha", next: [ask(2)] }, { sessions: chat })
  try {
    app.answer(await app.form((form) => form.title === "Question 1", "the first question"), { answer: "unknown" })
    await app.form((form) => form.title === "Question 2", "the second question")
  } finally { await app.stop() }
})

test("what was written for an answer that was refused is in the field again, and goes to the agent once recorded", async () => {
  const app = await opencode({ decisions: [DOCUMENT], reviewer: "Rohit", refuse: "The database is locked." }, { sessions: chat })
  try {
    const choose = async () => app.answer(await app.form(isDecision("document.design"), "the form"), { answer: "request-changes" })
    await choose()
    app.answer(await app.form((form) => form.metadata.followup === "reason", "the reason"), { reason: "Prices include tax" })
    const again = await app.form(isDecision("document.design"), "the decision again")
    assert.match(again.fields[0].description, /wasn't recorded: The database is locked/)
    await choose()
    const reason = await app.form((form) => form.metadata.followup === "reason", "the reason again")
    assert.equal(reason.fields[0].default, "Prices include tax")
    app.answer(reason, { reason: "Prices include tax" })
    const wake = await until(() => app.woken[0], "the Coordinator to be told")
    assert.match(wake.text, /They wrote: "Prices include tax"/)
    assert.equal(wake.description, "Dridh: continuing with the technical design of Orders")
  } finally { await app.stop() }
})

test("a finished action is said on the decision that follows, and leaves no card between two decisions", async () => {
  const app = await opencode({ decisions: [LOT], reviewer: "Rohit", queued: "job-1", next: [{ ...LOT, subject: "run#2", title: "Lot 2 is waiting for your verdict" }] }, { sessions: chat })
  try {
    app.answer(await app.form(isDecision("execute.lot"), "lot 1"), { answer: "approved" })
    await app.form((form) => form.metadata.kind === "card.job", "the card that says it started")
    app.write({ job: { status: "DONE", title: "Lot 1: approve the lot" } })
    await until(() => !app.open().some((form) => form.metadata.kind === "card.job"), "the started card to close")
    const next = await app.form((form) => form.metadata.subject === "run#2", "lot 2")
    assert.equal(app.open().length, 1)
    assert.ok([...app.made.values()].filter((form) => form.metadata.kind === "card.job").length === 1)
    assert.match(next.fields[0].description, /^Done: Lot 1: approve the lot\./)
  } finally { await app.stop() }
})

test("/dridh-decisions opens the decision itself", async () => {
  const app = await opencode({ decisions: [DOCUMENT], reviewer: "Rohit" })
  try {
    await app.commands.get("dridh-decisions").execute({ sessionID: "ses_here" })
    assert.ok(app.open().some((form) => isDecision("document.design")(form) && form.sessionID === "ses_here"))
    assert.ok(!app.open().some((form) => form.metadata.kind === "card.decisions"))
  } finally { await app.stop() }
})

const PAUSED = { kind: "research.control", subject: "RS-1", title: "Resume or close research RS-1", question: "Resume or close research RS-1", offer: true,
  continues: "Continue RS-1: hand the same session to the Researcher now.", answers: [{ value: "resume", label: "Resume it where it stopped" },
    { value: "close", label: "Close it for good" }, { value: "not-now", label: "Not now" }] }

for (const [answer, goesOn] of [["resume", true], ["close", false]]) {
  test(`${answer}: the Coordinator is ${goesOn ? "told to go on, after the command has run" : "not told to go on"}`, async () => {
    const app = await opencode({ decisions: [PAUSED], reviewer: "Rohit", queued: "job-9", job: { status: "DONE", title: "RS-1" } }, { sessions: chat })
    try {
      await until(() => app.read().secrets?.length, "the plugin has started")
      await app.commands.get("dridh-actions").execute({ sessionID: "ses_c" })
      app.answer(await app.form((form) => form.metadata.kind === "menu.actions", "the menu"), { answer: "0" })
      app.answer(await app.form(isDecision("research.control"), "the form"), { answer })
      if (goesOn) {
        const said = await until(() => app.woken[0], "the Coordinator told")
        assert.match(said.text, /hand the same session to the Researcher now/)
        assert.equal(app.woken.length, 1)
        assert.equal(app.open().some((form) => form.metadata.kind === "card.job"), false)  // no card that says only "done"
      } else {
        await app.form((form) => form.metadata.kind === "card.job", "the result")
        assert.equal(app.woken.length, 0)
      }
    } finally { await app.stop() }
  })
}

test("an answer that is faster than the form's number still counts, and the next part of the list comes", async () => {
  const answers = Array.from({ length: 20 }, (_, i) => ({ value: `shop/model-${i}`, label: `Model ${i}` }))
  const PICK = { kind: "models.pick", subject: "strong", title: "Which strong model?", question: "Which strong model?", sha256: "b".repeat(64), answers }
  let asked = 0
  const app = await opencode({ decisions: [PICK], reviewer: "Rohit" }, { sessions: chat, quick: (form) => {
    if (form.metadata.kind !== "models.pick") return undefined
    asked += 1
    const options = form.fields[0].options.map((option) => option.value)
    return { answer: options.includes("shop/model-12") ? "shop/model-12" : options.filter((value) => value.startsWith("view:")).at(asked === 1 ? 0 : -1) }
  } })
  try {
    await until(() => app.read().recorded?.length, "the model to be recorded")
    assert.equal(app.read().recorded[0].answer, "shop/model-12")
    assert.ok(asked >= 2, "it was on a later part of the list")
  } finally { await app.stop() }
})

test("closing a card brings its decision back, however fast; closing the decision leaves it alone", async () => {
  const plan = { ...DOCUMENT, kind: "research.report", subject: "RS-1", answers: [{ value: "approve", label: "Approve" }, { value: "read-report", label: "Read the report" }] }
  for (const quick of [undefined, (form) => form.metadata.kind === "card.report-text" ? "close" : undefined]) {
    const app = await opencode({ decisions: [plan], reviewer: "Rohit" }, { sessions: chat, quick })
    try {
      app.answer(await app.form(isDecision("research.report"), "the form"), { answer: "read-report" })
      if (!quick) app.close(await app.form((form) => form.metadata.kind === "card.report-text", "the report"))
      const again = await app.form(isDecision("research.report"), "the decision again")
      app.close(again)
      const count = app.made.size
      await new Promise((r) => setTimeout(r, 2000))
      assert.equal(app.made.size, count, "it is not pushed back at the person")
      assert.ok(!app.read().recorded?.length)
    } finally { await app.stop() }
  }
})
