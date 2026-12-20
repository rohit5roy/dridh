// Every command the panels run on the terminal: the real `dridh` accepts `--project` exactly when the
// table says so (a command about the person, such as `jev key`, does not), and every onTerminal call in
// the terminal panel is in the table.
import { test } from "node:test"
import assert from "node:assert/strict"
import { mkdtempSync, readFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join, resolve } from "node:path"
import { spawnSync } from "node:child_process"
import { fileURLToPath } from "node:url"

const pluginRoot = resolve(fileURLToPath(new URL("..", import.meta.url)))
const REAL = process.env.DRIDH_BIN ?? resolve(pluginRoot, "../../../.venv/bin/dridh")
const { TERMINAL_COMMANDS, takesProject, terminalArgs } = await import(new URL("../dist/terminal-commands.js", import.meta.url))

test("the real dridh accepts --project exactly when the table says it does", () => {
  const folder = mkdtempSync(join(tmpdir(), "dridh-terminal-commands-"))
  assert.ok(TERMINAL_COMMANDS.length > 0)
  for (const command of TERMINAL_COMMANDS) {
    // `--help` is eager: it exits 0 when every option before it is known, and 2 on an unknown one.
    const run = spawnSync(REAL, [...command.path, "--help"], { encoding: "utf8" })
    assert.equal(run.status, 0, `${command.path.join(" ")} --help failed: ${run.stderr}`)
    const withProject = spawnSync(REAL, [...command.path, "--project", folder, "--help"], { encoding: "utf8" })
    assert.equal(withProject.status === 0, command.project,
      `${command.path.join(" ")}: --project ${command.project ? "must" : "must not"} be accepted (exit ${withProject.status})`)
  }
})

test("the panel's argv carries --project only for the commands that take it", () => {
  assert.deepEqual(terminalArgs(["jev", "key", "opencode"], "/tmp/orders"), ["jev", "key", "opencode"])
  assert.deepEqual(terminalArgs(["research", "approve", "RS-001", "--reviewer", "R"], "/tmp/orders"),
    ["research", "approve", "RS-001", "--reviewer", "R", "--project", "/tmp/orders"])
  assert.equal(takesProject(["quality", "accept", "ENG-0123456789"]), true)
  assert.equal(takesProject(["jev", "key", "opencode"]), false)
})

test("an unknown command is refused, so a new one cannot silently get the wrong arguments", () => {
  assert.throws(() => terminalArgs(["jev", "brand-new"], "/tmp"), /No terminal-command entry for: jev brand-new/)
})

test("every onTerminal call in the terminal panel is in the table", () => {
  const source = readFileSync(new URL("../tui/index.tsx", import.meta.url), "utf8")
  const starts = [...source.matchAll(/onTerminal\(/g)].map((match) => match.index)
    .filter((at) => !source.slice(Math.max(0, at - 20), at).includes("function"))  // not the helper's own definition
  assert.ok(starts.length >= 10, `only ${starts.length} calls found: the scan is wrong`)
  for (const [callNumber, at] of starts.entries()) {
    const call = source.slice(at, starts[callNumber + 1] ?? source.length)
    // The args array is the first [...] that starts with a quoted lower-case word (titles and message lines never do).
    const found = call.match(/\[\s*"([a-z][a-z-]*)"(?:\s*,\s*"([a-z][a-z-]*)")?/)
    if (!found) {
      // A command built at run time (the document approvals come from the Python payload, `...doc.approve`): the
      // panel still passes it through terminalArgs, which refuses anything not in the table (a toast, never a run).
      assert.match(call.slice(0, 3000), /\[\.\.\.doc\.approve/, `cannot read the command of: ${call.slice(0, 120)}`)
      for (const stage of ["ideator", "designer", "planner"]) {
        assert.ok(TERMINAL_COMMANDS.some((command) => command.path[0] === stage && command.path[1] === "approve"),
          `${stage} approve is run by the panel but not in the table`)
      }
      continue
    }
    const [, first, second] = found
    const entry = TERMINAL_COMMANDS.find((command) => command.path[0] === first && (second === undefined || command.path[1] === second))
    assert.ok(entry, `onTerminal uses "${first}${second ? " " + second : ""}", which is not in src/terminal-commands.ts`)
  }
})

test("every command the native panel hands to the terminal is in the table with its --project rule", () => {
  // rune/ builds a decision as decide(project, [...]) (always on the terminal, with --project) and an ordinary command
  // as run(project, [...]) - of those, the ones that pass no project (Jev's key, the update) are the terminal table's
  // too. A read such as `ui state` is not a terminal command and is not in it; a call whose arguments are built at
  // runtime is skipped here and still refused at runtime by terminalArgs when it is not in the table.
  const source = readFileSync(new URL("../rune/init.js", import.meta.url), "utf8")
  const starts = [...source.matchAll(/(run|decide)\(project, ?\["/g)]
  assert.ok(starts.length >= 6, `only ${starts.length} calls found: the scan is wrong`)
  for (const [n, match] of starts.entries()) {
    const segment = source.slice(match.index, starts[n + 1]?.index ?? source.length)
    const found = segment.match(/\[\s*"([a-z][a-z-]*)"(?:\s*,\s*"([a-z][a-z-]*)")?/)
    const entry = found && TERMINAL_COMMANDS.find((c) => c.path[0] === found[1] && (found[2] === undefined || c.path[1] === found[2]))
    if (match[1] === "decide") {
      assert.ok(entry, `rune decides with "${found[1]} ${found[2] ?? ""}", which is not in src/terminal-commands.ts`)
      assert.equal(entry.project, true, `"${found[1]} ${found[2] ?? ""}" is run with --project in rune, the table says otherwise`)
    } else if (/noProject:\s*true/.test(segment)) {
      assert.ok(entry && entry.project === false, `rune runs "${found[1]} ${found[2] ?? ""}" without --project, the table says otherwise`)
    }
  }
})
