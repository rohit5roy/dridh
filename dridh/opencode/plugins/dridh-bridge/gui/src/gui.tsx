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
import { Command, Panel, Plugin, Style } from "@opencode/plugin/gui"
import { Schema } from "effect"
import { createEffect, createSignal } from "solid-js"
import { readReply } from "./commands.ts"
import { DridhDesktop } from "./contract.ts"
import { main } from "./main.ts"
import { DridhPanel, RESEARCH_TAB, ResearchPanel, type Env } from "./panel.tsx"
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
    const BLOCKING = new Set(["brief", "comparison"])
    const opened = new Set<string>()
    const seeded = new Set<string>()
    const stamps: Record<string, string> = {}
    let busy = false
    const watch = async () => {
      const session = ctx.sessions.current()
      if (busy || !session?.directory || !known()[session.directory]) return
      busy = true
      try {
        const stamped = readReply(await desk.read({ project: session.directory, args: ["ui", "stamp"] }))
        const stamp = stamped.ok ? JSON.stringify(stamped.data) : ""
        if (stamps[session.directory] === stamp) return
        stamps[session.directory] = stamp
        const read = readReply(await desk.read({ project: session.directory, args: ["ui", "state"] }))
        const state = (read.ok ? read.data : undefined) as
          { research?: { sessions?: { session_id: string; needs_you?: { kind: string; title: string; detail?: string }[] }[] } } | undefined
        const first = !seeded.has(session.directory)
        seeded.add(session.directory)
        for (const row of state?.research?.sessions ?? []) {
          const need = (row.needs_you ?? [])[0]
          if (!need) continue
          const key = `${session.directory}|${row.session_id}|${need.kind}|${need.detail ?? ""}`
          if (first) { opened.add(key); continue }
          if (opened.has(key)) continue
          opened.add(key)
          if (need.kind === "paused" && /by you/i.test(need.title)) continue  // the person did this themselves
          // Only what holds the research up until the person answers (the brief, the comparison) brings the tab forward;
          // the rest is a toast, so the panel is never pulled away from what the person is doing for something that waits.
          if (BLOCKING.has(need.kind)) ctx.layout.open(`${ctx.id}:${RESEARCH_TAB}`, session)
          ctx.toast.show({ title: `Research ${row.session_id}: ${need.title}`, description: need.detail ?? "Open the Research tab to answer.", variant: "default" })
          break
        }
      } catch { /* the next tick tries again */ } finally { busy = false }
    }
    const timer = setInterval(() => void watch(), 3000)
    void timer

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
  },
  main,
})
