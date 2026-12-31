/**
 * Production Dridh OpenCode V2 plugin.
 *
 * Registers one typed tool, `dridh.bridge`, that invokes `dridh bridge` with
 * protocol v1 and returns the bridge data. The adapter checks `ok`, protocol
 * version, request ID and response structure; it never treats exit code 0 as
 * success by itself.
 *
 * The caller identity is taken from OpenCode's execute context, never from the
 * model. Workflow operations are authorised by the bridge only for the
 * `dridh/coordinator` agent.
 *
 * Hooks, for Dridh agents (`dridh/...`) only, so ordinary sessions never touch Dridh state:
 * - session `context`: adds a compact summary of the feature, stage, next human step and blockers to the request;
 * - tool `execute.before`/`execute.after`: records each tool call's metadata (tool, agent, session, status, duration,
 *   input keys and SHA-256, never the input itself) in Dridh's audit table;
 * - session `model.request`: an agent with a model of its own is blocked before anything is sent when the request goes to another model;
 * - the event stream: records execution, idle and compaction events of Dridh sessions for correlation and status, and tells the research
 *   runner when a turn ended (research-runner.ts), which starts the agents Dridh names.
 * The experimental idle hook is not used, so no workflow correctness depends on it.
 */
import { Plugin } from "@opencode/plugin"
import { spawn } from "node:child_process"
import { appendFileSync, watch } from "node:fs"

const JEV_INTEGRATION = "dridh-jev"
import { mkdir, rm, readFile, writeFile } from "node:fs/promises"
import { homedir } from "node:os"
import { join } from "node:path"
import { createHash, randomBytes } from "node:crypto"
import { RELOAD_NEEDED, codeChanged, registryFor, reloadScope, type Registry } from "./reload-scope.js"
import { MIN_SUPPORTED_OPENCODE, subscriptionLoop, supported } from "./event-loop.js"
import { RESEARCH_ALLOWED, RESEARCH_INPUT_SCHEMA, RESEARCH_REFERENCE } from "./research-schema.js"
import { RESEARCH_AGENTS, ResearchRunner, type Next } from "./research-runner.js"
import { offeredModels, writeModels } from "./models-live.js"
import { PersonWords } from "./person-words.js"
import { refuseFromTools } from "./tool-operations.js"
import { PROTECTED_REASON, protects } from "./agent-guard.js"
import { fit } from "./cards.js"
import { askedChat } from "./now.js"
import { CHANGE_NAME, TICK, answerFrom, choiceField, choicesFor, viewOf, LIST_ROWS, findForm, settledForms, pagesOf, plain, withoutAnswers, decisionFrom, followupFields, followupMetadata, formFields, formKey, formMetadata, formSession, isCurrent, noticeFor, settledAnswer, wakeText, wakeNotice, refusalNotice, type PendingDecision, type View } from "./decision-forms.js"
import { startLiveWriter } from "./mcp-live.js"
import { panelOpencode } from "./executable.js"
import { BridgeClient, BridgeError, CODE_REACHER_OPERATIONS, COORDINATOR_OPERATIONS, DESIGNER_OPERATIONS, IDEATOR_OPERATIONS, JEV_OPERATIONS, PLANNER_OPERATIONS, RUNTIME_OPERATIONS, WORKSPACE_OPERATIONS } from "./bridge-client.js"

const DEFAULT_RUNTIME_TIMEOUT_MS = 30_000
const DEFAULT_WORKFLOW_TIMEOUT_MS = 1_200_000
const ALL_OPERATIONS = [...RUNTIME_OPERATIONS, ...JEV_OPERATIONS, ...WORKSPACE_OPERATIONS, ...IDEATOR_OPERATIONS, ...DESIGNER_OPERATIONS, ...PLANNER_OPERATIONS, ...COORDINATOR_OPERATIONS, ...CODE_REACHER_OPERATIONS,
  // read-only, for the Coordinator to point at the right button; Dridh refuses every other agent
  "approval.pending"]
const MAX_TIMEOUT_MS = 1_800_000

type ToolContext = {
  signal?: AbortSignal
  sessionID?: string
  agent?: string
}

function workspaceRoot(ctx: unknown): string {
  const location = (ctx as { location?: { directory?: string } } | undefined)?.location
  return location?.directory ?? process.cwd()
}

/** Code Reacher's read-only operations, offered to every Dridh agent through the dridh_code tool. */
export const CODE_SEARCH_OPERATIONS = ["lookup", "symbol", "dependencies", "code_for", "owners", "index_status"] as const
/** OpenCode's own text-search tools: a Dridh agent uses them only after it has searched with dridh_code. */
export const TEXT_SEARCH_TOOLS = ["grep", "glob"] as const
export const SEARCH_FIRST_MESSAGE =
  "Search with the dridh_code tool first (operation lookup, by meaning or by name; symbol for an exact name). " +
  "It knows this project's classes, methods and their parameters. Use grep or glob afterwards for exact text, or if dridh_code has no index or no answer."

/** True when a tool call is a Code Reacher search: the dridh_code tool, or a code_reacher.* operation on the bridge. */
// Decisions belong to people (typed, in a terminal) or to Dridh's own scripts, never to an agent. A shell call that
// would record one is refused before it runs; Dridh's commands also refuse when DRIDH_AGENT_SESSION is set.
export const SHELL_TOOLS = ["bash", "shell"] as const

/** The agents with a model of their own (observability/model_choice.py): each of their requests is checked before it is sent. */
export const MODEL_AGENTS: ReadonlySet<string> = new Set([...RESEARCH_AGENTS, "dridh/workers/code-summarizer", "dridh/workers/ideator-inquirer", "dridh/workers/designer-inquirer"])

/** What the dridh_research tool shows an agent: only what it may do. */
export function researchToolFor(agent: string): { description: string; input: Record<string, unknown> } {
  const mine = new Set(RESEARCH_ALLOWED[agent] ?? [])
  const schema = structuredClone(RESEARCH_INPUT_SCHEMA) as unknown as { properties: { operation: { enum: string[] }; payload: { anyOf: { title: string }[] } } }
  schema.properties.operation.enum = schema.properties.operation.enum.filter((operation) => mine.has(operation))
  schema.properties.payload.anyOf = schema.properties.payload.anyOf.filter((branch) => mine.has(branch.title))
  return { description: `${RESEARCH_TOOL} Each operation's fields go in \`payload\` (required | optional):\n${[...mine].map((operation) => RESEARCH_REFERENCE[operation]).join("\n")}`,
    input: schema as unknown as Record<string, unknown> }
}
/** Ask up to four times before giving up: an agent full of work must not end because Dridh was busy for a moment. An answer, also a "no", ends the asking. */
export async function patiently<T extends { allowed?: boolean } | undefined>(ask: () => Promise<T>, pauseMs = 2_000): Promise<{ reply?: T; why: string }> {
  let why = "no answer"
  for (let n = 0; n < 4; n++) {
    if (n) await new Promise((resolve) => setTimeout(resolve, pauseMs))
    try {
      const reply = await ask()
      if (typeof reply?.allowed === "boolean") return { reply, why: "" }
    } catch (error) { why = String((error as Error).message ?? error).split("\n")[0]!.slice(0, 160) }
  }
  return { why }
}

/** The payload as an object. Some models send it as one JSON text; text that is no JSON is said to be that, not taken apart letter by letter. */
/** The brackets a model forgot to close at the very end of a long JSON text. Only after a closed object or list: a text that breaks off in the
 *  middle of a sentence or a value is not completed. */
function missingBrackets(text: string): string {
  if (!/[}\]]$/.test(text)) return ""
  const open: string[] = []
  let quoted = false
  for (let at = 0; at < text.length; at += 1) {
    const sign = text[at]
    if (quoted) { if (sign === "\\") at += 1; else if (sign === "\"") quoted = false }
    else if (sign === "\"") quoted = true
    else if (sign === "{") open.push("}")
    else if (sign === "[") open.push("]")
    else if ((sign === "}" || sign === "]") && open.pop() !== sign) return ""
  }
  return quoted ? "" : open.reverse().join("")
}

export function payloadOf(given: unknown): Record<string, unknown> {
  if (given === undefined || given === null) return {}
  let value = given
  if (typeof value === "string") {
    const text = value.trim()
    try { value = text ? JSON.parse(text) : {} } catch (error) {
      try { value = JSON.parse(text + missingBrackets(text)) } catch {
        throw new Error(`\`payload\` is a text that is no valid JSON (${(error as Error).message}). Send it as an object: {operation, payload: {field: value}}.`)
      }
    }
  }
  if (typeof value !== "object" || value === null || Array.isArray(value)) throw new Error("`payload` has to be an object: {operation, payload: {field: value}}.")
  return value as Record<string, unknown>
}

const RESEARCH_TOOL = "Dridh research: the only way to research. Dridh saves the sources, checks every finding and writes the files. A payload that does not fit is refused with the fields to change. " +
  "Every decision belongs to the person, not to this tool."

/** A bridge refusal as the model sees it: "CODE: message", the details (what to change) and what to do, all in the text
 *  (the model reads the message, not properties on the error), then one line naming the operation, request, caller agent
 *  and duration so the failure can be traced. Never a payload, key or prompt. */
export function surfaceError(error: BridgeError, context: { operation?: string; agent?: string; startedAt?: number } = {}): Error {
  const surfaced = new Error() as Error & Record<string, unknown>
  Object.assign(surfaced, error.toJSON())
  const code = error.bridgeCode ?? error.code
  const lines = [`${code}: ${error.message}`]
  if (error.details.length) lines.push(`Details: ${error.details.join("; ")}`)
  if (error.recovery) lines.push(`What to do: ${error.recovery}`)
  const trace = [context.operation && `operation ${context.operation}`, error.requestId && `request ${error.requestId}`,
    context.agent && `agent ${context.agent}`, context.startedAt !== undefined && `${Date.now() - context.startedAt} ms`].filter(Boolean)
  if (trace.length) lines.push(`(${trace.join(" · ")})`)
  surfaced.message = lines.join("\n")
  return surfaced
}

/** A research refusal: the same text as every other Dridh tool's. */
export function researchError(error: BridgeError, context: { operation?: string; agent?: string; startedAt?: number } = {}): Error {
  return surfaceError(error, context)
}

export const DECISION_COMMAND =
  /\bdridh\b[^\n;&|]*\b(?:approve|signoff|review-lot|release|deliver\s+merge|execute\s+start|feature\s+complete|automation\s+(?:dependency|signoff|qualify|run|resume)|research\s+(?:answer|begin|change|approve|request-changes|stop|resume|write-up|close|prune|accept)|models\s+(?:set|choose)|jev\s+(?:key|add|use|remove|setup))\b/i
export const DECISION_REFUSED_MESSAGE =
  "Agents cannot record approvals, releases or other decisions. Tell the person which Dridh command to run in their terminal."

/** A tool that is neither OpenCode's own nor Dridh's: an MCP server's (OpenCode names them <server>_<tool>). */
const RESEARCH_OWN_TOOLS = new Set(["dridh_research", "dridh_code", "read", "glob", "grep", "question"])
export function isMcpTool(tool: string): boolean {
  return !RESEARCH_OWN_TOOLS.has(tool) && !tool.startsWith("dridh_") && tool.includes("_")
}

/** The text of a tool result, whatever its shape. */
export function resultText(result: { output?: unknown; content?: unknown } | undefined): string {
  if (!result) return ""
  if (typeof result.content === "string") return result.content
  if (Array.isArray(result.content)) return result.content.map((c: { text?: unknown }) => (typeof c?.text === "string" ? c.text : "")).join("\n")
  if (typeof result.output === "string") return result.output
  return result.output === undefined ? "" : JSON.stringify(result.output)
}

/** The same result with a note added at the end of its text. */
export function appendNote<T extends { content?: unknown }>(result: T, note: string): T {
  if (typeof result?.content === "string") return { ...result, content: result.content + note }
  if (Array.isArray(result?.content)) return { ...result, content: [...result.content, { type: "text", text: note }] }
  return { ...result, content: resultText(result as never) + note }
}

export function isDecisionCommand(tool: string, input: unknown): boolean {
  if (!(SHELL_TOOLS as readonly string[]).includes(tool) || !input || typeof input !== "object") return false
  const command = (input as Record<string, unknown>).command
  return typeof command === "string" && DECISION_COMMAND.test(command)
}

export function isCodeSearch(tool: string, input: unknown): boolean {
  if (tool === "dridh_code") return true
  const operation = input && typeof input === "object" ? (input as { operation?: unknown }).operation : undefined
  return tool === "dridh_bridge" && typeof operation === "string" && operation.startsWith("code_reacher.")
}

function positiveNumberFromEnvironment(name: string, fallback: number): number {
  const raw = Number(process.env[name] ?? fallback)
  return Number.isFinite(raw) && raw > 0 ? raw : fallback
}

/** The promise's result, or a refusal after five seconds; the clock stops with either. */
export function within5s<T>(work: Promise<T>): Promise<T> {
  let clock: ReturnType<typeof setTimeout> | undefined
  return Promise.race([work, new Promise<never>((_, reject) => { clock = setTimeout(() => reject(new Error("timeout")), 5_000) })])
    .finally(() => clearTimeout(clock))
}

/** Sets a key as the newest and forgets the oldest beyond `max`: other agents' conversations must not fill the place of Dridh's. */
export function keepNewest<V>(map: Map<string, V>, key: string, value: V, max: number): void {
  map.delete(key)
  map.set(key, value)
  for (const oldest of map.keys()) { if (map.size <= max) break; map.delete(oldest) }
}

/**
 * Once per OpenCode start, Dridh checks for a newer release in the background (`dridh update --auto`: at most once a
 * day; a release that opens the same projects installs itself when no Dridh work is running, any other waits for the
 * person). Detached and silent: it never delays or disturbs the session. Off with DRIDH_NO_AUTO_UPDATE=1, in CI, or
 * `dridh update off`.
 */
export function startUpdateCheck(executable: string, env: NodeJS.ProcessEnv = process.env, start: typeof spawn = spawn): boolean {
  const off = (value: string | undefined) => value !== undefined && !["", "0", "false", "no"].includes(value.trim().toLowerCase())
  if (off(env.DRIDH_NO_AUTO_UPDATE) || off(env.CI) || !executable.trim()) return false
  try {
    const child = start(executable, ["update", "--auto"], { detached: true, stdio: "ignore", env })
    child.on("error", () => {}) // a missing or broken dridh command is reported elsewhere (doctor, health), never here
    child.unref()
    return true
  } catch {
    return false
  }
}

export default Plugin.define({
  id: "dridh.bridge",
  async setup(ctx) {
    // OpenCode 2.6 or later: the form API and the permission domain this plugin uses exist from 2.6, and so does
    // the native desktop panel. An older host is refused clearly instead of half-working.
    if (!supported(ctx.app.version)) {
      throw new Error(`Update OpenCode to ${MIN_SUPPORTED_OPENCODE.split(".").slice(0, 2).join(".")} or later (this is ${ctx.app.version || "an unknown version"}).`)
    }
    // The form handler's secret: regenerated every start, kept in memory, and given to the bridge process over
    // stdin (one call), never in the environment or on a command line, so it is not in `ps` or /proc/environ.
    const formSecret = randomBytes(32).toString("hex")
    const serverOpencode = (): Record<string, string> => {
      const here = panelOpencode(process.env, [/^opencode(\.exe)?$/i.test(String(process.execPath).split(/[\\/]/).pop() ?? "") ? process.execPath : undefined])
      return here ? { DRIDH_OPENCODE_BIN: here } : {}
    }
    const client = new BridgeClient({
      executable: process.env.DRIDH_BIN,
      workspaceRoot: workspaceRoot(ctx),
      timeoutMs: positiveNumberFromEnvironment("DRIDH_BRIDGE_TIMEOUT_MS", DEFAULT_RUNTIME_TIMEOUT_MS),
      // every bridge call comes from an agent: Dridh refuses decisions in it. An action the person answers in a chat form
      // (start a run, resume after a lot) drives agents through the OpenCode this server runs in, which need not be on PATH.
      env: { DRIDH_AGENT_SESSION: "1", ...serverOpencode() },
      warm: true,
    })
    let ended = false  // OpenCode is closing, or a new copy of this plugin took over: nothing may go on asking
    // Dridh writes this small file after every change of its records: what waits for the person is asked again only when it moved,
    // or when half a minute passed. Asking costs a process or a turn of the helper; reading the file costs nothing.
    const stampFile = join(workspaceRoot(ctx), ".opencode", "dridh", "stamp")
    const readStamp = (): Promise<string | undefined> => readFile(stampFile, "utf8").catch(() => undefined)
    let lastWaiting: { stamp: string; at: number; text: string } | undefined
    async function whatWaits(): Promise<Record<string, unknown>> {
      const stamp = await readStamp()
      if (lastWaiting && stamp === lastWaiting.stamp && Date.now() - lastWaiting.at < 30_000) return JSON.parse(lastWaiting.text) as Record<string, unknown>
      const reply = await client.call("approval.pending", {}, { caller: { source: "plugin" } as never, timeoutMs: 20_000 })
      lastWaiting = stamp === undefined ? undefined : { stamp, at: Date.now(), text: JSON.stringify(reply) }
      return reply
    }
    const workflowTimeoutMs = positiveNumberFromEnvironment("DRIDH_WORKFLOW_TIMEOUT_MS", DEFAULT_WORKFLOW_TIMEOUT_MS)
    startUpdateCheck(client.executable)
    // An OpenCode that Dridh itself started for one of its agents (DRIDH_WORKER): it has no person to ask, so it holds no
    // secret, posts no form and writes no status file. Its folder may be a story's own, where any extra file is a change.
    const worker = process.env.DRIDH_WORKER === "1"
    const registerSecret = () => client.call("approval.secret", { secret: formSecret }, { caller: { source: "plugin" } as never, timeoutMs: 20_000 })
      .catch((error) => { console.warn(`dridh: could not register for your answers (${(error as Error).message})`) })
    let registered: Promise<unknown> = worker ? Promise.resolve() : registerSecret()
    /** A call that needs the secret. When Dridh does not know it (the state folder was cleared, Dridh was updated), it is
     *  registered again and the call made once more: the person's answer is not lost for it. */
    async function withSecret<T>(operation: "approval.record" | "approval.key", payload: Record<string, unknown>, timeoutMs: number): Promise<T> {
      await registered
      const call = () => client.call(operation, { ...payload, form_secret: formSecret }, { caller: { source: "plugin-form" } as never, timeoutMs })
      try { return await call() as T } catch (error) {
        if (!/needs the (form handler|server plugin)'s secret/.test(String((error as Error).message))) throw error
        registered = registerSecret()
        await registered
        return await call() as T
      }
    }
    // OpenCode's live MCP state (is Browse connected?) for Dridh's read-only status view: names and states only.
    const stopLiveWriter = worker ? undefined : startLiveWriter(async () => (ctx as unknown as { mcp?: { list?: () => Promise<unknown> } }).mcp?.list?.(), workspaceRoot(ctx))

    const registration = await ctx.tool.transform((editor) => {
      const doResearch = async (input: unknown, context: ToolContext) => {
        const { operation: named, payload: given } = input as { operation?: string; payload?: unknown }
        const payload = payloadOf(given)
        const operation = String(named ?? "").replace(/^(?!research\.)/, "research.")
        refuseFromTools(operation)  // a decision is never recorded from a tool, whatever the schema says
        if (!(operation in RESEARCH_REFERENCE)) throw new Error(`Not a research operation: ${named ?? "(none)"}. Call it with {operation, payload}. Yours are:\n` +
          (RESEARCH_ALLOWED[context.agent ?? ""] ?? []).map((name) => RESEARCH_REFERENCE[name]).join("\n"))
        const sessionID = context.sessionID
        // The person's messages come from OpenCode, never from the model: anything it put there is dropped.
        const { person_messages: _ignored, ...fields } = payload as Record<string, unknown>
        if (sessionID && (operation === "research.start" || operation === "research.answer")) {
          const history = await within5s(Promise.resolve(ctx.session.context?.({ sessionID } as never))).catch(() => undefined)
          fields.person_messages = words.all(sessionID, history)
        }
        if (sessionID && context.agent) markDridh(sessionID, context.agent)
        const startedAt = Date.now()
        try {
          const data = await client.call(operation as `research.${string}`, fields, {
            signal: context.signal, timeoutMs: workflowTimeoutMs,
            caller: { source: "plugin", agent: context.agent, session_id: sessionID },
          })
          return { content: [{ type: "text" as const, text: JSON.stringify(data) }], metadata: { operation, protocol_version: 1 } }
        } catch (error) {
          if (error instanceof BridgeError) throw researchError(error, { operation, agent: context.agent, startedAt })
          throw error
        }
      }
      editor.namespace({ name: "dridh", description: "Dridh runtime bridge tools" })
      editor.add({
        name: "bridge",
        description:
          "Invoke the Dridh Python bridge using protocol v1. Runtime operations: runtime.ping, runtime.info, and runtime.health {live?} (is Dridh ready here: workspace, model credentials, Jev, code index, repositories; read-only; live also tests Jev with sample text). " +
          "Workspace operations (Dridh Coordinator only): workspace.init, workspace.status. " +
          "Features go through the lifecycle below. No operation records a decision: Use Case and Technical Design approval are always a person's, on the form Dridh posts in the chat. " +
          "Plan approval, starting a run and lot release are a person's in manual mode (the default); in a qualified post_approval mode Dridh's own supervisor may take them as DRIDH-AUTO decisions when its checks pass. Never perform or claim either kind of decision. " +
          "Ideator operations: ideator.start {objective, existing_context, feature} (binds the session to the feature; one per feature), ideator.answer, ideator.status, ideator.generate, ideator.parity and ideator.gate. " +
          "Discovery is resumable. " +
          "Technical Designer operations: designer.start, designer.answer, designer.status, designer.generate, designer.parity and designer.gate. " +
          "TDD generation, validation and reconciliation are deterministic. " +
          "Planner operations: planner.start, planner.clarify, planner.status, planner.generate, planner.sync and planner.gate. Planner requires the current human-approved TDD and Code Reacher index for existing repositories; the plan is then approved by a person (manual) or found ready by Dridh's supervisor (post_approval); the Planner never approves it. "
          + "Lifecycle operations: coordinator.create_feature, coordinator.status, coordinator.sync and coordinator.transition; read-only coordinator.get_context, coordinator.query, coordinator.validate, coordinator.list_reviews {status} and coordinator.review_checklist {review_id} (what a human still has to tick; agents cannot tick or approve). Code Reacher (query the codebase index BEFORE searching files by hand): code_reacher.lookup {query,limit,semantic,repository}, code_reacher.symbol {name}, code_reacher.dependencies {symbol,direction,depth}, code_reacher.index_status, code_reacher.code_for {target} (code implementing a story, component, use case or flow) and code_reacher.owners {path} (which stories/use cases a file implements); only the Coordinator may call code_reacher.index. Unresolved call edges are reported as unresolved, never guessed. A feature advances only when the current stage's own evidence is satisfied; completing a feature and every approval are the person's. Research operations are on `tools.dridh.research`. Returns the bridge data object."
          + " Jev evaluator: jev.status (read-only: which provider and model answer, and whether the person should be asked to choose another) and jev.check (read-only live test of the chosen evaluator with sample text: passed or not, the key's source, what to do) and jev.select {provider, model?} (Coordinator only, only on the person's say-so: moves an already-configured provider to first place; it cannot add a provider, an address or a key).",
        input: {
          type: "object",
          properties: {
            operation: {
              type: "string",
              enum: [...ALL_OPERATIONS, ...(RESEARCH_ALLOWED["dridh/coordinator"] ?? [])],  // research asked for here works too, instead of a refusal that names nothing
              default: "runtime.ping",
              description: "Allow-listed Dridh bridge operation",
            },
            payload: {
              type: "object",
              description: "Optional operation payload, for example { workflow_id, objective, task_id, reason }",
              additionalProperties: true,
            },
            timeout_ms: {
              type: "number",
              description: "Bounded bridge timeout in milliseconds",
            },
          },
          required: [],
          additionalProperties: false,
        },
        options: { namespace: "dridh" },
        execute: async (input, context: ToolContext) => {
          refuseFromTools((input as { operation?: string }).operation)
          const args = input as {
            operation?: string
            payload?: Record<string, unknown>
            timeout_ms?: number
          }
          const operation = args.operation ?? "runtime.ping"
          if (operation.startsWith("research.")) return doResearch(args, context)
          const isWorkflow = ([...WORKSPACE_OPERATIONS, ...IDEATOR_OPERATIONS, ...DESIGNER_OPERATIONS, ...PLANNER_OPERATIONS, ...COORDINATOR_OPERATIONS, ...CODE_REACHER_OPERATIONS] as readonly string[]).includes(operation)
          const startedAt = Date.now()
          try {
            const data = await client.call(operation, args.payload ?? {}, {
              signal: context.signal,
              timeoutMs: args.timeout_ms === undefined ? (isWorkflow ? workflowTimeoutMs : undefined)
                : Math.min(Math.max(args.timeout_ms, isWorkflow ? workflowTimeoutMs : 1), MAX_TIMEOUT_MS),  // writing a design takes as long as it takes: an agent may allow more, never less
              caller: {
                source: "plugin",
                agent: context.agent,
                session_id: context.sessionID,
              },
            })
            return {
              content: [{ type: "text", text: JSON.stringify(data) }],
              metadata: {
                operation,
                protocol_version: 1,
              },
            }
          } catch (error) {
            if (error instanceof BridgeError) {
              throw surfaceError(error, { operation, agent: context.agent, startedAt })
            }
            throw error
          }
        },
      })

      editor.add({
        name: "research",
        // The Coordinator calls this from its code tool, which shows this fixed description: its own operations. The other agents get
        // theirs with each request (the context hook).
        description: researchToolFor("dridh/coordinator").description,
        input: RESEARCH_INPUT_SCHEMA as unknown as Record<string, unknown>,
        options: { namespace: "dridh" },
        execute: doResearch,
      })

      editor.add({
        name: "code",
        description:
          "Search this project's code with Code Reacher. Use it FIRST, before grep or glob: it finds code by meaning, not only by exact text. " +
          "Operations: lookup {query, limit, semantic, repository} finds classes, methods and functions by what they do or by words in their names (start here); " +
          "symbol {name} returns one class, method or function with its signature, parameters and location; " +
          "dependencies {symbol, direction: callers|callees|both, depth} returns the call graph around it; " +
          "code_for {target} returns the code implementing a story, component, use case or flow; owners {path} returns the stories and use cases a file implements; " +
          "index_status tells whether the code is indexed. Use grep or glob afterwards only for exact text, or when Code Reacher has no index or no answer. " +
          "Read-only: it never changes the project or the index.",
        input: {
          type: "object",
          properties: {
            operation: { type: "string", enum: CODE_SEARCH_OPERATIONS, default: "lookup", description: "lookup, symbol, dependencies, code_for, owners or index_status" },
            query: { type: "string", description: "lookup: what you are looking for, in plain words or identifiers" },
            limit: { type: "number", description: "lookup: maximum results (default 10)" },
            semantic: { type: "boolean", description: "lookup: also search by meaning (default true)" },
            repository: { type: "string", description: "lookup: another repository this project lists, by name (default: this project)" },
            name: { type: "string", description: "symbol: a qualified or simple name" },
            symbol: { type: "string", description: "dependencies: a qualified name" },
            direction: { type: "string", enum: ["callers", "callees", "both"], description: "dependencies: which way to follow calls" },
            depth: { type: "number", description: "dependencies: how many calls away, 1 to 5 (default 2)" },
            target: { type: "string", description: "code_for: a story, component, use case or flow ID" },
            path: { type: "string", description: "owners: a file path relative to the project" },
          },
          required: [],
          additionalProperties: false,
        },
        options: { namespace: "dridh" },
        execute: async (input, context: ToolContext) => {
          const { operation = "lookup", ...payload } = input as { operation?: (typeof CODE_SEARCH_OPERATIONS)[number] } & Record<string, unknown>
          if (!(CODE_SEARCH_OPERATIONS as readonly string[]).includes(operation)) throw new Error(`Unknown code search operation: ${operation}`)
          const startedAt = Date.now()
          try {
            const data = await client.call(`code_reacher.${operation}`, payload, {
              signal: context.signal,
              timeoutMs: 120_000,
              caller: { source: "plugin", agent: context.agent, session_id: context.sessionID },
            })
            return { content: [{ type: "text", text: JSON.stringify(data) }], metadata: { operation: `code_reacher.${operation}`, protocol_version: 1 } }
          } catch (error) {
            if (error instanceof BridgeError) {
              throw surfaceError(error, { operation: `code_reacher.${operation}`, agent: context.agent, startedAt })
            }
            throw error
          }
        },
      })

      editor.add({
        name: "jev_decide",
        description:
          "Ask Jev System One for a typed advisory decision. Use only noul, choice or score questions. " +
          "Jev is advisory: it cannot approve documents, override deterministic validation or replace human decisions. " +
          "The Python bridge validates the request, applies bounded provider retries, persists a redacted evaluation and returns a deterministic-fallback status when Jev is unavailable.",
        input: {
          type: "object",
          properties: {
            state: { type: "string", description: "Compact, redacted situation and evidence; do not include secrets." },
            evaluation_level: { type: "string", enum: ["TURN", "TASK", "ARTIFACT"], default: "TURN" },
            task_type: { type: "string", description: "Evaluation context, for example use-case completeness or test policy." },
            subject_id: { type: "string", description: "Stable task, artifact or session reference." },
            questions: {
              type: "array",
              minItems: 1,
              maxItems: 8,
              items: {
                type: "object",
                properties: {
                  key: { type: "string" },
                  type: { type: "string", enum: ["noul", "choice", "score"] },
                  instructions: { type: "string" },
                  criteria: { type: ["object", "array"] },
                },
                required: ["key", "type", "instructions"],
                additionalProperties: false,
              },
            },
          },
          required: ["state", "questions"],
          additionalProperties: false,
        },
        options: { namespace: "dridh" },
        execute: async (input, context: ToolContext) => {
          const args = input as {
            state: string
            evaluation_level?: "TURN" | "TASK" | "ARTIFACT"
            task_type?: string
            subject_id?: string
            questions: Array<{ key: string; type: "noul" | "choice" | "score"; instructions: string; criteria?: Record<string, unknown> | string[] }>
          }
          const data = await client.call(
            "jev.decide",
            {
              state: args.state,
              evaluation_level: args.evaluation_level ?? "TURN",
              task_type: args.task_type ?? "agent_turn",
              subject_id: args.subject_id,
              questions: args.questions,
            },
            {
              signal: context.signal,
              caller: {
                source: "plugin",
                agent: context.agent,
                session_id: context.sessionID,
              },
            },
          )
          return {
            content: [{ type: "text", text: JSON.stringify(data) }],
            metadata: { operation: "jev.decide", protocol_version: 1 },
          }
        },
      })
    })


    // ---------------------------------------------------------------- hooks
    const isDridh = (agent: unknown): agent is string => typeof agent === "string" && agent.startsWith("dridh/")
    const dridhSessions = new Map<string, string>() // sessionID -> agent, learned from Dridh agents' requests and tool calls
    // The latest Coordinator session of this project: a decision form goes there when the work started elsewhere.
    let coordinatorSession: string | undefined
    const contextCache = new Map<string, { at: number; text: string }>()
    const CONTEXT_TTL_MS = 20_000
    const hookCaller = (agent: string, sessionID: string) => ({ source: "plugin" as const, agent, session_id: sessionID })
    const inFlight = new Set<Promise<unknown>>()
    const quietly = (work: Promise<unknown>) => { // a hook must never disturb the session; shutdown waits for pending records
      const settled = work.catch(() => undefined).finally(() => inFlight.delete(settled))
      inFlight.add(settled)
    }
    // Events can arrive before a session is known to be a Dridh session (execution starts before the first request).
    const pendingEvents = new Map<string, string[]>()
    const recordEvent = (agent: string, sessionID: string, type: string) =>
      quietly(client.call("hook.session_event", { agent, session_id: sessionID, type }, { caller: hookCaller(agent, sessionID), timeoutMs: 10_000 }))
    const words = new PersonWords()
    const readSession = (sessionID: string) => within5s(Promise.resolve(ctx.session.get({ sessionID } as never)))
    const markDridh = (sessionID: string, agent: string) => {
      if (agent === "dridh/coordinator") coordinatorSession = sessionID
      if (dridhSessions.has(sessionID)) return
      dridhSessions.set(sessionID, agent)
      for (const type of pendingEvents.get(sessionID) ?? []) recordEvent(agent, sessionID, type)
      pendingEvents.delete(sessionID)
    }

    const started = new Map<string, number>() // tool call ID -> start time
    const searched = new Set<string>() // sessions that have searched with Code Reacher
    const hooks = [
      // Before every single model request of an agent with a model of its own: the one the person chose, or nothing is sent. When Dridh
      // cannot be asked, the request is stopped too.
      await ctx.session.hook("model.request", async (input) => {
        if (!MODEL_AGENTS.has(input.agent)) return
        const model = `${String(input.model.providerID)}/${String(input.model.id)}`
        const { reply, why } = await patiently(() => client.call("hook.model", { agent: input.agent, session_id: input.sessionID, model, feature: worker },
          { caller: hookCaller(input.agent, input.sessionID), timeoutMs: 15_000 }) as Promise<{ allowed?: boolean; message?: string } | undefined>)
        if (reply?.allowed !== true) throw new Error(reply?.message ?? `Dridh was too busy to check the model ${model}, so nothing was sent; the work goes on by itself in a moment (${why}).`)
      }),
      await ctx.session.hook("experimental.step", async (input) => {
        if (!input.first || !runner?.wokenForNothing(String(input.sessionID))) return
        await new Promise((resolve) => setTimeout(resolve, 10_000))  // it is stopped while it waits here
      }),
      await ctx.session.hook("prompt", (input) => { runner?.asked(String(input.sessionID)); words.heard(String(input.sessionID), String((input.prompt as { text?: unknown }).text ?? "")) }),
      // Agents may never read or edit the form handler's secret or Dridh's state database (agent-guard.ts): denied
      // for every tool, on any path at or under them, whatever the tool is.
      await ctx.permission.hook("evaluate", (evaluation) => {
        if (protects(evaluation.action, evaluation.resources, workspaceRoot(ctx), homedir())) {
          evaluation.effect = "deny"
          evaluation.message = PROTECTED_REASON
        }
      }),
      await ctx.session.hook("context", async (input) => {
        if (!isDridh(input.agent)) return
        markDridh(input.sessionID, input.agent)
        const tool = input.tools?.dridh_research
        if (tool) Object.assign(tool, researchToolFor(input.agent))  // each agent sees only its own operations
        if (RESEARCH_AGENTS.has(input.agent)) {
          for (const name of Object.keys(input.tools ?? {})) if (/^(opencode|automation)_|^generate_(image|video)$/.test(name)) delete (input.tools as Record<string, unknown>)[name]  // OpenCode's own, refused anyway
        }
        if (RESEARCH_AGENTS.has(input.agent)) return  // it gets its task and the dossier, nothing else
        let cached = contextCache.get(input.sessionID)
        if (!cached || Date.now() - cached.at > CONTEXT_TTL_MS) {
          try {
            const data = await client.call("hook.context", { agent: input.agent, session_id: input.sessionID }, { caller: hookCaller(input.agent, input.sessionID), timeoutMs: 10_000 })
            cached = { at: Date.now(), text: typeof data?.text === "string" ? data.text : "" }
          } catch {
            cached = { at: Date.now(), text: "" }
          }
          contextCache.set(input.sessionID, cached)
        }
        if (cached.text) input.system.push({ type: "text", text: cached.text, metadata: { source: "dridh" } })
      }),
      await ctx.tool.hook("execute.before", (input) => {
        if (!isDridh(input.agent)) return
        markDridh(input.sessionID, input.agent)
        if (isDecisionCommand(input.tool, input.input)) throw new Error(DECISION_REFUSED_MESSAGE)
        // MCP tools (and OpenCode Browse) for the agents of research: Dridh decides every call, whatever the model attempts. The
        // server must be named in the plan and the tool must only read (research/mcp.py).
        if (RESEARCH_AGENTS.has(input.agent) && isMcpTool(input.tool)) {
          return (async () => {  // only an MCP call waits for Dridh; every other check stays synchronous
            let verdict: { allowed?: boolean; reason?: string; recovery?: string } = {}
            try {
              verdict = await client.call("hook.mcp_check", { agent: input.agent, session_id: input.sessionID, tool: input.tool, arguments: input.input },
                { caller: hookCaller(input.agent, input.sessionID), timeoutMs: 15_000 })
            } catch (error) {
              throw new Error(`Dridh could not check this tool, so it is refused: ${(error as Error).message}`)
            }
            if (!verdict?.allowed) throw new Error([verdict?.reason ?? "Refused by Dridh.", verdict?.recovery].filter(Boolean).join(" "))
            started.set(input.id, Date.now())
          })()
        }
        if (isCodeSearch(input.tool, input.input)) searched.add(input.sessionID)
        else if ((TEXT_SEARCH_TOOLS as readonly string[]).includes(input.tool) && !searched.has(input.sessionID)) {
          // Code Reacher first: refused once per session, until the agent has searched with dridh_code (also when the
          // code is not indexed: that search answers so at once, and grep is allowed from then on). OpenCode runs no
          // execute.after for a refused call, so the refusal is recorded here.
          const value = input.input && typeof input.input === "object" ? (input.input as Record<string, unknown>) : {}
          quietly(client.call("hook.tool_call", {
            agent: input.agent, session_id: input.sessionID, tool: input.tool, status: "error", refused: true, duration_ms: 0,
            input_keys: Object.keys(value).slice(0, 50),
            input_sha256: createHash("sha256").update(JSON.stringify(input.input ?? null)).digest("hex"),
          }, { caller: hookCaller(input.agent, input.sessionID), timeoutMs: 10_000 }))
          throw new Error(SEARCH_FIRST_MESSAGE)
        }
        started.set(input.id, Date.now())
      }),
      await ctx.tool.hook("execute.after", (input) => {
        if (!isDridh(input.agent)) return
        // The result of an allowed MCP call is saved by Dridh, and the agent is told its number so that a finding can quote it. A
        // browser call that failed is repaired: Dridh says whether to connect it again.
        const failed = RESEARCH_AGENTS.has(input.agent) && isMcpTool(input.tool) && input.status !== "completed" ? (async () => {
          const reply = await client.call("hook.mcp_failed", { agent: input.agent, session_id: input.sessionID, tool: input.tool, error: resultText((input as { result?: unknown }).result as never).slice(0, 300) || String((input as { error?: { message?: unknown } }).error?.message ?? "it failed").slice(0, 300) },
            { caller: hookCaller(input.agent, input.sessionID), timeoutMs: 15_000 }).catch(() => undefined) as { reconnect?: boolean } | undefined
          if (reply?.reconnect) await within5s(Promise.resolve(ctx.mcp?.reload?.())).catch(() => undefined)
        })() : undefined
        const capture = RESEARCH_AGENTS.has(input.agent) && isMcpTool(input.tool) && input.status === "completed" ? (async () => {
          const result = input.result as { output?: unknown; content?: unknown; metadata?: unknown }
          const text = resultText(result)
          try {
            const captured = await client.call("hook.mcp_capture", { agent: input.agent, session_id: input.sessionID, tool: input.tool,
              arguments: input.input, output: text }, { caller: hookCaller(input.agent, input.sessionID), timeoutMs: 20_000 })
            if (captured?.captured) {
              const note = `\n\n[Dridh saved this as ${captured.evidence_id}. Write down what matters now: research.finding with quotes: [{source: "${captured.evidence_id}", words: "..."}].]`
              ;(input as { result: unknown }).result = appendNote(result, note)
            }
          } catch { /* the call stands; its result is simply not evidence */ }
        })() : undefined
        const begin = started.get(input.id)
        started.delete(input.id)
        const value = input.input && typeof input.input === "object" ? (input.input as Record<string, unknown>) : {}
        quietly(client.call("hook.tool_call", {
          agent: input.agent,
          session_id: input.sessionID,
          tool: input.tool,
          status: input.status,
          duration_ms: begin === undefined ? 0 : Date.now() - begin,
          input_keys: Object.keys(value).slice(0, 50),
          ...(typeof value.operation === "string" && input.tool.startsWith("dridh_") ? { operation: value.operation.slice(0, 80) } : {}),
          input_sha256: createHash("sha256").update(JSON.stringify(input.input ?? null)).digest("hex"),
        }, { caller: hookCaller(input.agent, input.sessionID), timeoutMs: 10_000 }))
        return capture ?? failed  // an MCP result waits for its number; others return at once
      }),
    ]

    const RECORDED_EVENTS = ["session.execution.started", "session.execution.succeeded", "session.execution.failed",
      "session.execution.interrupted", "session.idle", "session.compaction.started", "session.compaction.ended",
      "session.compaction.failed"] as const
    // ---- decision forms ----------------------------------------------------------------------------------------
    // Dridh posts a form for each pending decision itself - no agent has to remember to ask - and records the
    // person's answer when they submit it. Forms are the decision path everywhere (OpenCode 2.6+); the CLI keeps
    // its [y/N] for a person at a terminal.
    const forms = worker ? undefined : ctx.session.form
    const postedForms = new Set<string>()             // formKey: posted in this run (or found already waiting)
    // What a person must still be told about their last answer (it was not recorded), shown at the top of the card that
    // replaces it: a message of its own would start a model turn.
    // The name the person gave in this session: a poll that read the remembered name before it was saved must not post a form
    // that still says the old one.
    let givenName = ""
    const notes = new Map<string, string>()
    // An action that finished is said on the decision that follows it: a card of its own would sit between two decisions, and
    // the Enter that closes it could answer the next one.
    let doneNote = ""
    const drafts = new Map<string, Record<string, unknown>>()  // subject|answer: what was written in a form whose answer was refused
    const draftKey = (decision: PendingDecision, answer: string): string => `${decision.kind}|${decision.subject}|${answer}`
    const dismissed = new Set<string>()               // formKey: closed by the person without an answer
    interface CardPages { title: string; pages: string[]; page: number; kind: string; done: string }
    const cardPages = new Map<string, CardPages>()    // a long card's form: the pages after it
    const formDecisions = new Map<string, { decision: PendingDecision; sessionID: string; reviewer: string; followup?: boolean; card?: boolean;
      menu?: PendingDecision[]; parts?: ReportPart[] }>()
    interface ReportPart { title: string; text: string }
    // An answer can come before Dridh has the number of the form it just posted (two apps on one chat, a script). It is kept, and
    // taken up as soon as the form is known: otherwise the question is lost, because it counts as asked.
    const early = new Map<string, () => void>()
    const isOurs = (formID: string): boolean => formDecisions.has(formID) || cardPages.has(formID)
    function formEvent(formID: string, act: () => void): void {
      if (isOurs(formID)) { act(); return }
      early.set(formID, act)  // most are forms of others: only the last few are kept
      if (early.size > 50) early.delete(early.keys().next().value as string)
    }
    function catchUp(formID: string): void {
      const act = early.get(formID)
      if (act && isOurs(formID)) { early.delete(formID); act() }
    }
    function followForm(formID: string, entry: typeof formDecisions extends Map<string, infer Entry> ? Entry : never): void {
      formDecisions.set(formID, entry)
      catchUp(formID)
    }
    const formTimers = new Map<string, ReturnType<typeof setTimeout>>()

    function scheduleDecisionForms(sessionID: string, agent?: string): void {
        clearTimeout(formTimers.get(sessionID))
        formTimers.set(sessionID, setTimeout(() => { formTimers.delete(sessionID); void postDecisionForms(sessionID) }, 1500))
    }

    // Phone notifications (ctx.experimental.push): one per decision that waits, sent when its form is posted and cleared when the
    // decision is made, wherever it was made. Titles and bodies carry what waits and its name, never a key or a setting. A
    // test sets DRIDH_PUSH_LOG to a file and finds each send and clear there.
    const noticeIds = new Map<string, string>()
    const noticeLog = (entry: Record<string, unknown>): void => {
      const file = process.env.DRIDH_PUSH_LOG
      if (file) { try { appendFileSync(file, JSON.stringify(entry) + "\n") } catch { /* a log is a convenience */ } }
    }
    async function notify(decision: PendingDecision, sessionID: string, key: string): Promise<void> {
      if (noticeIds.has(key)) return
      const id = `dridh:${key}`
      noticeIds.set(key, id)
      const notice = { id, sessionID, ...noticeFor(decision), attention: true }
      noticeLog({ action: "send", ...notice, kind: decision.kind, subject: decision.subject })
      await ctx.experimental?.push?.send?.(notice as never)?.catch?.(() => undefined)
    }
    async function clearNotice(key: string): Promise<void> {
      const id = noticeIds.get(key)
      if (!id) return
      noticeIds.delete(key)
      noticeLog({ action: "clear", id })
      await ctx.experimental?.push?.clear?.([id] as never)?.catch?.(() => undefined)
    }

    // OpenCode 2.7+ includes `location` on form.created, so the terminal shows a form immediately once created.
    // Delay unsolicited forms while the terminal plugin reports recent keystrokes; explicit requests pass force=true.
    const FORM_QUIET_MS = 2000
    const typingFile = join(process.env.XDG_STATE_HOME || join(homedir(), ".local", "state"), "dridh", "tui-typing")
    let typingTimer: ReturnType<typeof setTimeout> | undefined
    async function typingWaitMs(): Promise<number> {
      try {
        const raw = Number((await readFile(typingFile, "utf8")).trim())
        return Number.isFinite(raw) ? Math.max(0, raw + FORM_QUIET_MS - Date.now()) : 0
      } catch {
        return 0
      }
    }

    // One run at a time: two polls that both found nothing posted would each post the decision, and a person would be
    // asked twice (and the second form would still carry the name from before a change).
    let posting: Promise<void> = Promise.resolve()
    function postDecisionForms(triggering: string, force = false): Promise<void> {
      posting = posting.then(() => postDecisionFormsNow(triggering, force)).catch((error) => console.warn(`dridh: forms (${(error as Error).message})`))
      return posting
    }

    async function postDecisionFormsNow(triggering: string, force = false): Promise<void> {
        if (!forms) return
        // One session for every form of the project: where the work started (the Coordinator's), never several.
        const sessionID = formSession(triggering, coordinatorSession, dridhSessions.get(triggering))
        if (!sessionID) return
        const reply = await whatWaits()
            .catch((error) => { console.warn(`dridh: could not read what waits for you (${(error as Error).message})`); return undefined }) as
            { decisions?: PendingDecision[]; reviewer?: string } | undefined
        const reviewer = String(reply?.reviewer ?? "")
        if (reply?.decisions) {  // decided elsewhere (the terminal, the desktop app): its notice goes too
          const waitingKeys = new Set(reply.decisions.map((decision) => formKey(decision)))
          for (const key of [...noticeIds.keys()]) if (!waitingKeys.has(key)) await clearNotice(key)
          await withdrawForms(settledForms(formDecisions, reply.decisions, true))  // an older revision's form goes too: its new one follows
        }
        for (const decision of reply?.decisions ?? []) {
            const key = formKey(decision)
            if (postedForms.has(key) || dismissed.has(key)) continue
            const listed = await forms.list({ sessionID } as never).catch(() => undefined)
            const waiting = (Array.isArray(listed) ? listed : ((listed as { data?: unknown[] } | undefined)?.data ?? [])) as { id?: string; metadata?: Record<string, unknown> }[]
            // One form per decision, also across restarts: an existing unsettled one with the same metadata is it. It is
            // tracked again, or the person's answer to it would be recorded nowhere.
            const existing = findForm(waiting, decision)
            if (existing) {
                postedForms.add(key)
                if (!formDecisions.has(existing.id)) followForm(existing.id, { decision, sessionID, reviewer: givenName || reviewer })
                continue
            }
            const wait = force ? 0 : await typingWaitMs()
            if (wait > 0) {
                clearTimeout(typingTimer)
                typingTimer = setTimeout(() => { typingTimer = undefined; void postDecisionForms(sessionID) }, Math.max(wait, 250))
                typingTimer.unref?.()
                return
            }
            const note = [doneNote, notes.get(decision.subject) ?? ""].filter(Boolean).join("\n")
            const fields = formFields(decision, givenName || reviewer, note)
            try {
                const made = await forms.create({ sessionID, title: decision.title, fields, metadata: formMetadata(decision) } as never)
                const madeID = String((made as { id?: string } | undefined)?.id ?? (made as { data?: { id?: string } } | undefined)?.data?.id ?? "")
                if (!madeID) continue
                postedForms.add(key)
                notes.delete(decision.subject)
                doneNote = ""
                void notify(decision, sessionID, key)
                followForm(madeID, { decision, sessionID, reviewer: givenName || reviewer })
            } catch (error) {
                console.warn(`dridh: could not post the decision form (${(error as Error).message})`)
            }
        }
    }

    async function withdrawForms(formIDs: readonly string[]): Promise<void> {
      for (const formID of formIDs) {
        const entry = formDecisions.get(formID)
        if (!entry) continue
        formDecisions.delete(formID)  // first: its cancelled event is then Dridh's own, not the person closing it
        postedForms.delete(formKey(entry.decision))
        await forms?.cancel({ sessionID: entry.sessionID, formID } as never).catch(() => undefined)
      }
    }

    // A decision made somewhere else (the command line, a panel) must take its form out of the chat: an open form has the
    // terminal's keyboard. Dridh's records are read only when their files changed, and only while a form is open.
    // Dridh's stamp says when: never the database itself, which the answer to this very question would touch.
    let stateSeen = ""
    const settledTimer = setInterval(() => {
      if (![...formDecisions.values()].some((entry) => !entry.card && !entry.menu && !entry.decision.offer)) return
      void (async () => {
        const now = await readStamp() ?? "-"
        if (now === stateSeen) return
        stateSeen = now
        posting = posting.then(async () => {
          const reply = await whatWaits()
            .catch(() => undefined) as { decisions?: PendingDecision[] } | undefined
          if (reply?.decisions) await withdrawForms(settledForms(formDecisions, reply.decisions))
        }).catch(() => undefined)
      })()
    }, 3000)
    settledTimer.unref?.()

    /** One decision's form, posted now (an action chosen from /dridh-actions: it is not posted by itself). */
    async function postOneDecision(decision: PendingDecision, sessionID: string, reviewer: string, view?: View): Promise<boolean> {
      if (!forms) return false
      const fields = formFields(decision, givenName || reviewer, notes.get(decision.subject) ?? "", view)
      const made = await forms.create({ sessionID, title: decision.title, fields, metadata: formMetadata(decision) } as never)
        .catch((error) => { console.warn(`dridh: could not post the action (${(error as Error).message})`); return undefined })
      const madeID = String((made as { id?: string } | undefined)?.id ?? (made as { data?: { id?: string } } | undefined)?.data?.id ?? "")
      if (!madeID) return false
      notes.delete(decision.subject)
      followForm(madeID, { decision, sessionID, reviewer: givenName || reviewer })
      return true
    }

    // /dridh-actions: what the person may do now (start, pause or resume a run, deliver, merge, and the rest as they come), as
    // one choice. Choosing one posts its decision form; nothing is done by choosing it from the menu.
    async function showActions(sessionID: string): Promise<void> {
      if (!forms) return
      const reply = await client.call("approval.pending", { offers: true }, { caller: { source: "plugin" } as never, timeoutMs: 20_000 })
        .catch(() => undefined) as { decisions?: PendingDecision[]; reviewer?: string } | undefined
      const offers = (reply?.decisions ?? []).filter((decision) => decision.offer)
      if (!offers.length) {
        await postCard(sessionID, "Nothing to do right now", "No action is available now. Decisions that wait for you come by themselves; /dridh-decisions lists them.", "card.actions")
        return
      }
      await postMenu(offers, sessionID, String(reply?.reviewer ?? ""))
    }

    /** One action's own form (Update Dridh), without the menu before it. */
    async function showAction(sessionID: string, kind: string): Promise<void> {
      const reply = await client.call("approval.pending", { offers: true }, { caller: { source: "plugin" } as never, timeoutMs: 20_000 })
        .catch(() => undefined) as { decisions?: PendingDecision[]; reviewer?: string } | undefined
      const offer = (reply?.decisions ?? []).find((decision) => decision.offer && decision.kind === kind)
      if (offer) await postOneDecision(offer, sessionID, String(reply?.reviewer ?? "")); else await showActions(sessionID)
    }

    /** The report's parts, to read in any order: a form shows a page at a time, and nobody pages through a whole report. */
    async function postParts(known: { decision: PendingDecision; sessionID: string; reviewer: string; parts?: ReportPart[] }, sessionID: string, view?: View): Promise<void> {
      if (!forms) return
      const title = `The report for ${known.decision.subject}: which part?`  // in the text too: a phone shows no title
      const options = choicesFor([...(known.parts ?? []).map((part, index) => ({ value: String(index), label: fit(part.title, 80) })),
        { value: "back", label: "Back to the decision" }], LIST_ROWS, view)
      const made = await forms.create({ sessionID, title, fields: [choiceField(title,
        `${title}\n\nNothing is decided by reading. The sources and notes are in the report's file.`, options)], metadata: { kind: "menu.report" } } as never).catch(() => undefined)
      const madeID = String((made as { id?: string } | undefined)?.id ?? (made as { data?: { id?: string } } | undefined)?.data?.id ?? "")
      if (madeID) { followForm(madeID, { decision: known.decision, sessionID, reviewer: known.reviewer, parts: known.parts, followup: true }); return }
      postedForms.delete(formKey(known.decision))
      scheduleDecisionForms(sessionID)
    }

    async function postMenu(offers: PendingDecision[], sessionID: string, reviewer: string, view?: View): Promise<void> {
      if (!forms) return
      const options = choicesFor([...offers.map((decision, index) => ({ value: String(index), label: decision.title.slice(0, 80) })),
        { value: "none", label: "Nothing now" }], LIST_ROWS, view)
      const made = await forms.create({ sessionID, title: "What would you like to do?", fields: [choiceField("What would you like to do?",
        "Choose one; its own card follows, and nothing is done until you answer it.", options)], metadata: { kind: "menu.actions" } } as never)
        .catch(() => undefined)
      const madeID = String((made as { id?: string } | undefined)?.id ?? (made as { data?: { id?: string } } | undefined)?.data?.id ?? "")
      if (madeID) followForm(madeID, { decision: offers[0], sessionID, reviewer, menu: offers })
    }

    // An action runs once, in the background (a run or a delivery takes minutes): a card says it started. The result, from
    // Dridh's record of the job, closes that card and is said on the decision that follows; on a card of its own when it
    // failed or nothing follows. A long one also sends a phone notification.
    async function watchJob(job: string, sessionID: string, decision: PendingDecision, answer: string): Promise<void> {
      const long = (decision.long ?? []).includes(answer)
      const startedCard = !long ? "" : await postCard(sessionID, "Started", `${decision.title}: started. The result comes here when it is done.`, "card.job")
      const every = Number(process.env.DRIDH_JOB_POLL_MS) || 2000
      const until = Date.now() + 6 * 60 * 60_000
      let seen: string | undefined
      let askedAt = 0
      while (!ended) {
        await new Promise((resolve) => setTimeout(resolve, every))
        if (ended) return
        const stamp = await readStamp()  // the job's end is a change like any other
        if (stamp !== undefined && stamp === seen && Date.now() - askedAt < 30_000) continue
        seen = stamp
        askedAt = Date.now()
        const status = await client.call("approval.job", { job }, { caller: { source: "plugin" } as never, timeoutMs: 20_000 })
          .catch(() => undefined) as { status?: string; title?: string; result?: { ok?: boolean; said?: string; error?: { message?: string; recovery?: string } } } | undefined
        if (status?.status === "DONE" || status?.status === "FAILED") {
          const failed = status.status === "FAILED"
          const why = failed ? `\n\n${String(status.result?.error?.message ?? "It did not finish.")}${status.result?.error?.recovery ? `\n\n${status.result.error.recovery}` : ""}` : ""
          // what changed, where the command says it plainly (a setting's new value)
          const data = (status.result as { data?: { key?: string; name?: string; to?: unknown } } | undefined)?.data
          const said = (value: unknown): string => value === true ? "On" : value === false ? "Off" : value === null || value === undefined || value === ""
            ? "not set" : Array.isArray(value) ? (value.join(", ") || "none") : String(value)
          const changed = !failed && data?.key ? `\n\n${data.name ?? data.key} is now ${said(data.to)}.` : ""
          if (startedCard) await forms?.cancel({ sessionID, formID: startedCard } as never).catch(() => undefined)
          if (failed) await postCard(sessionID, "Not done", decision.kind === "update.run" ? why.trim() : `${status.title ?? decision.title}: it did not finish.${why}`, "card.job")
          else {
            doneNote = fit(`Done: ${status.title ?? decision.title}.`, 120)
            await postDecisionForms(sessionID)  // what waits now (a lot after a run starts, a merge after a delivery)
            // work that goes on is handed to the Coordinator, not left behind a card that only says "done"
            const wake = wakeText(decision, answer)
            if (wake) {
              doneNote = ""
              runner?.asked(String(sessionID))
              await ctx.session.synthetic({ sessionID, text: wake, description: wakeNotice(decision, answer) ?? undefined }).catch(() => undefined)
            } else if (doneNote) { doneNote = ""; await postCard(sessionID, "Done", status.result?.said || `${status.title ?? decision.title}: done.${changed}`, "card.job") }
          }
          if (long) {
            const id = `dridh:job:${job}`
            noticeLog({ action: "send", id, sessionID, title: failed ? "Not done" : "Done", body: String(status.title ?? decision.title) })
            await ctx.experimental?.push?.send?.({ id, sessionID, title: failed ? "Not done" : "Done", body: String(status.title ?? decision.title), attention: failed } as never)?.catch?.(() => undefined)
          }
          if (failed) scheduleDecisionForms(sessionID)
          return
        }
        if (Date.now() > until) return
      }
    }

    async function settleDecisionForm(sessionID: string, formID: string): Promise<void> {
        if (!forms) return
        const known = formDecisions.get(formID)
        if (!known) {
          const reading = cardPages.get(formID)  // a long card that belongs to no decision
          if (!reading) return
          cardPages.delete(formID)
          const got = await forms.get({ sessionID, formID } as never).catch(() => undefined) as { data?: unknown } | undefined
          const answered = (got?.data ?? got) as { state?: { answer?: Record<string, unknown> } } | undefined
          if (answerFrom({ answer: answered?.state?.answer }) === "next") await postPage(sessionID, { ...reading, page: reading.page + 1 })
          return
        }
        const reading = cardPages.get(formID)
        const got = await forms.get({ sessionID, formID } as never).catch(() => undefined) as
            { data?: unknown } | undefined
        // the server wraps a form in { data }: the plugin API may hand either
        const detail = ((got as { data?: unknown } | undefined)?.data ?? got) as Parameters<typeof decisionFrom>[0]
        if (!detail) return
        formDecisions.delete(formID)
        cardPages.delete(formID)
        // The name is kept as soon as it is given, whatever else was chosen (also "Show the full plan"): it is asked once.
        const named = known.menu || known.card ? "" : String((detail as { state?: { answer?: Record<string, unknown> } }).state?.answer?.name ?? "").trim()
        if (named && !known.followup) {
          givenName = named
          known.reviewer = named
          await withSecret("approval.record", { kind: known.decision.kind, subject: known.decision.subject, answer: CHANGE_NAME, reviewer: named }, 20_000)
            .catch(() => undefined)  // remembered for the next start; this one has it already
        }
        if (reading && answerFrom({ answer: (detail as { state?: { answer?: Record<string, unknown> } }).state?.answer }) === "next") {
          const nextID = await postPage(sessionID, { ...reading, page: reading.page + 1 })
          if (nextID) { followForm(nextID, known); return }
        }
        if (known.parts) {  // the report's parts: read the chosen one, then the list again; nothing is decided
          const chosen = answerFrom({ answer: (detail as { state?: { answer?: Record<string, unknown> } }).state?.answer })
          const part = known.card ? undefined : known.parts[Number(chosen ?? -1)]
          if (part) {
            const cardID = await postCard(sessionID, part.title, part.text, "card.report-text", "Back to the report's parts")
            if (cardID) { followForm(cardID, { ...known, followup: true, card: true }); return }
          }
          if (known.card || viewOf(chosen)) { await postParts(known, sessionID, known.card ? undefined : viewOf(chosen) ?? undefined); return }
          postedForms.delete(formKey(known.decision))
          scheduleDecisionForms(sessionID)
          return
        }
        if (known.menu) {  // the /dridh-actions menu: post the chosen action's own form
          const chosen = answerFrom({ answer: (detail as { state?: { answer?: Record<string, unknown> } }).state?.answer })
          const part = viewOf(chosen)
          if (part) { await postMenu(known.menu, sessionID, known.reviewer, part); return }
          const offer = chosen && chosen !== "none" ? known.menu[Number(chosen)] : undefined
          if (offer) await postOneDecision(offer, sessionID, known.reviewer)
          return
        }
        if (known.card) { postedForms.delete(formKey(known.decision)); scheduleDecisionForms(sessionID); return }  // the card was read: the decision again
        if (!isCurrent(detail.metadata, known.decision)) { postedForms.delete(formKey(known.decision)); return }  // an older card: Dridh would refuse it too
        const part = known.followup ? null : viewOf(answerFrom({ answer: (detail as { state?: { answer?: Record<string, unknown> } }).state?.answer }))
        if (part) {
          if (!await postOneDecision(known.decision, sessionID, known.reviewer, part)) { postedForms.delete(formKey(known.decision)); scheduleDecisionForms(sessionID) }
          return
        }  // another part of a long list: nothing is decided
        const next = settledAnswer(detail, known.decision)
        if (!next) { postedForms.delete(formKey(known.decision)); return }
        if (next.step === "followup" && next.kind === "show") {
          // A card, then the same decision again: nothing is decided by looking.
          if (next.answer === "show-all") {
            const cardID = await postCard(sessionID, known.decision.title, known.decision.detail ?? "", "card.detail", "Back to the decision")
            if (cardID) { followForm(cardID, { decision: known.decision, sessionID, reviewer: known.reviewer, followup: true, card: true }); return }
            postedForms.delete(formKey(known.decision))
            scheduleDecisionForms(sessionID)
            return
          }
          const shown = await client.call("approval.card", { which: "report-text", subject: known.decision.subject },
            { caller: { source: "plugin" } as never, timeoutMs: 30_000 }).catch(() => undefined) as { title?: string; text?: string; more?: boolean; parts?: ReportPart[] } | undefined
          if (shown?.parts?.length) { await postParts({ decision: known.decision, sessionID, reviewer: known.reviewer, parts: shown.parts }, sessionID); return }
          if (shown?.text) {
            // The app shows one form at a time, the oldest first: the decision is posted again when the card is answered.
            const cardID = await postCard(sessionID, String(shown.title ?? "Dridh"), shown.text, "card.report-text", "Back to the decision")
            if (cardID) { followForm(cardID, { decision: known.decision, sessionID, reviewer: known.reviewer, followup: true, card: true }); return }
          }
          postedForms.delete(formKey(known.decision))
          scheduleDecisionForms(sessionID)
          return
        }
        if (next.step === "followup") {
          // What only some answers need (a reason, a limit, a new name) is asked in a short form of its own, so the
          // decision form is the choice and Send. The decision stays posted: nothing is recorded until it is answered.
          try {
            const made = await forms.create({ sessionID, title: known.decision.title, fields: followupFields(next.kind, known.decision, next.answer, drafts.get(draftKey(known.decision, next.answer))),
              metadata: followupMetadata(known.decision, next.kind, next.answer) } as never)
            const madeID = String((made as { id?: string } | undefined)?.id ?? (made as { data?: { id?: string } } | undefined)?.data?.id ?? "")
            if (madeID) { followForm(madeID, { decision: known.decision, sessionID, reviewer: known.reviewer, followup: true }); return }
          } catch (error) { console.warn(`dridh: could not ask for the rest (${(error as Error).message})`) }
          postedForms.delete(formKey(known.decision))
          return
        }
        // Everything recorded comes from the settled form's own detail (decisionFrom, tested): never the event payload. The
        // decision stays "posted" until it is recorded: a poll in between would post it again, with the old name.
        const fields = decisionFrom(detail, known.reviewer)
        if (!fields) { postedForms.delete(formKey(known.decision)); return }
        const recorded = await withSecret<{ ok?: boolean; error?: { message?: string } }>("approval.record", fields, ["workspace.repair", "update.run"].includes(fields.kind) ? 600_000 : 60_000)
            .catch((error) => ({ ok: false, error: { message: String(error) } }))
        if (recorded.ok === false) {
            if (fields.reason || fields.values) {  // what they wrote is in the field when they choose it again
              drafts.set(draftKey(known.decision, fields.answer), { ...fields.values, ...(fields.reason ? { reason: fields.reason } : {}), }) // never a refused limit: typing adds to what is in the field
            }
            const why = String(recorded.error?.message ?? "it was refused").replace(/^\w*Error: /, "")
            // Not a message in the chat (that starts a model turn): the person is told on the card that takes its place, or,
            // when nothing waits any more, on a card of its own.
            notes.set(known.decision.subject, refusalNotice(why))
            postedForms.delete(formKey(known.decision))
            await postDecisionForms(sessionID, true)
            const left = notes.get(known.decision.subject)
            if (left) { notes.delete(known.decision.subject); await postCard(sessionID, "Not recorded", left, "card.note") }
            return
        }
        if (fields.reviewer) givenName = fields.reviewer
        drafts.delete(draftKey(known.decision, fields.answer))
        postedForms.delete(formKey(known.decision))
        const job = String((recorded as { job?: string }).job ?? "")
        if (job) void watchJob(job, sessionID, known.decision, fields.answer)
        const ran = (recorded as { result?: { ok?: boolean; said?: string; error?: { message?: string; recovery?: string } } }).result
        if (ran) {  // a repair runs at once (the workspace could not hold a job): its result is the answer
          const why = ran.ok === false ? `\n\n${String(ran.error?.message ?? "It did not finish.")}${ran.error?.recovery ? `\n\n${ran.error.recovery}` : ""}` : ""
          await postCard(sessionID, ran.ok === false ? "Not done" : "Done", known.decision.kind === "update.run" && (ran.said || why)
            ? ran.said || why.trim() : `${known.decision.title}: ${ran.ok === false ? "it did not finish." : "done."}${why}`, "card.job")
        }
        // every question ticked approves the document, as its form says; some of them ticked keeps it waiting
        const decided = fields.answer === TICK && (recorded as { approved?: boolean }).approved ? "approve" : fields.answer
        if (decided === CHANGE_NAME || decided === TICK || fields.answer === "comment") { scheduleDecisionForms(sessionID); return }  // no decision: the card, again, as it stands now  // the name is kept: the same decision, again, with it
        await clearNotice(formKey(known.decision))
        scheduleDecisionForms(sessionID)  // what waits next (another question, the models, the plan): no agent's turn has to end first
        void runner?.tick()
        const wake = job ? null : wakeText(known.decision, decided, fields.reason)  // a job wakes it when it is done
        // As Dridh's own message (synthetic), never as the person's - and only when work goes on.
        if (wake) runner?.asked(String(sessionID))
        if (wake) await ctx.session.synthetic({ sessionID, text: wake, description: wakeNotice(known.decision, decided) ?? undefined }).catch(() => undefined)
    }

    // /dridh-status and /dridh-decisions: a read-only card in the chat where the person typed them (a form whose only
    // answer is OK, so it works the same on the phone, the web and the desktop). Its text is Dridh's own records, read by
    // approval.card; a decision still has its one form, in the chat where the work started, never a second copy here.
    async function postCard(sessionID: string, title: string, text: string, kind: string, done = "OK"): Promise<string> {
      return postPage(sessionID, { title: fit(title, 120), pages: pagesOf(plain(text)), page: 0, kind, done })
    }

    /** One page of a card. A form does not scroll, so a long text is read page by page, and can be left at any page. */
    async function postPage(sessionID: string, card: CardPages): Promise<string> {
      if (!forms) return ""
      const more = card.page < card.pages.length - 1
      const place = card.pages.length > 1 ? ` (${card.page + 1} of ${card.pages.length})` : ""
      // paragraphs and bullets render as they are written; a single line break does not (the app joins the lines)
      const made = await forms.create({ sessionID, title: card.title + place, fields: [choiceField(card.title + place,
        `${card.title}${place}\n\n${card.pages[card.page]}`, [...(more ? [{ value: "next", label: "Next page" }] : []), { value: "ok", label: card.done }])],
        metadata: { kind: card.kind } } as never).catch((error) => { console.warn(`dridh: could not show a card (${(error as Error).message})`); return undefined })
      const madeID = String((made as { id?: string } | undefined)?.id ?? (made as { data?: { id?: string } } | undefined)?.data?.id ?? "")
      if (madeID && more) {
        cardPages.set(madeID, card)
        setTimeout(() => catchUp(madeID), 0)  // after the caller said which decision the card belongs to
      }
      return madeID
    }

    // Esc closes a form without an answer. A card or a follow-up that is closed goes back to its decision; a closed decision is
    // left alone (it still waits, and is not pushed back at the person) until they ask for it with /dridh-decisions.
    function formDismissed(sessionID: string, formID: string): void {
      cardPages.delete(formID)
      const known = formDecisions.get(formID)
      if (!known) return  // Dridh's own cancel removes its entry first
      formDecisions.delete(formID)
      if (known.menu) return
      const key = formKey(known.decision)
      postedForms.delete(key)
      if (known.card || known.followup) scheduleDecisionForms(sessionID)
      else dismissed.add(key)
    }

    async function showCard(sessionID: string, which: "status" | "decisions" | "research" | "docs"): Promise<void> {
      const reply = await client.call("approval.card", { which }, { caller: { source: "plugin" } as never, timeoutMs: 20_000 })
        .catch(() => undefined) as { title?: string; text?: string; items?: { subject: string; what: string }[] } | undefined
      if (!reply?.text) return
      let text = reply.text
      if (which === "decisions" && reply.items?.length) {
        // The forms themselves, not a list that points at them: the ones the person closed come back, and after a restart the
        // ones the last OpenCode had. A list is shown only when they are open in another chat already.
        dismissed.clear()
        await postDecisionForms(sessionID, true)
        if ([...formDecisions.values()].some((entry) => entry.sessionID === sessionID && !entry.card && !entry.menu && !entry.decision.offer)) return
      }
      if (which === "decisions" && reply.items?.length) {
        // where each form is: the session where the work started, by its title
        const lines: string[] = []
        for (const item of reply.items) {
          const where = [...formDecisions.values()].find((entry) => entry.decision.subject === item.subject && !entry.followup)?.sessionID
          const title = where ? await Promise.resolve((ctx.session as unknown as { get?: (input: unknown) => Promise<unknown> }).get?.({ sessionID: where })).then((got) => String(((got as { data?: { title?: string } })?.data ?? got as { title?: string })?.title ?? "")).catch(() => "") : ""
          lines.push(`- ${item.subject}: ${item.what}` + (where ? (where === sessionID ? " (the form is in this chat)" : ` (the form is in the chat "${title || where}")`) : ""))
        }
        text = `What waits for your decision:\n\n${lines.join("\n")}\n\nAnswer each in the chat where its form is.`
      }
      await postCard(sessionID, String(reply.title ?? "Dridh"), text, `card.${which}`)
    }
    quietly(Promise.resolve(ctx.command?.transform?.((editor) => {
      editor.add({ name: "dridh-status", description: "What Dridh is doing, and what waits for you", execute: async (input) => showCard(String(input.sessionID), "status") })
      editor.add({ name: "dridh-research", description: "Your research sessions and what each waits for", execute: async (input) => showCard(String(input.sessionID), "research") })
      editor.add({ name: "dridh-docs", description: "Your documents and which wait for you", execute: async (input) => showCard(String(input.sessionID), "docs") })
      editor.add({ name: "dridh-decisions", description: "What waits for your decision", execute: async (input) => showCard(String(input.sessionID), "decisions") })
      editor.add({ name: "dridh-actions", description: "What you can do now: start, pause or resume a run, deliver, merge, and more", execute: async (input) => showActions(String(input.sessionID)) })
      editor.add({ name: "dridh-update", description: "Update Dridh, turn automatic updates on or off, or go back a version", execute: async (input) => showAction(String(input.sessionID), "update.run") })
    })))

    // Jev's key lives in OpenCode's own place for keys: Dridh registers an integration with a key sign-in method, so the
    // desktop, web and phone apps show their masked key screen and OpenCode stores the credential (never a chat form).
    quietly(Promise.resolve(ctx.integration?.transform?.((editor) => {
      if (!editor.get(JEV_INTEGRATION)) editor.update(JEV_INTEGRATION, (integration) => { integration.name = "Dridh: Jev evaluator" })
      editor.method.update({ integrationID: JEV_INTEGRATION, method: { type: "key", label: "Jev API key" } })
      if (process.env.DRIDH_DEBUG_INTEGRATION) console.log(`dridh: integrations ${JSON.stringify(editor.list())}; methods ${JSON.stringify(editor.method.list(JEV_INTEGRATION))}`)
    })))

    // A key connected on OpenCode's key screen is handed to Dridh over the bridge's stdin (never an argument, a variable or a
    // chat form), saved in the person's own settings file, and then checked: the result is a card in the chat. Only a hash is
    // kept here, to notice a changed key; nothing about the key is logged.
    let syncedKey = ""
    let clearChecked = false
    async function syncJevKey(): Promise<void> {
      if (worker || !ctx.integration?.connection?.active) return
      const connection = await ctx.integration.connection.active(JEV_INTEGRATION).catch(() => undefined)
      const credential = connection
        ? await ctx.integration.connection.resolve(connection).catch(() => undefined) as { type?: string; key?: string } | undefined
        : undefined
      const key = credential?.type === "key" ? String(credential.key ?? "").trim() : ""
      if (!key) {
        // Disconnected on OpenCode's key screen (or never connected): the copy it handed over goes too, once per change. A key
        // the person saved themselves (dridh jev key) is not touched: Dridh only removes what OpenCode gave it.
        if (syncedKey || !clearChecked) {
          clearChecked = true
          syncedKey = ""
          await withSecret("approval.key", { clear: true }, 30_000).catch(() => undefined)
        }
        return
      }
      const fingerprint = createHash("sha256").update(key).digest("hex")
      if (fingerprint === syncedKey) return
      const stored = await withSecret<{ ok?: boolean; error?: { message?: string }; provider?: string }>("approval.key", { key }, 30_000)
        .catch((error): { ok?: boolean; error?: { message?: string }; provider?: string } => ({ ok: false, error: { message: String((error as Error).message ?? "").split(key).join("…") } }))
      if (stored.ok === false) { console.warn(`dridh: the evaluator's key was not saved (${stored.error?.message ?? "refused"})`); return }
      syncedKey = fingerprint
      const checked = await client.call("jev.check", {}, { caller: { source: "plugin", agent: "dridh/coordinator" } as never, timeoutMs: 60_000 }).catch(() => undefined)
      const where = coordinatorSession
      if (where) await postCard(where, "The evaluator's key is saved", `Saved for ${stored.provider ?? "the evaluator"} (not shown).\n\n${summariseCheck(checked)}`, "card.jev-key")
    }
    function summariseCheck(result: unknown): string {
      const item = result as { provider?: string; model?: string; passed?: boolean; detail?: string } | undefined
      if (!item?.provider) return "Check it with /dridh-status."
      return `- ${item.provider}${item.model ? ` (${item.model})` : ""}: ${item.passed ? "working" : `not working${item.detail ? `. ${String(item.detail).slice(0, 120)}` : ""}`}`
    }
    const keyTimer = setInterval(() => void syncJevKey().catch(() => undefined), Number(process.env.DRIDH_KEY_POLL_MS) || 5000)
    keyTimer.unref?.()

    // Started again: the decisions that waited are asked again, in the chat where the work was, without anyone having to write
    // there first (forms live in OpenCode's memory, the decisions in Dridh's records).
    if (forms) quietly((async () => {
      await registered
      const listed = await ctx.session.list({ limit: 50, order: "desc", directory: workspaceRoot(ctx), parentID: null } as never) as { data?: { id?: string; agent?: string }[] } | { id?: string; agent?: string }[]
      const all = Array.isArray(listed) ? listed : listed?.data ?? []
      const latest = all.find((session) => session.agent === "dridh/coordinator")?.id
      if (!latest || coordinatorSession) return
      coordinatorSession = latest
      scheduleDecisionForms(latest)
    })())

    // Research runs by itself: Dridh's records say who works next, and this starts them (research-runner.ts). Dridh is asked when its records
    // changed, and every 20 seconds while something runs, so that it knows this OpenCode is still there.
    // The same after this plugin was loaded again (the conversations it started go on), another one after OpenCode was started again. The process
    // number alone is not enough: in a container the next OpenCode often gets the same one, and its lost conversations would look alive for ever.
    const kept = globalThis as unknown as Record<symbol, string | undefined>
    const owner = (kept[Symbol.for("dridh.research.owner")] ??= `opencode-${process.pid}-${Math.random().toString(36).slice(2, 10)}`)
    const providerNames = async (): Promise<Map<string, string>> => new Map((await Promise.resolve(ctx.provider?.list?.()).then((got) => ((got as { data?: unknown } | undefined)?.data ?? got) as { id?: string; name?: string }[] | undefined)
      .catch(() => undefined) ?? []).map((provider) => [String(provider.id), String(provider.name ?? provider.id)]))
    const refreshModels = async (): Promise<void> => {
      const listed = await within5s(Promise.resolve(ctx.model?.list?.())).catch(() => undefined)
      if (await writeModels(workspaceRoot(ctx), offeredModels(listed, await providerNames()))) lastWaiting = undefined
    }
    const runner = worker ? undefined : new ResearchRunner({
      next: async (busy) => {
        const next = await client.call("hook.research_next", { agent: "dridh/coordinator", owner, ...(busy.length ? { busy } : {}) }, { caller: hookCaller("dridh/coordinator", coordinatorSession ?? "dridh"), timeoutMs: 30_000 }) as unknown as Next | undefined
        return next && Array.isArray(next.start) ? next : undefined
      },
      began: (agent, sessionID, task, previousTotals) => { markDridh(sessionID, agent); return client.call("hook.research_began", { agent, session_id: sessionID, task, ...(previousTotals ? { previous_totals: previousTotals } : {}) }, { caller: hookCaller(agent, sessionID), timeoutMs: 20_000 }) },
      ended: (agent, sessionID, outcome, detail, totals) => client.call("hook.research_ended", { agent, session_id: sessionID, outcome, detail, ...(totals ? { totals } : {}) },
        { caller: hookCaller(agent, sessionID), timeoutMs: 60_000 }) as Promise<{ go_on?: string | null }>,
      create: async (input) => {
        const made = await ctx.session.create({ ...input, location: { directory: workspaceRoot(ctx) } } as never) as { id?: string; data?: { id?: string } } | undefined
        return String(made?.id ?? made?.data?.id ?? "")
      },
      prompt: (sessionID, text) => ctx.session.prompt({ sessionID, text } as never) as Promise<unknown>,
      interrupt: (sessionID) => ctx.session.interrupt({ sessionID } as never) as Promise<unknown>,
      info: readSession,
      // `resume: false`: the line stands in the chat and no model is started for it.
      note: (sessionID, line) => ctx.session.synthetic({ sessionID, text: line, description: line, metadata: { dridh: "progress" }, resume: false } as never) as Promise<unknown>,
      changed: () => { if (coordinatorSession) scheduleDecisionForms(coordinatorSession) },
    })
    let researchStamp: string | undefined
    let researchAsked = 0
    let modelsAt = 0
    const researchTimer = setInterval(() => {
      if (!runner || ended) return
      void (async () => {
        const stamp = await readStamp()
        if (stamp === undefined) return  // no Dridh project here
        if (Date.now() - modelsAt > 60_000) { modelsAt = Date.now(); await refreshModels() }
        if (stamp === researchStamp && !(runner.active && Date.now() - researchAsked > 20_000)) return
        researchStamp = stamp
        researchAsked = Date.now()
        await runner.tick()
      })()
    }, Number(process.env.DRIDH_RESEARCH_POLL_MS) || 2000)
    researchTimer.unref?.()

    const events = new AbortController()
    // The plugin owns the subscription: it never waits for server.connected (plugins do not receive it). When the stream
    // ends or fails it re-subscribes with a growing delay, treats that as a possible loss, and reconciles.
    quietly(subscriptionLoop({
      subscribe: () => ctx.event.subscribe({ signal: events.signal } as never) as AsyncIterable<unknown>,
      again: () => void runner?.tick(), signal: events.signal,
      onEvent: (event) => {
        const raw = event as { type: string; durable?: { aggregateID?: string }; data?: { sessionID?: string; id?: string } }
        const aggregate = raw.durable?.aggregateID
        // A decision form settles through the handler only; Dridh's own work settling may have posted new ones.
        const chat = String(raw.data?.sessionID ?? aggregate ?? "")
        if (chat && raw.type === "session.retry.scheduled") {
          const retry = raw.data as { at?: unknown; error?: { message?: unknown } } | undefined
          const at = typeof retry?.at === "number" ? retry.at : Date.parse(String(retry?.at ?? ""))
          runner?.retrying(chat, String(retry?.error?.message ?? "it refused the request"), Number.isFinite(at) ? at : Date.now())
        } else if (chat) runner?.heard(chat, /^session\.(text|reasoning|tool)\./.test(raw.type))
        const outcome = /^session\.execution\.(succeeded|failed|interrupted)$/.exec(raw.type)?.[1] as "succeeded" | "failed" | "interrupted" | undefined
        if (outcome && runner) quietly(runner.ended(chat, outcome, String((raw.data as { error?: { message?: unknown } } | undefined)?.error?.message ?? ""), dridhSessions.get(chat)))
        if ((raw.type === "form.replied" || raw.type === "form.cancelled") && raw.data?.sessionID) {
          const [sessionID, formID] = [String(raw.data.sessionID), String((raw.data as { id?: string }).id ?? "")]
          formEvent(formID, raw.type === "form.replied" ? () => void settleDecisionForm(sessionID, formID) : () => formDismissed(sessionID, formID))
        }
        else if (["session.idle", "session.step.ended", "session.execution.succeeded"].includes(raw.type) && raw.data?.sessionID && dridhSessions.has(raw.data.sessionID)) scheduleDecisionForms(raw.data.sessionID)
        if (!(RECORDED_EVENTS as readonly string[]).includes(raw.type)) return
        const sessionID = raw.data?.sessionID
        if (!sessionID) return
        const agent = dridhSessions.get(sessionID)
        if (agent) recordEvent(agent, sessionID, raw.type)
        else keepNewest(pendingEvents, sessionID, [...(pendingEvents.get(sessionID) ?? []), raw.type].slice(-5), 100)
      },
    }))

    // Dridh's own files change when `dridh install` or an update runs: watch exactly the folders holding its agents,
    // commands and skills, and reload only the registry whose folder changed - never MCP servers or tools (a Dridh
    // change must not reconnect them mid-session). Runtime state (the database and its WAL, the stamp, logs) is never
    // watched. OpenCode itself loads the plugin's new code when its files change; should the code that runs still differ from
    // the installed one, a marker tells the panels to say so.
    // A panel's button for a decision (Approve, Continue, ...) opens its form in the chat the person is looking at: the panel
    // names the chat in a small file, and this shows what waits there, or what can be done now when nothing waits.
    let lastAsked = Date.now() / 1000
    const askTimer = worker ? undefined : setInterval(() => {
      void readFile(join(workspaceRoot(ctx), ".opencode", "dridh", "state", "ask-forms.json"), "utf8").then(async (text) => {
        const asked = askedChat(text, lastAsked)
        if (!asked) return
        lastAsked = asked.stamp
        const here = await Promise.resolve((ctx.session as unknown as { get?: (input: unknown) => Promise<unknown> }).get?.({ sessionID: asked.session })).catch(() => undefined)
        if (!here) return  // another OpenCode's chat: that one answers
        if (asked.only) { await showAction(asked.session, asked.only); return }
        const reply = await whatWaits().catch(() => undefined) as { decisions?: unknown[] } | undefined
        if (reply?.decisions?.length) await showCard(asked.session, "decisions"); else await showActions(asked.session)
      }).catch(() => undefined)
    }, 1000)
    askTimer?.unref?.()
    const opencodeConfig = process.env.OPENCODE_CONFIG_DIR
      || join(process.env.XDG_CONFIG_HOME || join(homedir(), ".config"), "opencode")
    const scope = reloadScope(opencodeConfig)
    const pendingReloads = new Set<Registry>()
    let reloadTimer: ReturnType<typeof setTimeout> | undefined
    const schedule = (registry: Registry) => {
      pendingReloads.add(registry)
      clearTimeout(reloadTimer)
      reloadTimer = setTimeout(() => {
        const wanted = [...pendingReloads]
        pendingReloads.clear()
        for (const name of wanted) {
          const reload = { agent: () => ctx.agent.reload(), command: () => ctx.command.reload(), skill: () => ctx.skill.reload() }[name]
          void reload().catch(() => undefined)
        }
      }, 500)
    }
    const watchers: ReturnType<typeof watch>[] = []
    for (const folder of scope.folders) {
      try {
        watchers.push(watch(folder.path, { recursive: true }, (_event, file) => {
          if (file && registryFor(join(folder.path, String(file)), scope) === folder.registry) schedule(folder.registry)
        }))
      } catch { /* this registry's folder is not installed here: nothing to watch */ }
    }
    // The installer's manifest hashes every file it wrote: a plugin file that differs was replaced under the running
    // code. One line in the panels says so; the marker is beside the state, which the panels already read.
    void (async () => {
      try {
        const manifest = JSON.parse(await readFile(join(opencodeConfig, "dridh", "install-manifest.json"), "utf8")) as
          { files?: Record<string, string> }
        const installed = join(opencodeConfig, "dridh", "plugin", "dridh-bridge")
        const current: Record<string, string> = {}
        for (const file of ["dist/index.js", "tui/index.tsx"]) {
          try { current[file] = createHash("sha256").update(await readFile(join(installed, file))).digest("hex") } catch { /* not installed */ }
        }
        if (!worker && codeChanged(manifest?.files ?? null, current)) {
          // Where the panels read it: the project workspace's state folder (the terminal and desktop panel both do).
          await mkdir(join(workspaceRoot(ctx), ".opencode", "dridh", "state"), { recursive: true }).catch(() => undefined)
          await writeFile(join(workspaceRoot(ctx), ".opencode", "dridh", RELOAD_NEEDED), new Date().toISOString() + "\n").catch(() => undefined)
        } else if (!worker) {  // this plugin is the installed one: an earlier note no longer holds
          await rm(join(workspaceRoot(ctx), ".opencode", "dridh", RELOAD_NEEDED), { force: true }).catch(() => undefined)
        }
      } catch { /* no manifest: nothing recorded, nothing to compare */ }
    })()

    return async () => {
      ended = true
      for (const watcher of watchers) watcher.close()
      clearTimeout(reloadTimer)
      clearInterval(askTimer)
      clearInterval(settledTimer)
      clearInterval(keyTimer)
      stopLiveWriter?.()
      for (const timer of formTimers.values()) clearTimeout(timer)
      runner?.stop()
      clearInterval(researchTimer)
      events.abort()
      // Let pending audit records finish (bounded), so a short `opencode run` does not drop its last events.
      await Promise.race([Promise.allSettled([...inFlight]), new Promise((resolve) => setTimeout(resolve, 3_000))])
      client.close()
      for (const hook of hooks) await hook.dispose()
      await registration.dispose()
    }
  },
})
