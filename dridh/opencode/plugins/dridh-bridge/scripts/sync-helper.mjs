// Regenerates rune/helper.js from gui/src/confirm.py (the one helper both desktop plugins use).
import { readFileSync, writeFileSync } from "node:fs"
const source = readFileSync(new URL("../gui/src/confirm.py", import.meta.url), "utf8")
writeFileSync(new URL("../rune/helper.js", import.meta.url), `// GENERATED from ../gui/src/confirm.py by tests/rune.test.mjs's sync check: the helper that gives a Dridh decision command a
// pseudo-terminal, so a person's typed confirmation can be relayed. Edit confirm.py, then run \`node scripts/sync-helper.mjs\`.
"use strict";
module.exports = { SOURCE: ${JSON.stringify(source)} };
`)
