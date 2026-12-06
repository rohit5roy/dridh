// The plugin's side of research execution tracking (RESEARCH.md §3.2): the all-events cursor, gaps, interleaved
// conversations, the three-state idle observation, and re-subscription backoff.
import { test } from "node:test"
import assert from "node:assert/strict"

const { ResearchEvents, backoff, supported } = await import(new URL("../dist/research-events.js", import.meta.url))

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
  const ok = (time, version = "2.4.4") => ({ ok: true, version, info: info(time) })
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
  assert.deepEqual(fresh.classify("B", { ok: true, version: "2.4.4", info: { id: "B" } }), { state: "unavailable" })
  assert.deepEqual(fresh.classify("B", { ok: true, version: "2.4.4", info: "nonsense" }), { state: "unavailable" })
})

test("supported OpenCode versions and growing re-subscription delays", () => {
  assert.equal(supported("2.2.5"), true)
  assert.equal(supported("2.4.4"), true)
  assert.equal(supported("2.2.4"), false)
  assert.equal(supported(undefined), false)
  assert.deepEqual([0, 1, 2, 3, 10].map(backoff), [1000, 2000, 4000, 8000, 60000])
})

test("a research refusal reaches the model with Dridh's details, not only its headline", async () => {
  const { researchError } = await import(new URL("../dist/index.js", import.meta.url))
  const { BridgeError } = await import(new URL("../dist/bridge-client.js", import.meta.url))
  const error = new BridgeError("VALIDATION_ERROR", "The result's unit is not the declared unit.", {
    details: ["computed h, declared hours"] })
  const surfaced = researchError(error)
  assert.equal(surfaced.message, "The result's unit is not the declared unit.\ncomputed h, declared hours")
  assert.equal(surfaced.code, "VALIDATION_ERROR")
})

test("a Researcher model call Dridh cannot confirm is stopped with words the person can act on", async () => {
  const { modelRefusal, RESEARCHER } = await import(new URL("../dist/index.js", import.meta.url))
  assert.equal(RESEARCHER, "dridh/researcher")
  assert.match(modelRefusal("opencode/m"), /could not confirm .*opencode\/m.*resume/)
  assert.equal(modelRefusal("opencode/m", "Research RS-001 would now be sent to opencode/m"), "Research RS-001 would now be sent to opencode/m")
})
