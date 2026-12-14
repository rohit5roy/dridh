// The "Start research on this?" offer: only an explicit request, only after the turn, once, never starting anything.
import { test } from "node:test"
import assert from "node:assert/strict"

const { inboxText, isResearchRequest, offerFor } = await import(new URL("../dist/research-offer.js", import.meta.url))

test("an explicit research or browsing request is recognised, a plain question is not", () => {
  for (const text of ["Research which job queue libraries suit a small Python service.",
    "Please investigate why refunds post twice.",
    "Deep dive into how our retries work.",
    "Do a market analysis of review widgets.",
    "Compare vendors for email sending.",
    "Browse the Celery documentation.",
    "Use the Browse MCP to read the SQS page.",
    "Search the web for SQS pricing.",
    "Check Reddit for what people say about RabbitMQ."]) {
    assert.equal(isResearchRequest(text), true, text)
  }
  for (const text of ["What is a message queue?", "I want to understand rate limiting.", "Should we add caching?",
    "/dridh-research something", ""]) {
    assert.equal(isResearchRequest(text), false, text)
  }
})

test("a message that asks to build or change something is never offered research", () => {
  // Even when it mentions research, search or the web: it is work, not research.
  for (const text of ["Add a search box for orders.", "Build a web form for signups.", "Fix the search docs for the API page.",
    "Add a research tab to the admin page.", "Check the docs on pagination.", "Implement the research button.",
    "Change the Browse settings.", "Update the status row."]) {
    assert.equal(isResearchRequest(text), false, text)
  }
})

test("the offer waits for the turn, is once, and never follows research that ran", () => {
  const base = { text: "Research the best job queue for a small Python service", researchCalled: false, turnEnded: true, offered: false }
  assert.match(offerFor(base), /^Start research on this\? "Research the best job queue/)
  assert.equal(offerFor({ ...base, turnEnded: false }), null)
  assert.equal(offerFor({ ...base, researchCalled: true }), null)
  assert.equal(offerFor({ ...base, offered: true }), null)
  assert.equal(offerFor({ ...base, text: "What is a message queue?" }), null)
  assert.equal(offerFor({ ...base, agent: "build" }), null)
  assert.match(offerFor({ ...base, agent: "dridh/coordinator" }), /Start research on this\?/)
})

test("a long message is shortened in the offer, and the inbox text is read from any message shape", () => {
  const long = "Research " + "x".repeat(300)
  assert.ok(offerFor({ text: long, researchCalled: false, turnEnded: true, offered: false }).endsWith("…\""))
  assert.equal(inboxText({ text: "plain" }), "plain")
  assert.equal(inboxText({ prompt: { text: "prompted" } }), "prompted")
  assert.equal(inboxText({ parts: [{ type: "text", text: "one" }, { type: "file", path: "f" }, { type: "text", text: "two" }] }), "one\ntwo")
  assert.equal(inboxText(undefined), "")
})
