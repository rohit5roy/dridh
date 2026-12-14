// The reading view's a/c shortcuts: each condition that switches them off, and the hint beside them.
import { test } from "node:test"
import assert from "node:assert/strict"

import { readingHint, readingKey, type ReadingKeyState } from "../src/reading-keys.ts"

const open: ReadingKeyState = { readingViewOpen: true, dialogOpen: false, inputFocused: false, reviewOpen: true, canApprove: true }

test("a approves only when the checklist allows it; c always requests changes in an open review", () => {
  assert.equal(readingKey("a", open), "approve")
  assert.equal(readingKey("c", open), "request-changes")
  assert.equal(readingKey("a", { ...open, canApprove: false }), null)
  assert.equal(readingKey("x", open), null)  // a document has no reject: the terminal's x is for a dossier
})

test("the shortcuts are off with a dialog open, an input focused, no review, or no reading view", () => {
  assert.equal(readingKey("c", { ...open, dialogOpen: true }), null)
  assert.equal(readingKey("c", { ...open, inputFocused: true }), null)
  assert.equal(readingKey("c", { ...open, reviewOpen: false }), null)
  assert.equal(readingKey("c", { ...open, readingViewOpen: false }), null)
  assert.equal(readingKey("C", open), null)  // only the plain lower-case letter: no shift is read here
})

test("the hint says only what is possible now", () => {
  assert.equal(readingHint({ reviewOpen: true, canApprove: true }), "a approve · c request changes")
  assert.equal(readingHint({ reviewOpen: true, canApprove: false }), "c request changes")
  assert.equal(readingHint({ reviewOpen: false, canApprove: true }), "")
})
