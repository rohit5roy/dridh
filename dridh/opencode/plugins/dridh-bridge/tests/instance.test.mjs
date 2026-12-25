import assert from "node:assert/strict"
import test from "node:test"

import { takeOver } from "../dist/instance.js"

test("a new copy ends the one before it, once, and a part that fails does not keep the rest running", () => {
  const scope = {}
  const ended = []
  const first = takeOver("part", scope)
  first(() => { throw new Error("no") })
  first(() => ended.push("first"))
  const second = takeOver("part", scope)
  second(() => ended.push("second"))
  assert.deepEqual(ended, ["first"])
  first(() => ended.push("late")) // what the ended copy starts afterwards ends at once
  assert.deepEqual(ended, ["first", "late"])
  takeOver("another part", scope)
  assert.deepEqual(ended, ["first", "late"])
  takeOver("part", scope)
  assert.deepEqual(ended, ["first", "late", "second"])
})
