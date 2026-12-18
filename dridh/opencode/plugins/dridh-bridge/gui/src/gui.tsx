/**
 * Dridh in the OpenCode desktop app. The app loads this bundle as the plugin's `./gui-experimental` export (built by
 * `npm run build`, see vite.config.ts); OpenCode itself is not modified.
 *
 * - Windows (`setup`) show a "Dridh - Feature" tab and a "Dridh - Research" tab in each session's side panel for projects with a Dridh
 *   workspace, and add palette commands. They read Dridh's state with `dridh ui ...`, the same JSON the terminal panel shows.
 * - The main process (`main`, main.ts) runs the dridh command for the windows, limited to the commands in commands.ts.
 *
 * The terminal panel (tui/) is unchanged: the server, terminal and desktop parts share one OpenCode server.
 */
import { needKey, noticeFor } from "./watch.ts"
import { Command, Panel, Plugin, Style } from "@opencode/plugin/gui"
import { Schema } from "effect"
import { createEffect, createSignal } from "solid-js"
import { readReply } from "./commands.ts"
import { DridhDesktop } from "./contract.ts"
import { main } from "./main.ts"
import { DridhPanel, EvaluatorDialog, JevKeyDialog, RESEARCH_TAB, ResearchPanel, type Env } from "./panel.tsx"
import css from "./styles.css?inline"

const TAB = "dridh"

export default Plugin.define({
  setup(ctx) {
    ctx.add(Style, css)
    const desk = ctx.main(DridhDesktop)
    const reviewer = ctx.storage.store("reviewer", { schema: Schema.Struct({ name: Schema.String }), initial: { name: "" } })
    const env: Env = { ctx, desk, reviewer }

    /** Which directories hold a Dridh workspace, learnt as sessions open, so the tab shows only where Dridh is set up. */
    const [known, setKnown] = createSignal<Record<string, boolean>>({})
    const probe = async (directory: string) => {
      if (directory in known()) return
      setKnown((all) => ({ ...all, [directory]: false }))
      const reply = readReply(await desk.read({ project: directory, args: ["ui", "state"] }).catch(() => "{}"))
      setKnown((all) => ({ ...all, [directory]: reply.ok }))
    }
    createEffect(() => {
      const session = ctx.sessions.current()
      if (session?.directory) void probe(session.directory)
    })

    // When research needs the person (a brief to agree, a comparison to confirm, a dossier to decide), open the
    // Research tab beside the session, once for each new thing, even when the side panel is closed: the panel's own
    // alerts cannot reach a person who has not opened it. Dridh's stamp is read first; its state only when it changed.
    // Only what comes up while the person works opens the tab: what already waited when the app first looked at the
    // project is shown by the Research tab's list, and opening it then would pull the panel away from the Feature tab.
    const opened = new Set<string>()
    const seeded = new Set<string>()
    const stamps: Record<string, string> = {}
    let busy = false
    const watch = async () => {
      const session = ctx.sessions.current()
      if (busy || !session?.directory || !known()[session.directory]) return
      busy = true
      try {
        // The same shared reader the panels use (main.ts): it reads Python only when Dridh's stamp changed.
        const read = readReply(await desk.read({ project: session.directory, args: ["ui", "state"] }))
        const stamp = read.ok ? String((read.data as { research?: { stamp?: string } })?.research?.stamp ?? "") : ""
        if (stamps[session.directory] === stamp) return
        stamps[session.directory] = stamp
        const state = (read.ok ? read.data : undefined) as
          { research?: { sessions?: { session_id: string; needs_you?: { kind: string; title: string; detail?: string }[] }[] } } | undefined
        const first = !seeded.has(session.directory)
        seeded.add(session.directory)
        for (const row of state?.research?.sessions ?? []) {
          const need = (row.needs_you ?? [])[0]
          if (!need) continue
          const key = needKey(session.directory, row.session_id, need)
          if (first) { opened.add(key); continue }
          if (opened.has(key)) continue
          opened.add(key)
          const notice = noticeFor(need)  // watch.ts: the brief and the comparison bring the tab forward; the rest is a notice
          if (notice === "none") continue
          if (notice === "open") ctx.layout.open(`${ctx.id}:${RESEARCH_TAB}`, session)
          ctx.toast.show({ title: `Research ${row.session_id}: ${need.title}`, description: need.detail ?? "Open the Research tab to answer.", variant: "default" })
          break
        }
      } catch { /* the next tick tries again */ } finally { busy = false }
    }
    const timer = setInterval(() => void watch(), 3000)  // one watcher for every session folder (not one per folder)

    ctx.add(Panel, {
      id: TAB,
      region: "side",
      list: (input) => (known()[input.session.directory] || input.open.includes(TAB) ? [{ id: TAB, title: "Dridh - Feature", pinned: true, fallback: true }] : []),
      render: (props) => <DridhPanel env={env} session={props.session} screen={props.screen} />,
    })
    // Research has its own tab beside Dridh (RESEARCH.md §8.4, revision 33): its own lifecycle, not a stage of a feature.
    ctx.add(Panel, {
      id: RESEARCH_TAB,
      region: "side",
      list: (input) => (known()[input.session.directory] || input.open.includes(RESEARCH_TAB) ? [{ id: RESEARCH_TAB, title: "Dridh - Research", pinned: true }] : []),
      render: (props) => <ResearchPanel env={env} session={props.session} screen={props.screen} />,
    })

    const open = () => {
      const session = ctx.sessions.current()
      if (!session) {
        ctx.toast.show({ title: "Open a session first", description: "The Dridh panel opens beside a session.", variant: "default" })
        return
      }
      setKnown((all) => ({ ...all, [session.directory]: true }))
      ctx.layout.open(`${ctx.id}:${TAB}`, session)
    }
    ctx.add(Command, { id: "open", title: "Dridh: Open panel", description: "Documents, reviews and approvals for this feature", keywords: "dridh review approve design use cases plan", run: open })
    ctx.add(Command, { id: "open-research", title: "Dridh: Open research", description: "Research sessions, dossiers and decisions", keywords: "dridh research dossier evidence",
      run: () => { const session = ctx.sessions.current(); if (session) { setKnown((all) => ({ ...all, [session.directory]: true })); ctx.layout.open(`${ctx.id}:${RESEARCH_TAB}`, session) } } })
    // The terminal panel's /dridh-evaluator and /dridh-jev-key, as palette commands: they open the SAME dialogs as the
    // panel's Evaluator section, so there is one key-saving path (the hidden key prompt), not two.
    const here = () => {
      const session = ctx.sessions.current()
      if (!session) ctx.toast.show({ title: "Open a session first", description: "Dridh works on the project of the session you are in.", variant: "default" })
      return session?.directory
    }
    ctx.add(Command, { id: "jev-evaluator", title: "Dridh: Choose the Jev evaluator", description: "Which provider and model give Jev's advice: pick, test, save", keywords: "dridh jev evaluator provider model systemone openrouter free",
      run: () => {
        const project = here()
        if (project) ctx.dialogs.open((dialog) => <EvaluatorDialog env={env} project={project} close={() => dialog.close()} done={async () => undefined} />)
      } })
    ctx.add(Command, { id: "jev-key", title: "Dridh: Set the Jev key", description: "Save a provider's key in your own settings (hidden field), then check it", keywords: "dridh jev key api credential",
      run: async () => {
        const project = here()
        if (!project) return
        const reply = readReply(await desk.read({ project, args: ["ui", "jev"] }).catch(() => "{}"))
        const names: string[] = reply.ok ? ((reply.data as { providers?: { name: string; base_url?: string }[] }).providers ?? []).filter((p) => p.base_url).map((p) => p.name) : []
        const provider = names[0] ?? "opencode"  // the evaluator Jev asks first; the panel's Evaluator section sets another provider's key
        ctx.dialogs.open((dialog) => <JevKeyDialog env={env} project={project} provider={provider} close={() => dialog.close()} done={async () => undefined} />)
      } })
    return () => clearInterval(timer) // the watcher goes when the plugin does
  },
  main,
})
