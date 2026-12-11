// Which commands the desktop panel may run, and how replies cross from the main process to the window.
import assert from "node:assert/strict"
import { test } from "node:test"
import { CONFIRM, failure, permitted, permittedRecord, pythonFromShebang, READ, readReply, RECORD, SLOW, success } from "../src/commands.ts"

test("views, records and decisions are each limited to their own commands", () => {
  assert.ok(permitted(READ, ["ui", "state"]))
  assert.ok(permitted(READ, ["ui", "document", "design"]))
  assert.ok(permitted(READ, ["ui", "documents"]))
  assert.ok(permitted(READ, ["ui", "journeys"]) && !permitted(RECORD, ["ui", "journeys"]))
  assert.ok(permitted(RECORD, ["reviews", "checklist", "r-1", "An item", "--checked"]))
  assert.ok(permitted(CONFIRM, ["designer", "approve", "designer-1", "--reviewer", "Ada"]))
  // A view is not a record, a record is not a decision, and nothing else is listed.
  assert.ok(!permitted(READ, ["reviews", "checklist", "r-1", "x", "--checked"]))
  assert.ok(!permitted(RECORD, ["designer", "approve", "designer-1"]))
  for (const args of [["designer", "generate", "s"], ["designer", "gate", "s"], ["ledger", "draft"], ["validate", "tdd"], ["init"], ["ui"]]) {
    assert.ok(![READ, RECORD, CONFIRM].some((list) => permitted(list, args)), args.join(" "))
  }
})

test("repositories are listed, added and cloned as records; merging is a typed decision", () => {
  assert.ok(permitted(READ, ["ui", "repositories"]))
  assert.ok(permitted(RECORD, ["repo", "add", "payments", "git@github.com:acme/payments.git", "--into", "/work/payments"]))
  assert.ok(permitted(RECORD, ["repo", "clone", "payments", "--into", "/work/payments"]))
  assert.ok(permitted(SLOW, ["repo", "clone", "payments", "--into", "/work/payments"]) && !permitted(SLOW, ["repo", "move", "p", "/x"]))
  assert.ok(permitted(CONFIRM, ["deliver", "merge", "run-1"]) && !permitted(RECORD, ["deliver", "merge", "run-1"]))
  for (const args of [["repo", "remove", "payments"], ["deliver", "run", "run-1"], ["repo", "list"]]) {
    assert.ok(![READ, RECORD, CONFIRM].some((list) => permitted(list, args)), args.join(" "))
  }
})

test("the panel cannot choose the project or the output format", () => {
  assert.ok(!permitted(READ, ["ui", "state", "--project", "/elsewhere"]))
  assert.ok(!permitted(READ, ["ui", "state", "--workspace=/elsewhere"]))
  assert.ok(!permitted(CONFIRM, ["designer", "approve", "s", "--json"]))
  assert.ok(!permitted(READ, ["ui", 1 as unknown as string]))
})

test("replies carry data or Dridh's own error, and a broken reply is a failure", () => {
  assert.deepEqual(readReply(success({ a: 1 })), { ok: true, data: { a: 1 } })
  const error = Object.assign(new Error("The confirmation did not match."), { code: "APPROVAL_REQUIRED", recovery: "Type it again." })
  assert.deepEqual(readReply(failure(error)), { ok: false, error: { message: "The confirmation did not match.", code: "APPROVAL_REQUIRED", recovery: "Type it again." } })
  assert.equal(readReply("not json").ok, false)
  assert.equal(readReply(JSON.stringify({ data: 1 })).ok, false)
})

test("the Python that runs dridh is read from its first line", () => {
  assert.deepEqual(pythonFromShebang("#!/home/a/.local/share/uv/tools/dridh/bin/python3"), ["/home/a/.local/share/uv/tools/dridh/bin/python3"])
  assert.deepEqual(pythonFromShebang("#!/usr/bin/env python3.13"), ["python3.13"])
  assert.equal(pythonFromShebang("#!/bin/sh"), undefined)
  assert.equal(pythonFromShebang("\x7fELF"), undefined)
})

test("a clone is proposed next to the anchor, and URLs are told apart from folders", async () => {
  const { besideAnchor, isRepositoryUrl } = await import("../src/commands.ts")
  assert.equal(besideAnchor("/work/orders", "payments"), "/work/payments")
  assert.equal(besideAnchor("/work/orders/", "payments"), "/work/payments")
  assert.equal(besideAnchor("C:\\work\\orders", "payments"), "C:\\work\\payments")
  for (const url of ["git@github.com:acme/payments.git", "https://github.com/acme/payments", "ssh://git@host/x.git", "file:///srv/x.git"]) assert.ok(isRepositoryUrl(url), url)
  for (const folder of ["/work/payments", "../payments", "C:\\work\\payments", "payments"]) assert.ok(!isRepositoryUrl(folder), folder)
})

test("the evaluator settings may read the provider list, test, save, remove and set a key, but run nothing else", () => {
  assert.ok(permitted(READ, ["ui", "jev"]))
  assert.ok(permitted(READ, ["jev", "models", "--preset", "openrouter", "--base-url", "https://openrouter.ai/api/v1", "--key-env", "OPENROUTER_API_KEY"]))
  assert.ok(permitted(READ, ["jev", "check"]))
  assert.ok(permitted(RECORD, ["jev", "add", "--preset", "openrouter", "--model", "vendor/model", "--test-only"]))
  assert.ok(permitted(RECORD, ["jev", "add", "--preset", "openrouter", "--model", "vendor/model", "--no-test", "--fallback"]))
  assert.ok(permitted(RECORD, ["jev", "use", "openrouter"]))
  assert.ok(permitted(RECORD, ["jev", "remove", "openrouter"]))  // the person's settings, in the panel (owner's decision)
  assert.ok(permitted(CONFIRM, ["jev", "key", "openrouter"]) && !permitted(RECORD, ["jev", "key", "openrouter"]))  // the key only through the helper's terminal
  for (const args of [["jev", "setup"], ["jev", "status"]]) {
    assert.ok(![READ, RECORD, CONFIRM].some((list) => permitted(list, args)), args.join(" "))
  }
  assert.ok(!permitted(RECORD, ["jev", "add", "--project", "/elsewhere", "--preset", "custom", "--model", "m"]))
})

test("setting a project up needs the mode the person chose; a bare init (which would guess) is not listed", () => {
  assert.ok(permitted(RECORD, ["init", "--mode", "new"]) && permitted(RECORD, ["init", "--mode", "existing"]))
  assert.ok(![READ, RECORD, CONFIRM].some((list) => permitted(list, ["init"])))
})

test("the status card may run the full health check, and start a feature or discovery, but nothing else new", () => {
  assert.ok(permitted(READ, ["ui", "health", "--live"]))
  assert.ok(permitted(RECORD, ["feature", "create", "Order cancellation"]))
  assert.ok(permitted(RECORD, ["ideator", "start", "Let customers cancel an order", "--feature", "order-cancellation"]))
  for (const args of [["feature", "complete", "x"], ["ideator", "approve", "s"], ["ideator", "generate", "s"], ["health"], ["doctor"]]) {
    assert.ok(![READ, RECORD].some((list) => permitted(list, args)), args.join(" "))
  }
})

test("every research decision is made in the panel: records for the brief and the lifecycle, typed confirmations for the rest", () => {
  for (const action of ["stop", "resume", "close", "agree", "change", "cancel", "owner"]) assert.equal(permitted(RECORD, ["research", action, "RS-001"]), true)
  for (const action of ["approve", "reject", "request-changes", "confirm", "accept"]) {
    assert.equal(permitted(RECORD, ["research", action, "RS-001"]), false)  // never as a plain record
    assert.equal(permitted(CONFIRM, ["research", action, "RS-001", "--reviewer", "Ada"]), true)  // through the helper's terminal
  }
  for (const args of [["research", "prune"], ["research", "generate"], ["research", "start-anything"]]) {
    assert.ok(![RECORD, CONFIRM].some((list) => permitted(list, args)), args.join(" "))
  }
  assert.ok(permitted(READ, ["ui", "research-view", "RS-001"]) && permitted(READ, ["ui", "stamp"]))
})

test("a feature's run and automation can be paused, resumed and stopped; a run resumes only in the background", () => {
  for (const args of [["execute", "pause", "run-1"], ["execute", "stop", "run-1"], ["execute", "resume", "run-1", "--background"],
    ["automation", "pause", "orders"], ["automation", "resume", "orders"], ["automation", "stop", "orders"]]) {
    assert.ok(permittedRecord(args), args.join(" "))
  }
  assert.ok(!permittedRecord(["execute", "resume", "run-1"]), "a foreground resume would keep the panel waiting for hours")
  assert.ok(!permittedRecord(["execute", "start", "orders"]), "starting a run needs its typed confirmation")
  assert.ok(!permittedRecord(["execute", "pause", "run-1", "--project", "/elsewhere"]), "the project is the session's")
})
