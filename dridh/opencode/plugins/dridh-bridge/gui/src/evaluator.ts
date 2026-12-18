// The command-line flags the evaluator dialog sends to `dridh jev add`. A decision model answers at a path under its
// address (SystemOne's unless changed); a chat model has no path. For a provider whose kind is found by testing, the
// tested kind wins; untested, the kind the person chose.

export const SYSTEMONE_PATH = "/inference/systemone/v1/systemone"

export type Kind = "auto" | "decision" | "chat"

export interface Choice {
  preset: { id: string; kind: string }
  address: string
  keyEnv?: string
  name?: string
  path?: string
  kind?: Kind
}

/** The path as Dridh will call it: one leading slash, no trailing one, SystemOne's when empty. */
export function shownPath(path: string | undefined): string {
  return "/" + (path?.trim() || SYSTEMONE_PATH).replace(/^\/+|\/+$/g, "")
}

/** The flags for `dridh jev models` (no kind or path: listing models does not depend on them). */
export function baseFlags(choice: Choice): string[] {
  const key = choice.keyEnv?.trim()
  const name = choice.name?.trim()
  // An environment variable only when the person chose one: otherwise "none" is said out loud, or the preset's own variable
  // would be saved and a typed key would never be used.
  return ["--preset", choice.preset.id, "--base-url", choice.address.trim(), ...(key ? ["--key-env", key] : ["--no-key-env"]),
    ...(choice.preset.id === "custom" && name ? ["--name", name] : [])]
}

/** The flags for `dridh jev add`, after an optional test whose detected kind wins. */
export function addFlags(choice: Choice, tested?: { detected_kind?: string }): string[] {
  let kind: string[] = []
  if (choice.preset.kind === "auto") {
    const said = tested?.detected_kind ? (tested.detected_kind === "systemone" ? "decision" : "chat") : (choice.kind ?? "auto")
    kind = ["--kind", said]
  }
  const decision = choice.preset.kind === "systemone" || (kind.length ? kind[1] !== "chat" : choice.preset.kind !== "openai_compatible")
  const path = shownPath(choice.path)
  return [...baseFlags(choice), ...kind, ...(decision && path !== SYSTEMONE_PATH ? ["--path", path] : [])]
}
