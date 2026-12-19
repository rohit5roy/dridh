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

    const toast = (title, description, variant) => Toast.Show({ title, description, variant: variant || "default" });
    const refuse = (title, error) => toast(title, [error.message, error.recovery].filter(Boolean).join(" "), "error");

    async function record(project, args, done) {
        const reply = await run(project, args);
        if (!reply.ok) return refuse("Nothing was changed", reply.error), reply;
        if (done) toast(done, undefined, "success");
        await readerFor(project).refresh();
        return reply;
    }

    /** A decision: Dridh asks for a typed phrase on a terminal; the person types it here and only the exact text goes back. */
    async function decide(project, args, title) {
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
                if (event) deliver(event);
            }
        });
        child.Exited.Connect((exit) => deliver({ event: "exit", code: exit.code === undefined ? -1 : exit.code, stdout: "", tty: exit.error || "The confirmation helper stopped before Dridh answered." }));
        const next = () => new Promise((resolve) => (events.length ? resolve(events.shift()) : waiting.push(resolve)));
        let event = await next();
        if (event.event === "prompt") {
            const typed = await Dialog.PromptAsync({ title, body: `${event.summary}\n\nTo confirm, type exactly:\n${event.expected}`, placeholder: event.expected, confirmLabel: "Confirm", secret: Boolean(event.secret) });
            child.Write(`${typed === null || typed === undefined ? "" : typed}\n`, true);
            event = await next();
        }
        if (event.event !== "exit") { child.Kill(); return { ok: false, error: { message: "Dridh asked for a second confirmation." } }; }
        // Dridh's answer is on stdout; a refusal can come on the terminal instead, among its prompt text: look for the JSON there too.
        const inTty = (event.tty || "").slice((event.tty || "").indexOf("{"), (event.tty || "").lastIndexOf("}") + 1);
        let reply = model.parseResult(event.stdout, "", event.code !== 0);
        if (!reply.ok && !reply.error.code && inTty) reply = model.parseResult(inTty, event.tty, true);
        if (!reply.ok && !reply.error.code) reply = model.parseResult(event.stdout, event.tty, true);
        if (!reply.ok) return refuse(`${title}: nothing was recorded`, reply.error), reply;
        await readerFor(project).refresh();
        return reply;
    }

    async function approveDocument(project, doc, noun) {
        if (!doc || !Array.isArray(doc.approve)) return;
        const who = await Dialog.PromptAsync({ title: `Approve the ${noun}`, body: "Your approval is recorded under your name. Agents cannot approve; only you can, by typing the confirmation.", placeholder: "Your name", confirmLabel: "Continue" });
        if (!who || !who.trim()) return;
        const reply = await decide(project, [...doc.approve, "--reviewer", who.trim()], `Approve the ${noun}`);
        if (reply.ok) toast(`${noun[0].toUpperCase()}${noun.slice(1)} approved`, `Recorded by Dridh under ${who.trim()}.`, "success");
    }

    async function setKey(project, provider) {
        const key = await Dialog.PromptAsync({ title: `Key for ${provider}`, body: "Saved by Dridh on this computer. It is passed to Dridh's terminal command and never shown or logged.", confirmLabel: "Save key", secret: true });
        if (!key) return;
        const keyReply = await run(project, ["jev", "key", provider], { stdin: `${key}\n`, noProject: true });
        if (!keyReply.ok) return refuse("The key was not saved", keyReply.error);
        const check = await run(project, ["jev", "check", provider]);
        const result = check.ok ? check.data : { ok: false, status: "FAILED", detail: check.error.message };
        toast(`Key saved for ${provider}`, model.checkMessage(result), result.ok ? "success" : "warning");
        await readerFor(project).refresh();
    }

    async function chooseEvaluator(project) {
        const reply = await run(project, ["ui", "jev"]);
        if (!reply.ok) return refuse("Could not read the evaluators", reply.error);
        const saved = (reply.data.providers || []).filter((p) => p.configured || p.saved || p.active);
        const options = saved.map((p) => ({ value: `use:${p.name}`, label: p.name, description: p.key_label || p.base_url || "" }));
        options.push({ value: "free", label: "Use OpenCode's free model (jev-1.13-free)", description: "No key. Requests go to opencode.ai once you choose this; nothing is sent before." });
        options.push({ value: "openrouter", label: "Use an OpenRouter free decision model", description: "Needs an OpenRouter key: set it after choosing (Set key…)." });
        const picked = await Dialog.SelectAsync({ title: "Choose the Jev evaluator", body: "Jev advises at each checkpoint. It never approves anything.", options });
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
        const check = await run(project, ["jev", "check", name]);
        if (check.ok) toast(`Check: ${model.checkWord(check.data)}`, model.checkMessage(check.data), check.data.ok ? "success" : "warning");
        await readerFor(project).refresh();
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
                if (act.kind === "check") return run(project, ["jev", "check"]).then((r) => { toast(r.ok ? `Check: ${model.checkWord(r.data)}` : "Check failed", r.ok ? model.checkMessage(r.data) : r.error.message, r.ok && r.data.ok ? "success" : "warning"); return readerFor(project).refresh(); });
                if (act.kind === "setup") return chooseEvaluator(project);
                if (act.kind === "workspace" || act.kind === "searxng") return decide(project, act.command, entry.action.label || "Fix it");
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

    function researchList(project, snap) {
        const sessions = (snap.state && snap.state.research && snap.state.research.sessions) || [];
        const nodes = [ui.text("Research", { size: 16, weight: "semibold" })];
        if (!sessions.length) nodes.push(muted("No research yet. Ask the Research agent to start a session."));
        for (const r of sessions) {
            nodes.push(ui.col({ gap: 2, w: "full" }, [
                ui.text(r.title || r.session_id, { size: 13, weight: "semibold" }),
                muted([r.session_id, r.state, r.shown_as].filter(Boolean).join(" · ")),
            ]));
        }
        return ui.col({ w: "full", pad: 16, gap: 10 }, nodes);
    }

    function panel(build) {
        return (view, props) => {
            const project = directoryOf(props && props.sessionId);
            if (!project) return ui.col({ w: "full", pad: 16 }, [muted("Open a session in a project to see Dridh.")]);
            const reader = readerFor(project);
            if (!reader.snapshot().at && !reader.stats.stateReads) void reader.refresh();
            currentView = view;
            const snap = reader.snapshot();
            return view.Memo(`dridh:${project}`, `${changed.Version()}`, () => { currentView = view; return build(project, snap); });
        };
    }

    ctx.AddPanel({ id: "main", title: "Dridh", description: "The feature's progress, documents, status and evaluator", icon: "checklist", first: true, render: panel(overview) });
    ctx.AddPanel({ id: "research", title: "Dridh - Research", description: "Research sessions and their findings", icon: "search", render: panel(researchList) });

    const withProject = (fn) => () => { const project = directoryOf(); if (project) return fn(project); toast("Open a session in a project first."); return undefined; };
    ctx.AddCommand({ id: "open", title: "Dridh: Open panel", description: "Show the feature's progress and status", keywords: "dridh status", slash: { name: "dridh" }, run: () => Layout.TogglePanel("main") });
    ctx.AddCommand({ id: "research", title: "Dridh: Open research", description: "Research sessions", keywords: "dridh research", run: () => Layout.TogglePanel("research") });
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
