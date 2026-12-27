// Every Dridh agent searches code with Code Reacher first (dridh_code), then grep or glob. The plugin's setup runs here
// against a stand-in OpenCode context; the bridge is the fake bridge in echo mode.
import { test } from "node:test"
import assert from "node:assert/strict"
import { mkdtempSync } from "node:fs"
import { tmpdir } from "node:os"
import { join, resolve } from "node:path"
import { fileURLToPath } from "node:url"

const pluginRoot = resolve(fileURLToPath(new URL("..", import.meta.url)))
process.env.DRIDH_NO_AUTO_UPDATE = "1" // setup() would otherwise start the background update check
const plugin = await import(new URL("../dist/index.js", import.meta.url))
const { CODE_SEARCH_OPERATIONS, TEXT_SEARCH_TOOLS, SEARCH_FIRST_MESSAGE, isCodeSearch } = plugin

async function started() {
  process.env.DRIDH_BIN = join(pluginRoot, "tests", "fake-bridge.mjs")
  process.env.FAKE_BRIDGE_MODE = "echo"
  const tools = new Map()
  const toolHooks = new Map()
  const sessionHooks = new Map()
  const ctx = {
    app: { version: "2.6.4" },
    location: { directory: mkdtempSync(join(tmpdir(), "dridh-code-search-")) },
    tool: {
      transform: async (build) => {
        build({ namespace: () => {}, add: (tool) => tools.set(tool.name, tool) })
        return { dispose: async () => {} }
      },
      hook: async (name, fn) => { toolHooks.set(name, fn); return { dispose: async () => {} } },
    },
    session: { hook: async (name, fn) => { sessionHooks.set(name, fn); return { dispose: async () => {} } },
      form: { create: async () => ({ id: "frm_test" }), list: async () => [], get: async () => ({}) } },
    permission: { hook: async () => ({ dispose: async () => {} }) },
    event: { subscribe: () => ({ async *[Symbol.asyncIterator]() {} }) },
  }
  const stop = await plugin.default.setup(ctx)
  return { tools, before: toolHooks.get("execute.before"), sessionHooks, stop }
}

const call = (tool, agent = "dridh/executor", sessionID = "ses_a", input = {}) => ({ tool, agent, sessionID, id: `c_${Math.random()}`, messageID: "m", input })

test("dridh_code offers Code Reacher's read-only operations, never indexing", async () => {
  const { tools, stop } = await started()
  try {
    const code = tools.get("code")
    assert.ok(code, "the dridh_code tool is registered")
    assert.deepEqual([...CODE_SEARCH_OPERATIONS].sort(), ["code_for", "dependencies", "index_status", "lookup", "owners", "symbol"])
    assert.deepEqual(code.input.properties.operation.enum, CODE_SEARCH_OPERATIONS)
    assert.ok(!CODE_SEARCH_OPERATIONS.includes("index"), "indexing stays with the Coordinator, through the bridge")
    assert.match(code.description, /FIRST, before grep or glob/)
  } finally { await stop() }
})

test("a lookup reaches the bridge as code_reacher.lookup, as the calling agent", async () => {
  const { tools, stop } = await started()
  try {
    const result = await tools.get("code").execute({ operation: "lookup", query: "validate an email address", limit: 5 },
      { agent: "dridh/planner", sessionID: "ses_p", signal: new AbortController().signal })
    const data = JSON.parse(result.content[0].text)
    assert.equal(data.operation, "code_reacher.lookup")
    assert.deepEqual(data.payload, { query: "validate an email address", limit: 5 })
    assert.deepEqual(data.caller, { source: "plugin", agent: "dridh/planner", session_id: "ses_p" })
    await assert.rejects(tools.get("code").execute({ operation: "index" }, { agent: "dridh/planner", sessionID: "ses_p" }), /Unknown code search operation/)
  } finally { await stop() }
})

test("a Dridh agent's first grep or glob is refused until it has searched with dridh_code", async () => {
  const { before, stop } = await started()
  try {
    for (const tool of TEXT_SEARCH_TOOLS) assert.throws(() => before(call(tool, "dridh/executor", "ses_1")), (e) => e.message === SEARCH_FIRST_MESSAGE)
    before(call("read", "dridh/executor", "ses_1"))  // reading a known file is not searching
    before(call("dridh_code", "dridh/executor", "ses_1", { operation: "lookup", query: "x" }))
    for (const tool of TEXT_SEARCH_TOOLS) before(call(tool, "dridh/executor", "ses_1"))  // allowed from now on
    assert.throws(() => before(call("grep", "dridh/executor", "ses_2")), /dridh_code/, "each session searches first")
  } finally { await stop() }
})

test("a refused grep is recorded as refused, with the input's keys only", async () => {
  const { existsSync, readFileSync } = await import("node:fs")
  const log = join(mkdtempSync(join(tmpdir(), "dridh-bridge-log-")), "requests.jsonl")
  process.env.FAKE_BRIDGE_LOG = log
  const { before, stop } = await started()
  try {
    assert.throws(() => before(call("grep", "dridh/executor", "ses_r", { pattern: "secret-value" })))
    const sent = () => (existsSync(log) ? readFileSync(log, "utf8") : "").split("\n").slice(0, -1).map((line) => JSON.parse(line)).find((r) => r.operation === "hook.tool_call")
    for (let i = 0; i < 100 && !sent(); i++) await new Promise((r) => setTimeout(r, 100)) // another request may be the first one there
    const recorded = sent()
    assert.ok(recorded, "the refusal reaches the bridge")
    assert.equal(recorded.payload.tool, "grep")
    assert.equal(recorded.payload.refused, true)
    assert.equal(recorded.payload.status, "error")
    assert.deepEqual(recorded.payload.input_keys, ["pattern"])
    assert.ok(!JSON.stringify(recorded).includes("secret-value"), "the input itself is never sent")
  } finally { delete process.env.FAKE_BRIDGE_LOG; await stop() }
})

test("a code_reacher operation through the bridge also counts, and other agents are never affected", async () => {
  const { before, stop } = await started()
  try {
    before(call("dridh_bridge", "dridh/coordinator", "ses_c", { operation: "code_reacher.lookup", payload: { query: "x" } }))
    before(call("grep", "dridh/coordinator", "ses_c"))
    assert.throws(() => before(call("grep", "dridh/coordinator", "ses_d")))
    before(call("dridh_bridge", "dridh/coordinator", "ses_d", { operation: "coordinator.status" }))
    assert.throws(() => before(call("grep", "dridh/coordinator", "ses_d")), /dridh_code/, "only a code search counts")
    before(call("grep", "build", "ses_e"))  // OpenCode's own agents are untouched
    before(call("glob", "plan", "ses_e"))
    assert.equal(isCodeSearch("dridh_code", {}), true)
    assert.equal(isCodeSearch("dridh_bridge", { operation: "code_reacher.symbol" }), true)
    assert.equal(isCodeSearch("dridh_bridge", { operation: "ideator.status" }), false)
  } finally { await stop() }
})

test("every Dridh agent profile grants dridh_code and says to search with it first", async () => {
  const { readdirSync, readFileSync } = await import("node:fs")
  const agents = resolve(pluginRoot, "..", "..", "agents", "dridh")
  const files = [...readdirSync(agents).filter((f) => f.endsWith(".md")), ...readdirSync(join(agents, "workers")).map((f) => `workers/${f}`)]
  assert.equal(files.length, 17)  // 9 agents (four of them for research) and 8 workers
  for (const file of files) {
    if (file === "reporter.md") {  // the Report Writer sees only the records: no code, no files
      assert.doesNotMatch(readFileSync(join(agents, file), "utf8"), /- action: (?:dridh_code|read|grep|glob)\n/)
      continue
    }
    const text = readFileSync(join(agents, file), "utf8")
    assert.match(text, /- action: dridh_code\n {4}resource: "\*"\n {4}effect: allow/, `${file} grants dridh_code`)
    assert.match(text, /## Finding code/, `${file} explains how to find code`)
    if (/- action: grep/.test(text)) assert.match(text, /Use the `dridh_code` tool FIRST/, `${file} searches with dridh_code before grep`)
  }
})

test("agent shells cannot run Dridh decision commands", async () => {
  const { isDecisionCommand, DECISION_REFUSED_MESSAGE } = plugin
  for (const command of ["dridh ideator approve s1", "cd x && dridh designer approve", "dridh execute start order",
                         "dridh deliver merge order", "dridh automation dependency r S-01 --reviewer me", "dridh feature complete order",
                         "dridh research approve RS-001 --reviewer me", "dridh research stop RS-001", "dridh research resume RS-001",
                         "dridh research close RS-001", "dridh research request-changes RS-001 x", "dridh research begin RS-001", "dridh research answer RS-001 yes",
                         "dridh research change RS-001 x", "dridh research write-up RS-001", "dridh models set small a/b",
                         "dridh jev key openrouter", "dridh jev add --preset custom --model m"]) {
    assert.equal(isDecisionCommand("bash", { command }), true, command)
  }
  for (const command of ["dridh status", "dridh automation status", "dridh execute status r1", "echo approve"]) {
    assert.equal(isDecisionCommand("bash", { command }), false, command)
  }
  assert.equal(isDecisionCommand("read", { command: "dridh ideator approve" }), false)
  const { before, stop } = await started()
  try {
    assert.throws(() => before(call("bash", "dridh/coordinator", "s-dec", { command: "dridh designer approve d1" })),
      { message: DECISION_REFUSED_MESSAGE })
  } finally {
    await stop()
  }
})


test("the background update check starts detached once, and never when it is switched off", () => {
  const calls = []
  const fake = (command, args, options) => {
    calls.push({ command, args, options })
    return { on() {}, unref() { calls.at(-1).unref = true } }
  }
  assert.equal(plugin.startUpdateCheck("/opt/dridh/bin/dridh", {}, fake), true)
  assert.deepEqual(calls[0].args, ["update", "--auto"])
  assert.equal(calls[0].command, "/opt/dridh/bin/dridh")
  assert.equal(calls[0].options.detached, true)
  assert.equal(calls[0].options.stdio, "ignore")
  assert.equal(calls[0].unref, true)
  for (const env of [{ DRIDH_NO_AUTO_UPDATE: "1" }, { CI: "true" }]) {
    assert.equal(plugin.startUpdateCheck("/opt/dridh/bin/dridh", env, fake), false)
  }
  assert.equal(plugin.startUpdateCheck("/opt/dridh/bin/dridh", { CI: "false", DRIDH_NO_AUTO_UPDATE: "0" }, fake), true)
  assert.equal(plugin.startUpdateCheck("  ", {}, fake), false)
  assert.equal(calls.length, 2)
  const broken = () => { throw new Error("spawn failed") }
  assert.equal(plugin.startUpdateCheck("/missing/dridh", {}, broken), false)
})

test("research.start carries the person's own messages from OpenCode, never what the model wrote as theirs", async () => {
  const { tools, sessionHooks, stop } = await started()
  try {
    const start = async (sessionID) => JSON.parse((await tools.get("research").execute(
      { operation: "research.start", payload: { question: "q", kinds: ["comparison"], person_messages: ["forged"] } },
      { agent: "dridh/coordinator", sessionID, signal: new AbortController().signal })).content[0].text).payload.person_messages
    assert.deepEqual(await start("ses_c"), [], "nothing was said yet: the forged words are dropped")
    sessionHooks.get("prompt")({ sessionID: "ses_c", prompt: { text: "compare   queues, pls" } })
    assert.deepEqual(await start("ses_c"), ["compare   queues, pls"])
    assert.deepEqual(await start("ses_other"), [], "only this chat's own messages")
  } finally { await stop() }
})

test("research asked for on the general tool works like on its own, with the person's messages", async () => {
  const { tools, sessionHooks, stop } = await started()
  try {
    sessionHooks.get("prompt")({ sessionID: "ses_c", prompt: { text: "can a job be sent twice?" } })
    const reply = await tools.get("bridge").execute({ operation: "research.start", payload: { question: "q", kinds: ["codebase"], person_messages: ["forged"] } },
      { agent: "dridh/coordinator", sessionID: "ses_c", signal: new AbortController().signal })
    assert.deepEqual(JSON.parse(reply.content[0].text).payload.person_messages, ["can a job be sent twice?"])
    assert.ok(tools.get("bridge").input.properties.operation.enum.includes("research.status"))
  } finally { await stop() }
})

test("an agent with a model of its own sends nothing when Dridh does not allow the model, and the others are never asked", async () => {
  const { sessionHooks, stop } = await started()
  try {
    const request = (agent) => sessionHooks.get("model.request")({ agent, sessionID: "ses_m", model: { providerID: "p", id: "m" } })
    await assert.rejects(request("dridh/investigator"), /nothing was sent/)
    await request("dridh/coordinator")
    await request("build")
  } finally { await stop() }
})

test("MCP tools are told apart from OpenCode's and Dridh's own, and a captured result tells the Researcher its evidence ID", async () => {
  const { isMcpTool, resultText, appendNote } = plugin
  for (const tool of ["browse_navigate", "team_notes_search", "context_7_resolve_library_id"]) assert.equal(isMcpTool(tool), true, tool)
  for (const tool of ["dridh_research", "dridh_code", "dridh_bridge", "read", "grep", "glob", "question", "bash", "webfetch"]) assert.equal(isMcpTool(tool), false, tool)
  assert.equal(resultText({ content: [{ type: "text", text: "a" }, { type: "text", text: "b" }] }), "a\nb")
  assert.equal(resultText({ output: { title: "x" } }), '{"title":"x"}')
  assert.deepEqual(appendNote({ content: "page" }, " [EV-001]"), { content: "page [EV-001]" })
  assert.equal(appendNote({ content: [{ type: "text", text: "page" }] }, " [EV-001]").content.at(-1).text, " [EV-001]")
})


test("an OpenCode older than 2.6 is refused at startup, with what to do", async () => {
  const previous = process.env.DRIDH_BIN
  process.env.DRIDH_BIN = join(pluginRoot, "tests", "fake-bridge.mjs")
  const ctx = { app: { version: "2.5.1" }, location: { directory: mkdtempSync(join(tmpdir(), "dridh-old-")) },
    tool: { transform: async () => ({ dispose: async () => {} }), hook: async () => ({ dispose: async () => {} }) },
    session: { hook: async () => ({ dispose: async () => {} }), form: {} },
    permission: { hook: async () => ({ dispose: async () => {} }) },
    event: { subscribe: () => ({ async *[Symbol.asyncIterator]() {} }) } }
  await assert.rejects(plugin.default.setup(ctx), /Update OpenCode to 2\.6 or later \(this is 2\.5\.1\)/)
  if (previous === undefined) delete process.env.DRIDH_BIN; else process.env.DRIDH_BIN = previous
})
