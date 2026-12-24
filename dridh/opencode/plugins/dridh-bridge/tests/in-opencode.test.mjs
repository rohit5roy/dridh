// The terminal panel never hands the screen to a shell for what a person can do inside OpenCode.
import assert from "node:assert/strict"
import test from "node:test"
import { readFileSync } from "node:fs"

const { actionFor, inOpenCodeRoute, isKey } = await import(new URL("../dist/in-opencode.js", import.meta.url))

test("decisions that are forms in the chat, and the evaluator's key, have a route inside OpenCode", () => {
  for (const args of [["research", "approve", "RS-001", "--reviewer", "R"], ["research", "reject", "RS-001"], ["research", "request-changes", "RS-001"],
    ["research", "budget", "RS-001", "--max-total-tokens", "8000000"], ["research", "continue", "RS-001"], ["research", "confirm", "RS-001"],
    ["ideator", "approve", "s1"], ["designer", "approve", "s1"], ["planner", "approve", "s1"], ["reviews", "checklist", "r1", "--all"],
    ["execute", "start", "f"], ["execute", "review", "r", "1"], ["execute", "discard", "r", "ST-1"], ["deliver", "run", "r"], ["deliver", "merge", "r"],
    ["feature", "complete", "f"], ["research", "close", "RS-001"], ["research", "accept", "RS-001", "F-001"], ["research", "owner", "d", "o"],
    ["reviews", "comment", "r1", "text"], ["planner", "review", "s1"], ["update"], ["update", "rollback"], ["config", "edit"], ["searxng", "install", "--native"],
    ["ledger", "approve", "LDG-01"], ["quality", "accept", "E1"], ["repo", "add", "x", "y"], ["jev", "setup"], ["automation", "signoff", "q"],
    ["workspace", "relocate"], ["recovery", "migration"]]) {
    assert.match(inOpenCodeRoute(args) ?? "", /form in your chat/, args.join(" "))
  }
  assert.match(inOpenCodeRoute(["jev", "key", "judge"]) ?? "", /key screen/)
  assert.match(inOpenCodeRoute(["jev", "key", "judge"]) ?? "", /never typed in the chat/)
})

test("an action with no route inside OpenCode yet is not claimed to have one", () => {
  for (const args of [["update", "status"], ["jev", "status"], ["repo", "list"], ["quality", "findings"], ["ledger", "reconcile"]]) {
    assert.equal(inOpenCodeRoute(args), undefined, args.join(" "))
  }
})

test("the terminal panel asks for the in-OpenCode route before it ever suspends OpenCode", () => {
  const source = readFileSync(new URL("../tui/index.tsx", import.meta.url), "utf8")
  const guard = source.indexOf("if (inChat(title, args)) return null")
  const suspend = source.indexOf("await ctx.renderer.suspend()")
  assert.ok(guard > 0 && suspend > guard, "the route is checked first")
  assert.equal([...source.matchAll(/ctx\.renderer\.suspend\(\)/g)].length, 1, "one place suspends OpenCode, behind that check")
})

test("a command with a form of its own names it, and the key goes to OpenCode's key screen", () => {
  assert.equal(actionFor(["update"]), "update.run")
  assert.equal(actionFor(["config", "edit"]), "settings.edit")
  assert.equal(actionFor(["research", "approve", "RS-001"]), undefined)  // a decision that waits: the chat shows those
  assert.ok(isKey(["jev", "key", "opencode"]) && !isKey(["jev", "check"]))
  const source = readFileSync(new URL("../tui/index.tsx", import.meta.url), "utf8")
  assert.match(source, /if \(isKey\(args\)\) \{[^}]*keymap\.dispatch\("provider\.connect"\)/s)
})

test("the terminal panel imports each name once: a second one stops OpenCode from loading it at all", () => {
  const source = readFileSync(new URL("../tui/index.tsx", import.meta.url), "utf8")
  const names = [...source.matchAll(/^import (?:type )?\{([^}]*)\} from/gm)].flatMap((found) => found[1].split(","))
    .map((name) => name.trim().split(/\s+as\s+/).pop()).filter(Boolean)
  assert.deepEqual(names.filter((name, index) => names.indexOf(name) !== index), [])
})
