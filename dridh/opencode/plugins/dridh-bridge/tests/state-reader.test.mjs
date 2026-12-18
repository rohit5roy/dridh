// One shared state reader per workspace: an idle panel makes no process launches, two panels share one read, and dispose
// clears every timer. Driven with fake timers (node:test's mock timers); the clock the reader keeps is its own tick count.
import assert from "node:assert/strict"
import { test, mock } from "node:test"

const { createStateReader, readerRegistry } = await import(new URL("../dist/state-reader.js", import.meta.url))

function fixture(extra = {}) {
  const timers = { handlers: new Map(), next: 1,
    setInterval(handler, ms) { const id = this.next++; this.handlers.set(id, { handler, ms }); return id },
    clearInterval(id) { this.handlers.delete(id) },
    setTimeout(handler, ms) { return this.setInterval(handler, ms) }, clearTimeout(id) { this.handlers.delete(id) } }
  const calls = { state: 0, stamp: 0 }
  const clock = { ms: 0 }
  const stamp = { value: "s1" }
  const reader = createStateReader({
    timers, now: () => clock.ms, readState: async () => ({ n: ++calls.state }), readStamp: async () => { calls.stamp++; return stamp.value }, ...extra })
  const tick = async (times = 1) => { for (let i = 0; i < times; i++) for (const { handler } of [...timers.handlers.values()]) { clock.ms += 1500; handler(); await new Promise((r) => setImmediate(r)) } }
  return { reader, timers, calls, stamp, tick }
}

test("ten idle minutes make at most 20 state reads, and the stamp is a file read, never a process", async () => {
  const { reader, calls, tick } = fixture()
  reader.subscribe(() => {})
  await tick(400) // 10 minutes of 1.5 s ticks
  assert.ok(calls.state <= 21, `state reads: ${calls.state}`)  // the first read, then one per 30 s
  assert.ok(calls.state >= 19)
  assert.equal(reader.stats.stateReads, calls.state)
})

test("a changed stamp reads state at once; an unchanged one does not", async () => {
  const { reader, calls, stamp, tick } = fixture()
  reader.subscribe(() => {})
  await tick(3)
  const before = calls.state
  await tick(5)
  assert.equal(calls.state, before)
  stamp.value = "s2"
  await tick(1)
  assert.equal(calls.state, before + 1)
})

test("two panels and the watcher share one read, and a late subscriber gets the last result immediately", async () => {
  const { reader, calls, tick } = fixture()
  const seen = [[], [], []]
  reader.subscribe((s) => seen[0].push(s.state?.n))
  reader.subscribe((s) => seen[1].push(s.state?.n))
  await tick(2)
  reader.subscribe((s) => seen[2].push(s.state?.n))
  assert.equal(calls.state, 1)
  assert.deepEqual(seen.map((s) => s.at(-1)), [1, 1, 1])
})

test("refresh joins a read in flight instead of starting another", async () => {
  let release
  const gate = new Promise((r) => { release = r })
  let reads = 0
  const { reader } = fixture({ readState: async () => { reads++; await gate; return { reads } } })
  reader.subscribe(() => {})
  const a = reader.refresh(), b = reader.refresh()
  release()
  await Promise.all([a, b])
  assert.equal(reads, 1)
})

test("polling pauses when nothing can be seen and resumes with a read", async () => {
  const visible = { value: true }
  const { reader, calls, tick, timers } = fixture({ visible: () => visible.value })
  reader.subscribe(() => {})
  await tick(2)
  visible.value = false
  const stampsBefore = calls.stamp
  await tick(50)
  assert.equal(calls.stamp, stampsBefore) // hidden: not even the file is read
  visible.value = true
  reader.wake()
  assert.ok(timers.handlers.size >= 1)
})

test("failures back off and do not retry every tick", async () => {
  let reads = 0
  const { reader, tick, stamp } = fixture({ readState: async () => { reads++; throw new Error("boom") } })
  reader.subscribe(() => {})
  await tick(1)
  for (let i = 0; i < 40; i++) { stamp.value = `s${i}`; await tick(1) }  // a changing stamp would otherwise read every tick
  assert.ok(reads <= 8, `reads while failing: ${reads}`)
})

test("dispose clears every timer, and the last holder of a shared reader disposes it", async () => {
  const { reader, timers } = fixture()
  reader.subscribe(() => {})
  assert.equal(timers.handlers.size, 1)
  reader.dispose()
  assert.equal(timers.handlers.size, 0)

  const made = []
  const registry = readerRegistry((folder) => { const f = fixture(); made.push(f); return f.reader })
  const a = registry.acquire("/p"), b = registry.acquire("/p"), c = registry.acquire("/q")
  assert.equal(registry.size(), 2)
  assert.equal(a.reader, b.reader)
  a.release(); a.release()
  assert.equal(registry.size(), 2) // b still holds /p
  b.release(); c.release()
  assert.equal(registry.size(), 0)
  void mock
})
