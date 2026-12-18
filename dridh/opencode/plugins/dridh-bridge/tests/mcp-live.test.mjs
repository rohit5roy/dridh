// OpenCode's live MCP status reaches Dridh's status view as a small file of names and states, nothing else.
import assert from "node:assert/strict"
import { mkdtemp, readFile } from "node:fs/promises"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { test } from "node:test"

const { liveServers, writeLive, MCP_LIVE_FILE, MCP_ALIVE_FILE } = await import(new URL("../dist/mcp-live.js", import.meta.url))

const OPENCODE_LIST = [
  { name: "browse", status: { status: "connected" }, title: "Browse" },
  { name: "docs-search", status: { status: "failed", error: "spawn npx ENOENT" }, integrationID: "x" },
  { name: "docs", status: { status: "needs_auth", error: "Sign in" } },
  { name: "odd", status: { status: "pending" }, command: ["secret-tool", "--token", "abc123"] },
]

test("McpServer[] is reduced to names, states and error text", () => {
  const servers = liveServers(OPENCODE_LIST)
  assert.deepEqual(servers.map((s) => [s.name, s.status]), [["browse", "connected"], ["docs-search", "failed"], ["docs", "needs_auth"], ["odd", "pending"]])
  assert.equal(servers[1].error, "spawn npx ENOENT")
  assert.deepEqual(liveServers({ data: [OPENCODE_LIST[0]] }).map((s) => s.name), ["browse"])
  assert.deepEqual(liveServers(undefined), [])
  assert.deepEqual(liveServers([{ status: { status: "connected" } }, { name: "x" }]), [])
})

test("the file holds the shape `dridh ui state` reads, only when it changed, and no command or token", async () => {
  const root = await mkdtemp(join(tmpdir(), "dridh-live-"))
  assert.equal(await writeLive(root, liveServers(OPENCODE_LIST)), true)
  assert.equal(await writeLive(root, liveServers(OPENCODE_LIST)), false) // unchanged: not rewritten
  const text = await readFile(join(root, ".opencode", "dridh", MCP_LIVE_FILE), "utf8")
  const parsed = JSON.parse(text)
  assert.deepEqual(parsed[1], { name: "docs-search", status: { status: "failed", error: "spawn npx ENOENT" } })
  assert.ok(!text.includes("abc123") && !text.includes("secret-tool"))
})

test("an unchanged list is not rewritten, but the heartbeat that says it is current is", async () => {
  const { stat, utimes } = await import("node:fs/promises")
  const root = await mkdtemp(join(tmpdir(), "dridh-live-"))
  const folder = join(root, ".opencode", "dridh")
  await writeLive(root, liveServers(OPENCODE_LIST))
  const old = new Date(Date.now() - 600_000)
  await utimes(join(folder, MCP_ALIVE_FILE), old, old)
  await utimes(join(folder, MCP_LIVE_FILE), old, old)
  assert.equal(await writeLive(root, liveServers(OPENCODE_LIST)), false)
  assert.ok((await stat(join(folder, MCP_ALIVE_FILE))).mtimeMs > Date.now() - 60_000, "the heartbeat moved")
  assert.ok((await stat(join(folder, MCP_LIVE_FILE))).mtimeMs < Date.now() - 300_000, "the list did not, so panels are not woken")
})
