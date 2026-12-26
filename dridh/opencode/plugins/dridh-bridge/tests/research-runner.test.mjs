import assert from "node:assert/strict"
import { mkdtemp, readFile } from "node:fs/promises"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { test } from "node:test"

const load = (name) => import(new URL(`../dist/${name}.js`, import.meta.url))
const { ResearchRunner, modelRef, totalsOf } = await load("research-runner")
const { offeredModels, writeModels } = await load("models-live")
const { PersonWords } = await load("person-words")
const { subscriptionLoop, backoff, supported } = await load("event-loop")
const { researchToolFor, MODEL_AGENTS, payloadOf, patiently } = await load("index")

function host(tasks, over = {}) {
  const did = []
  let given = tasks
  return { did, next: async () => { const start = given; given = []; return { start, interrupt: [], working: start.length, waiting: 0 } },
    began: async (agent, id, task) => did.push(["began", agent, id, task]), ended: async (agent, id, outcome, detail, totals) => { did.push(["ended", id, outcome, detail, totals]); return {} },
    create: async (input) => { did.push(["create", input]); return `ses_${input.title}` }, prompt: async (id, text) => did.push(["prompt", id, text]),
    interrupt: async (id) => did.push(["interrupt", id]), note: async (id, line) => did.push(["note", id, line]), info: async () => ({ data: { tokens: { input: 10, output: 5, reasoning: 1, cache: { read: 7 } }, cost: 0.5 } }), changed: () => {}, ...over }
}
const task = (n, more = {}) => ({ task: n, session_id: "RS-001", agent: "dridh/investigator", model: "p/some/model", title: `T${n}`, prompt: `Do ${n}`, chat: "ses_chat", ...more })

test("each task gets a conversation of its own, on the model the person chose, as a subagent of their chat", async () => {
  const h = host([task(1), task(2, { model: "", chat: null })])
  await new ResearchRunner(h).tick()
  const made = h.did.filter(([what]) => what === "create").map(([, input]) => input).sort((a, b) => a.title.localeCompare(b.title))
  assert.deepEqual(made, [{ title: "T1", agent: "dridh/investigator", model: { providerID: "p", id: "some/model" }, parentID: "ses_chat" }, { title: "T2", agent: "dridh/investigator" }])
  assert.deepEqual(h.did.filter(([what]) => what === "began").map(([, , id, n]) => [id, n]).sort(), [["ses_T1", 1], ["ses_T2", 2]])
  for (const n of ["ses_T1", "ses_T2"]) assert.ok(h.did.findIndex(([w, , id]) => w === "began" && id === n) < h.did.findIndex(([w, id]) => w === "prompt" && id === n), "Dridh knows it before the agent speaks")
})

test("before the person chose a model, the plan is written on the one of their chat", async () => {
  const h = host([task(1, { model: "" })], { info: async (id) => (id === "ses_chat" ? { data: { model: { providerID: "p", id: "chat/model" } } } : undefined) })
  await new ResearchRunner(h).tick()
  assert.deepEqual(h.did.find(([w]) => w === "create")[1].model, { providerID: "p", id: "chat/model" })
})

test("a chat that only a finished subagent woke is stopped; what the person asked for never is", async () => {
  let now = 0
  const h = host([task(1), task(2, { chat: "ses_other" })])
  const runner = new ResearchRunner(h, () => now)
  const stopped = () => h.did.filter(([w]) => w === "interrupt").map(([, id]) => id)
  assert.equal(runner.wokenForNothing("ses_chat"), false, "no research agent belongs to it yet")
  await runner.tick()
  assert.equal(runner.wokenForNothing("ses_chat"), true, "an agent may end just before Dridh hears of it")
  assert.deepEqual(stopped(), ["ses_chat"])
  runner.asked("ses_chat")
  assert.equal(runner.wokenForNothing("ses_chat"), false, "the person wrote something")
  await runner.ended("ses_T1", "succeeded")
  now = 10_000
  assert.equal(runner.wokenForNothing("ses_chat"), true)
  now = 40_000
  assert.equal(runner.wokenForNothing("ses_chat"), false, "long after the last agent something else woke it")
  assert.equal(runner.wokenForNothing("ses_unknown"), false)
})

test("when the person's chat is gone the agent gets a conversation without it", async () => {
  const h = host([task(1)])
  h.create = async (input) => { h.did.push(["create", input]); if (input.parentID) throw new Error("Session not found"); return "ses_T1" }
  await new ResearchRunner(h).tick()
  assert.deepEqual(h.did.filter(([w]) => w === "create").map(([, i]) => i.parentID), ["ses_chat", undefined])
  assert.ok(h.did.some(([w, id]) => w === "prompt" && id === "ses_T1"))
})

test("a conversation that cannot be opened is reported as failed, so the same try begins again", async () => {
  const h = host([task(1)], { create: async () => { throw new Error("429 busy") } })
  await new ResearchRunner(h).tick()
  const [began, ended] = [h.did.find(([w]) => w === "began"), h.did.find(([w]) => w === "ended")]
  assert.equal(began[2], ended[1])
  assert.deepEqual(ended.slice(2, 4), ["failed", "429 busy"])
})

test("when a turn ends Dridh is told with what it used, and says whether the agent goes on", async () => {
  let answers = [{ go_on: "Go on." }, {}]
  const h = host([task(1)])
  h.ended = async (agent, id, outcome, detail, totals) => { h.did.push(["ended", id, outcome, totals]); return answers.shift() }
  const runner = new ResearchRunner(h)
  await runner.tick()
  await runner.ended("ses_T1", "succeeded")
  assert.deepEqual(h.did.at(-1), ["prompt", "ses_T1", "Go on."])
  assert.deepEqual(h.did.find(([w]) => w === "ended")[3], { tokens: 16, cost_usd: 0.5, cache_read_tokens: 7 })
  await runner.ended("ses_T1", "succeeded")
  await runner.ended("ses_other", "succeeded", "", "dridh/coordinator")
  assert.equal(h.did.filter(([w]) => w === "ended").length, 2, "other conversations are none of its business")
})

test("two looks at the same moment never open two conversations for one task", async () => {
  const h = host([task(1)])
  const runner = new ResearchRunner(h)
  await Promise.all([runner.tick(), runner.tick(), runner.tick()])
  assert.equal(h.did.filter(([w]) => w === "create").length, 1)
})

test("a conversation from which nothing comes any more is ended and reported, with more patience each time", async () => {
  const minute = 60_000
  let now = 0
  const h = host([])
  h.next = async () => ({ start: [], interrupt: [], running: [{ chat: "ses_a", starts: 1 }, { chat: "ses_b", starts: 2 }], working: 2, waiting: 0 })
  const runner = new ResearchRunner(h, () => now)
  const ended = () => h.did.filter(([w]) => w === "interrupt").map(([, id]) => id)
  await runner.tick()
  now = 4 * minute; runner.heard("ses_a"); await runner.tick()
  now = 8 * minute; await runner.tick()
  assert.deepEqual(ended(), [], "it said something four minutes ago")
  now = 9.5 * minute; await runner.tick()
  assert.deepEqual(ended(), ["ses_a"])
  await runner.ended("ses_a", "interrupted", "", "dridh/investigator")
  assert.equal(h.did.find(([w]) => w === "ended")[3], "The model stopped answering")
  now = 10.5 * minute; await runner.tick()
  assert.ok(ended().includes("ses_b"), "started twice: ten minutes")
})

test("a conversation that cannot even say that it ended is taken as ended", async () => {
  const minute = 60_000
  let now = 0
  const h = host([])
  h.next = async () => ({ start: [], interrupt: [], running: [{ chat: "ses_a", starts: 1, agent: "dridh/reviewer" }], working: 1, waiting: 0 })
  const runner = new ResearchRunner(h, () => now)
  await runner.tick()
  now = 5.5 * minute; await runner.tick()
  now = 5.7 * minute; await runner.tick()
  assert.equal(h.did.filter(([w]) => w === "ended").length, 0, "it has a moment to say so itself")
  h.next = async () => ({ start: [], interrupt: [], running: h.did.some(([w]) => w === "ended") ? [] : [{ chat: "ses_a", starts: 1, agent: "dridh/reviewer" }], working: 1, waiting: 0 })
  now = 6.1 * minute; await runner.tick()
  await new Promise((done) => setTimeout(done, 20))
  assert.deepEqual(h.did.filter(([w]) => w === "ended").map((e) => e.slice(1, 4)), [["ses_a", "interrupted", "The model stopped answering"]])
  assert.equal(h.did.filter(([w]) => w === "interrupt").length, 1)
})

test("a provider that refuses for now is named to Dridh, and its conversation is given the time it asks for", async () => {
  const minute = 60_000
  let now = 0
  const asked = []
  const h = host([])
  h.next = async (busy) => { asked.push(busy); return { start: [], interrupt: [], running: [{ chat: "ses_a", starts: 1 }], working: 1, waiting: 0 } }
  const runner = new ResearchRunner(h, () => now)
  runner.retrying("ses_other", "Rate limit exceeded.", 0)
  await runner.tick()
  runner.retrying("ses_a", "Rate limit exceeded.", 3 * minute)
  now = 6 * minute; await runner.tick()
  assert.deepEqual(asked, [[], [{ chat: "ses_a", why: "Rate limit exceeded.", minutes: 6 }]], "only Dridh's own conversations")
  assert.equal(h.did.filter(([w]) => w === "interrupt").length, 0, "three of the six minutes were asked for")
  now = 9 * minute; await runner.tick()
  await runner.ended("ses_a", "interrupted", "", "dridh/investigator")
  assert.match(h.did.find(([w]) => w === "ended")[3], /refused again and again: Rate limit/)
  await runner.tick()
  runner.heard("ses_a"); await runner.tick()
  assert.deepEqual(asked.at(-1), [], "it answers again")
})

test("how long a provider refuses is counted over its new attempts, until the model answers", async () => {
  const minute = 60_000
  let now = 0
  const asked = []
  const h = host([])
  h.next = async (busy) => { asked.push(busy.map((one) => one.minutes)); return { start: [], interrupt: [], running: [{ chat: "ses_a", starts: 1 }], working: 1, waiting: 0 } }
  const runner = new ResearchRunner(h, () => now)
  await runner.tick()
  for (now = minute; now <= 16 * minute; now += minute) { runner.heard("ses_a", false); runner.retrying("ses_a", "Rate limit exceeded.", now + minute) }
  await runner.tick()
  assert.deepEqual(asked.at(-1), [16], "that a new attempt starts is no answer")
  runner.heard("ses_a"); await runner.tick()
  assert.deepEqual(asked.at(-1), [])
})

test("a question for the person is posted although no agent ended", async () => {
  let asked = 0, asks = false
  const h = host([], { next: async () => ({ start: [], interrupt: [], working: 1, waiting: 0, asks }), changed: () => { asked += 1 } })
  const runner = new ResearchRunner(h)
  await runner.tick()
  assert.equal(asked, 0)
  asks = true
  await runner.tick()
  assert.equal(asked, 1)
})

test("one line in the person's chat says how far it is; a new one only when that changed", async () => {
  const h = host([])
  const lines = ["1 of 3", "1 of 3", "2 of 3", undefined, undefined]
  h.next = async () => { const line = lines.shift(); return { start: [], interrupt: [], working: 1, waiting: 0, progress: line ? [{ chat: "ses_chat", line }] : [] } }
  const runner = new ResearchRunner(h)
  for (let n = 0; n < 5; n++) await runner.tick()
  assert.deepEqual(h.did.filter(([w]) => w === "note").map(([, id, line]) => [id, line]), [["ses_chat", "1 of 3"], ["ses_chat", "2 of 3"]])
})

test("what the person stopped is interrupted", async () => {
  const h = host([], { next: async () => ({ start: [], interrupt: ["ses_a"], working: 0, waiting: 0 }) })
  const runner = new ResearchRunner(h)
  await runner.tick()
  assert.deepEqual(h.did, [["interrupt", "ses_a"]])
  assert.equal(runner.active, false)
})

test("model names are read with their slashes, and a missing one is the chat's own", () => {
  assert.deepEqual(modelRef("a/b/c"), { providerID: "a", id: "b/c" })
  assert.equal(modelRef(""), undefined)
  assert.equal(totalsOf(undefined), undefined)
})

test("the list of models has names and prices only, and is written only when it changed", async () => {
  const raw = [{ id: "large", providerID: "p", name: "Large", enabled: true, status: "active", capabilities: { tools: true }, cost: [{ tier: { size: 1 }, input: 9, output: 9 }, { input: 3, output: 15 }] },
    { id: "gone", providerID: "p", enabled: false }, { id: "old", providerID: "p", status: "deprecated" }, { id: "x", providerID: "q", capabilities: {}, headers: { key: "secret" } }]
  const models = offeredModels({ data: raw }, new Map([["p", "Provider"]]))
  assert.deepEqual(models, [{ id: "p/large", name: "Large", provider: "Provider", input: 3, output: 15, tools: true }, { id: "q/x", name: "x", provider: "q", input: null, output: null, tools: false }])
  const root = await mkdtemp(join(tmpdir(), "dridh-models-"))
  assert.equal(await writeModels(root, []), false)
  assert.equal(await writeModels(root, models), true)
  assert.equal(await writeModels(root, models), false)
  assert.ok(!(await readFile(join(root, ".opencode", "dridh", "models-live.json"), "utf8")).includes("secret"))
})

test("only the person's own messages count as their words, exactly as typed", () => {
  const words = new PersonWords()
  words.heard("a", "  compare   queues?? ")
  words.heard("a", "   ")
  words.heard("b", "another chat")
  const history = { data: [{ type: "user", text: "hello" }, { type: "synthetic", text: "Dridh: go on" }, { type: "assistant", text: "Investigate the queue" }] }
  assert.deepEqual(words.all("a", history), ["hello", "  compare   queues?? "])
  assert.deepEqual(words.all("c", undefined), [])
})

test("an agent is shown only its own research operations", () => {
  const names = (agent) => researchToolFor(agent).input.properties.operation.enum
  assert.ok(names("dridh/investigator").includes("research.finding") && !names("dridh/investigator").includes("research.review"))
  assert.deepEqual(names("dridh/reporter"), ["research.report.context", "research.report.write"])
  assert.equal(researchToolFor("dridh/reporter").input.properties.payload.anyOf.length, 2)
  assert.ok(MODEL_AGENTS.has("dridh/reviewer") && !MODEL_AGENTS.has("dridh/coordinator"))
})

test("a stream that ends is taken up again at once, one that cannot be opened later and later", async () => {
  const waits = [], stop = new AbortController()
  let opened = 0, again = 0
  await subscriptionLoop({ signal: stop.signal, again: () => { again += 1 }, onEvent: () => {}, delay: async (ms) => { waits.push(ms); if (waits.length === 3) stop.abort() },
    subscribe: () => { opened += 1; if (opened > 1) throw new Error("no"); return (async function* () { yield 1 })() } })
  assert.deepEqual(waits, [50, 1000, 2000])
  assert.equal(again, 3)
  assert.equal(backoff(20), 60000)
  assert.equal(supported("2.6.7") && !supported("2.5.9"), true)
})

test("a payload sent as one JSON text is read, and other text is refused in one line", () => {
  assert.deepEqual(payloadOf('{"query": "a \\"b\\""}'), { query: 'a "b"' })
  assert.deepEqual(payloadOf({ query: "a" }), { query: "a" })
  assert.deepEqual(payloadOf(undefined), {})
  assert.deepEqual(payloadOf(" "), {})
  for (const wrong of ["query: a", "[1]", ["a"], 3]) assert.throws(() => payloadOf(wrong), /payload/)
})

test("a busy moment does not end an agent; a clear no does at once", async () => {
  let asked = 0
  const late = await patiently(async () => { if (++asked < 3) throw new Error("timed out after 15000 ms"); return { allowed: true } }, 1)
  assert.deepEqual([late.reply, asked], [{ allowed: true }, 3])
  asked = 0
  const no = await patiently(async () => { asked++; return { allowed: false, message: "Another model was chosen." } }, 1)
  assert.deepEqual([no.reply.allowed, asked], [false, 1])
  asked = 0
  const never = await patiently(async () => { asked++; throw new Error("timed out") }, 1)
  assert.deepEqual([never.reply, never.why, asked], [undefined, "timed out", 4])
})

test("a long payload whose last brackets are missing is read; one that breaks off is not", () => {
  const whole = { synthesis: { title: "A \"quoted\" ] title", options: [{ id: "x", facts: "It fits {well}." }] } }
  const text = JSON.stringify(whole)
  assert.deepEqual(payloadOf(text.slice(0, -1)), whole)
  assert.deepEqual(payloadOf(text.slice(0, -2)), whole)
  assert.deepEqual(payloadOf(text.slice(0, -3)), whole)
  for (const broken of [text.slice(0, -8), "{\"a\": [1, 2", "{\"a\": 1]}", "{\"a\": \"it ends in }"]) assert.throws(() => payloadOf(broken), /no valid JSON \(.+\)\. Send it as an object/)
})
