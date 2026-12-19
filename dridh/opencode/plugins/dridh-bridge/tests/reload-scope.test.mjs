// What a Dridh file change reloads: only the registry whose folder changed, never MCP or tools, never runtime state.
import { test } from "node:test"
import assert from "node:assert/strict"

const scope = await import(new URL("../dist/reload-scope.js", import.meta.url))
const base = "/home/me/.config/opencode"
const targets = scope.reloadScope(base)

test("100 writes to the state database and the stamp reload nothing", () => {
  const writes = []
  for (let i = 0; i < 50; i += 1) {
    writes.push(`${base}/dridh/state/dridh.sqlite`, `${base}/dridh/state/dridh.sqlite-wal`, `${base}/dridh/stamp`)
  }
  assert.deepEqual(scope.reloadsFor(writes, targets), [])
  assert.equal(scope.registryFor(`${base}/dridh/state/dridh.sqlite`, targets), null)
  assert.equal(scope.registryFor(`${base}/dridh/logs/plugin.log`, targets), null)
  assert.equal(scope.registryFor(`${base}/dridh/evidence/EV-001.txt`, targets), null)
  assert.equal(scope.registryFor(`${base}/dridh/mcp-live.json`, targets), null)
})

test("editing an installed agent file reloads agents once, and nothing else", () => {
  assert.deepEqual(scope.reloadsFor([`${base}/agents/dridh/coordinator.md`], targets), ["agent"])
  assert.deepEqual(scope.reloadsFor([`${base}/agents/dridh/coordinator.md`, `${base}/agents/dridh/researcher.md`], targets), ["agent"])
})

test("commands and skills reload only their own registry", () => {
  assert.deepEqual(scope.reloadsFor([`${base}/commands/dridh/review.md`], targets), ["command"])
  assert.deepEqual(scope.reloadsFor([`${base}/skills/dridh/research/SKILL.md`], targets), ["skill"])
  assert.deepEqual(scope.reloadsFor([`${base}/agents/dridh/a.md`, `${base}/skills/dridh/s/SKILL.md`], targets), ["agent", "skill"])
})

test("a file no registry owns reloads nothing", () => {
  assert.deepEqual(scope.reloadsFor([`${base}/opencode.json`, `${base}/dridh/install-manifest.json`], targets), [])
})

test("a changed plugin file is told apart from the manifest that recorded it", () => {
  const manifest = { "dist/index.js": "aaa", "tui/index.tsx": "bbb" }
  assert.equal(scope.codeChanged(manifest, { "dist/index.js": "aaa", "tui/index.tsx": "bbb" }), false)
  assert.equal(scope.codeChanged(manifest, { "dist/index.js": "ccc", "tui/index.tsx": "bbb" }), true)
  assert.equal(scope.codeChanged(null, { "dist/index.js": "ccc" }), false)
})
