// What a change to Dridh's files should reload, and what it never should.
//
// Watching the whole `.opencode/dridh` folder was wrong: `state/dridh.sqlite` (with its WAL), `stamp`, `logs/`,
// `evidence/` and `artifacts/` change on almost every Dridh operation, so every research step reloaded every
// registry and reconnected the MCP servers - which can drop Browse mid-session. And Dridh's agents are not even
// installed there: `dridh install` writes them to <opencode config>/agents/dridh.
//
// So: watch exactly the folders that hold Dridh's agents, commands and skills (when present), and reload only the
// registry whose folder changed. Never reload MCP servers or tools because of Dridh files. The runtime state is
// ignored by name as a second guard. `tests/reload-scope.test.mjs` covers all of it.

export type Registry = "agent" | "command" | "skill"

export interface ReloadScope {
  /** Folder -> the registry it feeds, in watch order. */
  readonly folders: readonly { readonly path: string; readonly registry: Registry }[]
}

/** The folders to watch under OpenCode's configuration directory (the same layout `dridh install` writes). */
export function reloadScope(configDir: string): ReloadScope {
  const base = configDir.replace(/[\\/]+$/, "")
  return {
    folders: [
      { path: `${base}/agents/dridh`, registry: "agent" },
      { path: `${base}/commands/dridh`, registry: "command" },
      { path: `${base}/skills/dridh`, registry: "skill" },
    ],
  }
}

/** Names under the Dridh install root that are runtime state, never configuration. */
const RUNTIME = /(^|\/)(state|logs|evidence|artifacts|backups)(\/|$)|(^|\/)(stamp|mcp-live\.json|mcp-live\.alive)$/

/** Whether a changed path is runtime state (it always is for the state database and its WAL, the stamp, the logs). */
export function isRuntime(path: string): boolean {
  return RUNTIME.test(path.replace(/\\/g, "/"))
}

/** The one registry a changed file belongs to, or null (runtime state, or a file no panel registry owns). */
export function registryFor(path: string, scope: ReloadScope): Registry | null {
  const normal = path.replace(/\\/g, "/")
  if (isRuntime(normal)) return null
  for (const folder of scope.folders) {
    if (normal === folder.path || normal.startsWith(folder.path + "/")) return folder.registry
  }
  return null
}

/** The reloads one batch of changed paths needs: each registry at most once. */
export function reloadsFor(paths: readonly string[], scope: ReloadScope): Registry[] {
  const wanted = new Set<Registry>()
  for (const path of paths) {
    const registry = registryFor(path, scope)
    if (registry) wanted.add(registry)
  }
  return (["agent", "command", "skill"] as const).filter((registry) => wanted.has(registry))
}

/** The file through which the plugin tells the panels that its own code (or the terminal bundle) was replaced on
 *  disk and only `/reload` (or a restart) applies it. */
export const RELOAD_NEEDED = "state/panel-reload-needed"

/** Whether the installed plugin code changed under the running one, from the manifest's hashes of the files this
 *  plugin runs from: a difference means an update landed and the loaded code is old. */
export function codeChanged(manifest: Record<string, string> | null | undefined, current: Record<string, string>): boolean {
  if (!manifest) return false
  return Object.entries(current).some(([file, digest]) => typeof manifest[file] === "string" && manifest[file] !== digest)
}
