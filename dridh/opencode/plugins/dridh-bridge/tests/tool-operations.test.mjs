// The tools refuse the decision-recording operation by name; the read-only listing stays available to the Coordinator.
import { test } from "node:test"
import assert from "node:assert/strict"

const { NEVER_FROM_TOOLS, refuseFromTools } = await import(new URL("../dist/tool-operations.js", import.meta.url))

test("recording a decision and setting the handler's secret are refused to every tool, by name", () => {
  assert.deepEqual(NEVER_FROM_TOOLS, ["approval.record", "approval.secret"])
  assert.throws(() => refuseFromTools("approval.record"), /not available to any agent/)
  assert.throws(() => refuseFromTools("approval.secret"), /not available to any agent/)
})

test("reading what waits and every other operation is not refused here", () => {
  for (const operation of ["approval.pending", "research.status", "runtime.ping", undefined]) {
    assert.doesNotThrow(() => refuseFromTools(operation))
  }
})
