// Dridh for OpenCode Desktop 2.6+ (Rune): the side panel, the research list and the palette commands.
// Everything shown comes from `dridh ui state --json`; everything recorded is a `dridh ...` command. Decisions (approvals)
// run through helper.js on a pseudo-terminal and only with the person's typed confirmation: the app never types it.
"use strict";

const plugin = require("@opencode/plugin");
const ui = require("@opencode/ui");
const model = require("./model.js");
const { createReader } = require("./reader.js");
const helper = require("./helper.js");

let BIN = "dridh";
try { BIN = require("./dridh-bin.json").bin || "dridh"; } catch (_e) { /* not installed by `dridh install`: use PATH */ }

const DOCUMENTS = [
    { key: "use_cases", noun: "use cases" },
    { key: "design", noun: "technical design" },
    { key: "plan", noun: "plan" },
];
const TONE = { RUNNING: "status-success", PAUSED: "status-warning", FAILED: "status-danger" };

module.exports = plugin.defineWindow((ctx) => {
    const Process = ctx.GetService("Process");
    const Workspace = ctx.GetService("Workspace");
    const Sessions = ctx.GetService("Sessions");
    const Dialog = ctx.GetService("Dialog");
    const Toast = ctx.GetService("Toast");
    const Layout = ctx.GetService("Layout");

    const changed = ctx.CreateSignal();
    const readers = new Map();
    let ticking = false;

    const directoryOf = (sessionId) => {
        const session = sessionId ? Sessions.Get(sessionId) : Sessions.Routed();
        return session && session.directory;
    };

    async function run(project, args, options) {
        const out = await Process.RunAsync({ program: BIN, args: [...args, "--json", ...(options && options.noProject ? [] : ["--project", project])], cwd: project, stdin: options && options.stdin, timeout: 60 });
        return model.parseResult(out.stdout, out.stderr || out.error, !out.ok && !String(out.stdout || "").trim().startsWith("{"));
    }

    function readerFor(project) {
        let reader = readers.get(project);
        if (!reader) {
            reader = createReader({
                changed: () => changed.Fire(),
                readState: async () => {
                    const reply = await run(project, ["ui", "state"]);
                    if (!reply.ok) throw Object.assign(new Error(reply.error.message), { reply });
                    return reply.data;
                },
                readStamp: () => model.compositeStamp(project, (path) => Workspace.ReadFileAsync(path), (path) => Workspace.StatAsync(path)),
            });
            readers.set(project, reader);
        }
        return reader;
    }

    // One loop, started once from setup (never from render), ticks every reader every 1.5 s; each tick reads one small
    // file. ctx.task is the native panel's own scheduler: when this OpenCode release does not provide it, the host's
    // timer does the same, and when neither can start, the panel says so once and keeps working without ticking.
    let tickTimer = null;
    function keepTicking() {
        if (ticking) return;
        ticking = true;
        const tick = async () => { for (const reader of readers.values()) await reader.tick().catch(() => undefined); };
        try {
            const strategy = model.tickStrategy(ctx);
            if (strategy === "task") {
                const task = ctx.task;
                task.spawn(async () => {
                    while (ticking) {
                        await task.wait(1.5);
                        await tick();
                    }
                });
            } else if (strategy === "timer") {
                tickTimer = setInterval(() => { if (ticking) void tick(); }, 1500);
            } else {
                ticking = false;
                console.warn("dridh: this OpenCode provides no scheduler or timer; the panel works without ticking");
            }
        } catch (error) {
            ticking = false;
            console.warn(`dridh: no ticking in the panel (${(error && error.message) || error}); the panel still works`);
        }
    }
    ctx.Disposing.Connect(() => { ticking = false; if (tickTimer) clearInterval(tickTimer); });
    keepTicking();

    // A long command's own progress line (Prepare search), shown while it runs: the panel re-renders on changed.Fire.
    let panelWork = "";
    const toast = (title, description, variant) => Toast.Show({ title, description, variant: model.toastVariant(variant) });
    const refuse = (title, error) => toast(title, [error.message, error.recovery].filter(Boolean).join(" "), "error");

    async function record(project, args, done) {
        const reply = await run(project, args);
        if (!reply.ok) return refuse("Nothing was changed", reply.error), reply;
        if (done) toast(done, undefined, "success");
        await readerFor(project).refresh();
        return reply;
    }

    /** A decision: Dridh asks for a typed phrase on a terminal; the person types it here and only the exact text goes back. */
    async function decide(project, args, title, options) {
        const child = Process.Spawn({ program: "python3", args: ["-I", "-c", helper.SOURCE, JSON.stringify([BIN, ...args, "--json", "--project", project])], cwd: project, keepStdin: true });
        const events = [];
        const waiting = [];
        let buffer = "";
        const deliver = (event) => (waiting.length ? waiting.shift()(event) : events.push(event));
        child.Output.Connect((stream, text) => {
            if (stream !== "stdout") return;
            buffer += text;
            let at;
            while ((at = buffer.indexOf("\n")) >= 0) {
                const event = model.parseHelperLine(buffer.slice(0, at));
                buffer = buffer.slice(at + 1);
                if (!event) continue;
                if (event.event === "exit") {
                    helperExit = event;
                    if (hostExit) finish(helperExit);
                    else finish(event);
                    continue;
                }
                deliver(event);
            }
        });
        // The host's Exited signal can arrive before the helper's own {"event":"exit",…} line (which has the output):
        // the host's is used only if the helper's does not come within 2 s.
        let hostExit = null;
        let helperExit = null;
        let exited = false;
        let settle = null;
        const finish = (event) => {
            if (exited) return;
            exited = true;
            clearTimeout(settle);
            deliver(event);
        };
        child.Exited.Connect((exit) => {
            hostExit = { event: "exit", code: exit.code === undefined ? -1 : exit.code, stdout: "",
                         tty: exit.error || "The confirmation helper stopped before Dridh answered." };
            if (helperExit) finish(helperExit);
            else settle = setTimeout(() => finish(hostExit), 2000);
        });
        const next = () => new Promise((resolve) => (events.length ? resolve(events.shift()) : waiting.push(resolve)));
        let event = await next();
        let cancelled = false;
        if (event.event === "prompt") {
            // A button's own answer is written directly (the click is the decision); otherwise the person answers
            // the one question here. Dridh checks everything again.
            const given = options && options.answer;
            const typed = given !== undefined ? given : await ask({ title,
                body: `${event.summary}\n\n${event.choices ? `Answer one: ${event.choices.join(" / ")}` : "Proceed?"}`,
                placeholder: String(event.expected || "y"), confirmLabel: "Confirm", secret: Boolean(event.secret) });
            cancelled = typed === null || typed === undefined;
            child.Write(`${cancelled ? "" : typed}\n`, true);
            event = await next();
        }
        if (event.event !== "exit") { child.Kill(); return { ok: false, error: { message: "Dridh asked for a second confirmation." } }; }
        // Dridh's answer is on stdout; a refusal can come on the terminal instead, among its prompt text: look for the JSON there too.
        const inTty = (event.tty || "").slice((event.tty || "").indexOf("{"), (event.tty || "").lastIndexOf("}") + 1);
        let reply = model.parseResult(event.stdout, "", event.code !== 0);
        if (!reply.ok && !reply.error.code && inTty) reply = model.parseResult(inTty, event.tty, true);
        if (!reply.ok && !reply.error.code) {  // the real error line of the terminal, never the generic fallback
            const line = model.firstErrorLine(event.tty);
            reply = line ? { ok: false, error: { message: line } } : model.parseResult(event.stdout, event.tty, true);
        }
        if (!reply.ok && cancelled) return toast(`${title}: cancelled`, "Nothing was recorded.", "default"), Object.assign(reply, { cancelled: true });
        if (!reply.ok) return refuse(`${title}: nothing was recorded`, reply.error), reply;
        await readerFor(project).refresh();
        return reply;
    }

    /** Prepare Dridh's SearXNG as an ordinary command: progress while it runs, then the CLI's own result or error. */
    async function prepareSearch(project, command) {
        panelWork = "Preparing search… (downloading the search image)";
        changed.Fire();
        try {
            const reply = await run(project, command);
            if (reply.ok) { const out = model.searchOutcome(reply.data); toast(out.title, out.text, out.variant); }
            else refuse("Prepare search", reply.error);
        } finally {
            panelWork = "";
            changed.Fire();
            await readerFor(project).refresh();
        }
    }

    /** A text prompt that says so, in the console and a toast, when it cannot open (a host that lacks it, a failure in it)
     *  instead of leaving the person with nothing. A secret prompt is always asked with `secret: true` and never falls back
     *  to a plain one: if it cannot open, nothing is typed, nothing is saved, and the toast says how to do it in a terminal. */
    async function ask(spec) {
        try {
            return await Dialog.PromptAsync(spec);
        } catch (error) {
            const why = String((error && error.message) || error || "unknown error");
            console.warn(`dridh: the "${spec.title}" prompt could not open: ${why}`);
            toast("The prompt could not open", `${spec.title}: ${why}. Nothing was changed.${spec.secret ? " Save the key in a terminal instead: dridh jev key NAME." : ""}`, "error");
            return undefined;
        }
    }

    async function approveDocument(project, doc, noun) {
        if (!doc || !Array.isArray(doc.approve)) return;
        // The remembered name is the default, shown as "Deciding as <name> (change)": asked at most once.
        const known = String(((readerFor(project).snapshot().state || {}).person || {}).name || "").trim();
        const who = await ask({ title: known ? `Deciding as ${known} (change)` : `Approve the ${noun}`,
            body: "Your approval is recorded under your name. Agents cannot approve; only you can, by answering its one question.",
            value: known, placeholder: "Your name", confirmLabel: "Continue" });
        if (!who || !who.trim()) return;
        const reply = await decide(project, [...doc.approve, "--reviewer", who.trim()], `Approve the ${noun}`);
        if (reply.ok) toast(`${noun[0].toUpperCase()}${noun.slice(1)} approved`, `Recorded by Dridh under ${who.trim()}.`, "success");
    }

    async function setKey(project, provider) {
        const key = await ask({ title: `Key for ${provider}`, body: "Saved by Dridh on this computer. It is passed to Dridh's terminal command and never shown or logged.", confirmLabel: "Save key", secret: true });
        if (!key) return;
        const keyReply = await run(project, ["jev", "key", provider], { stdin: `${key}\n`, noProject: true });
        if (!keyReply.ok) return refuse("The key was not saved", keyReply.error);
        const check = await run(project, ["jev", "check", "--provider", provider]);
        const result = check.ok ? model.pickCheck(check.data, provider) : { ok: false, status: "FAILED", detail: check.error.message };
        toast(model.keySavedTitle(result, provider), model.keyToastBody(result), result.ok ? "success" : "warning");
        await readerFor(project).refresh();
    }

    async function chooseEvaluator(project) {
        const reply = await run(project, ["ui", "jev"]);
        if (!reply.ok) return refuse("Could not read the evaluators", reply.error);
        const saved = (reply.data.providers || []).filter((p) => p.configured || p.saved || p.active);
        const options = saved.map((p) => ({ value: `use:${p.name}`, label: p.name, description: p.key_label || p.base_url || "" }));
        options.push({ value: "free", label: "Use OpenCode's free model (jev-1.13-free)", description: "No key. Requests go to opencode.ai once you choose this; nothing is sent before." });
        options.push({ value: "openrouter", label: "Use an OpenRouter free decision model", description: "Needs an OpenRouter key: set it after choosing (Set key…)." });
        const picked = await Dialog.SelectAsync({ title: "Choose the Jev evaluator", body: "Set up Jev: it advises at each checkpoint and never approves anything. Pick what answers.", options });
        if (!picked) return;
        let name = picked.startsWith("use:") ? picked.slice(4) : undefined;
        if (picked === "free") {
            const added = await record(project, ["jev", "add", "--preset", "opencode", "--model", "jev-1.13-free", "--no-key-env"], "Jev now uses OpenCode's free model");
            if (!added.ok) return;
            name = "opencode";
        } else if (picked === "openrouter") {
            const added = await record(project, ["jev", "add", "--preset", "openrouter-decision", "--model", "perplexity/pplx-decider-v1.3:free", "--no-key-env"], "OpenRouter's decision model added");
            if (!added.ok) return;
            return setKey(project, "openrouter-decision");
        } else {
            const used = await record(project, ["jev", "use", name], `Jev now uses ${name}`);
            if (!used.ok) return;
        }
        const check = await run(project, ["jev", "check", "--provider", name]);
        if (check.ok) { const result = model.pickCheck(check.data, name); toast(`Check: ${model.checkWord(result)}`, model.checkMessage(result), result.ok ? "success" : "warning"); }
        else refuse("The check", check.error);
        await readerFor(project).refresh();
    }

    /** The first health check of a project sets Jev up from what already works (`dridh jev first-run`), once per
     *  project in this app run: a provider that answers is saved and announced; when none does, the picker opens. */
    const firstRunAsked = new Set();
    function firstRunJev(project) {
        if (!project || firstRunAsked.has(project)) return;
        firstRunAsked.add(project);
        run(project, ["jev", "first-run"]).then((reply) => {
            if (!reply.ok) return;
            if (reply.data.status === "set_up") toast("Jev is set up", String(reply.data.detail || "").slice(0, 160), "success");
            else if (reply.data.status === "needs_choice") void chooseEvaluator(project);
            return readerFor(project).refresh();
        }).catch(() => undefined);
    }

    // ---- views -------------------------------------------------------------------------------------------------

    const muted = (text, props) => ui.text(text, Object.assign({ size: 12, color: "text-weak" }, props || {}));
    const heading = (text) => ui.text(text, { size: 12, weight: "semibold", color: "text-weak" });
    const button = (text, onPress, props) => ui.button(Object.assign({ text, size: "small", variant: "ghost", onPress }, props || {}));

    function statusRows(project, status) {
        const rows = [];
        for (const entry of model.statusEntries(status)) {
            const act = model.statusAction(entry.action && entry.action.command);
            const pressed = () => {
                if (act.kind === "key") return setKey(project, act.provider);
                if (act.kind === "check") return run(project, ["jev", "check"]).then((r) => { const result = r.ok ? model.pickCheck(r.data) : undefined; toast(result ? `Check: ${model.checkWord(result)}` : "Check failed", result ? model.checkMessage(result) : r.error.message, result && result.ok ? "success" : "warning"); return readerFor(project).refresh(); });
                if (act.kind === "setup") return chooseEvaluator(project);
                if (act.kind === "searxng") return prepareSearch(project, act.command);
                if (act.kind === "workspace") return decide(project, act.command, entry.action.label || "Fix it");
                return undefined;
            };
            rows.push(ui.row({ gap: 8, align: "center", w: "full" }, [
                ui.text(entry.symbol, { color: entry.tone ? `status-${entry.tone}` : "text-weak" }),
                ui.text(`${entry.label}`, { weight: "semibold", size: 13 }),
                muted(entry.word),
                ...(entry.action && act.kind !== "none" ? [button(entry.action.label || "Fix", ctxHandler(pressed))] : []),
            ]));
            if (entry.reason) rows.push(muted(entry.reason, { w: "full" }));
            for (const line of entry.details) rows.push(muted(`   ${line}`, { w: "full" }));
        }
        return rows;
    }

    // `view.Handler` wraps a function for the host; the one view used by the current render is kept here.
    let currentView;
    const ctxHandler = (fn) => (currentView ? currentView.Handler(fn) : fn);

    function overview(project, snap) {
        const state = snap.state;
        if (!state) {
            return ui.col({ w: "full", pad: 16, gap: 8 }, [
                ui.text("Dridh", { size: 15, weight: "semibold" }),
                muted(snap.error ? `Dridh did not answer: ${snap.error.message}` : "Reading the project…"),
                ...(snap.error ? [button("Try again", ctxHandler(() => readerFor(project).refresh()))] : []),
            ]);
        }
        const nodes = [];
        const feature = state.feature;
        nodes.push(ui.text("Dridh", { size: 12, weight: "semibold", color: "text-weak" }));
        nodes.push(ui.text(feature ? feature.name : "No feature yet", { size: 16, weight: "semibold" }));
        if (panelWork) nodes.push(muted(panelWork));
        if (feature) nodes.push(muted(feature.stage_label));
        if (state.status) { nodes.push(ui.divider()); nodes.push(heading("Status")); nodes.push(...statusRows(project, state.status)); }
        if (state.human_action) {
            nodes.push(ui.divider());
            nodes.push(heading("Next step"));
            nodes.push(ui.text(state.human_action.text, { size: 13 }));
        }
        const docs = DOCUMENTS.filter((d) => state.documents && state.documents[d.key]);
        nodes.push(ui.divider());
        nodes.push(heading("Documents"));
        if (!docs.length) nodes.push(muted("No documents yet. They appear here as the agents write them."));
        for (const d of docs) {
            const doc = state.documents[d.key];
            const approved = doc.status === "APPROVED";
            nodes.push(ui.row({ gap: 8, align: "center", w: "full" }, [
                ui.text(d.noun, { size: 13, weight: "semibold" }),
                muted(doc.stale ? "changed since approval" : String(doc.status || "").toLowerCase().replace(/_/g, " ")),
                ...(doc.path ? [button("Open", ctxHandler(() => Workspace.OpenFile(Sessions.Routed() ? Sessions.Routed().id : "", doc.path)))] : []),
                ...(!approved && Array.isArray(doc.approve) ? [button("Approve…", ctxHandler(() => approveDocument(project, doc, d.noun)), { variant: "primary" })] : []),
            ]));
        }
        const runs = state.runs || [];
        const lastRun = runs[runs.length - 1];
        const auto = state.automation_control;
        if (lastRun || auto) {
            nodes.push(ui.divider());
            nodes.push(heading("Execution"));
            const has = (thing, control) => ((thing && thing.controls) || []).includes(control);
            if (lastRun) {
                const id = String(lastRun.id).slice(0, 8);
                nodes.push(ui.row({ gap: 8, align: "center", w: "full" }, [
                    ui.text(`Run ${id}`, { size: 13, weight: "semibold" }),
                    ui.pill({ text: lastRun.badge || lastRun.status, tone: TONE[lastRun.status] }),
                ]));
                if (lastRun.explanation) nodes.push(ui.text(lastRun.explanation, { size: 12 }));
                if (lastRun.next) nodes.push(muted(lastRun.next));
                const buttons = [];
                if (has(lastRun, "pause")) buttons.push(button("Pause", ctxHandler(() => record(project, ["execute", "pause", lastRun.id], `Run ${id} paused`))));
                if (has(lastRun, "resume")) buttons.push(button("Resume", ctxHandler(() => record(project, ["execute", "resume", lastRun.id, "--background"], `Run ${id} resumed`)), { variant: "primary" }));
                if (has(lastRun, "stop")) buttons.push(button("Stop…", ctxHandler(async () => {
                    if (await Dialog.ConfirmAsync({ title: `Stop run ${id} for good?`, body: "It cannot be resumed. Its story branches, worktrees and history are kept. To continue later instead, pause it.", confirmLabel: "Stop it", destructive: true })) await record(project, ["execute", "stop", lastRun.id], `Run ${id} stopped`);
                })));
                if (buttons.length) nodes.push(ui.row({ gap: 6 }, buttons));
            }
            if (auto && feature) {
                nodes.push(ui.row({ gap: 8, align: "center", w: "full" }, [
                    ui.text("Automation", { size: 13, weight: "semibold" }),
                    ui.pill({ text: auto.badge, tone: auto.state === "ACTIVE" ? "status-success" : "status-warning" }),
                ]));
                if (auto.explanation) nodes.push(muted(auto.explanation));
                const buttons = [];
                if (has(auto, "pause")) buttons.push(button("Pause", ctxHandler(() => record(project, ["automation", "pause", feature.slug], "Automation paused"))));
                if (has(auto, "resume")) buttons.push(button("Resume", ctxHandler(() => record(project, ["automation", "resume", feature.slug], "Automation resumed")), { variant: "primary" }));
                if (buttons.length) nodes.push(ui.row({ gap: 6 }, buttons));
            }
        }
        const jev = state.jev;
        if (jev) {
            nodes.push(ui.divider());
            nodes.push(heading("Evaluator (Jev)"));
            nodes.push(muted("Jev advises at each checkpoint. It never approves anything: people and Dridh's own checks decide."));
            for (const p of jev.providers || []) {
                nodes.push(ui.row({ gap: 8, align: "center", w: "full" }, [
                    ui.text(p.name, { size: 13, weight: p.active ? "semibold" : "regular" }),
                    muted([p.active ? "in use" : "", p.key_label || ""].filter(Boolean).join(" · ")),
                    button("Set key…", ctxHandler(() => setKey(project, p.name))),
                ]));
            }
            nodes.push(ui.row({ gap: 6 }, [button("Choose evaluator…", ctxHandler(() => chooseEvaluator(project)), { variant: "primary" })]));
        }
        return ui.col({ w: "full", pad: 16, gap: 10 }, nodes);
    }

    // ---- research: the list, and each session's detail page (the same payload as the terminal panel) -----------
    const RESEARCH_TONE = { OPEN: "status-success", PAUSED: "status-warning", BRIEFING: "status-warning", IN_REVIEW: "status-warning",
        APPROVED: "status-success", REJECTED: "status-danger", CLOSED: "status-muted" };
    let openedResearch = null;  // the session whose detail page is shown (null: the list)
    let researchView = null;    // its `dridh ui research-view` payload, or { error }

    async function openResearch(project, session) {
        openedResearch = session;
        researchView = null;
        changed.Fire();
        const reply = await run(project, ["ui", "research-view", session]);
        researchView = reply.ok ? reply.data : { error: reply.error.message };
        changed.Fire();
    }

    function researchControls(project, view) {
        const session = view.session_id;
        const controls = Array.isArray(view.controls) ? view.controls : [];
        const buttons = [];
        const after = () => openResearch(project, session);
        if (view.state === "PAUSED" || view.state === "OPEN") buttons.push(button("Continue", ctxHandler(() => decide(project, ["research", "continue", session], "Continue research", { answer: "y" }).then(after)), { variant: "primary" }));
        if (view.state !== "CLOSED") buttons.push(button("Raise budget…", ctxHandler(async () => {
            const typed = await ask({ title: `Raise ${session}'s token limit`,
                body: "It keeps the budget it was created with (dridh.yaml only sets limits for new sessions). A whole number above the current one: it can never be lowered.",
                placeholder: "8000000", confirmLabel: "Continue" });
            const value = String(typed || "").replace(/[^0-9]/g, "");
            if (!value) return;
            await decide(project, ["research", "budget", session, "--max-total-tokens", value], "Raise the budget", { answer: "y" }).then(after);
        })));
        if (view.state !== "CLOSED") buttons.push(button("Close…", ctxHandler(async () => {
            if (!(await Dialog.ConfirmAsync({ title: `Close ${session}?`, body: "It becomes read-only and cannot be resumed. Its evidence, findings and any dossier are kept.", confirmLabel: "Close it", destructive: true }))) return;
            const closed = await record(project, ["research", "close", session, "--yes"], `${session} closed`);
            if (closed.ok) { openedResearch = null; changed.Fire(); }
        })));
        return buttons.length ? [ui.row({ gap: 6 }, buttons)] : [];
    }

    function researchDetail(project) {
        const view = researchView;
        const nodes = [button("← All research", ctxHandler(() => { openedResearch = null; changed.Fire(); }))];
        if (!view) return ui.col({ w: "full", pad: 16, gap: 8 }, [...nodes, muted(`Opening ${openedResearch}…`)]);
        if (view.error) {
            return ui.col({ w: "full", pad: 16, gap: 8 }, [...nodes,
                muted(`Dridh could not read ${openedResearch}: ${view.error}`),
                button("Try again", ctxHandler(() => openResearch(project, openedResearch)))]);
        }
        nodes.push(ui.text(view.title || view.question || view.session_id, { size: 16, weight: "semibold" }));
        nodes.push(ui.row({ gap: 8, align: "center", w: "full" }, [
            ui.pill({ text: view.shown_as || view.state, tone: RESEARCH_TONE[view.state] || "status-warning" }),
            muted([view.session_id, view.stage].filter(Boolean).join(" · ")),
        ]));
        const after = () => openResearch(project, view.session_id);
        // an action Dridh offers (verb, args, typed): a decision runs with the typed confirmation, anything else is recorded
        const offered = (action, primary) => button(String(action.label || action.verb), ctxHandler(() => (action.typed
            ? decide(project, action.args, String(action.label || action.verb).replace(/…$/, "")) : record(project, action.args)).then(after)),
            Object.assign({ disabled: Boolean(action.disabled) }, primary ? { variant: "primary" } : {}));
        for (const need of view.needs_you || []) {
            nodes.push(ui.text(`⚠ ${model.needLine(need)}`, { size: 12 }));
            // Continue (below) is the way back for a paused session: it resumes it within its budget and hands it back, so the
            // plain Resume is not offered beside it
            const row = [need.action, ...(need.also || [])].filter((a) => a && a.verb !== "resume").map((a, n) => offered(a, n === 0));
            if (row.length) nodes.push(ui.row({ gap: 6 }, row));
        }
        if (view.now && !(view.needs_you || []).length) nodes.push(muted(String(view.now)));
        const brief = view.brief;
        if (brief) {  // the whole brief, always: it is what the person is agreeing (before anything is gathered)
            nodes.push(ui.divider());
            nodes.push(heading(`Brief, revision ${brief.revision}${view.state === "BRIEFING" ? " (waiting for you)" : ""}`));
            if (brief.restated) nodes.push(ui.text(brief.restated, { size: 13 }));
            for (const q of brief.questions || []) nodes.push(muted(`- ${q.text}`));
            for (const s of brief.sources || []) nodes.push(muted(`- source ${s.kind}${s.name ? ` (${s.name})` : ""}: ${s.why || ""}`));
            if ((brief.deliverables || []).length) nodes.push(muted(`- produces: ${brief.deliverables.join("; ")}`));
            if (brief.scope && (brief.scope.out || []).length) nodes.push(muted(`- out of scope: ${brief.scope.out.join("; ")}`));
            if (brief.method) nodes.push(muted(`- method: ${brief.method}`));
        }
        if ((view.progress || []).length) {
            nodes.push(ui.divider());
            nodes.push(heading("Sub-questions"));
            for (const q of view.progress) nodes.push(ui.text(`${q.symbol || "·"} ${q.text}`, { size: 12 }), muted(`    ${q.state}${q.findings ? ` · ${q.findings} finding(s)` : ""}`));
        }
        if ((view.budget || []).length) {
            nodes.push(ui.divider());
            nodes.push(heading("Budget"));
            for (const b of view.budget) {
                nodes.push(ui.text(`${b.label}: ${model.groupNumber(b.used)} of ${model.groupNumber(b.limit)}`, { size: 12, color: b.tone === "danger" || b.tone === "attention" ? `status-${b.tone === "danger" ? "danger" : "warning"}` : "text-weak" }));
                if (b.name === "total_tokens" && b.cache_reads !== undefined) nodes.push(muted(`cache reads: ${model.groupNumber(b.cache_reads)}, not counted`));
            }
        }
        const activity = (view.activity || []).slice(-5);
        if (activity.length) {
            nodes.push(ui.divider());
            nodes.push(heading("Recent activity"));
            for (const a of activity) nodes.push(muted(`${String(a.at).slice(11, 16)} ${a.text}`));
        }
        nodes.push(ui.divider());
        nodes.push(...researchControls(project, view));
        return ui.col({ w: "full", pad: 16, gap: 8 }, nodes);
    }

    function researchList(project, snap) {
        if (openedResearch) return researchDetail(project);
        const research = (snap.state && snap.state.research) || {};
        const sessions = research.sessions || [];
        const nodes = [ui.text("Research", { size: 16, weight: "semibold" })];
        if (research.error) {  // never "No research yet" when the read failed
            nodes.push(muted(`Dridh could not read research: ${research.error}`));
            nodes.push(button("Try again", ctxHandler(() => readerFor(project).refresh())));
        } else if (!sessions.length) {
            nodes.push(muted("No research yet. Ask the Research agent to start a session."));
        }
        for (const r of sessions) {
            nodes.push(ui.col({ gap: 2, w: "full" }, [
                ui.row({ gap: 8, align: "center", w: "full" }, [
                    ui.text(r.title || r.session_id, { size: 13, weight: "semibold" }),
                    ui.pill({ text: r.badge || r.shown_as || r.state, tone: RESEARCH_TONE[r.state] || "status-warning" }),
                ]),
                muted([r.session_id, r.state, r.shown_as].filter(Boolean).join(" · ")),
                ...(r.next ? [muted(r.next)] : []),
                ...(r.continue_requested ? [muted("The person asked to continue: the Coordinator hands it back.")] : []),
                ui.row({ gap: 6 }, [button("Open", ctxHandler(() => openResearch(project, r.session_id)))]),
            ]));
        }
        if (research.closed) {
            nodes.push(ui.divider());
            nodes.push(heading("Closed"));
            const closed = research.closed;
            nodes.push(ui.text(closed.title || closed.session_id, { size: 13, weight: "semibold" }));
            nodes.push(muted([closed.session_id, closed.state, closed.shown_as].filter(Boolean).join(" · ")));
            nodes.push(ui.row({ gap: 6 }, [button("Open", ctxHandler(() => openResearch(project, closed.session_id)))]));
        }
        return ui.col({ w: "full", pad: 16, gap: 10 }, nodes);
    }

    // ---- settings (read-only) -------------------------------------------------------------------------------------
    let settings = null;
    let settingsLoading = false;

    function settingsView(project) {
        if (!settings && !settingsLoading) {  // loaded once, then shown from the cache
            settingsLoading = true;
            run(project, ["config", "show"]).then((reply) => {
                settings = reply.ok ? reply.data : { error: reply.error.message };
            }).finally(() => {
                settingsLoading = false;
                changed.Fire();
            });
        }
        if (!settings) return ui.col({ w: "full", pad: 16, gap: 8 }, [ui.text("Settings", { size: 16, weight: "semibold" }), muted("Reading the settings…")]);
        if (settings.error) return ui.col({ w: "full", pad: 16, gap: 8 }, [ui.text("Settings", { size: 16, weight: "semibold" }), muted(`Dridh could not read the settings: ${settings.error}`)]);
        const nodes = [ui.text("Settings", { size: 16, weight: "semibold" }),
            muted("Read-only here: each value, where it comes from and what it allows.")];
        let group = "";
        for (const value of settings.values || []) {
            const top = String(value.key).split(".")[0];
            if (top !== group) { group = top; nodes.push(ui.divider()); nodes.push(heading(top)); }
            const range = [value.minimum !== undefined ? `>= ${value.minimum}` : "", value.maximum !== undefined ? `<= ${value.maximum}` : "",
                value.enum ? `one of ${value.enum.join(", ")}` : ""].filter(Boolean).join(" ");
            nodes.push(ui.row({ gap: 8, align: "center", w: "full" }, [
                ui.text(String(value.key).slice(top.length + 1), { size: 12 }),
                muted(model.settingValue(value.value)),
                ui.text(value.source, { size: 11, color: value.source === "project" ? "status-success" : value.source === "user" ? "status-warning" : "text-weak" }),
                muted(range),
            ]));
        }
        nodes.push(ui.divider());
        nodes.push(muted(`Project file: ${settings.project_file} · user file: ${settings.user_file}`));
        nodes.push(button("Edit…", ctxHandler(() => Toast.Show({ title: "Edit the settings",
            description: `Open ${settings.project_file} in your editor: Dridh validates it when you save and keeps the previous file as .bak.` }))));
        return ui.col({ w: "full", pad: 16, gap: 8 }, nodes);
    }

    function panel(build) {
        return (view, props) => {
            const project = directoryOf(props && props.sessionId);
            if (!project) return ui.col({ w: "full", pad: 16 }, [muted("Open a session in a project to see Dridh.")]);
            const reader = readerFor(project);
            firstRunJev(project);
            if (!reader.snapshot().at && !reader.stats.stateReads) void reader.refresh();
            currentView = view;
            const snap = reader.snapshot();
            return view.Memo(`dridh:${project}`, `${changed.Version()}`, () => { currentView = view; return build(project, snap); });
        };
    }

    ctx.AddPanel({ id: "main", title: "Dridh", description: "The feature's progress, documents, status and evaluator", icon: "checklist", first: true, render: panel(overview) });
    ctx.AddPanel({ id: "research", title: "Dridh - Research", description: "Research sessions and their findings", icon: "search", render: panel(researchList) });
    ctx.AddPanel({ id: "settings", title: "Dridh - Settings", description: "Every setting in force, read-only", icon: "settings", render: panel(settingsView) });

    const withProject = (fn) => () => { const project = directoryOf(); if (project) return fn(project); toast("Open a session in a project first."); return undefined; };
    ctx.AddCommand({ id: "open", title: "Dridh: Open panel", description: "Show the feature's progress and status", keywords: "dridh status", slash: { name: "dridh" }, run: () => Layout.TogglePanel("main") });
    ctx.AddCommand({ id: "research", title: "Dridh: Open research", description: "Research sessions", keywords: "dridh research", run: () => Layout.TogglePanel("research") });
    ctx.AddCommand({ id: "update", title: "Dridh: Update", description: "Update Dridh, then /reload to use the new plugin",
        keywords: "dridh update upgrade",
        run: async () => {
            const project = directoryOf() || ".";
            const reply = await run(project, ["update"], { noProject: true });
            if (reply.ok) { const out = model.updateOutcome(reply.data); toast(out.title, out.text, out.variant); }
            else refuse("Update", reply.error);
        } });
    ctx.AddCommand({ id: "research-budget", title: "Dridh: Research budget…", description: "Raise a session's limits (a person's decision)",
        keywords: "dridh research budget limit",
        run: withProject(async (project) => {
            const reply = await run(project, ["ui", "state"]);
            const sessions = reply.ok ? ((reply.data.research || {}).sessions || []) : [];
            const target = sessions.find((s) => s.state === "PAUSED") || sessions[0];
            if (!target) return toast("No research session", "Start research first.", "default");
            const typed = await ask({ title: `Raise ${target.session_id}'s token limit`,
                body: "It keeps the budget it was created with (dridh.yaml only sets limits for new sessions). A whole number above the current one.",
                placeholder: "8000000", confirmLabel: "Continue" });
            const value = String(typed || "").replace(/[^0-9]/g, "");
            if (!value) return;
            await decide(project, ["research", "budget", target.session_id, "--max-total-tokens", value], "Raise the budget", { answer: "y" });
        }) });
    ctx.AddCommand({ id: "settings", title: "Dridh: Settings", description: "Every setting in force, read-only",
        keywords: "dridh config settings", run: () => Layout.TogglePanel("settings") });
    ctx.AddCommand({ id: "evaluator", title: "Dridh: Choose the Jev evaluator", description: "Pick which provider Jev uses", keywords: "dridh jev evaluator provider", run: withProject(chooseEvaluator) });
    ctx.AddCommand({
        id: "key", title: "Dridh: Set the Jev key", description: "Save a provider key (never shown)", keywords: "dridh jev key",
        run: withProject(async (project) => {
            const reply = await run(project, ["ui", "jev"]);
            const names = reply.ok ? (reply.data.providers || []).map((p) => p.name) : [];
            if (!names.length) return toast("No provider yet", "Choose an evaluator first.");
            const name = names.length === 1 ? names[0] : await Dialog.SelectAsync({ title: "Set the Jev key", options: names.map((n) => ({ value: n, label: n })) });
            return name ? setKey(project, name) : undefined;
        }),
    });
});
