import assert from "node:assert/strict"
import { createRequire } from "node:module"
import test from "node:test"
import { askedChat, nowLine, priceLabel, untestedChoices } from "../dist/now.js"

const model = createRequire(import.meta.url)("../rune/model.js")
const at = Date.parse("2026-01-01T12:00:00Z")

test("both panels say the same line, with the time that has passed", () => {
  const cases = [
    [{ kind: "working", text: "Design: writing it (step 1 of 2)", since: "2026-01-01T11:53:30Z" }, "Design: writing it (step 1 of 2) · 6 min"],
    [{ kind: "working", text: "Building the stories (4 of 19 built)", since: "2026-01-01T10:30:00Z" }, "Building the stories (4 of 19 built) · 1 h 30 min"],
    [{ kind: "working", text: "Reading", since: "2026-01-01T11:59:50Z" }, "Reading"],
    [{ kind: "needs_you", text: "Approve the plan.", since: null }, "Approve the plan."],
    [undefined, ""],
  ]
  for (const [now, line] of cases) {
    assert.equal(nowLine(now, at), line)
    assert.equal(model.nowLine(now, at), line)
  }
})

test("a model says first whether it costs anything", () => {
  assert.equal(priceLabel({ free: true, prompt_price: "0" }), "FREE")
  assert.equal(priceLabel({ free: false, prompt_price: "0.0000002" }), "PAID · $0.20 / 1M in")
  assert.equal(priceLabel({ free: false }), "PAID")
  assert.equal(priceLabel({}), "")  // unknown: nothing is claimed
})

test("a failed evaluator test shows its reason, and Enter saves nothing", () => {
  const [first, second] = untestedChoices("The provider refused the key (HTTP 401).")
  assert.equal(first.value, "no")
  assert.match(first.description, /refused the key/)
  assert.equal(second.value, "save")
})

test("a panel's request is answered once, and never an old one", () => {
  const now = 1_000_000_000_000
  const text = JSON.stringify({ session: "ses_1", at: now / 1000 - 2 })
  const asked = askedChat(text, 0, now)
  assert.equal(asked.session, "ses_1")
  assert.equal(askedChat(text, asked.stamp, now), undefined)
  assert.equal(askedChat(JSON.stringify({ session: "ses_1", at: now / 1000 - 600 }), 0, now), undefined)
  assert.equal(askedChat("{half", 0, now), undefined)
})
