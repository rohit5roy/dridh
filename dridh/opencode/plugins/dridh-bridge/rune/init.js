// Dridh for OpenCode Desktop 2.6+ (Rune): the side panel, the research list and the palette commands.
// Everything shown comes from `dridh ui state --json`. A decision (an approval, a budget, a repair) is a form in the chat,
// the same on every app, answered with one click and recorded by the server plugin; a key is set on OpenCode's own key
// screen. The panel shows what waits and says where; it never asks for a decision or a key itself. What needs no decision
// (pause, resume or stop a run, close a session) is a `dridh ...` command run from here.
"use strict";

const plugin = require("@opencode/plugin");
const ui = require("@opencode/ui");
const model = require("./model.js");
const { createReader } = require("./reader.js");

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
                fallbackMs: 60000,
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
        // only the project on screen: one that was open earlier is read again when the person comes back to it
        const tick = async () => { const reader = readers.get(directoryOf()); if (reader) await reader.tick().catch(() => undefined); };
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

    /** A decision waits in the chat as a form (one click, the same on the desktop, the web and the phone): the panel
     *  says so, and records nothing itself. */
    async function inChat(title, only) {
        // the chat the person is looking at shows the form itself; without one open, say where it is
        const chat = Sessions.Routed();
        const asked = chat && chat.id && chat.directory ? await run(chat.directory, ["ui", "ask", "--session", String(chat.id), ...(only ? ["--only", only] : [])]) : undefined;
        const said = asked && asked.ok ? model.OPENED : model.IN_CHAT;
        toast(title, said, "default");
        return { ok: false, routed: true, error: { message: said } };
    }

    /** A key is connected on OpenCode's own key screen; Dridh saves it from there and checks it. Never typed here. */
    function keyScreen(provider) {
        toast(`Key for ${provider}`, model.KEY_SCREEN, "default");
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

    function approveDocument(project, doc, noun) {
        if (!doc || !Array.isArray(doc.approve)) return undefined;
        return inChat(`Approve the ${noun}`);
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
            return keyScreen("openrouter-decision");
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
    // As wide as the panel and no wider: a long line wraps instead of running out of it.
    const WRAP = { w: "full", minW: 0, wrap: true };
    const para = (text) => muted(text, WRAP);
    const line = (text, props) => ui.text(text, Object.assign({}, WRAP, props || {}));
    /** A panel's whole page: it fills the panel and scrolls when it is longer. */
    const page = (key, nodes, gap) => ui.col({ key: `dridh-${key}`, w: "full", grow: 1, minH: 0, scrollY: true, pad: 16, gap: gap || 8 }, nodes);
    const heading = (text) => ui.text(text, { size: 12, weight: "semibold", color: "text-weak" });
    const button = (text, onPress, props) => ui.button(Object.assign({ text, size: "small", variant: "ghost", onPress }, props || {}));

    /** A file of the project, in OpenCode's own viewer beside the chat. */
    const openFile = (path) => Workspace.OpenFile(Sessions.Routed() ? Sessions.Routed().id : "", path);

    function statusRows(project, status) {
        const rows = [];
        for (const entry of model.statusEntries(status)) {
            const act = model.statusAction(entry.action && entry.action.command);
            const pressed = () => {
                if (act.kind === "key") return keyScreen(act.provider);
                if (act.kind === "check") return run(project, ["jev", "check"]).then((r) => { const result = r.ok ? model.pickCheck(r.data) : undefined; toast(result ? `Check: ${model.checkWord(result)}` : "Check failed", result ? model.checkMessage(result) : r.error.message, result && result.ok ? "success" : "warning"); return readerFor(project).refresh(); });
                if (act.kind === "setup") return chooseEvaluator(project);
                if (act.kind === "searxng") return prepareSearch(project, act.command);
                if (act.kind === "workspace") return inChat(entry.action.label || "Repair the workspace");
                return undefined;
            };
            rows.push(ui.row({ gap: 8, align: "center", w: "full" }, [
                ui.text(entry.symbol, { color: entry.tone ? `status-${entry.tone}` : "text-weak" }),
                ui.text(`${entry.label}`, { weight: "semibold", size: 13 }),
                muted(entry.word),
                ...(entry.action && act.kind !== "none" ? [button(entry.action.label || "Fix", ctxHandler(pressed))] : []),
            ]));
            if (entry.reason) rows.push(para(entry.reason));
            for (const detail of entry.details) rows.push(para(`   ${detail}`));
        }
        return rows;
    }

    // `view.Handler` wraps a function for the host; the one view used by the current render is kept here.
    let currentView;
    const ctxHandler = (fn) => (currentView ? currentView.Handler(fn) : fn);

    let reading = null;  // the feature document shown in the tab: { project, key, noun, path, sha, text } or { ..., error }

    /** A feature document, drawn as a page of this tab with its diagrams: OpenCode's own file tab shows the Markdown source. */
    async function openDocument(project, d) {
        const asked = { project, key: d.key, noun: d.noun };
        reading = asked;
        changed.Fire();
        const reply = await run(project, ["ui", "document", d.key]);
        if (reading !== asked) return;  // the person went back, or opened another
        const got = reply.ok ? reply.data || {} : {};
        reading = Object.assign({}, asked, { path: got.path, sha: got.sha256, text: String(got.text || ""), error: reply.ok ? undefined : reply.error.message });
        changed.Fire();
    }

    function documentPage(project, state) {
        const doc = (state.documents || {})[reading.key] || {};
        const d = { key: reading.key, noun: reading.noun };
        const newer = Boolean(reading.sha && doc.sha256 && reading.sha !== doc.sha256);
        const nodes = [ui.row({ gap: 6, align: "center" }, [button("← Back", ctxHandler(() => { reading = null; changed.Fire(); })),
            ...(reading.path ? [button("Open the file", ctxHandler(() => openFile(reading.path)))] : []),
            ...(newer ? [button("It changed: read it again", ctxHandler(() => openDocument(project, d)))] : []),
            ...(!newer && reading.text && doc.status !== "APPROVED" && Array.isArray(doc.approve) ? [button("Approve", ctxHandler(() => approveDocument(project, doc, d.noun)), { variant: "primary" })] : [])])];
        if (reading.text) nodes.push(ui.markdown({ source: reading.text, w: "full" }));
        else nodes.push(para(reading.error ? `Dridh could not open the ${reading.noun}: ${reading.error}` : `Opening the ${reading.noun}…`));
        return page(`document-${reading.key}`, nodes, 12);
    }

    function overview(project, snap) {
        const state = snap.state;
        if (state && reading && reading.project === project) return documentPage(project, state);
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
        nodes.push(line(feature ? feature.name : "No feature yet", { size: 16, weight: "semibold" }));
        if (panelWork) nodes.push(para(panelWork));
        if (feature) nodes.push(para(feature.stage_label));
        const doing = model.nowLine(state.now);
        if (doing) nodes.push(line(doing, { size: 13, color: state.now.kind === "needs_you" ? "status-warning" : undefined }));
        if (state.status) { nodes.push(ui.divider()); nodes.push(heading("Status")); nodes.push(...statusRows(project, state.status)); }
        if (state.human_action && state.human_action.text !== (state.now || {}).text) {
            nodes.push(ui.divider());
            nodes.push(heading("Next step"));
            nodes.push(line(state.human_action.text, { size: 13 }));
            if (!feature) nodes.push(para("Research needs no feature: /dridh-research in the chat, or ask the Coordinator."));
        }
        const docs = DOCUMENTS.filter((d) => state.documents && state.documents[d.key]);
        nodes.push(ui.divider());
        nodes.push(heading("Documents"));
        if (!docs.length) nodes.push(para("No documents yet. They appear here as the agents write them."));
        for (const d of docs) {
            const doc = state.documents[d.key];
            const approved = doc.status === "APPROVED";
            nodes.push(ui.row({ gap: 8, align: "center", w: "full" }, [
                ui.text(d.noun, { size: 13, weight: "semibold" }),
                muted(doc.stale ? "changed since approval" : String(doc.status || "").toLowerCase().replace(/_/g, " ")),
                ...(doc.document ? [button("Open", ctxHandler(() => openDocument(project, d)))] : []),
                ...(!approved && Array.isArray(doc.approve) ? [button("Approve", ctxHandler(() => approveDocument(project, doc, d.noun)), { variant: "primary" })] : []),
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
                if (lastRun.explanation) nodes.push(line(lastRun.explanation, { size: 12 }));
                if (lastRun.next) nodes.push(para(lastRun.next));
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
                if (auto.explanation) nodes.push(para(auto.explanation));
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
            nodes.push(para("Jev advises at each checkpoint. It never approves anything: people and Dridh's own checks decide."));
            for (const p of jev.providers || []) {
                nodes.push(ui.row({ gap: 8, align: "center", w: "full" }, [
                    ui.text(p.name, { size: 13, weight: p.active ? "semibold" : "regular" }),
                    muted([p.active ? "in use" : "", p.key_label || ""].filter(Boolean).join(" · ")),
                    button("Set key", ctxHandler(() => keyScreen(p.name))),
                ]));
            }
            nodes.push(ui.row({ gap: 6 }, [button("Choose evaluator…", ctxHandler(() => chooseEvaluator(project)), { variant: "primary" })]));
        }
        return page("overview", nodes, 10);
    }

    // ---- research: the list, and each session's detail page (the same payload as the terminal panel) -----------
    const RESEARCH_TONE = { OPEN: "status-success", PAUSED: "status-warning", BRIEFING: "status-warning", IN_REVIEW: "status-warning",
        APPROVED: "status-success", REJECTED: "status-danger", CLOSED: "status-muted" };
    let openedResearch = null;  // the session whose detail page is shown (null: the list)
    let researchView = null;    // its `dridh ui research-view` payload, or { error }

    let report = null;          // the readable report shown in the tab: { session, title, text } or { session, error }

    /** The readable report, drawn as a page of the Research tab (the same text as the terminal panel's reader). */
    async function openReport(project, session, path) {
        report = { session, path };
        changed.Fire();
        const reply = await run(project, ["ui", "research-dossier", session]);
        const text = reply.ok ? String((reply.data || {}).report_reader || "") : "";
        report = { session, path, text, error: reply.ok ? (text ? undefined : (reply.data || {}).report_note || "it is not written yet.") : reply.error.message };
        changed.Fire();
    }

    function reportPage(project) {
        const nodes = [ui.row({ gap: 6 }, [button("← Back", ctxHandler(() => { report = null; changed.Fire(); })),
            ...(report.path ? [button("Open the file", ctxHandler(() => openFile(report.path)))] : [])])];
        if (report.text) nodes.push(ui.markdown({ source: report.text, w: "full" }));
        else nodes.push(para(report.error ? `${report.session}: ${report.error}` : `Opening the report of ${report.session}…`));
        return page(`report-${report.session}`, nodes, 12);
    }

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
        if (view.state === "PAUSED" || view.state === "OPEN") buttons.push(button("Continue", ctxHandler(() => inChat(`Continue ${session}`).then(after)), { variant: "primary" }));
        if (view.state !== "CLOSED") buttons.push(button("Raise budget", ctxHandler(() => inChat(`Raise ${session}'s budget`))));
        if (view.state !== "CLOSED") buttons.push(button("Close…", ctxHandler(async () => {
            if (!(await Dialog.ConfirmAsync({ title: `Close ${session}?`, body: "It becomes read-only and cannot be resumed. Its evidence, findings and any dossier are kept.", confirmLabel: "Close it", destructive: true }))) return;
            const closed = await record(project, ["research", "close", session, "--yes"], `${session} closed`);
            if (closed.ok) { openedResearch = null; changed.Fire(); }
        })));
        return buttons.length ? [ui.row({ gap: 6 }, buttons)] : [];
    }

    function researchDetail(project) {
        const view = researchView;
        const nodes = [ui.row({ gap: 6 }, [button("← All research", ctxHandler(() => { openedResearch = null; changed.Fire(); }))])];
        if (!view) return ui.col({ w: "full", pad: 16, gap: 8 }, [...nodes, muted(`Opening ${openedResearch}…`)]);
        if (view.error) {
            return ui.col({ w: "full", pad: 16, gap: 8 }, [...nodes,
                muted(`Dridh could not read ${openedResearch}: ${view.error}`),
                button("Try again", ctxHandler(() => openResearch(project, openedResearch)))]);
        }
        nodes.push(line(view.title || view.question || view.session_id, { size: 16, weight: "semibold" }));
        nodes.push(ui.row({ gap: 8, align: "center", w: "full" }, [
            ui.pill({ text: view.shown_as || view.state, tone: RESEARCH_TONE[view.state] || "status-warning" }),
            muted([view.session_id, view.stage].filter(Boolean).join(" · ")),
        ]));
        const files = [view.report ? button("Open report", ctxHandler(() => openReport(project, view.session_id, view.report.path)), { variant: "primary" }) : undefined,
            view.dossier && view.dossier.path ? button("Open dossier (every source)", ctxHandler(() => openFile(view.dossier.path))) : undefined].filter(Boolean);
        if (files.length) nodes.push(ui.row({ gap: 6 }, files));
        const after = () => openResearch(project, view.session_id);
        // an action Dridh offers (verb, args, typed): a decision waits in the chat, anything else is recorded from here
        const offered = (action, primary) => button(String(action.label || action.verb).replace(/…$/, ""), ctxHandler(() => (action.typed
            ? inChat(String(action.label || action.verb).replace(/…$/, "")) : record(project, action.args)).then(after)),
            Object.assign({ disabled: Boolean(action.disabled) }, primary ? { variant: "primary" } : {}));
        for (const need of view.needs_you || []) {
            nodes.push(line(`⚠ ${model.needLine(need)}`, { size: 12 }));
            // Continue (below) is the way back for a paused session: it resumes it within its budget and hands it back, so the
            // plain Resume is not offered beside it
            const row = [need.action, ...(need.also || [])].filter((a) => a && a.verb !== "resume").map((a, n) => offered(a, n === 0));
            if (row.length) nodes.push(ui.row({ gap: 6 }, row));
        }
        if (view.now && !(view.needs_you || []).length) nodes.push(para(String(view.now)));
        const brief = view.brief;
        if (brief) {  // the whole brief, always: it is what the person is agreeing (before anything is gathered)
            nodes.push(ui.divider());
            nodes.push(heading(`Brief, revision ${brief.revision}${view.state === "BRIEFING" ? " (waiting for you)" : ""}`));
            if (brief.restated) nodes.push(line(brief.restated, { size: 13 }));
            for (const q of brief.questions || []) nodes.push(para(`- ${q.text}`));
            for (const s of brief.sources || []) nodes.push(para(`- source ${s.kind}${s.name ? ` (${s.name})` : ""}: ${s.why || ""}`));
            if ((brief.deliverables || []).length) nodes.push(para(`- produces: ${brief.deliverables.join("; ")}`));
            if (brief.scope && (brief.scope.out || []).length) nodes.push(para(`- out of scope: ${brief.scope.out.join("; ")}`));
            if (brief.method) nodes.push(para(`- method: ${brief.method}`));
        }
        if ((view.progress || []).length) {
            nodes.push(ui.divider());
            nodes.push(heading("Sub-questions"));
            for (const q of view.progress) nodes.push(line(`${q.symbol || "·"} ${q.text}`, { size: 12 }), muted(`    ${q.state}${q.findings ? ` · ${q.findings} finding(s)` : ""}`));
        }
        if ((view.budget || []).length) {
            nodes.push(ui.divider());
            nodes.push(heading("Budget"));
            for (const b of view.budget) {
                nodes.push(ui.text(`${b.label}: ${model.groupNumber(b.used)} of ${model.groupNumber(b.limit)}`, { size: 12, color: b.tone === "danger" || b.tone === "attention" ? `status-${b.tone === "danger" ? "danger" : "warning"}` : "text-weak" }));
                if (b.name === "total_tokens" && b.cache_reads !== undefined) nodes.push(para(`cache reads: ${model.groupNumber(b.cache_reads)}, not counted`));
            }
        }
        const activity = (view.activity || []).slice(-5);
        if (activity.length) {
            nodes.push(ui.divider());
            nodes.push(heading("Recent activity"));
            for (const a of activity) nodes.push(para(`${String(a.at).slice(11, 16)} ${a.text}`));
        }
        nodes.push(ui.divider());
        nodes.push(...researchControls(project, view));
        return page("research-session", nodes);
    }

    function researchList(project, snap) {
        if (report) return reportPage(project);
        if (openedResearch) return researchDetail(project);
        const research = (snap.state && snap.state.research) || {};
        const sessions = research.sessions || [];
        const nodes = [ui.text("Research", { size: 16, weight: "semibold" })];
        if (research.error) {  // never "No research yet" when the read failed
            nodes.push(para(`Dridh could not read research: ${research.error}`));
            nodes.push(button("Try again", ctxHandler(() => readerFor(project).refresh())));
        } else if (!sessions.length) {
            nodes.push(para("No research yet. Ask the Research agent to start a session."));
        }
        for (const r of sessions) {
            nodes.push(ui.col({ gap: 2, w: "full" }, [
                ui.row({ gap: 8, align: "center", w: "full" }, [
                    ui.text(r.title || r.session_id, { size: 13, weight: "semibold", wrap: true, minW: 0, shrink: true }),
                    ui.pill({ text: r.badge || r.shown_as || r.state, tone: RESEARCH_TONE[r.state] || "status-warning" }),
                ]),
                muted(r.session_id),  // where it stands is the badge beside its title
                ...(r.next ? [para(r.next)] : []),
                ...(r.continue_requested ? [para("The person asked to continue: the Coordinator hands it back.")] : []),
                ui.row({ gap: 6 }, [button("Open", ctxHandler(() => openResearch(project, r.session_id))),
                    ...((r.report || {}).path ? [button("Open report", ctxHandler(() => openReport(project, r.session_id, r.report.path)))] : [])]),
            ]));
        }
        if (research.closed) {
            nodes.push(ui.divider());
            nodes.push(heading("Closed"));
            const closed = research.closed;
            nodes.push(line(closed.title || closed.session_id, { size: 13, weight: "semibold" }));
            nodes.push(para([closed.session_id, closed.shown_as || "Closed"].filter(Boolean).join(" · ")));
            nodes.push(ui.row({ gap: 6 }, [button("Open", ctxHandler(() => openResearch(project, closed.session_id)))]));
        }
        return page("research", nodes, 10);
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
            para("Read-only here: what each setting does, its value and where it is set. To change one: /dridh-actions in the chat.")];
        let group = "";
        for (const value of settings.values || []) {
            const top = String(value.area || String(value.key).split(".")[0]);
            if (top !== group) { group = top; nodes.push(ui.divider()); nodes.push(heading(top)); }
            nodes.push(ui.row({ gap: 8, align: "center", w: "full" }, [
                ui.text(String(value.name || value.key), { size: 12 }),
                muted(model.settingValue(value.value)),
                ui.text(value.source === "project" ? "this project" : value.source === "user" ? "all your projects" : "default",
                    { size: 11, color: value.source === "project" ? "status-success" : value.source === "user" ? "status-warning" : "text-weak" }),
            ]));
            if (value.purpose) nodes.push(para(String(value.purpose)));
        }
        nodes.push(ui.divider());
        nodes.push(para(`Project file: ${settings.project_file} · user file: ${settings.user_file}`));
        nodes.push(button("Change a setting", ctxHandler(() => Toast.Show({ title: "Change a setting",
            description: "In the chat: /dridh-actions, then Change a setting. The value is checked by the same rules as the file, and the previous file is kept as .bak." }))));
        return page("settings", nodes);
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
    ctx.AddCommand({ id: "update", title: "Dridh: Update", description: "Update Dridh",
        keywords: "dridh update upgrade",
        run: async () => {
            const project = directoryOf() || ".";
            const reply = await run(project, ["update"], { noProject: true });
            if (reply.ok) { const out = model.updateOutcome(reply.data); toast(out.title, out.text, out.variant); }
            else refuse("Update", reply.error);
        } });
    ctx.AddCommand({ id: "research-budget", title: "Dridh: Research budget", description: "Raise a session's limits (a person's decision, in the chat)",
        keywords: "dridh research budget limit", run: withProject(() => inChat("Raise a research budget")) });
    ctx.AddCommand({ id: "settings", title: "Dridh: Settings", description: "Every setting in force, read-only",
        keywords: "dridh config settings", run: () => Layout.TogglePanel("settings") });
    ctx.AddCommand({ id: "evaluator", title: "Dridh: Choose the Jev evaluator", description: "Pick which provider Jev uses", keywords: "dridh jev evaluator provider", run: withProject(chooseEvaluator) });
    ctx.AddCommand({ id: "key", title: "Dridh: Set the Jev key", description: "On OpenCode's own key screen (never typed here)", keywords: "dridh jev key",
        run: () => keyScreen("the evaluator") });
});
