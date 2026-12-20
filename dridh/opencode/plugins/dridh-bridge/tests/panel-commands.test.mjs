// Both panels' commands in one table: a command one panel has and the other lacks needs a recorded reason, and a command
// registered in either panel must be in the table.
import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import { test } from "node:test"

const { PANEL_COMMANDS } = await import(new URL("../dist/panel-commands.js", import.meta.url))
const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8")
const terminal = new Set([...read("../tui/index.tsx").matchAll(/slash: \{ name: "([a-z-]+)" \}/g)].map((m) => m[1]))
const desktop = new Set([...read("../gui/src/gui.tsx").matchAll(/ctx\.add\(Command, \{[^\n]*?title: "([^"]+)"/g)].map((m) => m[1]))
const rune = new Set([...read("../rune/init.js").matchAll(/ctx\.AddCommand\(\{[\s\S]*?title: "([^"]+)"/g)].map((m) => m[1]))

test("every command in either panel is in the table, and every row exists in the panel it names", () => {
  for (const name of terminal) assert.ok(PANEL_COMMANDS.some((c) => c.terminal === name), `/${name} is a terminal command missing from the table`)
  for (const title of desktop) assert.ok(PANEL_COMMANDS.some((c) => c.desktop === title), `"${title}" is a desktop command missing from the table`)
  for (const title of rune) assert.ok(PANEL_COMMANDS.some((c) => c.rune === title), `"${title}" is a native-panel command missing from the table`)
  for (const row of PANEL_COMMANDS) {
    if (row.terminal) assert.ok(terminal.has(row.terminal), `the table lists /${row.terminal}, which the terminal panel does not register`)
    if (row.desktop) assert.ok(desktop.has(row.desktop), `the table lists "${row.desktop}", which the desktop app does not register`)
    if (row.rune) assert.ok(rune.has(row.rune), `the table lists "${row.rune}", which the native panel does not register`)
  }
})

test("a command only one panel has comes with the reason the other does not need it", () => {
  for (const row of PANEL_COMMANDS) {
    if (row.terminal && row.desktop && (!row.rune || row.rune)) continue
    assert.ok(row.reason && row.reason.length > 10, `${row.terminal ?? row.desktop ?? row.rune} is not in every panel and has no recorded reason`)
  }
})

test("the Jev evaluator and the Jev key are commands in both panels", () => {
  const both = PANEL_COMMANDS.filter((c) => c.terminal && c.desktop).map((c) => c.desktop)
  assert.ok(both.includes("Dridh: Choose the Jev evaluator") && both.includes("Dridh: Set the Jev key"))
})
