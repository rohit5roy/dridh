// Pure logic of Dridh's desktop panel (OpenCode 2.6+, Rune): no host calls, so it runs under node's test runner.
"use strict";

const SYMBOLS = { ok: "●", attention: "▲", off: "○", unknown: "?" };
const WORDS = { ok: "ok", attention: "check", off: "off", unknown: "?" };
const TONES = { ok: "success", attention: "warning", off: undefined, unknown: undefined };

/** A bridge reply as `dridh ... --json` prints it: the data, or Dridh's own error. Never throws. */
/** The last line of a terminal error that says something: the CLI draws errors in boxes (│ text │, ╰────╯), and the box's
 *  last line is not a message. */
function lastMessageLine(text) {
    const lines = String(text || "").split("\n")
        .map((line) => line.replace(/^[\s│┃|]+|[\s│┃|]+$/g, "").trim())
        .filter((line) => /[A-Za-z0-9]/.test(line));
    return lines.pop() || "";
}

/** The result of `dridh jev check` ({ok, passed, results: [...]}) for one provider (else the first), as one result; a reply that is
 *  already one result is returned as it is. */
function pickCheck(data, provider) {
    const results = data && Array.isArray(data.results) ? data.results : null;
    if (!results) return data || { ok: false, status: "FAILED", detail: "Dridh did not say." };
    return results.find((r) => r && r.name === provider) || results[0] || { ok: false, status: "FAILED", detail: "No provider was checked." };
}

function parseResult(stdout, stderr, failed) {
    const text = String(stdout || "").trim();
    let value;
    try { value = JSON.parse(text); } catch (_e) { value = undefined; }
    if (value && typeof value === "object" && value.ok === false && value.error) {
        const e = value.error;
        return { ok: false, error: { code: e.code, message: String(e.message || "Dridh refused."), recovery: e.recovery || "", details: e.details || [] } };
    }
    if (value !== undefined && !failed) return { ok: true, data: value };
    return { ok: false, error: { code: undefined, message: lastMessageLine(stderr) || "Dridh did not answer.", recovery: "", details: [] } };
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

/** A provider's answer in the check's detail: "... Provider detail: {json}". The JSON is the provider's own and may be cut
 *  short; it is shown as the message it carries, or not at all, never raw. */
function cleanDetail(text) {
    const found = /\s*Provider detail:\s*([\s\S]*)$/.exec(String(text || ""));
    if (!found) return String(text || "").trim();
    const head = String(text).slice(0, found.index).trim();
    let said = "";
    try {
        const value = JSON.parse(found[1]);
        const error = value && value.error;
        said = typeof error === "string" ? error : (error && error.message) || (value && value.message) || "";
    } catch (_e) { said = ""; }
    return typeof said === "string" && said.trim() ? `The provider says: ${said.trim().replace(/[.\s]+$/, "")}. ${head}` : head;
}

function checkMessage(result) {
    return `${result.key_hint || "no key"} · check: ${checkWord(result)}${result.ok ? ` (${(Number(result.latency_ms || 0) / 1000).toFixed(1)} s)` : `. ${cleanDetail(result.detail)}`}`;
}

/** The body of the toast after a key was saved: the title says whether it worked; this says why not, in the provider's own
 *  words first and short enough to show whole. */
function keyToastBody(result) {
    return result.ok ? checkMessage(result) : cleanDetail(result.detail) || checkMessage(result);
}

/** The service a check talked to, as a person names it. */
function serviceName(result) {
    if (result.kind === "systemone" && (result.builtin || /opencode\.ai/.test(String(result.base_url || "")))) return "SystemOne";
    if (/openrouter\.ai/.test(String(result.base_url || ""))) return "OpenRouter";
    return result.name || "the provider";
}

/** What the toast after saving a key says first: saved, and whether the service took it. */
function keySavedTitle(result, provider) {
    if (result.ok) return `Key saved for ${provider}`;
    if (result.status === "KEY_REFUSED") return `Key saved, but ${serviceName(result)} refused it`;
    if (result.status === "UNAVAILABLE" || result.status === "TIMEOUT") return `Key saved, but ${serviceName(result)} could not be reached`;
    return "Key saved, but the check failed";
}

/** 4000000 as 4,000,000 (0.2 and 5 stay as they are). */
function groupNumber(value) {
    if (value === null || value === undefined || value === "") return "";
    const n = Number(value);
    if (!Number.isFinite(n)) return String(value);
    const [whole, fraction] = String(n).split(".");
    return whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",") + (fraction ? `.${fraction}` : "");
}

/** A setting's value as the settings page shows it: an empty list is "none", an unset value "not set". */
function settingValue(value) {
    if (Array.isArray(value)) return value.length ? value.map(settingValue).join(", ") : "none";
    if (value === null || value === undefined) return "not set";
    if (typeof value === "object") return JSON.stringify(value);
    return String(value);
}

/** "Stopped by you." + "Resume when you want…" as one line, without a full stop before the colon. */
function needLine(need) {
    const title = String((need && need.title) || "").replace(/[.:\s]+$/, "");
    return need && need.detail ? `${title}: ${need.detail}` : title;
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
    now: ".opencode/dridh/state/now.json",
};

/** One value that changes when any watched file does. The database and its WAL are not among them: reading the state opens them,
 *  so each read would look like a change and start the next. Python writes the stamp after every change of the database. `readText(path)` gives {text}, `stat(path)` gives {modified} or throws. */
async function compositeStamp(project, readText, stat) {
    const when = async (relative) => { try { return (await stat(`${project}/${relative}`)).modified; } catch (_e) { return ""; } };
    const stamp = await readText(`${project}/${WATCHED.stamp}`).catch(() => ({ text: "" }));
    const [mcp, now] = await Promise.all([when(WATCHED.mcp), when(WATCHED.now)]);
    return [String((stamp && stamp.text) || "").trim(), mcp, now].join("|");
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

/** What `dridh searxng first-run` answered, as the toast says it: ready and checked are good news; off and failed are not,
 *  and say why (the CLI's own words) instead of "ready". */
/** The host's toast tones are default, success, error and loading: anything else (a "warning") makes the host refuse the
 *  toast, and the message is lost. A warning is shown as an error toast: it is something the person has to act on. */
const TOAST_VARIANTS = ["default", "success", "error", "loading"];
function toastVariant(variant) {
    if (TOAST_VARIANTS.includes(variant)) return variant;
    return variant === "warning" || variant === "danger" ? "error" : "default";
}

/** What `dridh update` answered ({action, ok?, reason, version, from}), as the toast says it: only "updated" is an update. */
function updateOutcome(data) {
    const action = String((data && data.action) || "");
    const reason = String((data && data.reason) || "").slice(0, 200);
    if (action === "updated") return { title: "Dridh updated", text: `${data.from ? `${data.from} → ` : ""}${data.version || ""}. OpenCode switches to it within a few seconds. If a panel still looks old, type /reload or restart OpenCode.`, variant: "success" };
    if (action === "up_to_date") return { title: "Dridh is up to date", text: `Version ${(data && data.version) || ""}.`, variant: "default" };
    return { title: "Dridh was not updated", text: reason || `The update said: ${action || "nothing"}.`, variant: "error" };
}

function searchOutcome(data) {
    const status = String((data && data.status) || "");
    const detail = String((data && (data.detail || data.fix)) || "").slice(0, 180);
    if (status === "ready" || status === "checked") return { title: "Search is ready", text: detail || "Dridh's SearXNG answered a real search.", variant: "success" };
    if (status === "failed") return { title: "Search could not be prepared", text: detail || "Dridh's SearXNG did not answer.", variant: "error" };
    return { title: "Search is not available here", text: detail || "Web search is off.", variant: "default" };
}


// Where a person answers what waits, the same as the terminal panel says it (src/in-opencode.ts; a test keeps them equal):
// a decision is a form in the chat, and a key is set on OpenCode's own key screen. The panel never asks for either itself.
const IN_CHAT = "This is a form in your chat, and no chat is open. Open one and choose this again, or type /dridh-actions there.";
// The desktop's key screen is in its settings; a panel cannot open it, so it says where it is.
const KEY_SCREEN = "Connect the key on OpenCode's own key screen: Settings, Integrations, then \"Dridh: Jev evaluator\". Dridh saves and checks it; it is never typed in the chat.";

const OPENED = "The form is open in your chat.";

/** The one line that says what Dridh is doing now, with the time passed (the same as src/now.ts). */
function nowLine(now, at) {
    if (!now || !now.text) return "";
    const passed = now.kind === "working" && now.since ? Math.floor(((at === undefined ? Date.now() : at) - Date.parse(now.since)) / 60000) : 0;
    if (passed < 1) return now.text;
    return `${now.text} · ${passed >= 60 ? `${Math.floor(passed / 60)} h ${passed % 60} min` : `${passed} min`}`;
}

module.exports = { OPENED, nowLine, IN_CHAT, KEY_SCREEN, keyToastBody, cleanDetail, serviceName, keySavedTitle, groupNumber, settingValue, needLine, updateOutcome, pickCheck, lastMessageLine, searchOutcome, toastVariant, TOAST_VARIANTS, WATCHED, compositeStamp, tickStrategy, chooseExit, firstErrorLine, SYMBOLS, WORDS, parseResult, statusEntries, statusLine, statusAction, checkWord, checkMessage, evaluatorBase, evaluatorFlags, shownPath, SYSTEMONE_PATH, parseHelperLine };
