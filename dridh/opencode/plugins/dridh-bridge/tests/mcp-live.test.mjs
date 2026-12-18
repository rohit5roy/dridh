// OpenCode's live MCP status reaches Dridh's status view as a small file of names and states, nothing else.
import assert from "node:assert/strict"
import { mkdtemp, readFile } from "node:fs/promises"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { test } from "node:test"

const { liveServers, writeLive, MCP_LIVE_FILE } = await import(new URL("../dist/mcp-live.js", import.meta.url))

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
