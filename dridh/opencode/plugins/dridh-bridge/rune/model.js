// Pure logic of Dridh's desktop panel (OpenCode 2.6+, Rune): no host calls, so it runs under node's test runner.
"use strict";

const SYMBOLS = { ok: "●", attention: "▲", off: "○", unknown: "?" };
const WORDS = { ok: "ok", attention: "check", off: "off", unknown: "?" };
const TONES = { ok: "success", attention: "warning", off: undefined, unknown: undefined };

/** A bridge reply as `dridh ... --json` prints it: the data, or Dridh's own error. Never throws. */
function parseResult(stdout, stderr, failed) {
    const text = String(stdout || "").trim();
    let value;
    try { value = JSON.parse(text); } catch (_e) { value = undefined; }
    if (value && typeof value === "object" && value.ok === false && value.error) {
        const e = value.error;
        return { ok: false, error: { code: e.code, message: String(e.message || "Dridh refused."), recovery: e.recovery || "", details: e.details || [] } };
    }
    if (value !== undefined && !failed) return { ok: true, data: value };
    const last = String(stderr || "").trim().split("\n").filter(Boolean).pop();
    return { ok: false, error: { code: undefined, message: last || "Dridh did not answer.", recovery: "", details: [] } };
}

/** The status row's items as the panel draws them: symbol, word, tone and the lines under a row (other MCP servers). */
function statusEntries(status) {
    const out = [];
    for (const item of (status && status.items) || []) {
        if (!item || typeof item.id !== "string" || !(item.state in SYMBOLS)) continue;
        out.push({
            id: item.id, label: item.label, state: item.state, symbol: SYMBOLS[item.state], word: WORDS[item.state], tone: TONES[item.state],
            reason: String(item.reason || ""), action: item.action || null,
            details: (item.details || []).map((d) => String(d.note || `${d.name}: ${d.state}`)),
        });
    }
    return out;
}

function statusLine(status) {
    return statusEntries(status).map((e) => `${e.label} ${e.symbol}`).join("   ");
}

/** What a status action means: the backend's command decides which existing flow runs. */
function statusAction(command) {
    const args = (command || []).map(String);
    if (args[0] === "searxng" && args.length > 1) return { kind: "searxng", command: args };
    if (args[0] === "workspace" && (args[1] === "recreate" || args[1] === "relocate")) return { kind: "workspace", command: args };
    if (args[0] === "jev" && args[1] === "key" && args[2]) return { kind: "key", provider: args[2] };
    if (args[0] === "jev" && args[1] === "check") return { kind: "check" };
    if (args[0] === "jev") return { kind: "setup" };
    return { kind: "none" };
}

/** The check of a Jev provider, in words: separate from whether its key is saved. */
function checkWord(result) {
    if (result.ok) return "passed";
    if (result.status === "KEY_REFUSED") return "refused";
    if (result.status === "KEY_MISSING") return "not run (needs a key)";
    if (result.status === "UNAVAILABLE" || result.status === "TIMEOUT") return "unreachable";
    return "failed";
}

function checkMessage(result) {
    return `${result.key_hint || "no key"} · check: ${checkWord(result)}${result.ok ? ` (${(Number(result.latency_ms || 0) / 1000).toFixed(1)} s)` : `. ${result.detail || ""}`}`;
}

/** Flags for `dridh jev add`/`jev models`: an environment variable only when the person chose one; otherwise "none" is said out loud. */
function evaluatorBase(choice) {
    const key = (choice.keyEnv || "").trim();
    return ["--preset", choice.preset, "--base-url", choice.address.trim(), ...(key ? ["--key-env", key] : ["--no-key-env"]),
        ...(choice.preset === "custom" && choice.name ? ["--name", choice.name.trim()] : [])];
}

const SYSTEMONE_PATH = "/inference/systemone/v1/systemone";
function shownPath(path) { return "/" + (String(path || "").trim() || SYSTEMONE_PATH).replace(/^\/+|\/+$/g, ""); }

function evaluatorFlags(choice, tested) {
    let kind = [];
    if (choice.kind === "auto") {
        const said = tested && tested.detected_kind ? (tested.detected_kind === "systemone" ? "decision" : "chat") : (choice.chosenKind || "auto");
        kind = ["--kind", said];
    }
    const decision = choice.kind === "systemone" || (kind.length ? kind[1] !== "chat" : choice.kind !== "openai_compatible");
    const path = shownPath(choice.path);
    return [...evaluatorBase(choice), ...kind, ...(decision && path !== SYSTEMONE_PATH ? ["--path", path] : [])];
}

/** Where the typed text of a decision goes: the helper's prompt events (see helper.js). */
function parseHelperLine(line) {
    try { const event = JSON.parse(line); return event && typeof event.event === "string" ? event : undefined; } catch (_e) { return undefined; }
}

/** The files whose change means Dridh's state moved, relative to a project: the stamp, OpenCode's live MCP list, and the state
 *  database with its write-ahead log (a write that skipped the stamp still shows). The paths are the workspace layout's
 *  (tests/unit/test_watched_paths.py holds every reader to them). */
const WATCHED = {
    stamp: ".opencode/dridh/stamp",
    mcp: ".opencode/dridh/mcp-live.json",
    database: ".opencode/dridh/state/dridh.sqlite",
    wal: ".opencode/dridh/state/dridh.sqlite-wal",
};

/** One value that changes when any watched file does. `readText(path)` gives {text}, `stat(path)` gives {modified} or throws. */
async function compositeStamp(project, readText, stat) {
    const when = async (relative) => { try { return (await stat(`${project}/${relative}`)).modified; } catch (_e) { return ""; } };
    const stamp = await readText(`${project}/${WATCHED.stamp}`).catch(() => ({ text: "" }));
    const [mcp, database, wal] = await Promise.all([when(WATCHED.mcp), when(WATCHED.database), when(WATCHED.wal)]);
    return [String((stamp && stamp.text) || "").trim(), mcp, database, wal].join("|");
}

/** How the panel keeps ticking: the host's own scheduler when it provides one, a timer otherwise, or "none"
 * (said once, and the panel keeps working). A half-provided task API is not used. */
function tickStrategy(host) {
    const task = host && host.task;
    if (task && typeof task.spawn === "function" && typeof task.wait === "function") return "task";
    return typeof setInterval === "function" ? "timer" : "none";
}

/** Which exit event to believe: the helper's own line when it arrives within 2 s of the host's exit signal
 * (the host's fallback can arrive first, but it carries no output), else the host's. */
function chooseExit(host, helper, waitedMs) {
    if (helper && (waitedMs === undefined || waitedMs <= 2000)) return helper;
    return host;
}

/** The first meaningful error line of terminal text: box-drawing borders and blank lines stripped, an error
 * line preferred over whatever comes first. Never the generic fallback. */
function firstErrorLine(text) {
    const cleaned = String(text || "").split("\n")
        .map((line) => line.replace(/[│┃┌┐└┘├┤┬┴┼─━╭╮╰╯╹▀╻╽]/g, " ").replace(/\s+/g, " ").trim())
        .filter(Boolean);
    return cleaned.find((line) => /error|no such option|failed|refused|invalid|requires|unexpected/i.test(line)) || cleaned[0] || "";
}

module.exports = { WATCHED, compositeStamp, tickStrategy, chooseExit, firstErrorLine, SYMBOLS, WORDS, parseResult, statusEntries, statusLine, statusAction, checkWord, checkMessage, evaluatorBase, evaluatorFlags, shownPath, SYSTEMONE_PATH, parseHelperLine };
