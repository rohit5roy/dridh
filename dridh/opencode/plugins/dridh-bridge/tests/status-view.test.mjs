// The status row both panels show: each state, the row, the entries, the first action and the partial cases.
import { test } from "node:test"
import assert from "node:assert/strict"

const view = await import(new URL("../dist/status-view.js", import.meta.url))

const payload = {
  symbols: { ok: "●", attention: "▲", off: "○", unknown: "?" },
  summary: "Jev ▲   Search ●   Browse ○   Docker ●   Workspace ●",
  items: [
    { id: "jev", label: "Jev", state: "attention", reason: "The key is missing (OPENCODE_PROVIDER_CREDENTIAL).", action: { label: "Set the key", command: ["jev", "key", "opencode"] }, checked_at: "2026-12-14T09:30:00+00:00" },
    { id: "search", label: "Search", state: "ok", reason: "Dridh's SearXNG is running.", action: { label: "Prepare search", command: ["searxng", "install"] } },
    { id: "browse", label: "Browse", state: "off", reason: "No browser MCP server is configured." },
    { id: "docker", label: "Docker", state: "ok", reason: "Docker is running." },
    { id: "workspace", label: "Workspace", state: "ok", reason: "Workspace is set up." },
  ],
}

test("the row is exactly what Python computed, and empty when there is none", () => {
  assert.equal(view.statusRow(payload), payload.summary)
  assert.equal(view.statusRow(undefined), "")
  assert.equal(view.statusRow({}), "")
})

test("each state has a symbol and a tone, never colour alone", () => {
  assert.deepEqual(["ok", "attention", "off", "unknown"].map(view.statusTone), ["success", "attention", "muted", "muted"])
  assert.equal(view.statusSymbol("attention", payload.symbols), "▲")
  assert.equal(view.statusSymbol("attention"), "▲")  // its own fallback when the payload has no map
  assert.equal(view.statusTone("something-new"), "muted")
})

test("entries keep the order and skip anything the panel cannot read", () => {
  const withJunk = { ...payload, items: [...payload.items, { id: "x", label: "X", state: "weird" }, null] }
  const entries = view.statusEntries(withJunk)
  assert.deepEqual(entries.map((e) => e.id), ["jev", "search", "browse", "docker", "workspace"])
  assert.equal(entries[0].symbol, "▲")
  assert.equal(entries[1].action, "Prepare search")
})

test("what needs a person, and the first action, come from the payload", () => {
  assert.deepEqual(view.statusAttention(payload).map((i) => i.id), ["jev"])
  assert.deepEqual(view.firstAction(payload), { id: "jev", label: "Set the key", command: ["jev", "key", "opencode"] })
  assert.equal(view.firstAction({ items: [{ id: "b", label: "B", state: "off", reason: "" }] }), undefined)
})

test("the last check is said in words, or said to be missing", () => {
  assert.equal(view.checkedLine(payload.items[0]), "last checked 2026-12-14 09:30")
  assert.equal(view.checkedLine(payload.items[1]), "")  // ok, never checked: nothing to say
  assert.equal(view.checkedLine({ ...payload.items[1], state: "unknown" }), "not checked yet")
  assert.equal(view.checkedLine(undefined), "")  // no item, nothing to say
})

test("the other MCP servers are lines under the Browse row, each with its own state", async () => {
  const { statusEntries } = await import(new URL("../dist/status-view.js", import.meta.url))
  const payload = { items: [{ id: "browse", label: "Browse", state: "ok", reason: "Browse is connected.",
    details: [{ name: "docs-search", state: "failed", error: "spawn npx ENOENT", note: "docs-search: failed — spawn npx ENOENT" }] }] }
  const [entry] = statusEntries(payload)
  assert.equal(entry.state, "ok")
  assert.deepEqual(entry.details, ["docs-search: failed — spawn npx ENOENT"])
})

test("what Jev said is words, never its code", () => {
  assert.equal(view.jevSays("FALLBACK_DETERMINISTIC"), "gave no advice")
  assert.equal(view.jevSays("READY_FOR_REVIEW"), "says it is ready for review")
  assert.equal(view.jevSays("SOMETHING_NEW"), "something new")
  assert.equal(view.jevSays(undefined), "gave no advice")
})
