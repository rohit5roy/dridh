// The engineering checks as the panels show them: states, grouping, the three-item limit, accepted
// and expired exceptions, blocking delivery findings first, and the empty state.
import { test } from "node:test"
import assert from "node:assert/strict"

const view = await import(new URL("../dist/engineering-view.js", import.meta.url))

const check = (over = {}) => ({ check: "architecture", state: "passed", label: "passed", reason: "", findings: [], ...over })

test("a state is said in words, never as a code", () => {
  assert.equal(view.checkLabel("not_defined"), "not defined in the design")
  assert.equal(view.checkLabel("not_run"), "not run yet")
  assert.equal(view.checkLabel("failed"), "failed")
  assert.equal(view.checkLabel("advisory"), "advised")
})

test("a card shows at most three findings and counts the rest", () => {
  const long = ["one", "two", "three", "four", "five"]
  assert.deepEqual(view.shownFindings(long), { shown: ["one", "two", "three"], more: 2 })
  assert.deepEqual(view.shownFindings(["one"]), { shown: ["one"], more: 0 })
  assert.deepEqual(view.shownFindings([]), { shown: [], more: 0 })
})

test("each group is summarised on one line", () => {
  assert.equal(view.groupSummary({ enforced: "1 failed · 2 passed", measured: "2 warnings", reviewed: "" }),
    "Enforced: 1 failed · 2 passed · Measured: 2 warnings")
  assert.equal(view.groupSummary({}), "")
})

test("an exception says who accepted it until when and why; an expired one says it expired", () => {
  const accepted = { reviewer: "Rohit", expires: "2027-01-31", reason: "Legacy adapter" }
  assert.equal(view.exceptionLine(accepted), "accepted by Rohit until 2027-01-31: Legacy adapter")
  assert.equal(view.exceptionLine({ ...accepted, expired: true }), "exception expired on 2027-01-31: Legacy adapter")
  assert.equal(view.exceptionLine(null), "")
})

test("delivery findings put blocking ones first and keep the rest in order", () => {
  const findings = [{ id: "a", blocking: false }, { id: "b", blocking: true }, { id: "c", blocking: false }, { id: "d", blocking: true }]
  assert.deepEqual(view.blockingFirst(findings).map((f) => f.id), ["b", "d", "a", "c"])
  assert.deepEqual(findings.map((f) => f.id), ["a", "b", "c", "d"])  // the input is not changed
})

test("the empty state is one plain line, only when the design defines no rules", () => {
  assert.equal(view.emptyState({ defined: false }), view.EMPTY_STATE)
  assert.equal(view.emptyState({ defined: true }), null)
  assert.equal(view.emptyState(undefined), null)
})

test("checks needing attention are the failed and warning ones, enforced before measured", () => {
  const card = { defined: true, counts: {}, groups: {
    enforced: [check({ state: "failed" }), check({ check: "invariants" })],
    measured: [check({ check: "measured", state: "warning" })],
    reviewed: [check({ check: "design", state: "advisory" })] } }
  assert.deepEqual(view.checksNeedingAttention(card).map((c) => c.check), ["architecture", "measured"])
  assert.deepEqual(view.GROUP_ORDER, ["enforced", "measured", "reviewed"])
})
