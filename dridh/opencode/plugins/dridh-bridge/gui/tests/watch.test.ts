// When research needs the person, what the desktop plugin does (watch.ts), and the flags its evaluator dialog sends
// to `dridh jev add` (evaluator.ts).
import assert from "node:assert/strict"
import { test } from "node:test"
import { addFlags, baseFlags, shownPath, SYSTEMONE_PATH } from "../src/evaluator.ts"
import { needKey, noticeFor } from "../src/watch.ts"

test("only a brief or a comparison brings the Research tab forward; the rest is a notice", () => {
  assert.equal(noticeFor({ kind: "brief", title: "Agree the research brief" }), "open")
  assert.equal(noticeFor({ kind: "comparison", title: "Confirm how the options will be compared" }), "open")
  assert.equal(noticeFor({ kind: "dossier", title: "Decide on the dossier" }), "toast")
  assert.equal(noticeFor({ kind: "paused", title: "Paused: a budget limit was reached" }), "toast")
})

test("research the person stopped themselves is announced neither way", () => {
  assert.equal(noticeFor({ kind: "paused", title: "Stopped by you." }), "none")
})

test("a need is announced once: its key changes only when what it says changes", () => {
  const need = { kind: "dossier", title: "Decide on the dossier", detail: "Revision 1 is ready for your decision." }
  assert.equal(needKey("/p", "RS-001", need), needKey("/p", "RS-001", { ...need }))
  assert.notEqual(needKey("/p", "RS-001", need), needKey("/p", "RS-001", { ...need, detail: "Revision 2 is ready for your decision." }))
  assert.notEqual(needKey("/p", "RS-001", need), needKey("/q", "RS-001", need))
})

const systemone = { id: "opencode", kind: "systemone" }
const litellm = { id: "litellm", kind: "auto" }
const openrouter = { id: "openrouter", kind: "openai_compatible" }

test("a decision path is sent only when it differs from SystemOne's, written as Dridh calls it", () => {
  assert.equal(shownPath(""), SYSTEMONE_PATH)
  assert.equal(shownPath("v2/decide/"), "/v2/decide")
  assert.deepEqual(addFlags({ preset: systemone, address: "https://opencode.ai", path: SYSTEMONE_PATH }),
    ["--preset", "opencode", "--base-url", "https://opencode.ai", "--no-key-env"])  // no variable chosen: none is said, not the preset's
  assert.deepEqual(addFlags({ preset: systemone, address: "https://d.example.com", path: "v2/decide" }).slice(-2), ["--path", "/v2/decide"])
})

test("a chat model never gets a path, whether its preset says so, the person chose chat, or the test found one", () => {
  assert.ok(!addFlags({ preset: openrouter, address: "https://openrouter.ai/api/v1", path: "/x" }).includes("--path"))
  assert.deepEqual(addFlags({ preset: litellm, address: "http://localhost:4000", path: "/x", kind: "chat" }).slice(-2), ["--kind", "chat"])
  assert.deepEqual(addFlags({ preset: litellm, address: "http://localhost:4000", path: "/x" }, { detected_kind: "openai_compatible" }).slice(-2),
    ["--kind", "chat"])
})

test("for a provider found by testing, the tested kind wins; untested, the person's choice is sent", () => {
  assert.deepEqual(addFlags({ preset: litellm, address: "http://localhost:4000", kind: "chat" }, { detected_kind: "systemone" }).slice(-2),
    ["--kind", "decision"])
  assert.deepEqual(addFlags({ preset: litellm, address: "http://localhost:4000", kind: "decision", path: "/v2/decide" }).slice(-4),
    ["--kind", "decision", "--path", "/v2/decide"])
})

test("a key variable is sent only when the person chose one; otherwise the preset's own variable is explicitly dropped", () => {
  const flags = addFlags({ preset: systemone, address: "https://opencode.ai", keyEnv: "" })
  assert.ok(flags.includes("--no-key-env") && !flags.includes("--key-env"))
  const named = addFlags({ preset: systemone, address: "https://opencode.ai", keyEnv: "MY_KEY" })
  assert.ok(named.includes("--key-env") && !named.includes("--no-key-env"))
})

test("listing models sends the address, key name and, for another address, its name, and nothing else", () => {
  assert.deepEqual(baseFlags({ preset: { id: "custom", kind: "auto" }, address: " https://g.example.com/v1 ", keyEnv: "G_KEY", name: "gw" }),
    ["--preset", "custom", "--base-url", "https://g.example.com/v1", "--key-env", "G_KEY", "--name", "gw"])
  assert.deepEqual(baseFlags({ preset: openrouter, address: "https://openrouter.ai/api/v1", keyEnv: " ", name: "x" }),
    ["--preset", "openrouter", "--base-url", "https://openrouter.ai/api/v1", "--no-key-env"])
})
