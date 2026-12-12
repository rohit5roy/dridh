// The engineering view-model as the desktop panel reads it: the states in words, the three-item limit,
// grouping, exceptions, blocking findings first, and the empty state (the logic is shared with the TUI).
import { test } from "node:test"
import assert from "node:assert/strict"

import { blockingFirst, checkLabel, emptyState, exceptionLine, groupSummary, shownFindings } from "../../src/engineering-view.ts"

void (null as unknown as Parameters<typeof checkLabel>)  // the module is plain functions; no DOM is needed

test("states are read in words", () => {
  assert.equal(checkLabel("not_defined"), "not defined in the design")
  assert.equal(checkLabel("warning"), "warning")
})

test("a card keeps three findings and counts the rest", () => {
  assert.deepEqual(shownFindings(["a", "b", "c", "d"]), { shown: ["a", "b", "c"], more: 1 })
})

test("groups and exceptions read as one line each", () => {
  assert.equal(groupSummary({ enforced: "1 failed", measured: "2 warnings" }), "Enforced: 1 failed · Measured: 2 warnings")
  assert.match(exceptionLine({ reviewer: "R", expires: "2027-01-01", reason: "why" }), /accepted by R until 2027-01-01/)
  assert.match(exceptionLine({ reviewer: "R", expires: "2020-01-01", reason: "why", expired: true }), /expired/)
})

test("blocking findings come first and the empty state is one line", () => {
  assert.deepEqual(blockingFirst([{ id: "a" }, { id: "b", blocking: true }]).map((f) => f.id), ["b", "a"])
  assert.equal(emptyState({ defined: false }), "This design does not define engineering rules; the checks that need them did not run.")
  assert.equal(emptyState({ defined: true }), null)
})
