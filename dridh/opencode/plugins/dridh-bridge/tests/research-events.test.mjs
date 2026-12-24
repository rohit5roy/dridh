// The plugin's side of research execution tracking (RESEARCH.md §3.2): the all-events cursor, gaps, interleaved
// conversations, the three-state idle observation, and re-subscription backoff.
import { test } from "node:test"
import assert from "node:assert/strict"

const { ResearchEvents, backoff, subscriptionLoop, supported, turnOf, usageTotals } = await import(new URL("../dist/research-events.js", import.meta.url))

const ev = (session, seq, type = "session.step.started", data = {}) =>
  ({ id: `evt_${session}_${seq}`, type, durable: { aggregateID: session, seq, version: 1 }, data: { sessionID: session, ...data } })

test("execution events separated by other durable events are not a gap", () => {
  const r = new ResearchEvents()
  r.bind("A")
  assert.equal(r.onEvent(ev("A", 100, "session.execution.started")).forward.continuousFrom, 100)
  r.onEvent(ev("A", 101))
  r.onEvent(ev("A", 102, "session.tool.called"))
  const end = r.onEvent(ev("A", 103, "session.execution.succeeded"))
  assert.equal(end.gap, undefined)
  assert.deepEqual([end.forward.seq, end.forward.continuousFrom], [103, 100])
})

test("a skipped number in the all-events cursor is a gap and restarts continuity", () => {
  const r = new ResearchEvents()
  r.bind("A")
  r.onEvent(ev("A", 10, "session.execution.started"))
  const out = r.onEvent(ev("A", 13, "session.execution.failed", { error: { type: "api", message: "boom" } }))
  assert.equal(out.gap, "A")
  assert.equal(out.forward.continuousFrom, 13) // Dridh therefore cannot pair it with the start at 10
  assert.deepEqual(out.forward.data, { error: { type: "api", message: "boom" } })
})

test("interleaved conversations each keep their own cursor and never see a false gap", () => {
  const r = new ResearchEvents()
  r.bind("A")
  r.bind("B")
  for (const [s, n] of [["A", 1], ["B", 50], ["A", 2], ["B", 51], ["C", 7], ["A", 3]]) assert.equal(r.onEvent(ev(s, n)).gap, undefined)
  assert.deepEqual(r.cursor("A"), { last: 3, continuousFrom: 1 })
  assert.deepEqual(r.cursor("B"), { last: 51, continuousFrom: 50 })
  assert.equal(r.cursor("C"), undefined) // unbound conversations never move a cursor
})

test("events without a durable envelope never move a cursor, and duplicates are dropped", () => {
  const r = new ResearchEvents()
  r.bind("A")
  r.onEvent(ev("A", 5))
  assert.deepEqual(r.onEvent({ type: "session.execution.started", data: { sessionID: "A" } }), {})
  assert.deepEqual(r.onEvent(ev("A", 5, "session.execution.started")), {})
  assert.deepEqual(r.cursor("A"), { last: 5, continuousFrom: 5 })
})

test("after a re-subscription the next event starts a new continuous run", () => {
  const r = new ResearchEvents()
  r.bind("A")
  r.onEvent(ev("A", 1, "session.execution.started"))
  r.resubscribed()
  const out = r.onEvent(ev("A", 2, "session.execution.succeeded"))
  assert.equal(out.forward.continuousFrom, 2) // anything could have been missed while disconnected
})

test("the idle observation contract classifies each case exactly", () => {
  const r = new ResearchEvents()
  const info = (time) => ({ id: "A", time })
  const ok = (time, version = "2.6.4") => ({ ok: true, version, info: info(time) })
  assert.deepEqual(r.classify("A", ok({ created: 1, updated: 2 })), { state: "unset" })
  assert.deepEqual(r.classify("A", ok({ created: 1, updated: 2, idle: 500 })), { state: "value", value: 500 })
  // a value seen before, idle now absent: contradicts the schema, never a reset to unset
  assert.deepEqual(r.classify("A", ok({ created: 1, updated: 2 })), { state: "unavailable" })
  const fresh = new ResearchEvents()
  assert.deepEqual(fresh.classify("B", ok({ created: 1, updated: 2, idle: 5 }, "2.1.0")), { state: "unavailable" })
  assert.deepEqual(fresh.classify("B", ok({ created: 1, updated: 2, idle: null })), { state: "unavailable" })
  assert.deepEqual(fresh.classify("B", ok({ created: 1, updated: 2, idle: "yesterday" })), { state: "unavailable" })
  assert.deepEqual(fresh.classify("B", ok({ created: 1, updated: 2, idle: 1.5 })), { state: "unavailable" })
  assert.deepEqual(fresh.classify("B", { ok: false }), { state: "unavailable" })
  assert.deepEqual(fresh.classify("B", { ok: true, version: "2.6.4", info: { id: "B" } }), { state: "unavailable" })
  assert.deepEqual(fresh.classify("B", { ok: true, version: "2.6.4", info: "nonsense" }), { state: "unavailable" })
})

test("supported OpenCode versions and growing re-subscription delays", () => {
  assert.equal(supported("2.6.0"), true)
  assert.equal(supported("2.6.4"), true)
  assert.equal(supported("2.5.9"), false)  // OpenCode 2.6 or later
  assert.equal(supported("2.2.5"), false)
  assert.equal(supported(undefined), false)
  assert.deepEqual([0, 1, 2, 3, 10].map(backoff), [1000, 2000, 4000, 8000, 60000])
})

test("a research refusal reaches the model with Dridh's details, not only its headline", async () => {
  const { researchError } = await import(new URL("../dist/index.js", import.meta.url))
  const { BridgeError } = await import(new URL("../dist/bridge-client.js", import.meta.url))
  const error = new BridgeError("VALIDATION_ERROR", "The result's unit is not the declared unit.", {
    details: ["computed h, declared hours"] })
  const surfaced = researchError(error)
  assert.equal(surfaced.message, "VALIDATION_ERROR: The result's unit is not the declared unit.\nDetails: computed h, declared hours")
  const withRecovery = researchError(new BridgeError("DEPENDENCY_UNAVAILABLE", "No web search provider is configured.", {
    details: ["mode: comparison"], recovery: "Add one under research.search in dridh.yaml." }))
  assert.equal(withRecovery.message, "DEPENDENCY_UNAVAILABLE: No web search provider is configured.\nDetails: mode: comparison\nWhat to do: Add one under research.search in dridh.yaml.")
  assert.equal(surfaced.code, "VALIDATION_ERROR")
})

test("a Researcher model call Dridh cannot confirm is stopped with words the person can act on", async () => {
  const { modelRefusal, RESEARCHER } = await import(new URL("../dist/index.js", import.meta.url))
  assert.equal(RESEARCHER, "dridh/researcher")
  assert.match(modelRefusal("opencode/m"), /could not confirm .*opencode\/m.*resume/)
  assert.equal(modelRefusal("opencode/m", "Research RS-001 would now be sent to opencode/m"), "Research RS-001 would now be sent to opencode/m")
})

test("the subscription loop reconciles at the start and after every re-subscription, at once when the stream had worked", async () => {
  const research = new ResearchEvents()
  research.bind("ses_r")
  const log = []
  const forwarded = []
  const controller = new AbortController()
  let streams = 0
  async function* stream() {
    streams += 1
    log.push(`subscribe ${streams}`)
    if (streams === 1) {
      yield ev("ses_r", 1, "session.execution.started")
      yield ev("ses_r", 2)
      throw new Error("the stream failed")  // a failure: re-subscribe
    }
    if (streams === 2) {
      yield ev("ses_r", 5, "session.execution.succeeded")  // 3 and 4 were lost while re-subscribing: a gap
      return  // the stream ended: re-subscribe
    }
    controller.abort()
  }
  await subscriptionLoop({
    subscribe: stream, research, signal: controller.signal,
    reconcile: (session) => log.push(`reconcile ${session}`),
    onEvent: (raw) => {
      const { forward, gap } = research.onEvent(raw)
      if (forward) forwarded.push([forward.type, forward.seq, forward.continuousFrom])
      if (gap) log.push(`gap ${gap}`)
    },
    delay: async (ms) => { log.push(`wait ${ms}`) }, later: () => {},
  })
  assert.deepEqual(log, ["reconcile ses_r", "subscribe 1", "wait 50", "reconcile ses_r", "subscribe 2",
    "gap ses_r", "wait 50", "reconcile ses_r", "subscribe 3"])
  assert.deepEqual(forwarded, [["session.execution.started", 1, 1], ["session.execution.succeeded", 5, 5]])
})

test("a model step's end is forwarded with its tokens and cost only, never its text or files", () => {
  const r = new ResearchEvents()
  r.bind("A")
  const step = r.onEvent(ev("A", 7, "session.step.ended", { finish: "stop", cost: 0.0042, files: ["secret.txt"], snapshot: "s1",
    tokens: { input: 1200, output: 300, reasoning: 50, cache: { read: 4000, write: 0 } } }))
  assert.equal(step.forward.type, "session.step.ended")
  assert.deepEqual(step.forward.data, { tokens: { input: 1200, output: 300, reasoning: 50, cache: { read: 4000, write: 0 } }, cost: 0.0042 })
})

test("a step that reports no figures is forwarded without them, so they read as unknown rather than zero", () => {
  const r = new ResearchEvents()
  r.bind("A")
  const step = r.onEvent(ev("A", 8, "session.step.ended", { finish: "stop" }))
  assert.deepEqual(step.forward.data, { tokens: { input: undefined, output: undefined, reasoning: undefined, cache: { read: undefined, write: undefined } }, cost: undefined })
})

test("every Dridh tool's refusal puts the code, details and what to do in the message text, with a trace line and no payload", async () => {
  const { surfaceError } = await import(new URL("../dist/index.js", import.meta.url))
  const { BridgeError } = await import(new URL("../dist/bridge-client.js", import.meta.url))
  const error = new BridgeError("BRIDGE_OPERATION_FAILED", "The Researcher can use only research operations.", {
    bridgeCode: "AUTHORIZATION_DENIED", details: ["source: plugin", "caller: build"], requestId: "req-7",
    recovery: "This is a Dridh Coordinator operation. Switch this session to the Dridh Coordinator agent (Tab / agent picker) and ask again." })
  const surfaced = surfaceError(error, { operation: "coordinator.status", agent: "build", startedAt: Date.now() - 5 })
  const lines = surfaced.message.split("\n")
  assert.equal(lines[0], "AUTHORIZATION_DENIED: The Researcher can use only research operations.")
  assert.equal(lines[1], "Details: source: plugin; caller: build")
  assert.match(lines[2], /^What to do: This is a Dridh Coordinator operation\. Switch this session to the Dridh Coordinator agent/)
  assert.match(lines[3], /^\(operation coordinator\.status · request req-7 · agent build · \d+ ms\)$/)
  assert.equal(surfaced.recovery, error.recovery) // the properties stay for callers that read them
})

test("the conversation's total is passed on as numbers only, and not at all when OpenCode does not say", () => {
  const tokens = { input: 10, output: 2, reasoning: 0, cache: { read: 5, write: 1 } }
  assert.deepEqual(usageTotals({ id: "A", title: "private", cost: 0, tokens }), { tokens, cost: 0 })
  for (const nothing of [undefined, {}, { cost: 1 }, { tokens }]) assert.equal(usageTotals(nothing), undefined)
})

test("a stream that cannot be opened is tried with growing delays, and one that worked resets them", async () => {
  const waits = []
  const controller = new AbortController()
  let streams = 0
  async function* stream() {
    streams += 1
    if (streams === 4) yield ev("ses_r", 1)  // this one works, then ends
    if (streams === 6) controller.abort()
    throw new Error("cut")
  }
  await subscriptionLoop({ subscribe: stream, research: new ResearchEvents(), signal: controller.signal, reconcile: () => {}, onEvent: () => {},
    delay: async (ms) => { waits.push(ms) }, later: () => {} })
  assert.deepEqual(waits, [1000, 2000, 4000, 50, 1000])  // it worked the fourth time: at once, then from the start again
})

test("after a cut the end of a turn is looked up once more, in case it fell in between", async () => {
  const research = new ResearchEvents()
  research.bind("ses_r")
  const checked = []
  let then
  const controller = new AbortController()
  let streams = 0
  await subscriptionLoop({ research, signal: controller.signal, reconcile: (session) => checked.push(session), onEvent: () => {},
    subscribe: async function* () { streams += 1; if (streams === 1) { yield ev("ses_r", 1); return } then(); controller.abort() },
    delay: async () => {}, later: (check) => { then = check } })
  assert.equal(checked.length, 3)  // at the start, before subscribing again, and after it
})

test("OpenCode's record of a turn is passed on as times and one word", () => {
  assert.deepEqual(turnOf({ time: { created: 1, busy: 5, idle: 9 }, outcome: "succeeded", title: "private" }), { busy: 5, idle: 9, outcome: "succeeded" })
  for (const nothing of [undefined, {}, { time: {} }]) assert.deepEqual(turnOf(nothing), {})
})
