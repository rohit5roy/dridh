/**
 * The models OpenCode offers at this moment, with their prices, for the forms where the person chooses one (`.opencode/dridh/models-live.json`,
 * read by Dridh's observability/model_choice.py). Names and prices only; written again only when something changed.
 */
import { mkdir, readFile, rename, writeFile } from "node:fs/promises"
import { join } from "node:path"

export interface OfferedModel { id: string; name: string; provider: string; input: number | null; output: number | null; tools: boolean }

export function offeredModels(raw: unknown, providers: ReadonlyMap<string, string> = new Map()): OfferedModel[] {
  const list = Array.isArray(raw) ? raw : Array.isArray((raw as { data?: unknown })?.data) ? (raw as { data: unknown[] }).data : []
  const out: OfferedModel[] = []
  for (const item of list) {
    const model = item as { id?: unknown; providerID?: unknown; name?: unknown; enabled?: unknown; status?: unknown; capabilities?: { tools?: unknown }; cost?: unknown }
    if (typeof model?.id !== "string" || typeof model.providerID !== "string" || model.enabled === false || model.status === "deprecated") continue
    const base = (Array.isArray(model.cost) ? model.cost.find((cost) => !(cost as { tier?: unknown })?.tier) ?? model.cost[0] : model.cost) as { input?: unknown; output?: unknown } | undefined
    const price = (value: unknown): number | null => (typeof value === "number" && Number.isFinite(value) ? value : null)
    out.push({ id: `${model.providerID}/${model.id}`, name: typeof model.name === "string" && model.name ? model.name : model.id,
      provider: providers.get(model.providerID) ?? model.providerID, input: price(base?.input), output: price(base?.output), tools: model.capabilities?.tools === true })
  }
  return out.sort((a, b) => a.id.localeCompare(b.id))
}

export async function writeModels(workspaceRoot: string, models: OfferedModel[]): Promise<boolean> {
  if (!models.length) return false  // OpenCode is still loading them: the last list stands
  const path = join(workspaceRoot, ".opencode", "dridh", "models-live.json")
  const body = JSON.stringify(models)
  try {
    if ((await readFile(path, "utf8").catch(() => undefined)) === body) return false
    await mkdir(join(workspaceRoot, ".opencode", "dridh"), { recursive: true })
    await writeFile(`${path}.${process.pid}.tmp`, body, "utf8")
    await rename(`${path}.${process.pid}.tmp`, path)
    return true
  } catch { return false }
}
