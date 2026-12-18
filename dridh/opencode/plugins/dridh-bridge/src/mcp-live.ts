/**
 * OpenCode's live MCP connection state, handed to Dridh's read-only status view.
 *
 * Only OpenCode knows whether an MCP server (OpenCode Browse among them) is connected, pending, failed or needs sign-in;
 * Dridh's Python never connects to one. The server-side plugin asks OpenCode (`mcp.list`, the `McpServer[]` it returns) and
 * writes the answer to `.opencode/dridh/mcp-live.json`; `dridh ui state` reads that file. The file holds server names and
 * states only: no command, URL, token or tool result.
 */
import { mkdir, readFile, rename, writeFile } from "node:fs/promises"
import { join } from "node:path"

export interface LiveServer { name: string; status: string; error?: string }

/** `McpServer[]` (or the `{data}` an API may wrap it in) as name, state and error, nothing else. */
export function liveServers(raw: unknown): LiveServer[] {
  const list = Array.isArray(raw) ? raw : Array.isArray((raw as { data?: unknown })?.data) ? (raw as { data: unknown[] }).data : []
  const out: LiveServer[] = []
  for (const item of list) {
    const server = item as { name?: unknown; status?: unknown }
    if (typeof server?.name !== "string") continue
    const status = server.status as { status?: unknown; error?: unknown } | string | undefined
    const state = typeof status === "string" ? status : typeof status?.status === "string" ? status.status : undefined
    if (!state) continue
    const error = typeof status === "object" && typeof status?.error === "string" ? status.error.slice(0, 300) : undefined
    out.push({ name: server.name, status: state, ...(error ? { error } : {}) })
  }
  return out
}

export const MCP_LIVE_FILE = "mcp-live.json"
/** Touched on every refresh, even when nothing changed: it tells `research.capabilities` the list still describes the present. */
export const MCP_ALIVE_FILE = "mcp-live.alive"

/** Writes the live state when it changed. Returns whether it wrote. Never throws: the status view must not depend on it. */
export async function writeLive(workspaceRoot: string, servers: LiveServer[]): Promise<boolean> {
  const dir = join(workspaceRoot, ".opencode", "dridh")
  const path = join(dir, MCP_LIVE_FILE)
  const body = JSON.stringify(servers.map((s) => ({ name: s.name, status: { status: s.status, ...(s.error ? { error: s.error } : {}) } })))
  try {
    await mkdir(dir, { recursive: true })
    await writeFile(join(dir, MCP_ALIVE_FILE), String(Date.now()), "utf8") // not part of the panels' change signal
    if ((await readFile(path, "utf8").catch(() => undefined)) === body) return false
    const temporary = `${path}.${process.pid}.tmp`
    await writeFile(temporary, body, "utf8")
    await rename(temporary, path)
    return true
  } catch { return false }
}

/** Keeps the file current while this server runs: once now, then every `everyMs`. Returns what stops it. */
export function startLiveWriter(list: () => Promise<unknown>, workspaceRoot: string, everyMs = 10_000): () => void {
  let stopped = false
  const run = async () => {
    if (stopped) return
    try { await writeLive(workspaceRoot, liveServers(await list())) } catch { /* OpenCode not ready: the next tick tries again */ }
  }
  void run()
  const timer = setInterval(() => void run(), everyMs)
  ;(timer as { unref?: () => void }).unref?.()
  return () => { stopped = true; clearInterval(timer) }
}
