// The chat cards: golden text for generic fixtures (never a real project's content).
import { test } from "node:test"
import assert from "node:assert/strict"

const cards = await import(new URL("../dist/cards.js", import.meta.url))

const decision = { kind: "research.plan", subject: "RS-900", title: "The research plan", question: "Start research with this plan?",
  answers: [{ value: "start", label: "Start research with this plan" }, { value: "weights", label: "Use equal weights" }],
  revision: 2, sha256: "a".repeat(64), continues: "Continue RS-900.", detail: "Which job queue libraries suit a small Python service?\nSources: web (the libraries' docs)" }

test("a decision card says what it is, what is agreed, what each answer does and what can change", () => {
  assert.equal(cards.decisionCard(decision).title, "The research plan")
  assert.equal(cards.decisionCard(decision).description, [
    "The research plan", "",
    "What it is: Start research with this plan?", "",
    "What you agree to:",
    "- RS-900, revision 2 (SHA-256 aaaaaaaaaaaa…)",
    "- Which job queue libraries suit a small Python service?",
    "- Sources: web (the libraries' docs)", "",
    "What each answer does:",
    "- Start research with this plan",
    "- Use equal weights", "",
    "After an answer that continues: Dridh hands the same work back to the Coordinator.",
    "You can still change your mind before you submit, and a changed object is never decided on an old card.",
  ].join("\n"))
})

test("a card is cut at a word boundary under the limit, saying so", () => {
  const long = "word ".repeat(1000)
  const cut = cards.fit(long, 100)
  assert.ok(cut.length <= 100 && cut.endsWith("…"))
  assert.equal(cards.fit("short", 100), "short")
})

test("a read-only card offers OK, and the next steps only when there are some", () => {
  assert.equal(cards.readOnlyCard("Dridh status", "Jev off").description, "Jev off\n\nAnswers: OK")
  assert.match(cards.readOnlyCard("Dossier", "Section 1", { next: true, sources: true }).description,
    /Answers: OK \/ Show next section \/ Show sources/)
})

test("the status card lists the environment, the feature, documents, research and the next step", () => {
  const card = cards.statusCard({
    status: { items: [{ label: "Jev", state: "off", reason: "Not configured" }, { label: "Docker", state: "ok" }] },
    feature: { name: "Order intake", stage_label: "Design review" },
    documents: { design: { status: "IN_REVIEW" }, plan: undefined },
    research: { sessions: [{ session_id: "RS-901", state: "PAUSED", shown_as: "Paused" }] },
    human_action: { text: "Review the technical design" } })
  assert.equal(card.title, "Dridh status")
  assert.equal(card.description.split("\n").slice(0, 5).join("\n"),
    "Environment:\n- Jev: off - Not configured\n- Docker: ok\n\nFeature: Order intake (Design review)")
  assert.match(card.description, /Documents: design in_review/)
  assert.match(card.description, /Research: RS-901 Paused/)
  assert.match(card.description, /Next step: Review the technical design/)
  assert.match(card.description, /Answers: OK$/)
})
