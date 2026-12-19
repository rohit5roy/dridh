// The status row's action dispatch: the command the backend supplies decides what runs.
import { test } from "node:test"
import assert from "node:assert/strict"

import { statusAction } from "../src/status-actions.ts"

test("each Jev command maps to its own action, never to a fixed check", () => {
  assert.deepEqual(statusAction(["jev", "setup"]), { kind: "setup" })
  assert.deepEqual(statusAction(["jev", "key", "openrouter"]), { kind: "key", provider: "openrouter" })
  assert.deepEqual(statusAction(["jev", "check"]), { kind: "check" })
})

test("a key command without a provider, an unknown Jev command or no command does nothing", () => {
  assert.deepEqual(statusAction(["jev", "key"]), { kind: "none" })
  assert.deepEqual(statusAction(["jev", "remove", "x"]), { kind: "none" })
  assert.deepEqual(statusAction(["jev"]), { kind: "none" })
  assert.deepEqual(statusAction([]), { kind: "none" })
  assert.deepEqual(statusAction(undefined), { kind: "none" })
})

test("search keeps its own command, run as given", () => {
  assert.deepEqual(statusAction(["searxng", "install"]), { kind: "searxng", command: ["searxng", "install"] })
  assert.deepEqual(statusAction(["something", "else"]), { kind: "none" })
})

test("rebuilding or moving the workspace is a decision the person types, and nothing else under `workspace` is", () => {
  assert.deepEqual(statusAction(["workspace", "recreate"]), { kind: "workspace", command: ["workspace", "recreate"] })
  assert.deepEqual(statusAction(["workspace", "relocate"]), { kind: "workspace", command: ["workspace", "relocate"] })
  assert.deepEqual(statusAction(["workspace", "diagnose"]), { kind: "none" })
})
