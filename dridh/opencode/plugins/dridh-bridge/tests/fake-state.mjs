// The state file that a test and its stand-in processes (fake-approvals.mjs) share. Several of them run at once, so a change
// is made by one at a time and replaces the file whole: nobody reads half a file, and no change is lost.
import { closeSync, openSync, readFileSync, renameSync, rmSync, statSync, writeFileSync } from "node:fs"

const pause = (ms) => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms)

export const readState = (file) => JSON.parse(readFileSync(file, "utf8"))

export function changeState(file, change) {
  const lock = `${file}.lock`
  for (;;) {
    try { closeSync(openSync(lock, "wx")); break } catch (error) {
      if (error.code !== "EEXIST") throw error
      try { if (Date.now() - statSync(lock).mtimeMs > 5000) rmSync(lock, { force: true }) } catch { /* released just now */ }  // its holder was stopped
      pause(5)
    }
  }
  try {
    const state = readState(file)
    const result = change(state)
    writeFileSync(`${file}.${process.pid}`, JSON.stringify(state))
    renameSync(`${file}.${process.pid}`, file)
    return result
  } finally { rmSync(lock, { force: true }) }
}
