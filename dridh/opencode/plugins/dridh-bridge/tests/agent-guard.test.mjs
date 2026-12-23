// Agents may never read or edit the form-handler secret or Dridh's state database.
import { test } from "node:test"
import assert from "node:assert/strict"
import { readFileSync } from "node:fs"

const guard = await import(new URL("../dist/agent-guard.js", import.meta.url))
const workspace = "/home/me/projects/orders"
const home = "/home/me"

test("a read or edit of the secret or the state database (or under them) is protected", () => {
  const secret = "/home/me/.local/state/dridh/form-secret"
  const database = "/home/me/projects/orders/.opencode/dridh/state/dridh.sqlite"
  for (const action of ["read", "edit"]) {
    assert.equal(guard.protects(action, [secret], workspace, home), true, action)
    assert.equal(guard.protects(action, [database], workspace, home), true, action)
    assert.equal(guard.protects(action, [`${database}-wal`], workspace, home), true, action)  // its WAL beside it
    assert.equal(guard.protects(action, [`${secret}.tmp`], workspace, home), true, action)
  }
})

test("other actions and other files are left alone", () => {
  assert.equal(guard.protects("bash", ["/home/me/.local/state/dridh/form-secret"], workspace, home), false)
  assert.equal(guard.protects("read", ["/home/me/.local/state/other/file"], workspace, home), false)
  assert.equal(guard.protects("read", [`${workspace}/src/orders.py`], workspace, home), false)
  assert.equal(guard.protects("edit", [], workspace, home), false)
  assert.deepEqual(guard.protectedPaths(workspace, home).length, 2)
})


test("the server plugin registers the rule on OpenCode's permission hook", () => {
  const source = readFileSync(new URL("../src/index.ts", import.meta.url), "utf8")
  assert.match(source, /permission\.hook\("evaluate"/)
  assert.match(source, /evaluation\.effect = "deny"/)
  assert.match(source, /protects\(evaluation\.action, evaluation\.resources/)
})
