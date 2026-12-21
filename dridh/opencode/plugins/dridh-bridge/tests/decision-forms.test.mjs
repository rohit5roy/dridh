// A pending decision as a chat form: one form per decision, a choice capped at one, an outdated reply refused.
import { test } from "node:test"
import assert from "node:assert/strict"

const forms = await import(new URL("../dist/decision-forms.js", import.meta.url))
const decision = { kind: "research.plan", subject: "RS-900", title: "The research plan", question: "Start research with this plan?",
  answers: [{ value: "start", label: "Start research with this plan" }, { value: "weights", label: "Use equal weights" }],
  revision: 2, sha256: "a".repeat(64), continues: "Continue RS-900." }

test("the choice is a multiselect capped at one, so one click plus Submit decides", () => {
  const fields = forms.formFields(decision)
  assert.equal(fields.answer.type, "multiselect")
  assert.equal(fields.answer.maxItems, 1)
  assert.equal(fields.answer.minItems, 1)
  assert.equal(fields.answer.required, true)
  assert.deepEqual(fields.answer.options.map((option) => option.value), ["start", "weights"])
})

test("one form per object, revision and hash - not one per poll", () => {
  assert.equal(forms.formKey(decision), forms.formKey({ ...decision }))
  assert.notEqual(forms.formKey(decision), forms.formKey({ ...decision, revision: 3 }))
  assert.notEqual(forms.formKey(decision), forms.formKey({ ...decision, sha256: "b".repeat(64) }))
  assert.deepEqual(forms.formMetadata(decision), { kind: "research.plan", subject: "RS-900", revision: "2", sha256: "a".repeat(64) })
})

test("an answer is read from the form's reply, and an outdated one is refused", () => {
  assert.equal(forms.answerFrom({ answer: { answer: ["start"] } }), "start")
  assert.equal(forms.answerFrom({ answer: { answer: [] } }), null)
  assert.equal(forms.answerFrom(undefined), null)
  assert.equal(forms.isCurrent(forms.formMetadata(decision), decision), true)
  assert.equal(forms.isCurrent({ ...forms.formMetadata(decision), revision: "1" }, decision), false)
  assert.equal(forms.isCurrent({ ...forms.formMetadata(decision), sha256: "b".repeat(64) }, decision), false)
})

test("the Coordinator is woken only when the answer moves work on", () => {
  assert.equal(forms.wakeText(decision, "start"), 'RS-900: the person answered "Start research with this plan". Continue RS-900.')
  assert.equal(forms.wakeText(decision, null), null)
  assert.equal(forms.wakeText({ ...decision, continues: undefined }, "start"), null)
})
