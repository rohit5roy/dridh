/**
 * The Dridh side panel: the feature's progress, its documents, and the document reading view with its review
 * checklist, Approve and Request changes. Built from the app's own components (ctx.ui) and theme colours, so it
 * matches OpenCode in light and dark mode. Diagrams in documents are drawn by the app's Markdown renderer.
 */
import { addFlags as evaluatorFlags, baseFlags, shownPath as evaluatorPath, SYSTEMONE_PATH } from "./evaluator.ts"
import { GROUP_ORDER, blockingFirst, checkLabel, emptyState, exceptionLine, groupSummary, shownFindings } from "../../src/engineering-view.ts"
import { checkedLine, firstAction, statusAttention, statusEntries, statusRow, statusTone } from "../../src/status-view.ts"
import { readingHint, readingKey } from "./reading-keys.ts"
import { statusAction } from "./status-actions.ts"
import type { IpcClient, MountedSession, Persisted, SessionScreen, SetupContext } from "@opencode/plugin/gui"
import { createEffect, createMemo, createSignal, For, Match, on, onCleanup, onMount, Show, Switch, type JSX } from "solid-js"
import { createStore, reconcile } from "solid-js/store"
import { besideAnchor, type Challenge, type Failure, failure, isRepositoryUrl, readReply } from "./commands.ts"
import type { DridhDesktop } from "./contract.ts"

type Json = any // eslint-disable-line @typescript-eslint/no-explicit-any -- `dridh ui` JSON, documented in the CLI

export interface Env {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any -- the panel declares no stores or icons
  readonly ctx: SetupContext<any>
  readonly desk: IpcClient<(typeof DridhDesktop)["spec"]>
  readonly reviewer: Persisted<{ readonly name: string }>
}

/** The order documents appear in, and the noun used on buttons. */
const DOCUMENTS: readonly { key: string; noun: string }[] = [
  { key: "use_cases", noun: "use cases" },
  { key: "design", noun: "technical design" },
  { key: "plan", noun: "plan" },
]
const STAGES_WITH_DOCUMENT_ACTION = new Set(["checklist", "open_review", "approve"])

type Tone = "success" | "attention" | "danger" | "neutral"
interface Status { readonly label: string; readonly tone: Tone }

/** A document's status in words a person reads at a glance. */
export function documentStatus(doc: Json): Status {
  if (doc?.stale) return { label: "Changed since approval", tone: "danger" }
  const review = doc?.review
  if (doc?.status === "APPROVED" || review?.status === "APPROVED") return { label: "Approved", tone: "success" }
  if (review?.status === "OPEN") return { label: "Waiting for your review", tone: "attention" }
  if (review?.status === "REJECTED") return { label: "Changes requested", tone: "danger" }
  return { label: "Being written", tone: "neutral" }
}

const ICON: Record<Tone, string> = { success: "circle-check", attention: "circle-exclamation", danger: "warning", neutral: "file-document" }

function Pill(props: { status: Status; env: Env }) {
  const ui = props.env.ctx.ui
  return (
    <span class={`dridh-pill dridh-pill--${props.status.tone}`}>
      <ui.Icon name={ICON[props.status.tone] as never} size="small" />
      {props.status.label}
    </span>
  )
}

function Problem(props: { error: Failure }) {
  return (
    <div class="dridh-callout dridh-callout--danger" role="alert">
      <strong>{props.error.message}</strong>
      <Show when={props.error.recovery}><span>{props.error.recovery}</span></Show>
    </div>
  )
}

/** The state of the session's folder, from the app's shared reader (see main.ts), now and every 1.5 seconds while the panel is open. */
function useDridhState(env: Env, project: () => string) {
  // A store, reconciled: a new state updates only the values that changed, so the page's elements (buttons, cards) stay the same
  // elements while a run changes the state every few seconds. A fresh object each time rebuilt the page under the person's mouse.
  const [held, setHeld] = createStore<{ data?: Json }>({})
  const state = (): Json | undefined => held.data
  const setState = (next: Json | undefined) => { if (next === undefined) setHeld("data", undefined); else setHeld("data", reconcile(next, { merge: true })) }
  const [error, setError] = createSignal<Failure>()
  const [loading, setLoading] = createSignal(true)
  let alive = true
  let lastRaw = ""  // the state the panel shows, as text: an unchanged state is not set again (a re-render would reset scrolling and lose clicks)
  let appliedAt = 0
  // `force`: after an action the person made, apply at once. Otherwise a new state reaches the panel at most every 2.5 s (the old poll
  // took 5 s): a state that changes with every event of a run must not rebuild the page under the person's mouse.
  const load = async (force = true) => {
    const folder = project()
    const raw = await env.desk.read({ project: folder, args: ["ui", "state"] }).catch((e: unknown) => failure(e))
    const reply = readReply(raw)
    if (!alive || folder !== project()) return
    if (reply.ok && raw === lastRaw) { setLoading(false); return }
    if (reply.ok && !force && state() !== undefined && Date.now() - appliedAt < 2500) return
    appliedAt = Date.now()
    lastRaw = reply.ok ? raw : ""
    if (reply.ok) { setState(reply.data); setError(undefined) } else { setError(reply.error); if (reply.error.code === "WORKSPACE_NOT_FOUND") setState(undefined) }
    setLoading(false)
  }
  createEffect(on(project, () => { setLoading(true); setState(undefined); lastRaw = ""; void load() }))
  // The window asks the app's main process every 2 s (and at once after an action); that answers from ONE shared reader per folder, which runs
  // `dridh ui state` only when Dridh's stamp file changed, after an action or every 30 s. No process starts per ask.
  const timer = setInterval(() => void load(false), 2000)
  const stamp = () => String(state()?.research?.stamp ?? "")
  onCleanup(() => { alive = false; clearInterval(timer) })
  return { state, error, loading, refresh: load, stamp }
}

/** Health problems already announced, per project, for as long as the app runs: the panel is re-created when dialogs and
 *  views change, and a problem that was there before must not pop up again over what the person is doing. */
const ANNOUNCED = new Map<string, Set<string>>()
/** Projects whose first-run Jev setup ran in this app session (`dridh jev first-run` itself asks only once per project). */
const JEV_FIRST_RUN = new Set<string>()
/** Research needs and progress notes already announced, per project (see DridhPanel). */
const RESEARCH_ANNOUNCED = new Map<string, Map<string, string>>()

export function DridhPanel(props: { env: Env; session: MountedSession; screen: SessionScreen }) {
  const ui = props.env.ctx.ui
  const project = () => props.session.directory
  const live = useDridhState(props.env, project)
  const [open, setOpen] = createSignal<string>() // the document being read, by stage key, or "journeys"
  const [focus, setFocus] = createSignal<string>() // a heading to scroll to when the document opens (a UC ID)
  createEffect(on(project, () => setOpen(undefined)))
  createEffect(() => {
    const health = live.state()?.health
    if (!health) return
    // The first look at a project raises only failures: its warnings are on the Dridh - Feature tab already ("need
    // attention"). A problem that appears later is announced once.
    const first = !ANNOUNCED.has(project())
    const announced = ANNOUNCED.get(project()) ?? new Set<string>()
    // A problem is known by the check that raised it, not its wording (details such as file counts change as work goes on).
    const problems: Json[] = (health.checks ?? []).filter((c: Json) => c.state === "warn" || c.state === "fail")
    const fresh = problems.filter((c) => !announced.has(`${c.id}:${c.state}`) && (!first || c.state === "fail"))
    ANNOUNCED.set(project(), new Set(problems.map((c) => `${c.id}:${c.state}`)))
    if (fresh.length) {
      props.env.ctx.toast.show({ title: `Dridh: ${health.summary}`, description: `${`${fresh[0].label}: ${fresh[0].detail}`.slice(0, 140)}${fresh.length > 1 ? ` (and ${fresh.length - 1} more)` : ""}`, variant: "default" })
    }
    // The first health check also sets Jev up: what already works here is saved; otherwise the person is asked, once.
    if (!JEV_FIRST_RUN.has(project())) {
      JEV_FIRST_RUN.add(project())
      void firstRunJev(props.env, project(), live.refresh)
    }
  })
  // Research: what newly waits for the person and a new progress note are announced once each (the terminal panel
  // announces the same, from the same state).
  createEffect(on(() => live.state()?.research?.sessions, (sessions?: Json[]) => {
    const seen = RESEARCH_ANNOUNCED.get(project()) ?? new Map<string, string>()
    const first = !RESEARCH_ANNOUNCED.has(project())
    for (const r of sessions ?? []) {
      const need = (r.needs_you ?? [])[0]
      const key = need ? `${need.kind}:${r.brief?.revision ?? ""}:${r.dossier?.revision ?? ""}` : ""
      if (!first && key && seen.get(r.session_id) !== key) {
        props.env.ctx.toast.show({ title: `Research ${r.session_id}`, description: `${need.title}. Open Dridh - Research.`, variant: "default" })
      }
      seen.set(r.session_id, key)
      const note = r.checkpoint?.at ? String(r.checkpoint.at) : ""
      if (!first && note && seen.get(`${r.session_id}:note`) !== note) {
        props.env.ctx.toast.show({ title: `Research ${r.session_id}: progress`, description: String(r.checkpoint.found).slice(0, 160), variant: "default" })
      }
      seen.set(`${r.session_id}:note`, note)
    }
    RESEARCH_ANNOUNCED.set(project(), seen)
  }))
  const openDocument = (stage: string, heading?: string) => { setFocus(heading); setOpen(stage) }
  return (
    <div class="dridh">
      <Switch>
        <Match when={live.loading() && !live.state()}>
          <div class="dridh-center"><ui.Loader size="large" /><span>Reading Dridh…</span></div>
        </Match>
        <Match when={live.error()?.code === "WORKSPACE_NOT_FOUND"}>
          <SetUpProject env={props.env} project={project()} done={live.refresh} />
        </Match>
        <Match when={!live.state() && live.error()}>
          <div class="dridh-pad"><Problem error={live.error()!} /></div>
        </Match>
        <Match when={open() === "journeys" && live.state()?.documents?.use_cases}>
          <JourneysView env={props.env} project={project()} state={live.state()} onBack={() => setOpen(undefined)}
            onDocument={(useCase) => openDocument("use_cases", useCase)} />
        </Match>
        <Match when={open() && live.state()?.documents?.[open()!]}>
          <DocumentView env={props.env} project={project()} stage={open()!} state={live.state()} screen={props.screen} focus={focus()}
            onBack={() => setOpen(undefined)} refresh={live.refresh} onJourneys={() => setOpen("journeys")} />
        </Match>
        <Match when={live.state()}>
          <Overview env={props.env} project={project()} state={live.state()} refresh={live.refresh} onOpen={(stage) => openDocument(stage)} onJourneys={() => setOpen("journeys")}
            onResearch={() => props.env.ctx.layout.open(`${props.env.ctx.id}:${RESEARCH_TAB}`, props.session)} />
        </Match>
      </Switch>
    </div>
  )
}

/** The stages where discovery is what a person is waiting on: the status card shows in full. */
const EARLY_STAGES = new Set(["INITIALISED", "CODEBASE_INDEXING", "IDEATION", "USE_CASE_REVIEW"])

function Overview(props: { env: Env; project: string; state: Json; refresh: () => Promise<void>; onOpen: (stage: string) => void; onJourneys: () => void; onResearch: () => void }) {
  const ui = props.env.ctx.ui
  const feature = () => props.state.feature
  const timeline = (): Json[] => props.state.timeline ?? []
  const current = () => Math.max(0, timeline().findIndex((step) => step.state === "current"))
  const action = () => props.state.human_action
  const docs = () => DOCUMENTS.filter((d) => props.state.documents?.[d.key]).map((d) => ({ ...d, doc: props.state.documents[d.key] }))
  return (
    <div class="dridh-pad dridh-stack">
      <header class="dridh-head">
        <StatusBadges env={props.env} project={props.project} state={props.state} refresh={props.refresh} />
        <div class="dridh-eyebrow">Dridh</div>
        <h1 class="dridh-title">{feature()?.name ?? "No feature yet"}</h1>
        <Show when={feature()}>
          <p class="dridh-muted">{feature().stage_label} · stage {current() + 1} of {timeline().length}</p>
        </Show>
      </header>

      <Show when={props.state.status}>
        <StatusRow env={props.env} project={props.project} status={props.state.status} refresh={props.refresh} />
      </Show>

      <Show when={props.state.reload_needed}>
        <div class="dridh-callout dridh-callout--attention" role="alert">Dridh was updated: /reload (or restart OpenCode) to use the new panel.</div>
      </Show>

      <Show when={timeline().length}>
        <ol class="dridh-track" aria-label="Feature stages">
          <For each={timeline()}>
            {(step) => <li class={`dridh-track__step dridh-track__step--${step.state}`} title={`${step.label}: ${step.state === "done" ? "done" : step.state === "current" ? "now" : "to do"}`} />}
          </For>
        </ol>
      </Show>

      <Show when={action()}>
        <section class={`dridh-next ${STAGES_WITH_DOCUMENT_ACTION.has(action().kind) ? "dridh-next--you" : ""}`}>
          <div class="dridh-eyebrow">{STAGES_WITH_DOCUMENT_ACTION.has(action().kind) ? "Your turn" : "Next step"}</div>
          <p>{action().text}</p>
          <Show when={STAGES_WITH_DOCUMENT_ACTION.has(action().kind) && action().stage_key}>
            <div><ui.Button variant="contrast" icon="file-document" onClick={() => props.onOpen(action().stage_key)}>
              Review the {DOCUMENTS.find((d) => d.key === action().stage_key)?.noun ?? "document"}
            </ui.Button></div>
          </Show>
        </section>
      </Show>

      <Show when={!feature() || EARLY_STAGES.has(feature().stage)}>
        <StatusCard env={props.env} project={props.project} state={props.state} refresh={props.refresh} />
      </Show>


      <section class="dridh-stack dridh-stack--tight">
        <h2 class="dridh-h2">Documents</h2>
        <Show when={docs().length} fallback={<p class="dridh-muted">No documents yet. They appear here as the agents write them.</p>}>
          <For each={docs()}>
            {(item) => (
              <div class="dridh-doc-card">
                <button type="button" class="dridh-doc-card__main" onClick={() => props.onOpen(item.key)} title={`Read the ${item.noun}`}>
                  <span class="dridh-doc-card__icon"><ui.Icon name="file-document" /></span>
                  <span class="dridh-doc-card__body">
                    <span class="dridh-doc-card__title">{item.doc.label}</span>
                    <span class="dridh-mono dridh-muted">{String(item.doc.document ?? "").split("/").at(-1)}</span>
                    <Show when={item.doc.review?.status === "OPEN" && item.doc.review.total}>
                      <Meter done={item.doc.review.ticked} total={item.doc.review.total} />
                    </Show>
                  </span>
                </button>
                <Show when={item.key === "use_cases"}>
                  <ui.Tooltip value="Every use case as one tree of user journeys">
                    <ui.Button variant="neutral" size="small" icon="eye" onClick={props.onJourneys}>Visualise</ui.Button>
                  </ui.Tooltip>
                </Show>
                <Pill status={documentStatus(item.doc)} env={props.env} />
              </div>
            )}
          </For>
          <Show when={props.state.documents?.use_cases?.document}>
            <button type="button" class="dridh-doc-card dridh-doc-card--link" onClick={props.onJourneys}>
              <span class="dridh-doc-card__icon dridh-doc-card__icon--journeys"><ui.Icon name="file-tree" /></span>
              <span class="dridh-doc-card__body">
                <span class="dridh-doc-card__title">Use case journeys</span>
                <span class="dridh-muted dridh-small">Every use case as one tree: success steps and the branches off each step</span>
              </span>
              <ui.Icon name="chevron-right" size="small" />
            </button>
          </Show>
        </Show>
      </section>

      {/* below the documents, so what they lead to follows them (and the cards above keep their places) */}
      <Show when={(props.state.runs ?? []).length || props.state.automation_control}>
        <ExecutionCard env={props.env} project={props.project} state={props.state} refresh={props.refresh} />
      </Show>

      <ResearchSummary env={props.env} state={props.state} onResearch={props.onResearch} />

      <DocumentTree env={props.env} project={props.project} state={props.state} onOpen={props.onOpen} />

      <Show when={props.state.delivery}>
        <Delivery env={props.env} project={props.project} delivery={props.state.delivery} />
      </Show>

      <Show when={props.state.engineering}>
        <Engineering env={props.env} project={props.project} engineering={props.state.engineering} />
      </Show>

      <Show when={props.state.automation && (props.state.automation.mode !== "manual" || props.state.automation.open > 0)}>
        <Automation automation={props.state.automation} />
      </Show>

      <Show when={props.state.jev && (props.state.jev.needs_choice || props.state.jev.configured || props.state.jev.providers.length > 1)}>
        <Evaluator env={props.env} project={props.project} jev={props.state.jev} refresh={props.refresh} />
      </Show>

      <Repositories env={props.env} project={props.project} />
    </div>
  )
}

/** A project Dridh does not know yet: one question (new or existing, never guessed), then the workspace is created. */
function SetUpProject(props: { env: Env; project: string; done: () => Promise<void> }) {
  const { ctx, desk } = props.env
  const ui = ctx.ui
  const [busy, setBusy] = createSignal<string>()
  const [error, setError] = createSignal<Failure>()
  const choose = async (mode: "new" | "existing") => {
    setBusy(mode)
    setError(undefined)
    const reply = readReply(await desk.record({ project: props.project, args: ["init", "--mode", mode] }).catch((e: unknown) => failure(e)))
    setBusy(undefined)
    if (!reply.ok) return setError(reply.error)
    ctx.toast.show({ title: "Dridh is set up", variant: "success",
      description: mode === "existing" ? "Next the code is indexed: ask the Dridh Coordinator, or type /dridh-index in the terminal." : "Select Dridh/Coordinator and describe what you want to build." })
    await props.done()
  }
  return (
    <div class="dridh-empty">
      <div class="dridh-eyebrow">Dridh</div>
      <h1 class="dridh-title">Set up Dridh in this project</h1>
      <p class="dridh-muted">Is this a new codebase or an existing repository? Dridh asks rather than guesses: an existing one is indexed first.</p>
      <Show when={error()}><Problem error={error()!} /></Show>
      <div class="dridh-status__line">
        <ui.Button variant="contrast" busy={busy() === "new"} disabled={Boolean(busy())} onClick={() => void choose("new")}>New codebase</ui.Button>
        <ui.Button variant="neutral" busy={busy() === "existing"} disabled={Boolean(busy())} onClick={() => void choose("existing")}>Existing repository</ui.Button>
      </div>
      <p class="dridh-muted dridh-small">Or select Dridh/Coordinator and say anything: it asks the same question.</p>
    </div>
  )
}

/** Where Dridh stands, in the header's corner: it floats over the header, so it moves nothing. A click opens the details. */
function StatusBadges(props: { env: Env; project: string; state: Json; refresh: () => Promise<void> }) {
  const { ctx } = props.env
  const ui = ctx.ui
  const problems = () => (props.state.health?.problems ?? []).length
  const open = () => ctx.dialogs.open((dialog) => (
    <ui.Dialog title="Dridh status" description="Is Dridh ready, is it working, and where discovery stands." size="fit"
      footer={<ui.Button variant="ghost" onClick={() => dialog.close()}>Close</ui.Button>}>
      <div class="dridh-dialog"><StatusCard env={props.env} project={props.project} state={props.state} refresh={props.refresh} /></div>
    </ui.Dialog>
  ))
  return (
    <div class="dridh-badges">
      <Show when={props.state.activity?.state === "working"}>
        <span class="dridh-pill dridh-pill--success" role="status"><ui.Loader size="small" /> Working</span>
      </Show>
      <Show when={props.state.health}>
        <button type="button" class="dridh-badge-button" onClick={open} title="Dridh status: health, activity and discovery">
          <span class={`dridh-pill dridh-pill--${problems() ? "attention" : "success"}`}>{problems() ? `${problems()} need${problems() === 1 ? "s" : ""} attention` : "Ready"}</span>
        </button>
      </Show>
    </div>
  )
}

/** Is Dridh active, is it ready, where discovery stands, and when the Ideator starts. The answer to "what is Dridh doing?". */
function StatusCard(props: { env: Env; project: string; state: Json; refresh: () => Promise<void> }) {
  const { ctx, desk } = props.env
  const ui = ctx.ui
  const [full, setFull] = createSignal<Json>()
  const [checking, setChecking] = createSignal(false)
  const activity = () => props.state.activity
  const health = () => full() ?? props.state.health
  const found = () => props.state.discovery
  const trigger = () => props.state.trigger
  // Jev and Docker are in the status row at the top, with their fix: not repeated here.
  const problems = (): Json[] => (health()?.checks ?? []).filter((x: Json) => (x.state === "warn" || x.state === "fail") && !["jev", "docker"].includes(x.id))
  const ago = (s: number) => (s < 5 ? "just now" : s < 90 ? `${Math.round(s)} s ago` : s < 5400 ? `${Math.round(s / 60)} min ago` : `${Math.round(s / 3600)} h ago`)
  const check = async () => {
    setChecking(true)
    const reply = readReply<Json>(await desk.read({ project: props.project, args: ["ui", "health", "--live"] }).catch((e: unknown) => failure(e)))
    setChecking(false)
    if (reply.ok) setFull(reply.data); else ctx.toast.show({ title: "Health check failed", description: reply.error.message, variant: "error" })
  }
  const start = () => ctx.dialogs.open((dialog) => (
    <StartDialog env={props.env} project={props.project} start={trigger().start} close={() => dialog.close()} done={props.refresh} />
  ))
  return (
    <section class="dridh-card dridh-status" aria-labelledby="dridh-status">
      <div class="dridh-card__head">
        <h2 class="dridh-h2" id="dridh-status">Dridh</h2>
        <ui.Button variant="ghost" size="small" busy={checking()} onClick={() => void check()}>Check again</ui.Button>
      </div>
      <Show when={activity() && (activity().state === "working" || activity().state === "idle")}>
        <div class="dridh-status__line" role="status">
          <Show when={activity().state === "working"} fallback={<span class="dridh-pill dridh-pill--neutral">Idle</span>}>
            <span class="dridh-pill dridh-pill--success"><ui.Loader size="small" /> Working</span>
          </Show>
          <span class="dridh-muted dridh-small">{activity().label ? `${activity().label} · ` : ""}{ago(activity().seconds_ago)}</span>
        </div>
      </Show>
      <Show when={health()}>
        <Show when={problems().length} fallback={<p class="dridh-small"><span class="dridh-pill dridh-pill--success">Ready</span> <span class="dridh-muted">Nothing needs attention{full()?.live ? " (Jev tested just now)" : ""}.</span></p>}>
          <div class="dridh-callout dridh-callout--attention" role="alert">
            <strong>{health().summary}</strong>
            <ul class="dridh-health">
              <For each={problems()}>
                {(x: Json) => <li><span>{x.label}: {x.detail}</span><Show when={x.fix}><span class="dridh-muted dridh-small"> → {x.fix}</span></Show></li>}
              </For>
            </ul>
          </div>
        </Show>
      </Show>
      <Show when={found()}>
        <div class="dridh-status__line"><strong class="dridh-small">Discovery</strong><span class="dridh-muted dridh-small">{found().answered} of {found().total} topics{found().next_label ? ` · next: ${found().next_label}` : ""}</span></div>
        <Meter done={found().answered} total={found().total} unit="answered" />
        <div class="dridh-topics" aria-label="Discovery topics">
          <For each={found().topics}>{(t: Json) => <span class={`dridh-topic dridh-topic--${t.state}`}>{t.label}</span>}</For>
        </div>
      </Show>
      <Show when={trigger()?.text}><p class="dridh-muted dridh-small">{trigger().text}</p></Show>
      <Show when={trigger()?.start?.available}>
        <div><ui.Button variant="contrast" icon="plus" onClick={start}>{trigger().start.kind === "feature" ? "Start a feature" : "Start discovery"}</ui.Button></div>
      </Show>
      <Show when={trigger()?.start && !trigger().start.available && trigger().start.blocked}>
        <p class="dridh-small dridh-repo__reason">{trigger().start.blocked}</p>
      </Show>
    </section>
  )
}

/** The side-panel tab for research (revision 33), "Dridh - Research", beside "Dridh - Feature". */
export const RESEARCH_TAB = "research"

/** The Dridh tab's one line about research: how many sessions and what waits for the person, and a button to the tab. */
function ResearchSummary(props: { env: Env; state: Json; onResearch: () => void }) {
  const ui = props.env.ctx.ui
  const sessions = (): Json[] => props.state.research?.sessions ?? []
  const waiting = () => sessions().filter((s) => s.state === "IN_REVIEW").length
  const paused = () => sessions().filter((s) => s.state === "PAUSED").length
  const line = () => sessions().length
    ? [`${sessions().length} session${sessions().length === 1 ? "" : "s"}`, waiting() ? `${waiting()} dossier${waiting() === 1 ? "" : "s"} waiting for you` : "", paused() ? `${paused()} paused` : ""].filter(Boolean).join(" · ")
    : "No research yet"
  return (
    <section class="dridh-status__line" aria-label="Research">
      <strong class="dridh-small">Research</strong>
      <span class="dridh-muted dridh-small">{line()}</span>
      <ui.Button variant="ghost" size="small" icon="file-document" onClick={props.onResearch}>Open Dridh - Research</ui.Button>
    </section>
  )
}

/** The Research tab (RESEARCH.md §8.4, revision 33): research is its own lifecycle, not a stage of a feature, so its
 *  sessions, dossiers and decisions have their own tab, with or without a feature. */
export function ResearchPanel(props: { env: Env; session: MountedSession; screen: SessionScreen }) {
  const ui = props.env.ctx.ui
  const project = () => props.session.directory
  const live = useDridhState(props.env, project)
  return (
    <div class="dridh">
      <Switch>
        <Match when={live.loading() && !live.state()}>
          <div class="dridh-center"><ui.Loader size="large" /><span>Reading Dridh…</span></div>
        </Match>
        <Match when={live.error()?.code === "WORKSPACE_NOT_FOUND"}>
          <div class="dridh-pad"><p class="dridh-muted">Set up Dridh for this project in the Dridh - Feature tab first.</p></div>
        </Match>
        <Match when={!live.state() && live.error()}>
          <div class="dridh-pad"><Problem error={live.error()!} /></div>
        </Match>
        <Match when={live.state()}>
          <ResearchTab env={props.env} project={project()} state={live.state()} refresh={live.refresh} screen={props.screen} />
        </Match>
      </Switch>
    </div>
  )
}

/** Raise one paused session's limit: the new number, then Dridh's own typed confirmation in the helper terminal. */
function RaiseBudgetDialog(props: { env: Env; project: string; session: Json; close: () => void; done: () => Promise<void> }) {
  const ui = props.env.ctx.ui
  const current = () => props.session.budget?.total_tokens?.limit ?? ""
  const [tokens, setTokens] = createSignal(String(current()))
  const [typed, setTyped] = createSignal(false)
  const value = () => Number(String(tokens()).replace(/[^0-9]/g, ""))
  const raise = () => {
    const limit = value()
    if (!limit || !props.session.session_id) return
    setTyped(true)
  }
  return (
    <Switch>
      <Match when={typed()}>
        <TypedDecisionDialog env={props.env} project={props.project} args={["research", "budget", props.session.session_id, "--max-total-tokens", String(value())]}
          title={`Raise ${props.session.session_id}'s token limit`} action="Raise it" done="The limit was raised"
          description="Only a person can raise a session's budget; it is recorded under your name, and Resume continues the same session afterwards."
          close={props.close} />
      </Match>
      <Match when={!typed()}>
        <ui.Dialog title={`Raise ${props.session.session_id}'s token limit`} description={`It was created with ${current() || "its own"} tokens and keeps that limit: editing dridh.yaml does not change an existing session.`} size="fit"
          footer={<><ui.Button variant="ghost" onClick={props.close}>Cancel</ui.Button>
            <ui.Button variant="contrast" disabled={!value() || value() <= Number(current() || 0)} onClick={raise}>Continue</ui.Button></>}>
          <label class="dridh-field"><span class="dridh-field__label">New token limit</span>
            <ui.TextInput value={tokens()} onInput={setTokens} label="New token limit" placeholder="8000000" size="large" class="dridh-wide dridh-mono" autofocus /></label>
          <p class="dridh-muted dridh-small">It can only be raised, never lowered. A reason is asked with the confirmation.</p>
        </ui.Dialog>
      </Match>
    </Switch>
  )
}


function ResearchTab(props: { env: Env; project: string; state: Json; refresh: () => Promise<void>; screen?: SessionScreen }) {
  const { ctx } = props.env
  const ui = ctx.ui
  const sessions = (): Json[] => props.state.research?.sessions ?? []
  const dossiers = () => sessions().filter((s) => s.dossier)
  // A session opens in this tab, the whole side panel (items 11 and 16): its live page, and its dossier in the same space.
  const [opened, setOpened] = createSignal<{ session: string; reader?: boolean; fromList?: boolean }>()
  const read = (session: string, fromList = true) => setOpened({ session, reader: true, fromList })
  // Escape steps back one level, to where the person came from (the dossier read from the list returns to the list),
  // and is left to a dialog while one is open (a decision's dialog closes first).
  const onKey = (e: KeyboardEvent) => {
    const at = opened()
    if (e.key !== "Escape" || !at || document.querySelector('[role="dialog"]')) return
    e.stopPropagation()
    setOpened(at.reader && !at.fromList ? { session: at.session } : undefined)
  }
  document.addEventListener("keydown", onKey)
  onCleanup(() => document.removeEventListener("keydown", onKey))
  return (
    <Switch>
      <Match when={opened()?.reader}>
        <ResearchReader env={props.env} project={props.project} session={opened()!.session} inline close={() => setOpened({ session: opened()!.session })} />
      </Match>
      <Match when={opened()}>
        <ResearchSessionView env={props.env} project={props.project} session={opened()!.session} stamp={props.state.research?.stamp} screen={props.screen}
          back={() => setOpened(undefined)} read={() => read(opened()!.session, false)} refresh={props.refresh} />
      </Match>
      <Match when={!opened()}>
    <div class="dridh-pad dridh-stack">
      <header class="dridh-head">
        <div class="dridh-eyebrow">Dridh</div>
        <h1 class="dridh-title">Research</h1>
        <p class="dridh-muted">Evidence first, decisions second. Research is its own lifecycle, with or without a feature.</p>
      </header>
      <div><ui.Button variant="contrast" icon="plus" onClick={() => ctx.dialogs.open((dialog) => (
        <ResearchStartDialog env={props.env} project={props.project} close={() => dialog.close()} done={props.refresh} />
      ))}>Start research</ui.Button></div>
      <section class="dridh-stack dridh-stack--tight" aria-labelledby="dridh-research-sessions">
        <h2 class="dridh-h2" id="dridh-research-sessions">Sessions</h2>
        <Show when={props.state.research?.error}><p class="dridh-small dridh-repo__reason">Research could not be read: {String(props.state.research.error)}. Try again in a moment.</p></Show>
        <Show when={sessions().length} fallback={<Show when={!props.state.research?.error}><p class="dridh-muted">No research yet. Start research, or ask the Coordinator: it suggests research when a question needs evidence.</p></Show>}>
          <For each={sessions()}>
            {(r: Json) => <ResearchCard env={props.env} project={props.project} session={r} refresh={props.refresh} open={() => setOpened({ session: r.session_id })} />}
          </For>
        </Show>
      </section>
      <section class="dridh-stack dridh-stack--tight" aria-labelledby="dridh-research-dossiers">
        <h2 class="dridh-h2" id="dridh-research-dossiers">Dossiers</h2>
        <Show when={dossiers().length} fallback={<p class="dridh-muted">No dossier yet. A dossier appears when the Researcher has generated one for your decision.</p>}>
          <div class="dridh-tree-card" role="list" aria-label="Research dossiers">
            <For each={dossiers()}>
              {(r: Json) => (
                <button type="button" role="listitem" class="dridh-tree__row" onClick={() => read(r.session_id)} title={`Read the dossier of ${r.session_id}`}>
                  <ui.Icon name="file-document" size="small" />
                  <span class="dridh-mono dridh-tree__name">{String(r.folder).split("/").at(-1)}/</span>
                  <span class="dridh-muted">{r.session_id} · revision {r.dossier.revision}</span>
                  <span class={`dridh-tree__status dridh-tree__status--${r.dossier.stale ? "attention" : r.dossier.status === "APPROVED" ? "success" : r.dossier.status === "REJECTED" ? "danger" : "attention"}`}>
                    {String(r.dossier.status).replace("_", " ").toLowerCase()}{r.dossier.stale ? " · stale" : ""}</span>
                </button>
              )}
            </For>
          </div>
        </Show>
      </section>
    </div>
      </Match>
    </Switch>
  )
}

/** One research session as it happens (RESEARCH-GAPS.md items 6, 11, 12, 15), the same as the terminal panel shows it:
 *  what needs the person first, with the one action Dridh says answers it; what is happening now; progress by
 *  sub-question; findings with their excerpts; sources; budget; recent activity; files. Reloads when Dridh's stamp moves. */
function ResearchSessionView(props: { env: Env; project: string; session: string; stamp?: string; back: () => void; read: () => void; refresh: () => Promise<void>; screen?: SessionScreen }) {
  const { ctx, desk } = props.env
  const ui = ctx.ui
  const [view, setView] = createSignal<Json>()
  const [error, setError] = createSignal<Failure>()
  const [busy, setBusy] = createSignal<string>()
  const load = async () => {
    const reply = readReply<Json>(await desk.read({ project: props.project, args: ["ui", "research-view", props.session] }).catch((e: unknown) => failure(e)))
    if (reply.ok) { setView(reply.data); setError(undefined) } else setError(reply.error)
  }
  createEffect(on(() => props.stamp, () => void load()))
  const after = async () => { await Promise.all([load(), props.refresh()]) }
  const run = async (action: Json) => {
    if (action.verb === "agree" || action.verb === "change" || action.verb === "cancel") {
      return ctx.dialogs.open((dialog) => <BriefDecisionDialog env={props.env} project={props.project} session={props.session} action={action} view={view()} close={() => dialog.close()} done={after} screen={props.screen} />)
    }
    if (["approve", "request-changes", "reject", "confirm"].includes(action.verb)) {
      return ctx.dialogs.open((dialog) => <ResearchDecisionDialog env={props.env} project={props.project} session={{ session_id: props.session, dossier: view()?.dossier }} verb={action.verb} close={() => dialog.close()} done={after} screen={props.screen} />)
    }
    setBusy(action.verb)
    const reply = readReply<Json>(await desk.record({ project: props.project, args: action.args }).catch((e: unknown) => failure(e)))
    setBusy(undefined)
    if (!reply.ok) return ctx.toast.show({ title: `Could not ${action.verb} ${props.session}`, description: reply.error.message, variant: "error" })
    await after()
  }
  const SYMBOL: Record<string, string> = { answered: "success", "in progress": "attention", "not started": "neutral" }
  return (
    <div class="dridh-pad dridh-stack">
      <div><ui.Button variant="ghost" size="small" icon="arrow-left" onClick={props.back}>All research</ui.Button></div>
      <Show when={error()}><Problem error={error()!} /></Show>
      <Show when={view()} fallback={<Show when={!error()}><ui.Loader size="small" /></Show>}>
        <header class="dridh-head">
          <div class="dridh-eyebrow">Research {props.session} · {view().mode}</div>
          <h1 class="dridh-title">{view().title}</h1>
          <p class="dridh-muted dridh-small">{view().shown_as}{view().stage ? ` · ${view().stage}` : ""}</p>
        </header>
        <For each={view().needs_you ?? []}>
          {(n: Json) => (
            <div class="dridh-callout dridh-callout--attention" role="alert">
              <strong>{n.title}</strong>
              <Show when={n.detail}><span>{n.detail}</span></Show>
              <div class="dridh-actions">
                <ui.Button variant="contrast" size="small" busy={busy() === n.action.verb} disabled={Boolean(n.action.disabled)} onClick={() => void run(n.action)}>{n.action.label}</ui.Button>
                <For each={n.also ?? []}>{(a: Json) => <ui.Button variant="ghost" size="small" onClick={() => void run(a)}>{a.label}</ui.Button>}</For>
              </div>
            </div>
          )}
        </For>
        <p class="dridh-small"><strong>Now:</strong> {view().now}</p>
        <Show when={view().checkpoint}><p class="dridh-small dridh-muted">Latest note: {view().checkpoint.found} <em>Left:</em> {view().checkpoint.left}</p></Show>
        <Show when={view().brief}>
          <details class="dridh-details dridh-small" open={view().state === "BRIEFING"}>
            <summary>Brief, revision {view().brief.revision}</summary>
            <p>{view().brief.restated}</p>
            <p class="dridh-muted">Sources: {(view().brief.sources ?? []).map((x: Json) => `${x.kind}${x.name ? ` (${x.name})` : ""}: ${x.why}`).join("; ")}</p>
            <p class="dridh-muted">Produces: {(view().brief.deliverables ?? []).join("; ")}</p>
            <Show when={(view().brief.scope?.out ?? []).length}><p class="dridh-muted">Out of scope: {view().brief.scope.out.join("; ")}</p></Show>
          </details>
        </Show>
        <section class="dridh-stack dridh-stack--tight" aria-label="Progress">
          <h2 class="dridh-h2">Progress</h2>
          <For each={view().progress ?? []} fallback={<p class="dridh-muted dridh-small">No sub-questions yet.</p>}>
            {(q: Json) => <div class="dridh-status__line"><span class={`dridh-pill dridh-pill--${SYMBOL[q.state] ?? "danger"}`}>{q.id} {q.state}</span><span class="dridh-small">{q.text}</span>
              <Show when={q.findings}><span class="dridh-muted dridh-small">{q.findings} finding{q.findings === 1 ? "" : "s"}</span></Show></div>}
          </For>
        </section>
        <section class="dridh-stack dridh-stack--tight" aria-label="Findings">
          <h2 class="dridh-h2">Findings so far</h2>
          <Show when={(view().findings ?? []).some((g: Json) => g.findings.length)} fallback={<p class="dridh-muted dridh-small">No findings yet.</p>}>
            <For each={view().findings ?? []}>{(g: Json) => <Show when={g.findings.length}>
              <h3 class="dridh-small"><strong>{g.question.id ? `${g.question.id} ` : ""}{g.question.text}</strong></h3>
              <For each={g.findings}>{(f: Json) => (
                <details class="dridh-details dridh-small">
                  <summary><span class="dridh-mono">{f.finding_id}</span> {f.claim} <span class="dridh-muted">({f.sure})</span></summary>
                  <For each={f.cited}>{(e: Json) => <blockquote class="dridh-quote">“{e.text}” <span class="dridh-muted">— {e.url ? <a href={e.url} target="_blank" rel="noreferrer">{e.title ?? e.ref}</a> : e.title ?? e.ref}</span></blockquote>}</For>
                  <Show when={f.reasoning}><p class="dridh-muted">Why: {f.reasoning}</p></Show>
                </details>)}</For>
            </Show>}</For>
          </Show>
        </section>
        <section class="dridh-stack dridh-stack--tight" aria-label="Sources">
          <h2 class="dridh-h2">Sources</h2>
          <For each={view().sources ?? []} fallback={<p class="dridh-muted dridh-small">Nothing captured yet.</p>}>
            {(src: Json) => (
              <details class="dridh-details dridh-small">
                <summary><span class="dridh-mono">{src.evidence_id}</span> {src.url ? <a href={src.url} target="_blank" rel="noreferrer">{src.title}</a> : src.title} <span class="dridh-muted">{src.where}{src.owner ? ` · ${src.owner}` : ""}{src.private ? " · private (your login)" : ""}</span></summary>
                <For each={src.excerpts}>{(e: Json) => <blockquote class="dridh-quote"><span class="dridh-mono">{e.id}</span> “{e.text}”</blockquote>}</For>
                <Show when={src.kind === "web" && !src.owner && src.domain}>
                  <ui.Button variant="ghost" size="small" onClick={() => ctx.dialogs.open((dialog) => <OwnerDialog env={props.env} project={props.project} domain={src.domain} close={() => dialog.close()} done={after} />)}>Record who owns {src.domain}…</ui.Button>
                </Show>
              </details>)}
          </For>
          <For each={view().searches ?? []}>{(q: Json) => <p class="dridh-muted dridh-small">{q.discovery_id} searched “{q.query}” · {q.results} results{q.warning ? ` · ${q.warning}` : ""}</p>}</For>
        </section>
        <section class="dridh-stack dridh-stack--tight" aria-label="Budget">
          <h2 class="dridh-h2">Budget</h2>
          <For each={(view().budget ?? []).filter((b: Json) => b.limit != null)}>{(b: Json) => b.text ? <span class="dridh-muted dridh-small">{b.text}</span> : <Meter done={Math.min(Number(b.used), Number(b.limit))} total={Number(b.limit)} unit={b.label} />}</For>
        </section>
        <section class="dridh-stack dridh-stack--tight" aria-label="Activity">
          <h2 class="dridh-h2">Recent activity</h2>
          <ul class="dridh-small dridh-list">
            <For each={view().activity ?? []} fallback={<li class="dridh-muted">Nothing yet.</li>}>{(a: Json) => <li><span class="dridh-muted dridh-mono">{String(a.at).slice(11, 16)}</span> {a.text}</li>}</For>
          </ul>
        </section>
        <section class="dridh-stack dridh-stack--tight" aria-label="Files">
          <h2 class="dridh-h2">Files</h2>
          <For each={view().files ?? []} fallback={<p class="dridh-muted dridh-small">No files yet: the dossier and the report appear here when written.</p>}>
            {(f: Json) => <div class="dridh-status__line"><span class="dridh-mono dridh-small">{f.path}</span>
              <Show when={f.kind !== "file"}><ui.Button variant="ghost" size="small" onClick={props.read}>Open</ui.Button></Show></div>}
          </For>
        </section>
        <div class="dridh-actions">
          <Show when={(view().controls ?? []).includes("stop")}><ui.Button variant="ghost" size="small" busy={busy() === "stop"} onClick={() => void run({ verb: "stop", args: ["research", "stop", props.session] })}>Stop</ui.Button></Show>
          <Show when={(view().controls ?? []).includes("change") && view().state !== "BRIEFING"}><ui.Button variant="ghost" size="small" onClick={() => void run({ verb: "change", args: ["research", "change", props.session] })}>Change the brief…</ui.Button></Show>
          <Show when={view().dossier}><ui.Button variant="ghost" size="small" icon="file-document" onClick={props.read}>{(view().files ?? []).some((f: Json) => f.kind === "report") ? "Read the report" : "Read the dossier"}</ui.Button></Show>
          <Show when={view().dossier?.status === "APPROVED"}><ui.Button variant="ghost" size="small" onClick={() => ctx.dialogs.open((dialog) => <AcceptDialog env={props.env} project={props.project} session={props.session} view={view()} close={() => dialog.close()} done={after} />)}>Accept findings for a feature…</ui.Button></Show>
        </div>
      </Show>
    </div>
  )
}

/** Who owns a publisher's domain, as the person states it: two web sources corroborate only when their owners differ. */
function OwnerDialog(props: { env: Env; project: string; domain: string; close: () => void; done: () => Promise<void> }) {
  const { ctx, desk } = props.env
  const ui = ctx.ui
  const [owner, setOwner] = createSignal("")
  const [busy, setBusy] = createSignal(false)
  const [error, setError] = createSignal<Failure>()
  const save = async () => {
    if (!owner().trim()) return
    setBusy(true)
    const reply = readReply<Json>(await desk.record({ project: props.project, args: ["research", "owner", props.domain, owner().trim(), "--basis", "person"] }).catch((e: unknown) => failure(e)))
    setBusy(false)
    if (!reply.ok) return setError(reply.error)
    await props.done()
    props.close()
  }
  return (
    <ui.Dialog title={`Who owns ${props.domain}?`} description="Recorded as your statement. Two web sources count as independent only when different organisations own them." size="fit"
      footer={<><ui.Button variant="ghost" onClick={props.close}>Cancel</ui.Button><ui.Button variant="contrast" busy={busy()} disabled={!owner().trim()} onClick={() => void save()}>Record</ui.Button></>}>
      <div class="dridh-dialog">
        <Show when={error()}><Problem error={error()!} /></Show>
        <label class="dridh-field"><span class="dridh-field__label">Organisation</span>
          <ui.TextInput value={owner()} onInput={setOwner} onSubmit={() => void save()} label="Organisation" placeholder="The company that owns the site" size="large" class="dridh-wide" autofocus /></label>
      </div>
    </ui.Dialog>
  )
}

/** Accept findings of an approved dossier for a feature: the Ideator and Technical Designer may use them as proposed
 *  context, which the person still confirms answer by answer. */
function AcceptDialog(props: { env: Env; project: string; session: string; view: Json; close: () => void; done: () => Promise<void> }) {
  const { ctx, desk, reviewer } = props.env
  const ui = ctx.ui
  const all = (): Json[] => (props.view?.findings ?? []).flatMap((g: Json) => g.findings)
  const [chosen, setChosen] = createSignal<string[]>([])
  const [name, setName] = createSignal(reviewer.value?.name ?? "")
  const [busy, setBusy] = createSignal(false)
  const [error, setError] = createSignal<Failure>()
  const toggle = (id: string) => setChosen(chosen().includes(id) ? chosen().filter((x) => x !== id) : [...chosen(), id])
  const save = async () => {
    if (!chosen().length || !name().trim()) return
    reviewer.set({ name: name().trim() })
    setBusy(true)
    const reply = readReply<Json>(await desk.begin({ project: props.project, args: ["research", "accept", props.session, ...chosen(), "--reviewer", name().trim()] }).catch((e: unknown) => failure(e)))
    setBusy(false)
    if (!reply.ok) return setError(reply.error)
    if (reply.data?.id) { void desk.cancel(reply.data.id); return setError({ message: "Dridh asked for a confirmation this dialog does not offer." }) }
    ctx.toast.show({ title: `Research ${props.session}`, description: `${chosen().length} finding(s) accepted for a feature.`, variant: "success" })
    await props.done()
    props.close()
  }
  return (
    <ui.Dialog title={`Accept findings of ${props.session}`} description="Accepted findings become proposed context for a feature; you still confirm each answer there." size="fit"
      footer={<><ui.Button variant="ghost" onClick={props.close}>Cancel</ui.Button><ui.Button variant="contrast" busy={busy()} disabled={!chosen().length || !name().trim()} onClick={() => void save()}>Accept {chosen().length || ""}</ui.Button></>}>
      <div class="dridh-dialog">
        <Show when={error()}><Problem error={error()!} /></Show>
        <ul class="dridh-list">
          <For each={all()}>{(f: Json) => <li><label class="dridh-small"><input type="checkbox" checked={chosen().includes(f.finding_id)} onChange={() => toggle(f.finding_id)} /> <span class="dridh-mono">{f.finding_id}</span> {f.claim}</label></li>}</For>
        </ul>
        <label class="dridh-field"><span class="dridh-field__label">Your name</span>
          <ui.TextInput value={name()} onInput={setName} label="Your name" placeholder="Recorded with the acceptance" size="large" class="dridh-wide" /></label>
      </div>
    </ui.Dialog>
  )
}

/** Agree the research brief, ask for changes (with what to change), or cancel before anything is gathered. One action,
 *  recorded with the person's name; not a typed confirmation, because it decides nothing irreversible. */
function BriefDecisionDialog(props: { env: Env; project: string; session: string; action: Json; view: Json; close: () => void; done: () => Promise<void>; screen?: SessionScreen }) {
  const { ctx, desk, reviewer } = props.env
  const ui = ctx.ui
  const [name, setName] = createSignal(reviewer.value?.name ?? "")
  const [note, setNote] = createSignal("")
  const [busy, setBusy] = createSignal(false)
  const [error, setError] = createSignal<Failure>()
  const verb = () => String(props.action.verb)
  const TITLE: Record<string, string> = { agree: "Start research", change: "Change the brief", cancel: "Cancel this research" }
  const go = async () => {
    const who = name().trim()
    if (!who || (verb() === "change" && !note().trim())) return
    reviewer.set({ name: who })
    setBusy(true)
    const revision = props.view?.brief?.revision && verb() !== "cancel" ? ["--revision", String(props.view.brief.revision)] : []
    const args = ["research", verb(), props.session, ...revision, "--by", who, "--from", "DESKTOP", ...(verb() === "change" ? ["--note", note().trim()] : [])]
    const reply = readReply<Json>(await desk.record({ project: props.project, args }).catch((e: unknown) => failure(e)))
    setBusy(false)
    if (!reply.ok) return setError(reply.error)
    // The Researcher's turn ended when it proposed the brief: the conversation is what starts it again. The message
    // goes into the message box for the person to send, as Request changes does; nothing is sent for them.
    const revisionShown = props.view?.brief?.revision
    const handover = verb() === "agree"
      ? `The brief for ${props.session}${revisionShown ? ` (revision ${revisionShown})` : ""} is agreed. Hand it to the Researcher to start the research.`
      : verb() === "change" ? `I asked for a change to the brief of ${props.session}: ${note().trim()}\n\nHave the Researcher propose a revised brief.` : ""
    if (handover && props.screen) {
      props.screen.composer.setText(handover)
      props.screen.composer.focus()
    }
    ctx.toast.show({ title: `Research ${props.session}`, description: verb() === "agree"
      ? (props.screen ? "Agreed. Press Enter to send the message in the box: the Researcher then starts gathering evidence." : "Agreed. Tell the Coordinator to continue: the Researcher then starts gathering evidence.")
      : verb() === "change" ? (props.screen ? "Asked. Press Enter to send the note in the box to the Researcher." : "Asked. Tell the Coordinator to continue.") : "Cancelled.", variant: "success" })
    await props.done()
    props.close()
  }
  return (
    <ui.Dialog title={`${TITLE[verb()] ?? verb()} · ${props.session}`} description={verb() === "agree" ? "The Researcher starts gathering evidence for this brief." : verb() === "change" ? "The Researcher reads your note and proposes a revised brief." : "The session closes. Nothing was gathered yet."} size="fit"
      footer={<><ui.Button variant="ghost" onClick={props.close}>Back</ui.Button>
        <ui.Button variant="contrast" busy={busy()} disabled={!name().trim() || (verb() === "change" && !note().trim())} onClick={() => void go()}>{TITLE[verb()] ?? "Continue"}</ui.Button></>}>
      <div class="dridh-dialog">
        <Show when={error()}><Problem error={error()!} /></Show>
        <Show when={verb() === "agree" && props.view?.brief}>
          <ol class="dridh-small">
            <For each={props.view.brief.questions ?? []}>{(q: Json) => <li><span class="dridh-mono">{q.id}</span> {q.text}</li>}</For>
          </ol>
        </Show>
        <label class="dridh-field">
          <span class="dridh-field__label">Your name</span>
          <ui.TextInput value={name()} onInput={setName} onSubmit={() => void go()} label="Your name" placeholder="Recorded with the decision" size="large" class="dridh-wide" autofocus />
        </label>
        <Show when={verb() === "change"}>
          <label class="dridh-field">
            <span class="dridh-field__label">What should change?</span>
            <ui.TextInput value={note()} onInput={setNote} onSubmit={() => void go()} label="What to change" placeholder="Add, drop or reorder sub-questions, change the scope or the sources" size="large" class="dridh-wide" />
          </label>
        </Show>
      </div>
    </ui.Dialog>
  )
}

/** The feature's execution run and its automation, paused and resumed as research is (from the review of the panels:
 *  a run could not be paused and continued, and no panel offered it): a short badge, one plain sentence, what to do
 *  next, and only the controls the state allows. Resume drives the run in a background process; stop is final, so it
 *  asks first. */
function ExecutionCard(props: { env: Env; project: string; state: Json; refresh: () => Promise<void> }) {
  const { ctx, desk } = props.env
  const ui = ctx.ui
  const [busy, setBusy] = createSignal<string>()
  const run = (): Json | undefined => (props.state.runs ?? []).at(-1)
  const auto = (): Json | undefined => props.state.automation_control
  const tone = (r: Json) => (r.status === "RUNNING" ? "success" : r.status === "PAUSED" ? "attention" : r.status === "FAILED" ? "danger" : "neutral")
  const act = async (what: string, args: string[], done: string) => {
    setBusy(what)
    const reply = readReply<Json>(await desk.record({ project: props.project, args }).catch((e: unknown) => failure(e)))
    setBusy(undefined)
    if (!reply.ok) return ctx.toast.show({ title: "Nothing was changed", description: reply.error.message, variant: "error" })
    ctx.toast.show({ title: done, variant: "success" })
    await props.refresh()
  }
  const confirmThen = (title: string, description: string, label: string, go: () => void) => ctx.dialogs.open((dialog) => (
    <ui.Dialog title={title} description={description} size="fit"
      footer={<><ui.Button variant="ghost" onClick={() => dialog.close()}>Keep it</ui.Button>
        <ui.Button variant="contrast" onClick={() => { dialog.close(); go() }}>{label}</ui.Button></>} />
  ))
  const has = (thing: Json | undefined, control: string) => (thing?.controls ?? []).includes(control)
  return (
    <section class="dridh-stack dridh-stack--tight" aria-labelledby="dridh-execution">
      <h2 class="dridh-h2" id="dridh-execution">Execution</h2>
      <Show when={run()}>{(r) => (
        <div class="dridh-research" role="group" aria-label={`Run ${r().id.slice(0, 8)}`}>
          <div class="dridh-status__line">
            <strong class="dridh-small">Run {r().id.slice(0, 8)}</strong>
            <span class={`dridh-pill dridh-pill--${tone(r())}`}>{r().badge ?? r().status}</span>
            <Show when={(r().lots ?? []).length}><span class="dridh-muted dridh-small">{r().lots.length} lot{r().lots.length === 1 ? "" : "s"}</span></Show>
          </div>
          <Show when={r().explanation}><p class="dridh-small"><strong>{r().explanation}</strong></p></Show>
          <Show when={r().next}><p class="dridh-small">{r().next}</p></Show>
          <div class="dridh-actions">
            <Show when={has(r(), "pause")}><ui.Button variant="ghost" size="small" busy={busy() === "pause"}
              onClick={() => void act("pause", ["execute", "pause", r().id], `Run ${r().id.slice(0, 8)} paused: its agents stop within seconds`)}>Pause</ui.Button></Show>
            <Show when={has(r(), "resume")}><ui.Button variant="contrast" size="small" busy={busy() === "resume"}
              onClick={() => void act("resume", ["execute", "resume", r().id, "--background"], `Run ${r().id.slice(0, 8)} resumed`)}>Resume</ui.Button></Show>
            <Show when={has(r(), "stop")}><ui.Button variant="ghost" size="small" busy={busy() === "stop"}
              onClick={() => confirmThen(`Stop run ${r().id.slice(0, 8)} for good?`, "It cannot be resumed. Its story branches, worktrees and history are kept. To continue later instead, pause it.",
                "Stop it", () => void act("stop", ["execute", "stop", r().id], `Run ${r().id.slice(0, 8)} stopped`))}>Stop…</ui.Button></Show>
          </div>
        </div>
      )}</Show>
      <Show when={auto()}>{(a) => (
        <div class="dridh-research" role="group" aria-label="Automation">
          <div class="dridh-status__line">
            <strong class="dridh-small">Automation</strong>
            <span class={`dridh-pill dridh-pill--${a().state === "ACTIVE" ? "success" : "attention"}`}>{a().badge}</span>
          </div>
          <p class="dridh-small">{a().explanation}</p>
          <div class="dridh-actions">
            <Show when={has(a(), "pause")}><ui.Button variant="ghost" size="small" busy={busy() === "auto-pause"}
              onClick={() => void act("auto-pause", ["automation", "pause", props.state.feature.slug], "Automation paused")}>Pause</ui.Button></Show>
            <Show when={has(a(), "resume")}><ui.Button variant="contrast" size="small" busy={busy() === "auto-resume"}
              onClick={() => void act("auto-resume", ["automation", "resume", props.state.feature.slug], "Automation resumed")}>Resume</ui.Button></Show>
            <Show when={has(a(), "stop")}><ui.Button variant="ghost" size="small" busy={busy() === "auto-stop"}
              onClick={() => confirmThen("Stop automation for this feature for good?", "Its active run stops too. History and approvals are kept; you continue the feature by hand. To hold it for now, pause it.",
                "Stop it", () => void act("auto-stop", ["automation", "stop", props.state.feature.slug], "Automation stopped"))}>Stop…</ui.Button></Show>
          </div>
        </div>
      )}</Show>
    </section>
  )
}

function ResearchCard(props: { env: Env; project: string; session: Json; refresh: () => Promise<void>; open?: () => void }) {
  const { ctx, desk } = props.env
  const ui = ctx.ui
  const [busy, setBusy] = createSignal<string>()
  const r = () => props.session
  const tone = () => (r().state === "PAUSED" ? (["failed", "outcome_unknown"].includes(r().pause_reason) ? "danger" : "attention") : r().running ? "success" : "neutral")
  const decide = (verb: "approve" | "request-changes" | "reject") => ctx.dialogs.open((dialog) => (
    <ResearchDecisionDialog env={props.env} project={props.project} session={r()} verb={verb} close={() => dialog.close()} done={props.refresh} />
  ))
  const run = async (action: "stop" | "resume" | "close") => {
    setBusy(action)
    const reply = readReply<Json>(await desk.record({ project: props.project, args: ["research", action, r().session_id, ...(action === "close" ? ["--yes"] : [])] })
      .catch((e: unknown) => failure(e)))
    if (reply.ok && action === "stop" && r().conversation) {
      try { await (ctx as any).client.session.interrupt({ sessionID: r().conversation }) } catch { /* the stored stop already refuses every research call */ }
    }
    setBusy(undefined)
    if (!reply.ok) return ctx.toast.show({ title: `Could not ${action} ${r().session_id}`, description: reply.error.message, variant: "error" })
    ctx.toast.show({ title: `${r().session_id} ${action === "stop" ? "stopped" : action === "resume" ? "resumed" : "closed"}`, variant: "success" })
    const id = r().session_id
    await props.refresh()
    // The list puts what needs the person first, so a resumed or stopped session moves to another group: keep its card
    // in view, under the person's eyes, instead of leaving them where it was.
    setTimeout(() => document.querySelector(`[data-research="${id}"]`)?.scrollIntoView({ block: "nearest" }), 50)
  }
    // A paused session keeps the budget it was created with: raising it is a human decision, typed in the helper
    // terminal like every other (the panel never records it). Then Resume continues the same session.
    const raiseBudget = () => ctx.dialogs.open((dialog) => (
      <RaiseBudgetDialog env={props.env} project={props.project} session={r()} close={() => dialog.close()} done={props.refresh} />
    ))
  const close = () => ctx.dialogs.open((dialog) => (
    <ui.Dialog title={`Close ${r().session_id}?`} description="It becomes read-only and cannot be resumed. Its evidence, findings and any dossier are kept." size="fit"
      footer={<><ui.Button variant="ghost" onClick={() => dialog.close()}>Keep it</ui.Button>
        <ui.Button variant="contrast" onClick={() => { dialog.close(); void run("close") }}>Close it</ui.Button></>}>
      <p class="dridh-small">{r().question}</p>
    </ui.Dialog>
  ))
  return (
    <div class="dridh-research" role="group" aria-label={`Research ${r().session_id}`} data-research={r().session_id}>
      {/* What needs the person first (from the UX review: every line had the same weight): the state, what happened and
          what to do; then one line of what is established; the technical detail stays behind Details. */}
      <div class="dridh-status__line">
        <strong class="dridh-small">Research {r().session_id}</strong>
        <span class={`dridh-pill dridh-pill--${tone()}`}>{r().badge ?? (r().running ? "Running" : r().shown_as)}</span>
        <Show when={r().step_shown}><span class="dridh-muted dridh-small">{r().step_shown}</span></Show>
      </div>
      <p class="dridh-small">{r().question}</p>
      <Show when={r().explanation}><p class="dridh-small"><strong>{r().explanation}</strong></p></Show>
      <Show when={r().next}><p class="dridh-small">{r().next}</p></Show>
      <For each={r().warnings ?? []}>{(w: string) => <div class="dridh-callout dridh-callout--attention dridh-small" role="alert">{w}</div>}</For>
      <Show when={r().budget_shown}>{(b) => <Meter done={Math.min(Number(b().used), Number(b().limit))} total={Number(b().limit)} unit={b().label} text={b().text} />}</Show>
      <Show when={r().overview}><p class="dridh-muted dridh-small">{r().overview}</p></Show>
      <Show when={r().review?.headline}><p class={r().review.reviewed && r().review.counts?.concerns ? "dridh-small" : "dridh-muted dridh-small"}>Jev review (advice only): {r().review.headline}</p></Show>
      <Show when={r().disclosure && ["BRIEFING", "OPEN", "PAUSED"].includes(r().state)}><p class="dridh-muted dridh-small">{r().disclosure}</p></Show>
      <Show when={r().detail}><details class="dridh-details dridh-small"><summary>Details</summary><p class="dridh-muted">{r().detail}</p></details></Show>
      <Show when={(r().needs_you ?? [])[0]}><p class="dridh-small"><strong>Needs you:</strong> {r().needs_you[0].title}</p></Show>
      <div class="dridh-actions">
        <Show when={props.open}><ui.Button variant={(r().needs_you ?? []).length ? "contrast" : "ghost"} size="small" onClick={() => props.open!()}>Open</ui.Button></Show>
        <Show when={r().dossier?.status === "IN_REVIEW"}>
          <ui.Button variant="contrast" size="small" icon="check" disabled={Boolean(r().dossier?.stale)} onClick={() => decide("approve")}>Approve…</ui.Button>
          <ui.Button variant="ghost" size="small" onClick={() => decide("request-changes")}>Request changes…</ui.Button>
          <ui.Button variant="ghost" size="small" onClick={() => decide("reject")}>Reject…</ui.Button>
        </Show>
        <Show when={(r().controls ?? []).includes("stop")}><ui.Button variant="ghost" size="small" busy={busy() === "stop"} onClick={() => void run("stop")}>Stop</ui.Button></Show>
        <Show when={(r().controls ?? []).includes("resume")}><ui.Button variant="contrast" size="small" busy={busy() === "resume"} onClick={() => void run("resume")}>Resume</ui.Button></Show>
        <Show when={r().state === "PAUSED"}><ui.Button variant="ghost" size="small" onClick={raiseBudget}>Raise budget…</ui.Button></Show>
        <Show when={(r().controls ?? []).includes("close")}><ui.Button variant="ghost" size="small" busy={busy() === "close"} onClick={close}>Close…</ui.Button></Show>
      </div>
    </div>
  )
}

/** The kinds of research (RESEARCH.md §4); Dridh refuses one that is not available here and says why. */
const RESEARCH_MODE_CHOICES = [
  { value: "codebase", label: "Codebase investigation: how this code behaves" },
  { value: "problem", label: "Problem investigation: why something goes wrong here" },
  { value: "comparison", label: "Comparison: options against criteria you confirm" },
  { value: "technology", label: "Technology assessment: what a technology can and cannot do" },
  { value: "feasibility", label: "Feasibility study: whether it can be done here" },
  { value: "build_vs_buy", label: "Build versus buy (needs a web search provider)" },
  { value: "market", label: "Market research (needs a web search provider)" },
  { value: "competitive", label: "Competitive analysis (needs a web search provider)" },
]
const RESEARCH_SOURCE_CHOICES = [
  { value: "web", label: "Public web pages (needs a web search provider)" },
  { value: "web,code", label: "Public web pages and this codebase" },
  { value: "code", label: "This codebase" },
  { value: "provided", label: "Information I provide" },
]

/** Start research on purpose: the question, then what will receive the research, shown before the Researcher runs. */
function ResearchStartDialog(props: { env: Env; project: string; close: () => void; done: () => Promise<void> }) {
  const { ctx, desk } = props.env
  const ui = ctx.ui
  const [question, setQuestion] = createSignal("")
  const [mode, setMode] = createSignal<string>()
  const [sources, setSources] = createSignal<string>()
  const [busy, setBusy] = createSignal(false)
  const [error, setError] = createSignal<Failure>()
  const [started, setStarted] = createSignal<Json>()
  const needsSources = () => ["comparison", "technology", "feasibility"].includes(mode() ?? "")
  const ready = () => Boolean(question().trim() && mode() && (!needsSources() || sources()))
  const submit = async (fresh = false) => {
    if (!ready() || busy()) return
    setBusy(true)
    setError(undefined)
    const from = needsSources() ? (sources() ?? "").split(",").flatMap((x) => ["--source", x]) : []
    const reply = readReply<Json>(await desk.record({ project: props.project, args: ["research", "start", question().trim(), "--mode", mode()!, ...from, ...(fresh ? ["--new"] : [])] })
      .catch((e: unknown) => failure(e)))
    setBusy(false)
    if (!reply.ok) return setError(reply.error)
    setStarted(reply.data)
    await props.done()
  }
  return (
    <ui.Dialog title="Start research" description="Dridh captures the evidence, the Researcher records checked findings, and you decide on the dossier." size="fit"
      footer={<Show when={started()?.created} fallback={<><ui.Button variant="ghost" onClick={props.close}>Cancel</ui.Button>
        <Show when={started() && !started().created}><ui.Button variant="ghost" busy={busy()} onClick={() => void submit(true)}>Open another session</ui.Button></Show>
        <ui.Button variant="contrast" busy={busy()} disabled={!ready()} onClick={() => void submit()}>Start</ui.Button></>}>
        <ui.Button variant="contrast" onClick={props.close}>Done</ui.Button></Show>}>
      <div class="dridh-dialog dridh-stack">
        <Show when={!started()?.created}>
          <ui.TextInput value={question()} onInput={setQuestion} onSubmit={() => void submit()} label="Question"
            placeholder="Why do refunds sometimes post twice?" size="large" class="dridh-wide" />
          <ui.Select label="Kind of research" placeholder="Kind of research…" value={mode()} onChange={(v: string) => { setMode(v); setSources(undefined) }}
            options={RESEARCH_MODE_CHOICES} />
          <Show when={needsSources()}>
            <ui.Select label="Where the evidence comes from" placeholder="Where the evidence comes from…" value={sources()} onChange={setSources}
              options={RESEARCH_SOURCE_CHOICES} />
          </Show>
        </Show>
        <Show when={started() && !started().created}>
          <div class="dridh-callout">Research is already open: <For each={started().open_sessions}>{(s: Json) => <div class="dridh-small">{s.session_id}: {s.question}</div>}</For></div>
        </Show>
        <Show when={started()?.created}>
          <p><strong>Research {started().session_id} is open.</strong> Say anything to the Dridh Coordinator: the Researcher first proposes a brief, and nothing is gathered until you agree it.</p>
          <div class="dridh-callout" role="note">
            <strong class="dridh-small">What receives the research</strong>
            <For each={started().disclosure?.recipients ?? []}>
              {(r: Json) => <p class="dridh-small">Researcher: {r.model} via {r.provider} · {r.label}<br /><span class="dridh-muted">receives {r.evidence_scope}</span></p>}
            </For>
            <p class="dridh-muted dridh-small">{started().disclosure?.leaves_the_machine}</p>
          </div>
        </Show>
        <Show when={error()}><Problem error={error()!} /></Show>
      </div>
    </ui.Dialog>
  )
}

/** Start a feature (or discovery for a feature that has none) on purpose; the Coordinator then asks the first question. */
function StartDialog(props: { env: Env; project: string; start: Json; close: () => void; done: () => Promise<void> }) {
  const { ctx, desk } = props.env
  const ui = ctx.ui
  const [name, setName] = createSignal("")
  const [objective, setObjective] = createSignal("")
  const [busy, setBusy] = createSignal(false)
  const [error, setError] = createSignal<Failure>()
  const needsName = () => props.start.kind === "feature"
  const ready = () => objective().trim().length > 0 && (!needsName() || name().trim().length > 0)
  const submit = async () => {
    if (!ready() || busy()) return
    setBusy(true)
    setError(undefined)
    let slug: string = props.start.feature
    if (needsName()) {
      const created = readReply<Json>(await desk.record({ project: props.project, args: ["feature", "create", name().trim()] }).catch((e: unknown) => failure(e)))
      if (!created.ok) { setBusy(false); return setError(created.error) }
      slug = created.data.feature.slug
    }
    const started = readReply<Json>(await desk.record({ project: props.project, args: ["ideator", "start", objective().trim(), "--feature", slug] }).catch((e: unknown) => failure(e)))
    setBusy(false)
    if (!started.ok) return setError(started.error)
    ctx.toast.show({ title: "Discovery is ready", description: "Say anything to the Dridh Coordinator and it asks the first question.", variant: "success" })
    await props.done()
    props.close()
  }
  return (
    <ui.Dialog title={needsName() ? "Start a feature" : "Start discovery"} description="Nothing starts by itself. This begins the Ideator's questions for you, one at a time." size="fit"
      footer={<><ui.Button variant="ghost" onClick={props.close}>Cancel</ui.Button>
        <ui.Button variant="contrast" icon="plus" busy={busy()} disabled={!ready()} onClick={() => void submit()}>{needsName() ? "Start the feature" : "Start discovery"}</ui.Button></>}>
      <div class="dridh-dialog">
        <Show when={error()}><Problem error={error()!} /></Show>
        <Show when={needsName()}>
          <label class="dridh-field">
            <span class="dridh-field__label">Name</span>
            <ui.TextInput value={name()} onInput={setName} label="Name" placeholder="Order cancellation" size="large" class="dridh-wide" autofocus />
            <span class="dridh-field__hint">A few words. Its documents go in their own numbered folder.</span>
          </label>
        </Show>
        <label class="dridh-field">
          <span class="dridh-field__label">What do you want to build?</span>
          <ui.TextInput value={objective()} onInput={setObjective} onSubmit={() => void submit()} label="Objective" placeholder="Let customers cancel an order before it ships" size="large" class="dridh-wide" />
          <span class="dridh-field__hint">A sentence or two. The Coordinator asks about the rest.</span>
        </label>
      </div>
    </ui.Dialog>
  )
}

/** Jev, the advisory evaluator: which provider and model answer, whether they do, and a way to choose another. */
function Evaluator(props: { env: Env; project: string; jev: Json; refresh: () => Promise<void> }) {
  const [tested, setTested] = createSignal<Record<string, Json>>({})
  const [testing, setTesting] = createSignal<string>()
  const test = async (name: string) => {
    setTesting(name)
    const reply = readReply<Json>(await props.env.desk.read({ project: props.project, args: ["jev", "check", "--provider", name] }).catch((e: unknown) => failure(e)))
    setTesting(undefined)
    const result = reply.ok ? (reply.data.results ?? [])[0] : { ok: false, detail: reply.error.message }
    setTested({ ...tested(), [name]: result ?? { ok: false, detail: "No answer." } })
  }
  const remove = async (name: string) => {
    const reply = readReply<Json>(await props.env.desk.record({ project: props.project, args: ["jev", "remove", name] }).catch((e: unknown) => failure(e)))
    if (!reply.ok) return props.env.ctx.toast.show({ title: `Could not remove ${name}`, description: reply.error.message, variant: "error" })
    props.env.ctx.toast.show({ title: "Dridh", description: `${name} removed from Jev's list.`, variant: "success" })
    await props.refresh()
  }
  const setKey = (name: string) => props.env.ctx.dialogs.open((dialog) => (
    <JevKeyDialog env={props.env} project={props.project} provider={name} close={() => dialog.close()} done={async () => { await props.refresh(); await test(name) }} />
  ))
  const { ctx, desk } = props.env
  const ui = ctx.ui
  const jev = () => props.jev
  const choose = () => ctx.dialogs.open((dialog) => (
    <EvaluatorDialog env={props.env} project={props.project} close={() => dialog.close()} done={props.refresh} />
  ))
  const status = (p: Json): Status =>
    p.unreachable ? { label: "Not reachable", tone: "danger" }
    : p.last === "HEALTHY" ? { label: "Answering", tone: "success" }
    : p.key === "missing" || p.key === "needs_key" ? { label: p.key === "missing" ? "Key missing" : "Needs a key", tone: "attention" }
    : p.check === "refused" ? { label: "Key refused", tone: "danger" }
    : { label: "Not used yet", tone: "neutral" }
  const makeFirst = async (name: string) => {
    const reply = readReply(await desk.record({ project: props.project, args: ["jev", "use", name] }).catch((e: unknown) => failure(e)))
    if (!reply.ok) return ctx.toast.show({ title: "Could not switch", description: reply.error.message, variant: "error" })
    ctx.toast.show({ title: "Dridh", description: `Jev now asks ${name} first.`, variant: "success" })
    await props.refresh()
  }
  return (
    <section class="dridh-stack dridh-stack--tight" aria-labelledby="dridh-evaluator">
      <div class="dridh-card__head">
        <h2 class="dridh-h2" id="dridh-evaluator">Evaluator (Jev)</h2>
        <ui.Button variant="ghost" size="small" icon="plus" onClick={choose}>Change…</ui.Button>
      </div>
      <p class="dridh-muted dridh-small">Jev advises at each checkpoint. It never approves anything: people and Dridh's own checks decide.</p>
      <Show when={jev().needs_choice}>
        <div class="dridh-callout dridh-callout--attention" role="alert">
          <strong>Jev is not answering</strong>
          <span>{jev().reason} Reviews still work, without Jev's advice.</span>
          <div><ui.Button variant="contrast" size="small" onClick={choose}>Choose another evaluator</ui.Button></div>
        </div>
      </Show>
      <ul class="dridh-repos">
        <For each={jev().providers}>
          {(p: Json) => (
            <li class="dridh-evaluator__row">
              <span class="dridh-evaluator__body">
                <span class="dridh-repo__name">{p.name}<span class="dridh-muted dridh-small">{p.priority === 1 ? " · first choice" : " · fallback"}</span></span>
                <span class="dridh-mono dridh-muted dridh-small">{p.kind_label ? `${p.kind_label} · ` : ""}{p.model}{p.endpoint ? ` · ${p.endpoint}` : p.base_url ? ` · ${p.base_url}` : ""}</span>
                <Show when={p.advice_only}><span class="dridh-muted dridh-small">Advice only: a chat model's answers are its own statement, so no threshold applies.</span></Show>
                <Show when={p.key === "missing"}><span class="dridh-small dridh-repo__reason">This model needs a key and none was found ({p.key_hint}). Set key… saves it for every project on this computer, or choose the free model, which needs none.</span></Show>
                <Show when={p.key === "needs_key"}><span class="dridh-small dridh-repo__reason">{p.key_label}. Set key… saves one.</span></Show>
                <Show when={p.key === "refused"}><span class="dridh-small dridh-repo__reason">{p.key_hint}</span></Show>
                <Show when={p.key === "optional"}><span class="dridh-muted dridh-small">{p.key_note ?? "No key needed."}</span></Show>
                <Show when={p.key === "found"}><span class="dridh-muted dridh-small">{p.key_label ?? p.key_hint}</span></Show>
                {/* two separate facts: the key (saved or not, from where) and the check (passed, refused, unreachable, not run) */}
                <span class="dridh-muted dridh-small">check: {p.check ?? "not run"}</span>
                <Show when={tested()[p.name]}><span class={`dridh-small ${tested()[p.name].ok ? "dridh-muted" : "dridh-repo__reason"}`}>{tested()[p.name].ok ? `Answered in ${(tested()[p.name].latency_ms / 1000).toFixed(1)} s.` : tested()[p.name].detail}</span></Show>
              </span>
              <span class="dridh-evaluator__side">
                <Pill status={status(p)} env={props.env} />
                <Show when={p.priority > 1}><ui.Button variant="neutral" size="small" onClick={() => void makeFirst(p.name)}>Use first</ui.Button></Show>
                <ui.Button variant={p.key === "missing" || p.key === "refused" || p.key === "needs_key" ? "contrast" : "ghost"} size="small" onClick={() => setKey(p.name)}>Set key…</ui.Button>
                <ui.Button variant="ghost" size="small" busy={testing() === p.name} onClick={() => void test(p.name)}>Test</ui.Button>
                <Show when={!p.builtin}><ui.Button variant="ghost" size="small" onClick={() => void remove(p.name)}>Remove</ui.Button></Show>
              </span>
            </li>
          )}
        </For>
      </ul>
    </section>
  )
}

/** A provider's key, typed into a password field. It reaches Dridh only through `dridh jev key`'s own terminal prompt
 *  (never a command line), and Dridh saves it in the person's own settings file, readable only by them. The app keeps
 *  nothing. Or the key can stay where it is: an environment variable or a file, saved as a reference. */
export function JevKeyDialog(props: { env: Env; project: string; provider: string; close: () => void; done: () => Promise<void> }) {
  const { ctx, desk } = props.env
  const ui = ctx.ui
  const [how, setHow] = createSignal<"key" | "env" | "file">("key")
  const [value, setValue] = createSignal("")
  const [busy, setBusy] = createSignal(false)
  const [error, setError] = createSignal<Failure>()
  const save = async () => {
    const text = value().trim()
    if (!text) return
    setBusy(true)
    setError(undefined)
    if (how() !== "key") {
      const reply = readReply<Json>(await desk.begin({ project: props.project, args: ["jev", "key", props.provider, `--${how()}`, text] }).catch((e: unknown) => failure(e)))
      setBusy(false)
      if (!reply.ok) return setError(reply.error)
    } else {
      const started = readReply<Json>(await desk.begin({ project: props.project, args: ["jev", "key", props.provider] }).catch((e: unknown) => failure(e)))
      if (!started.ok) { setBusy(false); return setError(started.error) }
      if (!started.data?.secret) { setBusy(false); if (started.data?.id) void desk.cancel(started.data.id); return setError({ message: "Dridh did not ask for the key." }) }
      const reply = readReply<Json>(await desk.finish({ id: started.data.id, typed: text }).catch((e: unknown) => failure(e)))
      setValue("")
      setBusy(false)
      if (!reply.ok) return setError(reply.error)
    }
    ctx.toast.show({ title: "Dridh", description: `Key saved in your Dridh settings for ${props.provider}. Checking it now.`, variant: "success" })
    // The result, not just "saved": does the key work, is it refused, or is the service unreachable?
    const tested = readReply<Json>(await desk.read({ project: props.project, args: ["jev", "check"] }).catch((e: unknown) => failure(e)))
    if (!tested.ok) {
      ctx.toast.show({ title: "Dridh", description: `The saved key could not be checked: ${tested.error.message}`, variant: "default" })
    } else {
      for (const r of tested.data.results ?? []) {
        const check = r.ok ? "passed" : r.status === "KEY_REFUSED" ? "refused" : r.status === "UNAVAILABLE" || r.status === "TIMEOUT" ? "unreachable" : r.status === "KEY_MISSING" ? "not run (needs a key)" : "failed"
        ctx.toast.show({ title: `${r.name} · ${r.model}`, description: `${r.key_hint ?? "no key"} · check: ${check}${r.ok ? ` (${(Number(r.latency_ms) / 1000).toFixed(1)} s)` : `. ${String(r.detail)}`}`, variant: r.ok ? "success" : "default" })
      }
    }
    await props.done()
    props.close()
  }
  return (
    <ui.Dialog title={`Key for ${props.provider}`} description="Saved in your own settings file (~/.config/dridh/dridh.yaml), readable only by you, for every project on this computer. Never in the project, never shown again." size="fit"
      footer={<><ui.Button variant="ghost" onClick={props.close}>Cancel</ui.Button>
        <ui.Button variant="contrast" busy={busy()} disabled={!value().trim()} onClick={() => void save()}>Save</ui.Button></>}>
      <div class="dridh-dialog">
        <Show when={error()}><Problem error={error()!} /></Show>
        <label class="dridh-field">
          <span class="dridh-field__label">Where the key comes from</span>
          <select class="dridh-select" value={how()} onChange={(e) => { setHow(e.currentTarget.value as "key" | "env" | "file"); setValue("") }}>
            <option value="key">The key itself (pasted here)</option>
            <option value="env">An environment variable OpenCode starts with</option>
            <option value="file">A file on this computer</option>
          </select>
        </label>
        <label class="dridh-field">
          <span class="dridh-field__label">{how() === "key" ? "Key" : how() === "env" ? "Variable name" : "File path"}</span>
          <input class="dridh-input" type={how() === "key" ? "password" : "text"} autocomplete="off" spellcheck={false} value={value()}
            placeholder={how() === "key" ? "Paste the key" : how() === "env" ? "OPENROUTER_API_KEY" : "~/.secrets/openrouter"}
            onInput={(e) => setValue(e.currentTarget.value)} onKeyDown={(e) => { if (e.key === "Enter") void save() }} />
        </label>
      </div>
    </ui.Dialog>
  )
}

/** Choose an evaluator in two steps: where Jev's advice comes from, then the model, a test with sample text, and whether it goes first. */
/** The first health check of a project: Jev (`dridh jev first-run`): a provider that already works is saved and
 *  announced, and when none does the evaluator picker opens with what was found here (asked once per project); then web
 *  search (`dridh searxng first-run`): started if needed and asked one real search, its result announced. */
async function firstRunJev(env: Env, project: string, refresh: () => Promise<void>) {
  const { ctx, desk } = env
  const reply = readReply<Json>(await desk.record({ project, args: ["jev", "first-run"] }).catch((e: unknown) => failure(e)))
  if (!reply.ok) return
  if (reply.data.status === "set_up") {
    ctx.toast.show({ title: "Dridh: Jev is set up", description: reply.data.detail, variant: "success" })
    void refresh()
  }
  if (reply.data.status === "needs_choice") {
    ctx.dialogs.open((dialog) => <EvaluatorDialog env={env} project={project} intro={reply.data} close={() => dialog.close()} done={refresh} />)
  }
  // and web search: Dridh's own SearXNG (or the listed provider) is started if needed and asked one real search
  const web = readReply<Json>(await desk.record({ project, args: ["searxng", "first-run"] }).catch((e: unknown) => failure(e)))
  if (!web.ok) return
  if (web.data.status === "ready") ctx.toast.show({ title: "Dridh: web search is ready", description: web.data.detail, variant: "success" })
  if (web.data.status === "failed") ctx.toast.show({ title: "Dridh: web search is not working", description: `${web.data.detail} ${web.data.fix ?? ""}`.trim().slice(0, 240), variant: "error" })
}

export function EvaluatorDialog(props: { env: Env; project: string; intro?: Json; close: () => void; done: () => Promise<void> }) {
  const { ctx, desk } = props.env
  const ui = ctx.ui
  const [view, setView] = createSignal<Json>()
  const [preset, setPreset] = createSignal<Json>()
  const [address, setAddress] = createSignal("")
  const [keyEnv, setKeyEnv] = createSignal("")
  // Where the key comes from: a key saved for the person (typed only in the secure key dialog), a named environment variable, or none.
  const [keyHow, setKeyHow] = createSignal<"saved" | "env" | "none">("saved")
  const [path, setPath] = createSignal("")
  const [kind, setKind] = createSignal<"auto" | "decision" | "chat">("auto")
  const [name, setName] = createSignal("")
  const [models, setModels] = createSignal<Json>()
  const [model, setModel] = createSignal("")
  const [filter, setFilter] = createSignal("")
  const [test, setTest] = createSignal<Json>()
  const [position, setPosition] = createSignal<"first" | "fallback">("first")
  const [busy, setBusy] = createSignal("")
  const [error, setError] = createSignal<Failure>()
  void (async () => {
    const reply = readReply<Json>(await desk.read({ project: props.project, args: ["ui", "jev"] }).catch((e: unknown) => failure(e)))
    if (reply.ok) setView(reply.data); else setError(reply.error)
  })()
  const keyNote = (p: Json) => p.key_saved ? "key saved" : p.key === "found" ? "key found" : p.key === "missing" ? `key missing (${p.key_env})` : p.key === "optional" && p.no_key_choice ? "free model: no key" : "no key needed"
  const first = () => (view()?.providers ?? []).find((p: Json) => p.base_url)
  // evaluator.ts: a decision model (Jev, or another one) answers at a path under the address, SystemOne's unless changed.
  const choice = () => ({ preset: preset()!, address: address(), keyEnv: keyHow() === "env" ? keyEnv() : "", name: name(), path: path(), kind: kind() })
  const openKeyDialog = () => ctx.dialogs.open((dialog) => (
    <JevKeyDialog env={props.env} project={props.project} provider={preset()!.id} close={() => dialog.close()} done={async () => { await props.done() }} />
  ))
  const flags = () => baseFlags(choice())
  const decides = () => preset()!.kind === "systemone" || (preset()!.kind === "auto" && kind() !== "chat")
  const shownPath = () => evaluatorPath(path())
  const addFlags = (tested?: Json) => evaluatorFlags(choice(), tested)
  const choose = async (p: Json) => {
    setPreset(p); setPath(p.path ?? ""); setKind("auto"); setAddress(p.base_url ?? ""); setKeyEnv(p.key_env ?? ""); setKeyHow(p.key_saved ? "saved" : p.key === "found" ? "env" : p.no_key_choice ? "none" : "saved"); setName(p.id === "custom" ? "custom" : ""); setModel(p.model ?? ""); setModels(undefined); setTest(undefined); setError(undefined)
    if (p.base_url) await loadModels()
  }
  const loadModels = async () => {
    setBusy("Loading models…"); setError(undefined); setTest(undefined)
    const reply = readReply<Json>(await desk.read({ project: props.project, args: ["jev", "models", ...flags()] }).catch((e: unknown) => failure(e)))
    setBusy("")
    if (reply.ok) setModels(reply.data); else { setModels(undefined); setError(reply.error) }
  }
  const matches = () => (models()?.models ?? []).filter((m: Json) => m.id.toLowerCase().includes(filter().trim().toLowerCase())).slice(0, 40)
  const run = async () => {
    if (!model().trim() || busy()) return
    setBusy("Testing with sample text…"); setError(undefined)
    const reply = readReply<Json>(await desk.record({ project: props.project, args: ["jev", "add", ...addFlags(), "--model", model().trim(), "--test-only"] }).catch((e: unknown) => failure(e)))
    setBusy("")
    if (reply.ok) setTest(reply.data.test); else setError(reply.error)
  }
  const save = async () => {
    if (!model().trim() || busy()) return
    if (preset()!.kind === "auto" && kind() === "auto" && !test()?.detected_kind) {
      return setError({ message: "Test it first, or say which kind of model it is.", recovery: "Untested, Dridh cannot tell a decision model from a chat model." })
    }
    setBusy("Saving…"); setError(undefined)
    const reply = readReply<Json>(await desk.record({ project: props.project, args: ["jev", "add", ...addFlags(test()), "--model", model().trim(), "--no-test", ...(position() === "fallback" ? ["--fallback"] : [])] }).catch((e: unknown) => failure(e)))
    setBusy("")
    if (!reply.ok) return setError(reply.error)
    ctx.toast.show({ title: "Dridh", description: `Jev ${position() === "first" ? "asks" : "falls back to"} ${preset()!.label} · ${model().trim()}.`, variant: "success" })
    await props.done()
    props.close()
  }
  return (
    <ui.Dialog title={preset() ? `${preset()!.label}: pick a model` : "Choose the evaluator"}
      description={preset() ? "Loaded from the provider. Nothing from your project is sent while testing." : "Where should Jev's advice come from? You can change this any time."} size="fit"
      footer={<>
        <ui.Button variant="ghost" onClick={preset() ? () => setPreset(undefined) : props.close}>{preset() ? "Back" : props.intro ? "Not now" : "Cancel"}</ui.Button>
        <Show when={preset()}>
          <ui.Button variant="neutral" busy={busy().startsWith("Testing")} disabled={!model().trim() || Boolean(busy())} onClick={() => void run()}>Test</ui.Button>
          <ui.Button variant="contrast" busy={busy() === "Saving…"} disabled={!model().trim() || Boolean(busy())} onClick={() => void save()}>{test() && !test().ok ? "Save anyway" : "Save"}</ui.Button>
        </Show>
      </>}>
      <div class="dridh-dialog">
        <Show when={error()}><Problem error={error()!} /></Show>
        <Show when={!view() && !error()}><div class="dridh-muted"><ui.Loader size="small" /></div></Show>
        <Show when={props.intro && !preset()}>
          {/* opened by the first health check: why, and what is already on this machine */}
          <div class="dridh-callout" role="note">
            <strong>Set up Jev, Dridh's evaluator</strong>
            <span class="dridh-small">Jev advises at each checkpoint; it never approves anything. {props.intro!.detail}</span>
            <Show when={(props.intro!.found ?? []).length}>
              <ul class="dridh-health">
                <For each={props.intro!.found}>{(item: Json) => <li class="dridh-small">{item.label}: {item.why}</li>}</For>
              </ul>
            </Show>
            <span class="dridh-muted dridh-small">Not now keeps the fixed fallback; Evaluator (Jev) → Change… opens this again.</span>
          </div>
        </Show>
        <Show when={view() && !preset()}>
          <div class="dridh-choices" role="list">
            <For each={view().presets}>
              {(p: Json) => (
                <button type="button" class="dridh-choice" onClick={() => void choose(p)}>
                  <span class="dridh-choice__title">{p.id === "opencode" && p.no_key_choice ? "OpenCode SystemOne" : p.label}<span class={`dridh-pill dridh-pill--${p.key === "missing" ? "attention" : "success"}`}>{keyNote(p)}</span></span>
                  <span class="dridh-muted dridh-small">{p.about}{p.no_key_choice ? " The free model needs no key; requests go to opencode.ai, and nothing is sent until you save." : ""}</span>
                </button>
              )}
            </For>
          </div>
        </Show>
        <Show when={preset()}>
          {/* Every provider's address can be changed: a decision model (SystemOne) is called at
              /inference/systemone/v1/systemone under it, a chat model at /chat/completions (advice only). */}
          <p class="dridh-small"><span class={`dridh-pill dridh-pill--${preset()!.kind === "systemone" || kind() === "decision" ? "success" : "neutral"}`}>
            {!decides() ? "Chat model: advice only" : preset()!.kind === "auto" && kind() === "auto" ? "Decision model first, else chat (advice only)" : "Decision model"}</span></p>
          <label class="dridh-field">
            <span class="dridh-field__label">Address</span>
            <ui.TextInput value={address()} onInput={setAddress} onSubmit={() => void loadModels()} label="Address" placeholder={preset()!.kind === "systemone" ? "https://opencode.ai" : "https://gateway.example.com/v1"} size="large" class="dridh-wide dridh-mono" />
            <span class="dridh-field__hint">{address().trim()
              ? `Dridh calls ${address().trim().replace(/\/+$/, "")}${!decides() ? "/chat/completions" : preset()!.kind === "auto" && kind() === "auto" ? `${shownPath()} first, and …/chat/completions only if that does not answer` : shownPath()}. Plain http is accepted only for localhost.`
              : "The base address. Plain http is accepted only for localhost."}</span>
          </label>
          <Show when={preset()!.kind === "auto"}>
            <div class="dridh-field" role="radiogroup" aria-label="Kind of model">
              <span class="dridh-field__label">Kind of model</span>
              <label><input type="radio" name="jev-kind" checked={kind() === "auto"} onChange={() => { setKind("auto"); setTest(undefined) }} /> Find out by testing (decision model first)</label>
              <label><input type="radio" name="jev-kind" checked={kind() === "decision"} onChange={() => { setKind("decision"); setTest(undefined) }} /> A decision model (typed answers with probabilities)</label>
              <label><input type="radio" name="jev-kind" checked={kind() === "chat"} onChange={() => { setKind("chat"); setTest(undefined) }} /> A chat model (advice only)</label>
            </div>
          </Show>
          <Show when={decides()}>
            <label class="dridh-field">
              <span class="dridh-field__label">Decision path</span>
              <ui.TextInput value={path()} onInput={(v: string) => { setPath(v); setTest(undefined) }} label="Decision path" placeholder={SYSTEMONE_PATH} size="large" class="dridh-wide dridh-mono" />
              <span class="dridh-field__hint">Where the decision model answers under the address. Keep {SYSTEMONE_PATH} for SystemOne; change it for a decision model served elsewhere.</span>
            </label>
          </Show>
          <Show when={preset()!.id !== "ollama"}>
            <div class="dridh-field" role="radiogroup" aria-label="The key">
              <span class="dridh-field__label">The key</span>
              <label><input type="radio" name="jev-key" checked={keyHow() === "saved"} onChange={() => { setKeyHow("saved"); setTest(undefined) }} /> A key saved for you in your Dridh settings</label>
              <Show when={keyHow() === "saved"}>
                <div><ui.Button variant="neutral" size="small" onClick={openKeyDialog}>Set key…</ui.Button>
                  <span class="dridh-field__hint"> {preset()!.key_saved ? "A key is saved already; Set key… replaces it." : "Typed in a hidden field; never in the project."}</span></div>
              </Show>
              <label><input type="radio" name="jev-key" checked={keyHow() === "env"} onChange={() => { setKeyHow("env"); setTest(undefined) }} /> From an environment variable</label>
              <label><input type="radio" name="jev-key" checked={keyHow() === "none"} onChange={() => { setKeyHow("none"); setTest(undefined) }} /> No key{preset()!.no_key_choice ? " (OpenCode SystemOne's free model needs none)" : ""}</label>
            </div>
            <Show when={keyHow() === "env"}>
              <label class="dridh-field">
                <span class="dridh-field__label">Name of the environment variable (not the key)</span>
                <ui.TextInput value={keyEnv()} onInput={setKeyEnv} label="Name of the environment variable (not the key)" placeholder="MY_GATEWAY_KEY" size="large" class="dridh-wide dridh-mono" />
                <span class="dridh-field__hint">The NAME of the variable that holds the key, never the key itself. To type the key, choose "A key saved for you".</span>
              </label>
            </Show>
          </Show>
          <Show when={preset()!.id === "custom"}>
            <label class="dridh-field">
              <span class="dridh-field__label">Name</span>
              <ui.TextInput value={name()} onInput={(v: string) => setName(v.toLowerCase().replace(/[^a-z0-9_-]/g, "-"))} label="Name" size="large" class="dridh-wide" />
            </label>
          </Show>
          <Show when={keyHow() === "env" && preset()!.key === "missing" && preset()!.key_env}>
            <div class="dridh-callout dridh-callout--attention"><span>{preset()!.key_env} is not set in the environment OpenCode started from. Set it and restart OpenCode; the test will say so.</span></div>
          </Show>
          <Show when={!models() && !busy() && !preset()!.base_url}>
            <div><ui.Button variant="neutral" size="small" onClick={() => void loadModels()}>Load models</ui.Button></div>
          </Show>
          <Show when={busy().startsWith("Loading")}><div class="dridh-muted dridh-small"><ui.Loader size="small" /> {busy()}</div></Show>
          <Show when={models()?.listed}>
            <label class="dridh-field">
              <span class="dridh-field__label">{`Model (${models().models.length} available)`}</span>
              <ui.TextInput value={filter()} onInput={setFilter} label="Filter models" placeholder="Type to filter" size="large" class="dridh-wide" autofocus />
            </label>
            <div class="dridh-models" role="list">
              <For each={matches()}>
                {(m: Json) => (
                  <button type="button" class={`dridh-choice ${model() === m.id ? "dridh-choice--on" : ""}`} onClick={() => { setModel(m.id); setTest(undefined) }}>
                    <span class="dridh-mono">{m.id}</span>
                    <span class="dridh-muted dridh-small">{[m.context ? `${Math.round(m.context / 1000)}k context` : "", m.prompt_price ? `$${(Number(m.prompt_price) * 1e6).toFixed(2)} / 1M in` : "", m.limit ? `limit: ${m.limit}` : ""].filter(Boolean).join(" · ")}</span>
                  </button>
                )}
              </For>
            </div>
          </Show>
          <Show when={models() && !models()!.listed}>
            <label class="dridh-field">
              <span class="dridh-field__label">Model</span>
              <ui.TextInput value={model()} onInput={(v: string) => { setModel(v); setTest(undefined) }} label="Model" size="large" class="dridh-wide dridh-mono" />
              <span class="dridh-field__hint">{models()!.note}</span>
            </label>
          </Show>
          <Show when={model()}><p class="dridh-small">Selected: <span class="dridh-mono">{model()}</span></p></Show>
          <Show when={preset()!.kind === "openai_compatible"}>
            <div class="dridh-callout dridh-callout--attention"><span>These models report their own confidence, not true probabilities. Jev stays advisory, but its readiness thresholds were tuned for SystemOne, so expect different flagging. Dridh records the provider, model and "self-reported" on every evaluation.</span></div>
          </Show>
          <Show when={busy().startsWith("Testing")}><div class="dridh-muted dridh-small"><ui.Loader size="small" /> {busy()}</div></Show>
          <Show when={test()}>
            <div class={`dridh-callout dridh-callout--${test()!.ok ? "success" : "danger"}`} role="status">
              <strong>{test()!.ok ? `Answered in ${(test()!.latency_ms / 1000).toFixed(1)} s.` : "The test did not pass."}</strong>
              <span>{test()!.ok ? "The model returned valid typed answers for the sample questions. Nothing from your project was sent." : test()!.detail}</span>
            </div>
          </Show>
          <fieldset class="dridh-field" style={{ border: "0", padding: "0", margin: "0" }}>
            <legend class="dridh-field__label">How should it be used?</legend>
            <label><input type="radio" name="jev-position" checked={position() === "first"} onChange={() => setPosition("first")} /> Make it the first choice{first() ? ` (${first().name} becomes the fallback)` : ""}</label>
            <label><input type="radio" name="jev-position" checked={position() === "fallback"} onChange={() => setPosition("fallback")} /> Add it as a fallback only{first() ? ` (${first().name} stays first)` : ""}</label>
          </fieldset>
          <span class="dridh-field__hint">Saved to dridh.yaml. The key is never stored, only its name.</span>
        </Show>
      </div>
    </ui.Dialog>
  )
}

const REPOSITORY_STATE: Record<string, Status> = {
  ready: { label: "Ready", tone: "success" },
  missing: { label: "Not on this computer", tone: "attention" },
  not_git: { label: "Not a Git repository", tone: "danger" },
  different_remote: { label: "Different remote", tone: "danger" },
}

/** The repositories a feature may change (`dridh ui repositories`): the anchor keeps the documents; a missing one is
 *  cloned into a folder the person confirms; another can be added by its folder or URL. */
function Repositories(props: { env: Env; project: string }) {
  const { ctx, desk } = props.env
  const ui = ctx.ui
  const [data, setData] = createSignal<Json>()
  const [error, setError] = createSignal<Failure>()
  const load = async () => {
    const reply = readReply<Json>(await desk.read({ project: props.project, args: ["ui", "repositories"] }).catch((e: unknown) => failure(e)))
    if (reply.ok) { setData(reply.data); setError(undefined) } else setError(reply.error)
  }
  createEffect(on(() => props.project, () => void load()))
  const anchorPath = () => String((data()?.repositories ?? [])[0]?.path ?? props.project)
  const add = () => ctx.dialogs.open((dialog) => (
    <AddRepositoryDialog env={props.env} project={props.project} anchorPath={anchorPath()} close={() => dialog.close()} done={load} />
  ))
  const clone = (item: Json) => ctx.dialogs.open((dialog) => (
    <CloneDialog env={props.env} project={props.project} repository={item} close={() => dialog.close()} done={load} />
  ))
  return (
    <section class="dridh-stack dridh-stack--tight" aria-labelledby="dridh-repositories">
      <div class="dridh-card__head">
        <h2 class="dridh-h2" id="dridh-repositories">Repositories</h2>
        <ui.Button variant="ghost" size="small" icon="plus" onClick={add}>Add a repository</ui.Button>
      </div>
      <Show when={error()}><Problem error={error()!} /></Show>
      <Show when={data()} fallback={<Show when={!error()}><div class="dridh-muted"><ui.Loader size="small" /></div></Show>}>
        <ul class="dridh-repos">
          <For each={data().repositories}>
            {(item: Json) => (
              <li class="dridh-repo">
                <span class="dridh-repo__icon"><ui.Icon name={item.anchor ? "pin" : "folder"} /></span>
                <span class="dridh-repo__body">
                  <span class="dridh-repo__name">{item.name}
                    <span class="dridh-muted dridh-small">{item.anchor ? " · anchor, keeps the documents" : ` · pull requests to ${item.base_branch}`}</span>
                  </span>
                  <span class="dridh-mono dridh-muted dridh-repo__path" title={item.url ?? ""}>{item.path}</span>
                  <Show when={item.reason && item.state !== "missing"}><span class={`dridh-small ${item.state === "ready" ? "dridh-muted" : "dridh-repo__reason"}`}>{item.reason}</span></Show>
                </span>
                <span class="dridh-repo__side">
                  <Pill status={REPOSITORY_STATE[item.state] ?? { label: item.state, tone: "neutral" }} env={props.env} />
                  <Show when={item.state === "missing" && item.can_clone}>
                    <ui.Button variant="neutral" size="small" icon="download" onClick={() => clone(item)}>Clone…</ui.Button>
                  </Show>
                </span>
              </li>
            )}
          </For>
        </ul>
        <Show when={!data().multi_repository}>
          <p class="dridh-muted dridh-small">Only this project. Add another repository when a feature also changes code there; the design then assigns each component to a repository.</p>
        </Show>
      </Show>
    </section>
  )
}

/** Add a repository: its folder on this computer, or its URL and the folder to clone it into (proposed, editable). */
function AddRepositoryDialog(props: { env: Env; project: string; anchorPath: string; close: () => void; done: () => Promise<void> }) {
  const { ctx, desk } = props.env
  const ui = ctx.ui
  const [name, setName] = createSignal("")
  const [source, setSource] = createSignal("")
  const [into, setInto] = createSignal("")
  const [edited, setEdited] = createSignal(false)
  const [busy, setBusy] = createSignal(false)
  const [error, setError] = createSignal<Failure>()
  const url = () => isRepositoryUrl(source())
  const slug = () => name().trim()
  createEffect(() => { if (!edited()) setInto(slug() ? besideAnchor(props.anchorPath, slug()) : "") })
  const ready = () => Boolean(slug() && source().trim() && (!url() || into().trim()))
  const submit = async () => {
    if (!ready() || busy()) return
    setBusy(true)
    setError(undefined)
    const args = ["repo", "add", slug(), source().trim(), ...(url() ? ["--into", into().trim()] : [])]
    const reply = readReply<Json>(await desk.record({ project: props.project, args }).catch((e: unknown) => failure(e)))
    setBusy(false)
    if (!reply.ok) return setError(reply.error)
    ctx.toast.show({ title: `${slug()} added`, description: reply.data?.cloned ? `Cloned into ${into().trim()} and indexed.` : "Its code is indexed for the agents.", variant: "success" })
    await props.done()
    props.close()
  }
  return (
    <ui.Dialog title="Add a repository" description="A repository this project's features may change. Dridh opens its pull requests there; the documents stay in this project." size="fit"
      footer={<><ui.Button variant="ghost" onClick={props.close}>Cancel</ui.Button>
        <ui.Button variant="contrast" icon={url() ? "download" : "plus"} busy={busy()} disabled={!ready()} onClick={() => void submit()}>{url() ? "Clone and add" : "Add"}</ui.Button></>}>
      <div class="dridh-dialog">
        <Show when={error()}><Problem error={error()!} /></Show>
        <label class="dridh-field">
          <span class="dridh-field__label">Name</span>
          <ui.TextInput value={name()} onInput={(v: string) => setName(v.toLowerCase().replace(/[^a-z0-9-]/g, "-"))} label="Name" placeholder="payments" size="large" class="dridh-wide" autofocus />
          <span class="dridh-field__hint">Lowercase letters, digits and hyphens. The design names components by it.</span>
        </label>
        <label class="dridh-field">
          <span class="dridh-field__label">Folder or URL</span>
          <ui.TextInput value={source()} onInput={setSource} onSubmit={() => void submit()} label="Folder or URL" placeholder="/work/payments or git@github.com:acme/payments.git" size="large" class="dridh-wide" />
        </label>
        <Show when={url()}>
          <label class="dridh-field">
            <span class="dridh-field__label">Clone into</span>
            <ui.TextInput value={into()} onInput={(v: string) => { setEdited(true); setInto(v) }} onSubmit={() => void submit()} label="Clone into" size="large" class="dridh-wide dridh-mono" />
            <span class="dridh-field__hint">Proposed: next to this project. Change it if you keep repositories elsewhere; the folders need no common parent.</span>
          </label>
        </Show>
      </div>
    </ui.Dialog>
  )
}

/** Clone a listed repository that is missing on this computer, into the folder the person confirms. */
function CloneDialog(props: { env: Env; project: string; repository: Json; close: () => void; done: () => Promise<void> }) {
  const { ctx, desk } = props.env
  const ui = ctx.ui
  const [into, setInto] = createSignal(String(props.repository.proposed_location ?? ""))
  const [busy, setBusy] = createSignal(false)
  const [error, setError] = createSignal<Failure>()
  const submit = async () => {
    if (!into().trim() || busy()) return
    setBusy(true)
    setError(undefined)
    const reply = readReply(await desk.record({ project: props.project, args: ["repo", "clone", props.repository.name, "--into", into().trim()] }).catch((e: unknown) => failure(e)))
    setBusy(false)
    if (!reply.ok) return setError(reply.error)
    ctx.toast.show({ title: `${props.repository.name} cloned`, description: into().trim(), variant: "success" })
    await props.done()
    props.close()
  }
  return (
    <ui.Dialog title={`Clone ${props.repository.name}`} description="This project lists it, but it is not on this computer." size="fit"
      footer={<><ui.Button variant="ghost" onClick={props.close}>Cancel</ui.Button>
        <ui.Button variant="contrast" icon="download" busy={busy()} disabled={!into().trim()} onClick={() => void submit()}>Clone here</ui.Button></>}>
      <div class="dridh-dialog">
        <Show when={error()}><Problem error={error()!} /></Show>
        <dl class="dridh-facts"><dt>From</dt><dd class="dridh-mono">{props.repository.url}</dd></dl>
        <label class="dridh-field">
          <span class="dridh-field__label">Clone into</span>
          <ui.TextInput value={into()} onInput={setInto} onSubmit={() => void submit()} label="Clone into" size="large" class="dridh-wide dridh-mono" autofocus />
          <span class="dridh-field__hint">Proposed: next to this project. Dridh uses your own Git access and clones only after you confirm.</span>
        </label>
      </div>
    </ui.Dialog>
  )
}

/** The latest run's pull requests and, when merging is on, Merge in order with a typed confirmation. */
/** Who decided: a person (with their name) or Dridh's own checks. Inline icons so they follow the theme colour. */
function PersonIcon() {
  return (<svg class="dridh-actor__icon" viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="5" r="3" fill="none" stroke="currentColor" stroke-width="1.5" />
    <path d="M2.5 14c.6-2.8 2.8-4.3 5.5-4.3s4.9 1.5 5.5 4.3" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" /></svg>)
}

function RobotIcon() {
  return (<svg class="dridh-actor__icon" viewBox="0 0 16 16" aria-hidden="true">
    <path d="M8 1.5v2" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" /><circle cx="8" cy="1.5" r="0.9" fill="currentColor" />
    <rect x="2.5" y="4" width="11" height="8.5" rx="2.2" fill="none" stroke="currentColor" stroke-width="1.5" />
    <circle cx="5.8" cy="7.6" r="1.1" fill="currentColor" /><circle cx="10.2" cy="7.6" r="1.1" fill="currentColor" />
    <path d="M6 10.4h4" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" />
    <path d="M1 7v2.5M15 7v2.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" /></svg>)
}

/** Post-approval automation (`ui state` .automation): whether Dridh may act, and what it is waiting on you for.
 * Read-only: the decisions it asks for are typed in a terminal (`dridh automation notifications`). */
function Automation(props: { automation: Json }) {
  const a = () => props.automation
  return (
    <section class="dridh-card dridh-stack dridh-stack--tight" aria-labelledby="dridh-automation">
      <div class="dridh-card__head">
        <h2 class="dridh-h2" id="dridh-automation">Automation</h2>
        <span class="dridh-muted dridh-small">{a().open ? `${a().open} waiting for you` : a().mode === "manual" ? "manual" : "post-approval"}</span>
      </div>
      <p class="dridh-muted dridh-small">{a().summary}</p>
      <For each={a().notifications ?? []}>
        {(n: Json) => <p class="dridh-small"><strong>{n.title}</strong> <span class="dridh-muted">{n.message}</span></p>}
      </For>
      <Show when={(a().decisions ?? []).length}>
        <h3 class="dridh-eyebrow">Recent decisions</h3>
        <ul class="dridh-decisions">
          <For each={a().decisions}>
            {(d: Json) => (
              <li class="dridh-decision">
                <span class={`dridh-actor dridh-actor--${d.actor === "HUMAN" ? "person" : "auto"}`}
                  title={d.actor === "HUMAN" ? `Decided by ${d.by}` : "Decided by Dridh's own checks (DRIDH-AUTO)"}>
                  {d.actor === "HUMAN" ? <PersonIcon /> : <RobotIcon />}
                  <span class="dridh-actor__name">{d.actor === "HUMAN" ? d.by : "Dridh"}</span>
                </span>
                <span class="dridh-small"><strong>{d.label}</strong> <span class="dridh-muted">{d.subject}</span>
                  <Show when={d.detail}><br /><span class="dridh-muted">{d.detail}</span></Show></span>
              </li>
            )}
          </For>
        </ul>
      </Show>
    </section>
  )
}

/** The compact status row (Jev, Search, Browse, Docker, Workspace) and its detail view: each item's reason, its
 *  fix and its action, from the one payload the terminal panel reads too. */
function StatusRow(props: { env: Env; project: string; status: Json; refresh: () => Promise<void> }) {
  const { ctx, desk } = props.env
  const [open, setOpen] = createSignal(false)
  const entries = () => statusEntries(props.status)
  const runnable = () => firstAction(props.status)
  const checked = (id: string) => checkedLine((props.status.items ?? []).find((item: Json) => item.id === id))
  const act = async () => {
    const action = runnable()
    if (!action) return
    const what = statusAction(action.command)  // the backend's command decides, never a fixed one
    if (what.kind === "searxng") {
      const reply = readReply<Json>(await desk.record({ project: props.project, args: what.command }).catch((e: unknown) => failure(e)))
      ctx.toast.show(reply.ok ? { title: "Dridh", description: "Web search is prepared.", variant: "success" }
        : { title: "Dridh", description: reply.error.message, variant: "error" })
      if (reply.ok) await props.refresh()
    } else if (what.kind === "workspace") {
      // Rebuilding or moving the workspace is a decision: the existing typed-confirmation dialog, never a click.
      const move = what.command[1] === "relocate"
      ctx.dialogs.open((dialog) => <TypedDecisionDialog env={props.env} project={props.project} args={what.command}
        title={move ? "Move the workspace to this folder" : "Rebuild the workspace"} action={move ? "Move it" : "Rebuild it"}
        description={move ? "The project moved. Dridh checks it is the same project, backs the workspace up and updates where it lives."
          : "Dridh backs the workspace up outside the project, moves the old one aside (never deletes it) and creates a fresh one here."}
        done={move ? "The workspace was moved" : "The workspace was rebuilt"} close={() => dialog.close()} />)
      await props.refresh()
    } else if (what.kind === "setup") {
      // The same provider/setup workflow the Evaluator section uses (no second implementation).
      ctx.dialogs.open((dialog) => <EvaluatorDialog env={props.env} project={props.project} close={() => dialog.close()} done={props.refresh} />)
    } else if (what.kind === "key") {
      // The same secure key entry the evaluator row uses; it checks Jev after saving and refreshes the panel.
      ctx.dialogs.open((dialog) => <JevKeyDialog env={props.env} project={props.project} provider={what.provider}
        close={() => dialog.close()} done={async () => { await props.refresh() }} />)
    } else if (what.kind === "check") {
      const reply = readReply<Json>(await desk.read({ project: props.project, args: ["jev", "check"] }).catch((e: unknown) => failure(e)))
      const results: Json[] = reply.ok ? (reply.data.results ?? []) : []
      if (!reply.ok) ctx.toast.show({ title: "Dridh", description: reply.error.message, variant: "error" })
      else if (!results.length) ctx.toast.show({ title: "Dridh", description: "Jev answered nothing; see the evaluator's line.", variant: "default" })
      else for (const r of results) {
        ctx.toast.show({ title: `${r.name} · ${r.model}`, description: r.ok ? `answered in ${(Number(r.latency_ms) / 1000).toFixed(1)} s` : String(r.detail),
          variant: r.ok ? "success" : "default" })
      }
      await props.refresh()
    }
  }
  return (
    <section class="dridh-stack dridh-stack--tight" aria-label="Status">
      <div class="dridh-card__head">
        <p class="dridh-small" aria-label="Jev, Search, Browse, Docker, Workspace">
          <For each={entries()}>{(entry: Json, at: () => number) => (
            <span class={`dridh-status-word dridh-status-word--${entry.state}`}>{(at() ? "  ·  " : "") + `${entry.label} ${entry.symbol} ${entry.word}`}</span>
          )}</For>
        </p>
        <button type="button" class="dridh-choice" onClick={() => setOpen((v) => !v)}>{open() ? "Hide details" : "Details"}</button>
      </div>
      <Show when={open()}>
        <div class="dridh-small dridh-stack dridh-stack--tight">
          {/* the key: what each symbol and colour means (the same rule the terminal panel shows) */}
          <p class="dridh-muted">{props.status.rule}</p>
          <For each={entries()}>{(item: Json) => (
            <div>
              <span class={`dridh-pill dridh-pill--${statusTone(item.state) === "success" ? "success" : statusTone(item.state) === "attention" ? "attention" : "neutral"}`}>{item.label} {item.symbol}</span>
              {" "}{item.reason}
              <Show when={item.id === "jev"}><span class="dridh-muted"> · {checked(item.id)}</span></Show>
              <Show when={item.action}><span class="dridh-muted"> · {item.action}{item.id === runnable()?.id ? "" : ""}</span></Show>
              <For each={item.details ?? []}>{(line: string) => <div class="dridh-muted dridh-small dridh-mono">{"  " + line}</div>}</For>
            </div>)}</For>
          <Show when={runnable()}>
            <div><button type="button" class="dridh-choice" onClick={() => void act()}>{runnable()!.label}</button>
              <span class="dridh-muted"> Nothing changes without you.</span></div>
          </Show>
          <Show when={!statusAttention(props.status).length}><div class="dridh-muted">Nothing needs attention.</div></Show>
        </div>
      </Show>
    </section>
  )
}


/** The engineering checks of the latest run: the rules in force, the feature-wide findings, and each story's card
 *  grouped as enforced, measured and reviewed (at most three findings each, the rest in the lot's detail view). */
function Engineering(props: { env: Env; project: string; engineering: Json }) {
  const e = () => props.engineering
  const [rulesOpen, setRulesOpen] = createSignal(false)
  const accept = (finding: Json) => props.env.ctx.dialogs.open((dialog) => (
    <EngineeringExceptionDialog env={props.env} project={props.project} finding={finding} close={() => dialog.close()} done={async () => {}} />
  ))
  return (
    <section class="dridh-card dridh-stack dridh-stack--tight" aria-labelledby="dridh-engineering">
      <div class="dridh-card__head">
        <h2 class="dridh-h2" id="dridh-engineering">Engineering</h2>
        <button type="button" class="dridh-choice" onClick={() => setRulesOpen((v) => !v)}>{rulesOpen() ? "Hide rules" : "Rules in force"}</button>
      </div>
      <Show when={emptyState(e())}>{(line: () => string) => <p class="dridh-muted dridh-small">{line()}</p>}</Show>
      <Show when={rulesOpen()}>
        <div class="dridh-small">
          <For each={Object.entries(e().thresholds ?? {})}>{([key, value]: [string, Json]) => (
            <div class="dridh-mono">{key} {String(value.value)} <span class="dridh-muted">from {value.source}</span></div>)}</For>
          <p class="dridh-muted">Layers: {(e().architecture?.layers ?? []).map((l: Json) => `${l.order} ${l.name}`).join(" → ") || "none defined"}
            {" · contexts: "}{(e().architecture?.contexts ?? []).map((c: Json) => `${c.id}${c.contract ? ` (${c.contract})` : ""}`).join(", ") || "none"}</p>
          <p class="dridh-muted">Change them in <code>dridh.yaml</code> (<code>standards:</code>) or the design's Engineering Standards; the panels do not edit them.</p>
        </div>
      </Show>
      <Show when={e().delivery}>
        <p class="dridh-small"><strong>Feature-wide:</strong> {e().delivery.blocking} blocking · {e().delivery.warnings} warnings</p>
        <For each={blockingFirst(e().delivery.findings ?? []).slice(0, 5)}>{(f: Json) => (
          <div class="dridh-small">
            <span class={`dridh-pill dridh-pill--${f.blocking ? "danger" : "attention"}`}>{f.blocking ? "blocking" : "warning"}</span>
            {" "}<code>{f.id}</code> {f.rule} · {String(f.message).slice(0, 160)} <span class="dridh-muted">{f.path}</span>
            <Show when={f.exception} fallback={<Show when={f.blocking}><button type="button" class="dridh-choice" onClick={() => accept(f)}>Accept…</button></Show>}>
              <div class="dridh-muted">{exceptionLine(f.exception)}</div>
            </Show>
          </div>)}</For>
      </Show>
      <For each={e().stories ?? []}>{(s: Json) => (
        <div class="dridh-small">
          <strong>{s.story_id}</strong>
          <Show when={s.reuse}><span class="dridh-muted">{` · reuse ${s.reuse.decision}: ${s.reuse.capability}`}{s.reuse.symbol ? ` (${s.reuse.symbol})` : ""}{s.reuse.reason ? ` — ${s.reuse.reason}` : ""}</span></Show>
          <Show when={s.reuse?.decision === "create" && s.reuse?.symbol}><span class="dridh-pill dridh-pill--attention">needs attention</span></Show>
          <For each={[...GROUP_ORDER]}>{(group: string) => (
            <Show when={group !== "reviewed" && (s.engineering?.groups?.[group] ?? []).length}>
              <div class="dridh-muted">{groupSummary({ [group]: s.engineering?.counts?.[group] ?? "" })}</div>
              <For each={s.engineering.groups[group]}>{(check: Json) => (
                <>
                  <div>{check.check} · {checkLabel(check.state)}{check.reason ? ` · ${String(check.reason).slice(0, 120)}` : ""}</div>
                  <For each={shownFindings(check.findings ?? []).shown}>{(f: string) => <div class="dridh-muted dridh-mono">{String(f).slice(0, 140)}</div>}</For>
                  <Show when={shownFindings(check.findings ?? []).more}>{(more: () => number) => <div class="dridh-muted">{more()} more in the lot detail</div>}</Show>
                  <For each={check.accepted ?? []}>{(a: Json) => <div class="dridh-small">{a.id} {String(a.line)}</div>}</For>
                </>
              )}</For>
            </Show>
          )}</For>
        </div>)}</For>
    </section>
  )
}


/** Accepting one engineering finding: the fields, then the same typed confirmation as every human decision. The panel
 *  never records it; the helper terminal runs `dridh quality accept` and Dridh checks the typed text. */
function EngineeringExceptionDialog(props: { env: Env; project: string; finding: Json; close: () => void; done: () => Promise<void> }) {
  const { ctx, desk, reviewer } = props.env
  const ui = ctx.ui
  const [name, setName] = createSignal(reviewer.value?.name ?? "")
  const [reason, setReason] = createSignal("")
  const [scope, setScope] = createSignal("feature")
  const [expires, setExpires] = createSignal("")
  const [step, setStep] = createSignal<"who" | "starting" | "type" | "saving">("who")
  const [challenge, setChallenge] = createSignal<Challenge>()
  const [typed, setTyped] = createSignal("")
  const [error, setError] = createSignal<Failure>()
  let finished = false
  onCleanup(() => { const c = challenge(); if (c && !finished) void desk.cancel(c.id) })
  const start = async () => {
    const who = name().trim()
    if (!who || !reason().trim() || !expires().trim()) return
    reviewer.set({ name: who })
    setError(undefined)
    setStep("starting")
    const args = ["quality", "accept", String(props.finding.id), "--reviewer", who, "--reason", reason().trim(), "--scope", scope(), "--expires", expires().trim()]
    const reply = readReply<Json>(await desk.begin({ project: props.project, args }).catch((e: unknown) => failure(e)))
    if (!reply.ok) { setError(reply.error); return setStep("who") }
    if (reply.data.done) { finished = true; await props.done(); return props.close() }
    setChallenge(reply.data as Challenge)
    setStep("type")
  }
  const confirm = async () => {
    const c = challenge()
    if (!c || typed() !== c.expected) return  // only the exact text is sent; Dridh checks it again
    setStep("saving")
    finished = true
    const reply = readReply(await desk.finish({ id: c.id, typed: typed() }).catch((e: unknown) => failure(e)))
    if (!reply.ok) {
      setChallenge(undefined)
      setTyped("")
      setError(reply.error.code === "APPROVAL_REQUIRED" ? { ...reply.error, recovery: "Press Continue and type the confirmation exactly as shown." } : reply.error)
      return setStep("who")
    }
    ctx.toast.show({ title: `Finding ${props.finding.id} accepted`, description: `Recorded under ${name().trim()} until ${expires()}.`, variant: "success" })
    await props.done()
    props.close()
  }
  return (
    <ui.Dialog title={`Accept ${props.finding.id}`}
      description="Recorded under your name. Agents cannot accept a finding; only you can, by typing the confirmation." size="fit"
      footer={<><ui.Button variant="ghost" onClick={props.close}>Cancel</ui.Button>
        <Show when={step() === "who" || step() === "starting"} fallback={
          <ui.Button variant="contrast" busy={step() === "saving"} disabled={typed() !== challenge()?.expected} onClick={() => void confirm()}>Accept</ui.Button>
        }>
          <ui.Button variant="contrast" busy={step() === "starting"} disabled={!name().trim() || !reason().trim() || !expires().trim()} onClick={() => void start()}>Continue</ui.Button>
        </Show></>}>
      <div class="dridh-dialog dridh-stack">
        <Show when={error()}><Problem error={error()!} /></Show>
        <dl class="dridh-facts">
          <dt>Finding</dt><dd class="dridh-mono">{props.finding.id} · {props.finding.rule}</dd>
          <dt>What it matched</dt><dd>{String(props.finding.message).slice(0, 300)}</dd>
          <dt>Where</dt><dd class="dridh-mono">{props.finding.path ?? ""}</dd>
        </dl>
        <Show when={step() === "who" || step() === "starting"}>
          <label class="dridh-field"><span class="dridh-field__label">Your name</span>
            <ui.TextInput value={name()} onInput={setName} label="Your name" placeholder="Recorded with the decision" size="large" class="dridh-wide" autofocus /></label>
          <label class="dridh-field"><span class="dridh-field__label">Reason</span>
            <ui.TextInput value={reason()} onInput={setReason} label="Reason" placeholder="Why the finding is accepted" size="large" class="dridh-wide" /></label>
          <label class="dridh-field"><span class="dridh-field__label">Scope</span>
            <ui.TextInput value={scope()} onInput={setScope} label="Scope" placeholder="story or feature" size="large" class="dridh-wide dridh-mono" /></label>
          <label class="dridh-field"><span class="dridh-field__label">Expires</span>
            <ui.TextInput value={expires()} onInput={setExpires} onSubmit={() => void start()} label="Expires" placeholder="YYYY-MM-DD" size="large" class="dridh-wide dridh-mono" /></label>
        </Show>
        <Show when={step() === "type" || step() === "saving"}>
          <p class="dridh-small">Dridh asks you to type exactly:</p>
          <p class="dridh-mono">{challenge()?.expected}</p>
          <ui.TextInput value={typed()} onInput={setTyped} onSubmit={() => void confirm()} label="Confirmation" placeholder="the exact text" size="large" class="dridh-wide dridh-mono" autofocus />
        </Show>
      </div>
    </ui.Dialog>
  )
}


function Delivery(props: { env: Env; project: string; delivery: Json }) {
  const { ctx } = props.env
  const ui = ctx.ui
  const d = () => props.delivery
  const merge = () => ctx.dialogs.open((dialog) => (
    <TypedDecisionDialog env={props.env} project={props.project} args={["deliver", "merge", d().run_id]} title="Merge the pull requests in order"
      description="Dridh merges each pull request on GitHub after the ones it depends on, only with its checks green, then the documents last. The first problem stops it; nothing is reverted."
      action="Merge" done={`Merged in order`} close={() => dialog.close()} />
  ))
  return (
    <section class="dridh-card dridh-stack dridh-stack--tight" aria-labelledby="dridh-delivery">
      <div class="dridh-card__head">
        <h2 class="dridh-h2" id="dridh-delivery">Pull requests</h2>
        <span class="dridh-muted dridh-small">{d().merged} of {d().pull_requests} merged</span>
      </div>
      <Show when={d().merge_enabled} fallback={
        <p class="dridh-muted dridh-small">Merging is yours on GitHub. To let Dridh merge them in order, set <code>delivery.merge: true</code> in <code>.opencode/dridh/dridh.yaml</code>.</p>}>
        <Show when={d().to_merge > 0} fallback={<p class="dridh-muted dridh-small">Every pull request of this run is merged.</p>}>
          <div><ui.Button variant="contrast" icon="branch" onClick={merge}>Merge {d().to_merge} in order…</ui.Button></div>
        </Show>
      </Show>
    </section>
  )
}

/** A decision with no reviewer name: Dridh shows what it will do and the phrase; the person types it. */
function TypedDecisionDialog(props: { env: Env; project: string; args: string[]; title: string; description: string; action: string; done: string; close: () => void }) {
  const { ctx, desk } = props.env
  const ui = ctx.ui
  const [challenge, setChallenge] = createSignal<Challenge>()
  const [typed, setTyped] = createSignal("")
  const [busy, setBusy] = createSignal(true)
  const [error, setError] = createSignal<Failure>()
  const [outcome, setOutcome] = createSignal<Json>()
  let finished = false
  onCleanup(() => { const c = challenge(); if (c && !finished) void desk.cancel(c.id) })
  void (async () => {
    const reply = readReply<Json>(await desk.begin({ project: props.project, args: props.args }).catch((e: unknown) => failure(e)))
    setBusy(false)
    if (!reply.ok) return setError(reply.error)
    if (reply.data.done) { finished = true; return setOutcome(reply.data.result) }
    setChallenge(reply.data as Challenge)
  })()
  const confirm = async () => {
    const c = challenge()
    if (!c || typed() !== c.expected) return  // only the exact text is sent; Dridh checks it again
    setBusy(true)
    finished = true
    const reply = readReply<Json>(await desk.finish({ id: c.id, typed: typed() }).catch((e: unknown) => failure(e)))
    setBusy(false)
    setChallenge(undefined)
    if (!reply.ok) return setError(reply.error)
    setOutcome(reply.data)
    ctx.toast.show({ title: reply.data?.complete ? props.done : "Stopped", description: reply.data?.reason ?? "", variant: reply.data?.complete ? "success" : "default" })
  }
  return (
    <ui.Dialog title={props.title} description={props.description} size="fit"
      footer={<><ui.Button variant="ghost" onClick={props.close}>{outcome() ? "Close" : "Cancel"}</ui.Button>
        <Show when={challenge()}><ui.Button variant="contrast" busy={busy()} disabled={typed() !== challenge()?.expected} onClick={() => void confirm()}>{props.action}</ui.Button></Show></>}>
      <div class="dridh-dialog">
        <Show when={error()}><Problem error={error()!} /></Show>
        <Show when={busy() && !challenge()}><div class="dridh-center"><ui.Loader size="large" /></div></Show>
        <Show when={challenge()}>
          <Show when={challenge()!.summary}><pre class="dridh-summary">{challenge()!.summary}</pre></Show>
          <div class="dridh-field" ref={(el) => setTimeout(() => el.querySelector("input")?.focus(), 50)}>
            <span class="dridh-field__label">To continue, type exactly</span>
            <code class="dridh-phrase">{challenge()!.expected}</code>
            <ui.TextInput value={typed()} onInput={setTyped} onSubmit={() => void confirm()} label="Confirmation" placeholder="Type the text above" size="large" class="dridh-wide" autofocus invalid={Boolean(typed()) && !challenge()!.expected.startsWith(typed())} />
            <span class={`dridh-field__hint ${typed() === challenge()!.expected ? "dridh-field__hint--ok" : ""}`}>{confirmHint(typed(), challenge()!.expected, "Matches.")}</span>
          </div>
        </Show>
        <Show when={outcome()}>
          <div class={`dridh-callout ${outcome().complete ? "dridh-callout--success" : "dridh-callout--attention"}`}>
            <strong>{outcome().complete ? `Merged ${outcome().merged?.length ?? 0} pull request(s), then the documents.` : `Stopped at ${outcome().stopped_at}.`}</strong>
            <Show when={outcome().reason}><span>{outcome().reason}</span></Show>
            <Show when={outcome().recovery}><span>{outcome().recovery}</span></Show>
          </div>
          <ul class="dridh-small"><For each={outcome().merged ?? []}>{(m: Json) => <li class="dridh-mono">{m.repository} #{m.number} {m.story_id}</li>}</For></ul>
        </Show>
      </div>
    </ui.Dialog>
  )
}

/** Under a typed confirmation: whether it matches yet. The action stays disabled until it does; Dridh checks it again. */
function confirmHint(typed: string, expected: string, ok: string): string {
  if (typed === expected) return ok
  if (typed && !expected.startsWith(typed)) return "Does not match the text above. Nothing is recorded until it does."
  return "Dridh checks the text exactly; it is not filled in for you."
}

const TREE_TONE: Record<string, Tone> = {
  approved: "success", in_review: "attention", stale: "danger", edited: "attention", changes_requested: "danger",
  missing: "danger", recorded: "neutral", untracked: "neutral", rejected: "danger", evidence_stale: "attention",
}

/** Every document Dridh wrote (`dridh ui documents`): one folder per feature, folders open and close, a reviewable
 *  document opens in the reading view. Refreshed when the feature's state changes. */
function DocumentTree(props: { env: Env; project: string; state: Json; onOpen: (stage: string) => void }) {
  const { ctx, desk } = props.env
  const ui = ctx.ui
  const [tree, setTree] = createSignal<Json>()
  const [error, setError] = createSignal<Failure>()
  const [closed, setClosed] = createSignal<Record<string, boolean>>({})
  const load = async () => {
    const reply = readReply<Json>(await desk.read({ project: props.project, args: ["ui", "documents"] }).catch((e: unknown) => failure(e)))
    if (reply.ok) { setTree(reply.data); setError(undefined) } else setError(reply.error)
  }
  // Reload when anything Dridh shows about the documents changes (a new document, a tick, an approval, a new stage).
  createEffect(on(() => JSON.stringify([props.project, props.state?.feature?.stage, props.state?.documents]), () => void load()))
  const stageOf = (path: string) => Object.entries(props.state?.documents ?? {}).find(([, d]: [string, Json]) => d.document === path)?.[0]
  const toggle = (key: string) => setClosed((all) => ({ ...all, [key]: !all[key] }))
  const features = () => (tree()?.features ?? []).filter((f: Json) => f.folder)
  const research = (): Json[] => tree()?.research ?? []
  const openResearch = (session: string) => ctx.dialogs.open((dialog) => (
    <ResearchReader env={props.env} project={props.project} session={session} close={() => dialog.close()} />
  ))

  const Nodes = (p: { nodes: Json[]; depth: number; parent: string }): JSX.Element => (
    <ul class="dridh-tree" role={p.depth ? "group" : undefined}>
      <For each={p.nodes}>
        {(node: Json) => {
          const key = `${p.parent}/${node.name}`
          return node.type === "folder" ? (
            <li role="treeitem" aria-expanded={!closed()[key]}>
              <button type="button" class="dridh-tree__row" style={{ "padding-left": `${8 + p.depth * 16}px` }} onClick={() => toggle(key)}>
                <ui.Icon name={closed()[key] ? "chevron-right" : "chevron-down"} size="small" />
                <span class="dridh-mono">{node.name}/</span>
              </button>
              <Show when={!closed()[key]}><Nodes nodes={node.children} depth={p.depth + 1} parent={key} /></Show>
            </li>
          ) : (
            <li role="treeitem">
              <button type="button" class={`dridh-tree__row ${stageOf(node.path) || node.session ? "" : "dridh-tree__row--plain"}`} style={{ "padding-left": `${24 + p.depth * 16}px` }}
                title={stageOf(node.path) || node.session ? `Open ${node.path}` : node.path}
                onClick={() => { if (node.session) return openResearch(node.session); const stage = stageOf(node.path); if (stage) props.onOpen(stage) }}>
                <ui.Icon name="file-document" size="small" />
                <span class="dridh-mono dridh-tree__name">{node.name}</span>
                <span class={`dridh-tree__status dridh-tree__status--${TREE_TONE[node.status] ?? "neutral"}`}>{node.label}</span>
              </button>
            </li>
          )
        }}
      </For>
    </ul>
  )

  return (
    <section class="dridh-stack dridh-stack--tight" aria-labelledby="dridh-all-documents">
      <div class="dridh-card__head">
        <h2 class="dridh-h2" id="dridh-all-documents">All documents</h2>
        <span class="dridh-mono dridh-muted">{(props.state?.repositories ?? []).length ? `${props.state.repositories[0].name}: ` : ""}{tree()?.root ?? "docs/dridh"}/</span>
      </div>
      <Show when={error()}><Problem error={error()!} /></Show>
      <Show when={tree()} fallback={<Show when={!error()}><div class="dridh-muted"><ui.Loader size="small" /></div></Show>}>
        <Show when={features().length || research().length || tree().other?.length} fallback={<p class="dridh-muted">No documents yet. They appear here as the agents write them.</p>}>
          <div class="dridh-tree-card" role="tree" aria-label="All documents">
            <For each={features()}>
              {(feature: Json) => {
                const key = feature.folder
                return (
                  <div class="dridh-tree__feature">
                    <button type="button" class="dridh-tree__row dridh-tree__row--feature" aria-expanded={!closed()[key]} onClick={() => toggle(key)}>
                      <ui.Icon name={closed()[key] ? "chevron-right" : "chevron-down"} size="small" />
                      <span class="dridh-mono dridh-tree__name">{String(feature.folder).split("/").at(-1)}/</span>
                      <span class="dridh-muted">{feature.name} · {feature.stage_label}</span>
                    </button>
                    <Show when={!closed()[key]}>
                      <Show when={feature.tree.length} fallback={<p class="dridh-muted dridh-tree__empty">No documents yet.</p>}>
                        <Nodes nodes={feature.tree} depth={1} parent={key} />
                      </Show>
                    </Show>
                  </div>
                )
              }}
            </For>
            <Show when={research().length}>
              <div class="dridh-tree__feature">
                <div class="dridh-tree__row dridh-tree__row--feature dridh-muted">Research</div>
                <For each={research()}>
                  {(r: Json) => (
                    <div class="dridh-tree__feature">
                      <button type="button" class="dridh-tree__row dridh-tree__row--feature" onClick={() => openResearch(r.session_id)}>
                        <ui.Icon name="file-document" size="small" />
                        <span class="dridh-mono dridh-tree__name">{String(r.folder).split("/").at(-1)}/</span>
                        <span class="dridh-muted">{r.session_id} · {r.dossier ? `${String(r.dossier.status).replace("_", " ").toLowerCase()}${r.dossier.stale ? " · stale" : ""}` : "no dossier yet"}</span>
                      </button>
                      <Show when={r.tree.length}>
                        <Nodes nodes={r.tree.map((n: Json) => ({ ...n, session: r.session_id }))} depth={2} parent={r.folder} />
                      </Show>
                    </div>
                  )}
                </For>
              </div>
            </Show>
            <Show when={tree().other?.length}>
              <div class="dridh-tree__feature">
                <div class="dridh-tree__row dridh-tree__row--feature dridh-muted">Older documents (before feature folders)</div>
                <Nodes nodes={tree().other} depth={1} parent="other" />
              </div>
            </Show>
          </div>
        </Show>
      </Show>
    </section>
  )
}

/** A Research Dossier in a reading dialog: rendered text, status, staleness and the person's decision (Approve, Request
 *  changes, Reject) with Dridh's typed confirmation, as amended in RESEARCH.md §9. Approval is disabled while cited
 *  evidence is stale; Dridh refuses it too. */
function ResearchReader(props: { env: Env; project: string; session: string; close: () => void; inline?: boolean }) {
  const { ctx, desk } = props.env
  const ui = ctx.ui
  const [view, setView] = createSignal<Json>()
  const [error, setError] = createSignal<Failure>()
  const [tocOpen, setTocOpen] = createSignal(false)
  // The readable report first, when it was written; the dossier (the record) is one click away.
  const [showDossier, setShowDossier] = createSignal(false)
  const reading = () => (view()?.report_text && !showDossier() ? "report" : "dossier")
  let body: HTMLElement | undefined
  // A dossier runs to dozens of screens: its sections, as the feature documents list theirs, jump to each part.
  const sections = createMemo((): Json[] => ((reading() === "report" ? view()?.report_sections : view()?.sections) ?? []).filter((s: Json) => s.level >= 2 && s.level <= 3))
  const jump = (title: string) => {
    const headings = body?.querySelectorAll("h1, h2, h3, h4") ?? []
    const target = [...headings].find((h) => h.textContent?.trim() === title) ?? [...headings].find((h) => h.textContent?.includes(title))
    target?.scrollIntoView({ behavior: "smooth", block: "start" })
    setTocOpen(false)
  }
  // One layer at a time (from the UX review: the decision opened over the reader, two dimmed layers): the reader
  // closes and the decision dialog, which names the dossier and its revision, takes its place.
  const decide = (verb: "approve" | "request-changes" | "reject") => {
    const session = { session_id: props.session, dossier: view().dossier }
    props.close()
    ctx.dialogs.open((dialog) => (
      <ResearchDecisionDialog env={props.env} project={props.project} session={session} verb={verb} close={() => dialog.close()} done={async () => {}} />
    ))
  }
  void (async () => {
    const reply = readReply<Json>(await desk.read({ project: props.project, args: ["ui", "research-dossier", props.session] }).catch((e: unknown) => failure(e)))
    if (reply.ok) setView(reply.data); else setError(reply.error)
  })()
  // Inline (in the Research tab, the whole side panel) by default; a dialog only where a dialog is all there is.
  const content = () => (
      <div class={props.inline ? "dridh-stack" : "dridh-dialog dridh-stack"}>
        <Show when={error()}><Problem error={error()!} /></Show>
        <Show when={view()} fallback={<Show when={!error()}><ui.Loader size="small" /></Show>}>
          <Show when={view().dossier} fallback={<p class="dridh-muted">No dossier yet. {view().session?.shown_as} · {view().session?.step}</p>}>
            <p class="dridh-small">
              <span class={`dridh-pill dridh-pill--${view().dossier.status === "APPROVED" ? "success" : view().dossier.status === "REJECTED" ? "danger" : "attention"}`}>
                {String(view().dossier.status).replace("_", " ").toLowerCase()}</span>
              <span class="dridh-muted"> revision {view().dossier.revision} · SHA-256 {String(view().dossier.markdown_sha256).slice(0, 12)}…</span>
            </p>
            <Show when={view().dossier.stale}>
              <div class="dridh-callout dridh-callout--attention" role="alert">Stale: {(view().dossier.stale_reasons ?? []).join("; ")}</div>
            </Show>
            <Show when={view().report_text} fallback={<p class="dridh-muted dridh-small">{view().report_note || "No readable report yet: the Report Writer writes it from this dossier. The dossier below is the record."}</p>}>
              <div class="dridh-actions" role="tablist" aria-label="Report or dossier">
                <ui.Button variant={reading() === "report" ? "contrast" : "ghost"} size="small" onClick={() => setShowDossier(false)}>Report</ui.Button>
                <ui.Button variant={reading() === "dossier" ? "contrast" : "ghost"} size="small" onClick={() => setShowDossier(true)}>Dossier (the record)</ui.Button>
                <span class="dridh-muted dridh-small">{reading() === "report" ? `Report revision ${view().report.revision}, from dossier revision ${view().report.dossier_revision}. Your decision binds both.` : "Every finding, excerpt, calculation and source."}</span>
              </div>
            </Show>
            <Show when={view().dossier.status === "IN_REVIEW"}>
              <p class="dridh-small"><strong>Your decision.</strong>{view().dossier.stale
                ? " Approval is disabled while cited evidence is stale; you can request changes or reject."
                : " Approve, request changes or reject this revision; you type a confirmation that names it."}</p>
              <div class="dridh-actions">
                <For each={[["approve", "Approve…"], ["request-changes", "Request changes…"], ["reject", "Reject…"]] as const}>
                  {([verb, label]) => <ui.Button variant={verb === "approve" ? "contrast" : "ghost"} size="small"
                    disabled={verb === "approve" && Boolean(view().dossier.stale)}
                    onClick={() => decide(verb)}>{label}</ui.Button>}
                </For>
              </div>
            </Show>
            <div class="dridh-doc__grid">
              <Show when={sections().length}>
                <nav class={`dridh-toc ${tocOpen() ? "dridh-toc--open" : ""}`} aria-label="Contents">
                  <button type="button" class="dridh-toc__toggle" aria-expanded={tocOpen()} onClick={() => setTocOpen((v) => !v)}>
                    <ui.Icon name="bullet-list" size="small" /> Contents <span class="dridh-muted">({sections().length})</span>
                  </button>
                  <ul class="dridh-toc__list">
                    <For each={sections()}>
                      {(s: Json) => <li class={`dridh-toc__item dridh-toc__item--l${s.level}`}><button type="button" onClick={() => jump(s.title)}>{s.title}</button></li>}
                    </For>
                  </ul>
                </nav>
              </Show>
              <article class="dridh-prose" ref={body}><ui.Markdown text={reading() === "report" ? (view().report_reader || view().report_text) : view().text} /></article>
            </div>
          </Show>
        </Show>
      </div>
  )
  return (
    <Show when={props.inline} fallback={
      <ui.Dialog title={`Research ${props.session}`} description={view()?.session?.question ?? ""} size="x-large"
        footer={<ui.Button variant="ghost" onClick={props.close}>Close</ui.Button>}>{content()}</ui.Dialog>}>
      <div class="dridh-pad dridh-stack">
        <div><ui.Button variant="ghost" size="small" icon="arrow-left" onClick={props.close}>Back to {props.session}</ui.Button></div>
        <header class="dridh-head"><div class="dridh-eyebrow">Research {props.session} · {reading() === "report" ? "report" : "dossier"}</div>
          <p class="dridh-muted">{view()?.session?.question ?? ""}</p></header>
        {content()}
      </div>
    </Show>
  )
}

function Meter(props: { done: number; total: number; unit?: string; text?: string }) {
  return (
    <span class="dridh-meter" role="progressbar" aria-valuemin={0} aria-valuemax={props.total} aria-valuenow={props.done}>
      <span class="dridh-meter__bar"><span style={{ width: `${props.total ? (100 * props.done) / props.total : 0}%` }} /></span>
      <span class="dridh-meter__text">{props.text ?? `${props.done} of ${props.total} ${props.unit ?? "checked"}`}</span>
    </span>
  )
}

function DocumentView(props: {
  env: Env; project: string; stage: string; state: Json; screen: SessionScreen; onBack: () => void; refresh: () => Promise<void>
  focus?: string; onJourneys?: () => void
}) {
  const { ctx, desk } = props.env
  const ui = ctx.ui
  const summary = () => props.state.documents[props.stage] // from ui state: refreshed every 5 s
  const [doc, setDoc] = createSignal<Json>()
  const [text, setText] = createSignal<string>()
  const [error, setError] = createSignal<Failure>()
  const [busyItem, setBusyItem] = createSignal<string>()
  const [tocOpen, setTocOpen] = createSignal(false)
  let body: HTMLElement | undefined
  let checklistCard: HTMLElement | undefined

  const load = async () => {
    const reply = readReply<Json>(await desk.read({ project: props.project, args: ["ui", "document", props.stage] }).catch((e: unknown) => failure(e)))
    if (reply.ok) {
      setDoc(reply.data)
      if (reply.data?.text !== text()) setText(String(reply.data?.text ?? "")) // re-draw the text only when it changed
      setError(undefined)
    } else setError(reply.error)
  }
  // Reload when the document or its review changes (a new revision, a tick from the terminal, an approval).
  createEffect(on(() => `${summary()?.sha256}|${summary()?.review?.ticked}|${summary()?.review?.status}|${summary()?.status}`, () => void load()))

  const review = () => doc()?.review
  const status = () => documentStatus(summary())
  const noun = () => DOCUMENTS.find((d) => d.key === props.stage)?.noun ?? "document"
  const remaining = () => (review() ? review().total - review().ticked : 0)
  const reviewOpen = () => review()?.status === "OPEN"
  const sections = createMemo((): Json[] => (doc()?.sections ?? []).filter((s: Json) => s.level >= 2 && s.level <= 3))

  const jump = (title: string) => {
    const headings = body?.querySelectorAll("h1, h2, h3, h4") ?? []
    const target = [...headings].find((h) => h.textContent?.trim() === title) ?? [...headings].find((h) => h.textContent?.includes(title))
    target?.scrollIntoView({ behavior: "smooth", block: "start" })
    setTocOpen(false)
  }

  // Opened from a journey: scroll to that use case once its text is drawn.
  createEffect(on(text, (drawn) => { if (drawn !== undefined && props.focus) setTimeout(() => jump(props.focus!), 150) }))

  const tick = async (item: Json) => {
    if (busyItem() || !reviewOpen()) return
    setBusyItem(item.item)
    const reply = readReply(await desk.record({ project: props.project, args: ["reviews", "checklist", review().id, item.item, item.checked ? "--unchecked" : "--checked"] }).catch((e: unknown) => failure(e)))
    if (!reply.ok) ctx.toast.show({ title: "Could not update the checklist", description: reply.error.message, variant: "error" })
    await load()
    void props.refresh()
    setBusyItem(undefined)
  }

  /** Diagrams are drawn small in a narrow panel: a click opens one large, with its title from the nearest heading. */
  const enlarge = (event: MouseEvent) => {
    const svg = (event.target as Element | null)?.closest?.("svg[aria-roledescription]")
    if (!svg) return
    let heading: Element | null = svg
    while (heading && !/^H[1-4]$/.test(heading.tagName)) heading = heading.previousElementSibling ?? heading.parentElement
    const title = heading && heading !== svg ? heading.textContent?.trim() || "Diagram" : "Diagram"
    // The app colours a diagram through the box it sits in (lines, labels, background), so the box is copied with it,
    // and its computed colours are carried over in case its rules depend on where it sits in the document.
    const box = (svg.parentElement ?? svg) as HTMLElement
    const look = getComputedStyle(box)
    const copy = box.cloneNode(true) as HTMLElement
    const drawing = (copy.tagName.toLowerCase() === "svg" ? copy : copy.querySelector("svg")) as SVGElement | null
    if (drawing) {
      drawing.removeAttribute("width")
      drawing.removeAttribute("height")
      drawing.style.maxWidth = "100%"
      drawing.style.width = "100%"
      drawing.style.height = "auto"
    }
    copy.style.width = "100%"
    copy.style.maxWidth = "none"
    copy.style.backgroundColor = look.backgroundColor
    copy.style.color = look.color
    copy.style.cursor = "default"
    ctx.dialogs.open(() => (
      <ui.Dialog title={title} size="x-large"><div class="dridh-diagram" style={{ "background-color": look.backgroundColor }}>{copy}</div></ui.Dialog>
    ))
  }

  const approve = () => ctx.dialogs.open((dialog) => (
    <ApproveDialog env={props.env} project={props.project} noun={noun()} doc={doc()} approve={summary().approve}
      close={() => dialog.close()} done={async () => { await props.refresh(); await load() }} />
  ))
  let page: HTMLDivElement | undefined
  onMount(() => page?.focus())  // the reading view takes focus, so a letter is a shortcut, not a message

  const requestChanges = () => ctx.dialogs.open((dialog) => (
    <ChangesDialog env={props.env} noun={noun()} file={String(doc()?.path ?? summary()?.document ?? "")} screen={props.screen} close={() => dialog.close()} />
  ))

  // The terminal panel's reader shortcuts (a approve, c request changes), through the one tested rule: only while
  // this view is open, no dialog is open and no input has focus. The app's own shortcuts are leader/ctrl based.
  // Captured on window (as the journey view does), so the listener sees the key before the app's keymap; when it
  // declines, the hint says what had focus, so the reason is visible instead of silent.
  const [keyNote, setKeyNote] = createSignal("")
  createEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return
      const active = document.activeElement as HTMLElement | null
      const tag = (active?.tagName ?? "").toLowerCase()
      const inDialog = Boolean(active?.closest?.('[role="dialog"], [aria-modal="true"], .dridh-dialog'))
      const inView = !active || active === document.body || tag === "html" || Boolean(page?.contains(active))
      const inputFocused = Boolean(active?.isContentEditable) || ["input", "textarea", "select"].includes(tag) || !inView
      const action = readingKey(event.key.toLowerCase(), {
        readingViewOpen: true, dialogOpen: inDialog, inputFocused,
        reviewOpen: Boolean(reviewOpen()), canApprove: remaining() === 0,
      })
      if (!action) {
        if (["a", "c"].includes(event.key.toLowerCase())) {
          setKeyNote(`${event.key} did nothing: ${inDialog ? "a dialog has focus" : `focus is ${tag || "nowhere"}${active?.isContentEditable ? " (editable)" : ""}`}`)
        }
        return
      }
      event.preventDefault()
      event.stopPropagation()
      setKeyNote("")
      if (action === "approve") approve()
      else requestChanges()
    }
    window.addEventListener("keydown", onKey, true)
    onCleanup(() => window.removeEventListener("keydown", onKey, true))
  })

  return (
    <div class="dridh-doc" tabindex="-1" ref={page}>
      <div class="dridh-doc__bar">
        <ui.IconButton icon="arrow-left" label="Back to the overview" onClick={props.onBack} />
        <div class="dridh-doc__heading">
          <span class="dridh-doc__title">{summary()?.label}</span>
          <span class="dridh-mono dridh-muted">{doc()?.path ?? summary()?.document}</span>
        </div>
        <Show when={props.stage === "use_cases" && props.onJourneys}>
          <ui.Button variant="ghost" size="small" icon="eye" onClick={() => props.onJourneys!()}>Visualise</ui.Button>
        </Show>
        <Pill status={status()} env={props.env} />
      </div>

      <Show when={error()}><div class="dridh-pad"><Problem error={error()!} /></div></Show>
      <Show when={!doc() && !error()}><div class="dridh-center"><ui.Loader size="large" /><span>Opening the document…</span></div></Show>

      <Show when={doc()}>
        <div class="dridh-doc__scroll">
          <div class="dridh-doc__meta">
            <span class="dridh-chip dridh-mono" title={doc().sha256}>rev {String(doc().sha256 ?? "").slice(0, 12)}</span>
            <Show when={doc().validation}>
              <span class={`dridh-chip ${doc().validation.ok ? "dridh-chip--success" : "dridh-chip--danger"}`}>
                {doc().validation.ok ? "Checks passed" : `${doc().validation.errors.length} check(s) failed`}
                {doc().validation.warnings?.length ? ` · ${doc().validation.warnings.length} warning(s)` : ""}
              </span>
            </Show>
            <Show when={doc().jev?.decision}><span class="dridh-chip">Jev: {doc().jev.decision} (advisory)</span></Show>
          </div>

          <Show when={doc().concerns?.length}>
            <div class="dridh-callout dridh-callout--attention">
              <strong>Open concerns</strong>
              <ul><For each={doc().concerns}>{(c: Json) => <li>{typeof c === "string" ? c : c.text ?? JSON.stringify(c)}</li>}</For></ul>
            </div>
          </Show>

          <div class="dridh-doc__grid">
            <nav class={`dridh-toc ${tocOpen() ? "dridh-toc--open" : ""}`} aria-label="On this page">
              <button type="button" class="dridh-toc__toggle" aria-expanded={tocOpen()} onClick={() => setTocOpen((v) => !v)}>
                <ui.Icon name="bullet-list" size="small" /> On this page <span class="dridh-muted">({sections().length})</span>
              </button>
              <ul class="dridh-toc__list">
                <For each={sections()}>
                  {(s: Json) => <li class={`dridh-toc__item dridh-toc__item--l${s.level}`}><button type="button" onClick={() => jump(s.title)}>{s.title}</button></li>}
                </For>
              </ul>
            </nav>
            <article class="dridh-prose" ref={body} onClick={enlarge}>
              <Show when={text() !== undefined}><ui.Markdown text={text()!} /></Show>
            </article>
          </div>

          <Show when={review()}>
            <section class="dridh-card" aria-labelledby="dridh-checklist" ref={checklistCard}>
              <div class="dridh-card__head">
                <h2 class="dridh-h2" id="dridh-checklist">Review checklist</h2>
                <Show when={review().total}><Meter done={review().ticked} total={review().total} /></Show>
              </div>
              <Show when={review().status === "APPROVED"}>
                <div class="dridh-callout dridh-callout--success"><strong>Approved{review().approved_by ? ` by ${review().approved_by}` : ""}.</strong>
                  <span>If the document changes, the approval goes stale and it is reviewed again.</span></div>
              </Show>
              <ul class="dridh-checklist">
                <For each={review().items ?? []}>
                  {(item: Json) => (
                    <li>
                      <label class={`dridh-check ${item.checked ? "dridh-check--on" : ""}`}>
                        <input type="checkbox" checked={item.checked} disabled={!reviewOpen() || Boolean(busyItem())} onChange={() => void tick(item)} />
                        <span>{item.item}</span>
                        <Show when={busyItem() === item.item}><ui.Loader size="small" /></Show>
                      </label>
                    </li>
                  )}
                </For>
              </ul>
            </section>
          </Show>
        </div>

        <Show when={reviewOpen()}>
          <div class="dridh-actions">
            <button type="button" class="dridh-actions__hint" onClick={() => checklistCard?.scrollIntoView({ behavior: "smooth", block: "start" })}>
              {remaining() > 0 ? `${remaining()} checklist item${remaining() === 1 ? "" : "s"} left to check` : "Checklist complete"}
              <ui.Icon name="chevron-down" size="small" />
            </button>
            <span class="dridh-muted dridh-small">{readingHint({ reviewOpen: Boolean(reviewOpen()), canApprove: remaining() === 0 })}
              {keyNote() ? ` · ${keyNote()}` : ""}</span>
            <ui.Tooltip value="c">
              <ui.Button variant="neutral" icon="pencil-line" onClick={requestChanges}>Request changes</ui.Button>
            </ui.Tooltip>
            <ui.Tooltip value={(remaining() > 0 ? "Check every item on the review checklist first" : `Approve this ${noun()} under your name`) + " (a)"}>
              <ui.Button variant="contrast" icon="check" disabled={remaining() > 0} onClick={approve}>Approve</ui.Button>
            </ui.Tooltip>
          </div>
        </Show>
      </Show>
    </div>
  )
}

/** A research decision in the app: the person's name (and reason), then Dridh's own typed confirmation naming the
 *  session, the dossier revision and its hash. Dridh runs the same command as in a terminal (`dridh research approve`,
 *  `reject`, `request-changes`) in a private pseudo-terminal; agents cannot reach it (RESEARCH.md §9). */
function ResearchDecisionDialog(props: { env: Env; project: string; session: Json; verb: "approve" | "request-changes" | "reject" | "confirm"; close: () => void; done: () => Promise<void>; screen?: SessionScreen }) {
  const { ctx, desk, reviewer } = props.env
  const ui = ctx.ui
  const WORDS = { approve: ["Approve", "approved"], "request-changes": ["Request changes to", "sent back for changes"], reject: ["Reject", "rejected"],
    confirm: ["Confirm the comparison of", "comparison confirmed"] } as const
  const [name, setName] = createSignal(reviewer.value?.name ?? "")
  const [reason, setReason] = createSignal("")
  const [step, setStep] = createSignal<"who" | "starting" | "type" | "saving">("who")
  const [challenge, setChallenge] = createSignal<Challenge>()
  const [typed, setTyped] = createSignal("")
  const [error, setError] = createSignal<Failure>()
  const needsReason = props.verb !== "approve" && props.verb !== "confirm"
  let finished = false
  onCleanup(() => { const c = challenge(); if (c && !finished) void desk.cancel(c.id) })
  const d = () => props.session.dossier ?? {}
  const start = async () => {
    const who = name().trim()
    if (!who || (needsReason && !reason().trim())) return
    reviewer.set({ name: who })
    setError(undefined)
    setStep("starting")
    const args = ["research", props.verb, props.session.session_id, "--reviewer", who, ...(needsReason ? ["--reason", reason().trim()] : [])]
    const reply = readReply<Json>(await desk.begin({ project: props.project, args }).catch((e: unknown) => failure(e)))
    if (!reply.ok) { setError(reply.error); return setStep("who") }
    if (reply.data.done) { finished = true; await props.done(); return props.close() }
    setChallenge(reply.data as Challenge)
    setStep("type")
  }
  const confirm = async () => {
    const c = challenge()
    if (!c || typed() !== c.expected) return  // only the exact text is sent; Dridh checks it again
    setStep("saving")
    finished = true
    const reply = readReply(await desk.finish({ id: c.id, typed: typed() }).catch((e: unknown) => failure(e)))
    if (!reply.ok) {
      setChallenge(undefined)
      setTyped("")
      setError(reply.error.code === "APPROVAL_REQUIRED" ? { ...reply.error, recovery: "Press Continue and type the confirmation exactly as shown." } : reply.error)
      return setStep("who")
    }
    // A confirmed comparison is what the Researcher waits for to map and score it: as for the brief, the message that
    // goes on is put in the message box for the person to send.
    const handover = props.verb === "confirm" && props.screen
    if (handover) {
      props.screen!.composer.setText(`I confirmed the comparison of ${props.session.session_id}. Go on with the research.`)
      props.screen!.composer.focus()
    }
    ctx.toast.show({ title: `Research ${props.session.session_id} ${WORDS[props.verb][1]}`, description: `Recorded by Dridh under ${name().trim()}.${handover ? " Press Enter to send the message in the box: the Researcher goes on." : ""}`, variant: "success" })
    await props.done()
    props.close()
  }
  const matches = () => Boolean(challenge()) && typed() === challenge()!.expected
  return (
    <ui.Dialog title={`${WORDS[props.verb][0]} research ${props.session.session_id}`}
      description="Recorded under your name. Agents cannot decide on research; only you can, by typing the confirmation." size="fit"
      footer={<><ui.Button variant="ghost" onClick={props.close}>Cancel</ui.Button>
        <Show when={step() === "who" || step() === "starting"} fallback={
          <ui.Button variant="contrast" busy={step() === "saving"} disabled={typed() !== challenge()?.expected} onClick={() => void confirm()}>{WORDS[props.verb][0].split(" ")[0]}</ui.Button>}>
          <ui.Button variant="contrast" busy={step() === "starting"} disabled={!name().trim() || (needsReason && !reason().trim())} onClick={() => void start()}>Continue</ui.Button>
        </Show></>}>
      <div class="dridh-dialog">
        <Show when={error()}><Problem error={error()!} /></Show>
        <Show when={props.verb === "confirm"} fallback={
          <dl class="dridh-facts">
            <dt>Dossier</dt><dd class="dridh-mono">{d().path}</dd>
            <dt>Revision</dt><dd class="dridh-mono">{d().revision} · {String(d().markdown_sha256 ?? "").slice(0, 16)}…</dd>
            <Show when={d().stale}><dt>Stale</dt><dd>{(d().stale_reasons ?? []).join("; ") || "its evidence changed"}</dd></Show>
          </dl>}>
          <p class="dridh-small">You confirm the options, criteria, weights and assumptions together. Nothing is scored until you do: the
            weights are yours, not the model's. Dridh shows them next, then asks you to type the confirmation.</p>
        </Show>
        <Show when={step() === "who" || step() === "starting"}>
          <label class="dridh-field">
            <span class="dridh-field__label">Your name</span>
            <ui.TextInput value={name()} onInput={setName} onSubmit={() => void start()} label="Your name" placeholder="Recorded with the decision" size="large" class="dridh-wide" autofocus />
          </label>
          <Show when={needsReason}>
            <label class="dridh-field">
              <span class="dridh-field__label">{props.verb === "reject" ? "Why reject it?" : "What should change?"}</span>
              <ui.TextInput value={reason()} onInput={setReason} onSubmit={() => void start()} label="Reason" placeholder="Recorded with the decision" size="large" class="dridh-wide" />
            </label>
          </Show>
        </Show>
        <Show when={challenge()}>
          <Show when={challenge()!.summary && props.verb === "confirm"}><pre class="dridh-summary">{challenge()!.summary}</pre></Show>
          <Show when={challenge()!.summary && props.verb !== "confirm"}><details class="dridh-details dridh-small"><summary>Technical details: the full path and SHA-256</summary><pre class="dridh-summary">{challenge()!.summary}</pre></details></Show>
          <div class="dridh-field" ref={(el) => setTimeout(() => el.querySelector("input")?.focus(), 50)}>
            <span class="dridh-field__label">To confirm, type exactly</span>
            <code class="dridh-phrase">{challenge()!.expected}</code>
            <ui.TextInput value={typed()} onInput={setTyped} onSubmit={() => void confirm()} label="Confirmation" placeholder="Type the text above" size="large" class="dridh-wide" autofocus invalid={Boolean(typed()) && !challenge()!.expected.startsWith(typed())} />
            <span class={`dridh-field__hint ${matches() ? "dridh-field__hint--ok" : ""}`}>{confirmHint(typed(), challenge()!.expected, "Matches.")}</span>
          </div>
        </Show>
        <p class="dridh-muted dridh-small">Approval never makes research an approved requirement or design; a feature is started separately.</p>
      </div>
    </ui.Dialog>
  )
}

/** Approve: the person names themselves, Dridh shows what is approved and the phrase, the person types it. */
function ApproveDialog(props: { env: Env; project: string; noun: string; doc: Json; approve: string[]; close: () => void; done: () => Promise<void> }) {
  const { ctx, desk, reviewer } = props.env
  const ui = ctx.ui
  const [name, setName] = createSignal(reviewer.value?.name ?? "")
  const [step, setStep] = createSignal<"who" | "starting" | "type" | "saving">("who")
  const [challenge, setChallenge] = createSignal<Challenge>()
  const [typed, setTyped] = createSignal("")
  const [error, setError] = createSignal<Failure>()
  let finished = false
  onCleanup(() => { const c = challenge(); if (c && !finished) void desk.cancel(c.id) }) // Escape or Cancel: nothing is recorded

  const start = async () => {
    const who = name().trim()
    if (!who) return
    reviewer.set({ name: who })
    setError(undefined)
    setStep("starting")
    const reply = readReply<Json>(await desk.begin({ project: props.project, args: [...props.approve, "--reviewer", who] }).catch((e: unknown) => failure(e)))
    if (!reply.ok) { setError(reply.error); return setStep("who") }
    if (reply.data.done) { finished = true; await props.done(); return props.close() }
    setChallenge(reply.data as Challenge)
    setStep("type")
  }

  const confirm = async () => {
    const c = challenge()
    if (!c || typed() !== c.expected) return  // only the exact text is sent; Dridh checks it again
    setStep("saving")
    finished = true
    const reply = readReply(await desk.finish({ id: c.id, typed: typed() }).catch((e: unknown) => failure(e)))
    if (!reply.ok) {
      setChallenge(undefined)
      setTyped("")
      // Dridh's own advice names the terminal command; here the person presses Continue instead.
      setError(reply.error.code === "APPROVAL_REQUIRED" ? { ...reply.error, recovery: "Press Continue and type the confirmation exactly as shown." } : reply.error)
      return setStep("who")
    }
    ctx.toast.show({ title: `${props.noun[0].toUpperCase()}${props.noun.slice(1)} approved`, description: `Recorded by Dridh under ${name().trim()}.`, variant: "success" })
    await props.done()
    props.close()
  }

  const matches = () => Boolean(challenge()) && typed() === challenge()!.expected
  const footer = (): JSX.Element => (
    <>
      <ui.Button variant="ghost" onClick={props.close}>Cancel</ui.Button>
      <Show when={step() === "who" || step() === "starting"} fallback={
        <ui.Button variant="contrast" icon="check" busy={step() === "saving"} disabled={typed() !== challenge()?.expected} onClick={() => void confirm()}>Approve</ui.Button>
      }>
        <ui.Button variant="contrast" busy={step() === "starting"} disabled={!name().trim()} onClick={() => void start()}>Continue</ui.Button>
      </Show>
    </>
  )

  return (
    <ui.Dialog title={`Approve the ${props.noun}`} description="Your approval is recorded under your name. Agents cannot approve; only you can, by typing the confirmation." footer={footer()} size="fit">
      <div class="dridh-dialog">
        <Show when={error()}><Problem error={error()!} /></Show>
        <dl class="dridh-facts">
          <dt>Document</dt><dd class="dridh-mono">{props.doc?.path}</dd>
          <dt>Revision</dt><dd class="dridh-mono">{String(props.doc?.sha256 ?? "").slice(0, 16)}…</dd>
          <Show when={props.doc?.review}><dt>Checklist</dt><dd>{props.doc.review.ticked} of {props.doc.review.total} checked</dd></Show>
        </dl>
        <Show when={step() === "who" || step() === "starting"}>
          <label class="dridh-field">
            <span class="dridh-field__label">Your name</span>
            <ui.TextInput value={name()} onInput={setName} onSubmit={() => void start()} label="Your name" placeholder="Recorded with the approval" size="large" class="dridh-wide" autofocus />
          </label>
        </Show>
        <Show when={challenge()}>
          <Show when={challenge()!.summary}><details class="dridh-details dridh-small"><summary>Technical details: the full path and SHA-256</summary><pre class="dridh-summary">{challenge()!.summary}</pre></details></Show>
          <div class="dridh-field" ref={(el) => setTimeout(() => el.querySelector("input")?.focus(), 50)}>
            <span class="dridh-field__label">To approve, type exactly</span>
            <code class="dridh-phrase">{challenge()!.expected}</code>
            <ui.TextInput value={typed()} onInput={setTyped} onSubmit={() => void confirm()} label="Confirmation" placeholder="Type the text above" size="large" class="dridh-wide" autofocus invalid={Boolean(typed()) && !challenge()!.expected.startsWith(typed())} />
            <span class={`dridh-field__hint ${matches() ? "dridh-field__hint--ok" : ""}`}>{confirmHint(typed(), challenge()!.expected, "Matches. Press Approve.")}</span>
          </div>
        </Show>
        <p class="dridh-muted dridh-small">If the document changes after approval, the approval goes stale and the document is reviewed again.</p>
      </div>
    </ui.Dialog>
  )
}

/** Request changes: the person's note goes into the session's message box, addressed to the agent. They send it. */
function ChangesDialog(props: { env: Env; noun: string; file: string; screen: SessionScreen; close: () => void }) {
  const { ctx } = props.env
  const ui = ctx.ui
  const [text, setText] = createSignal("")
  const put = () => {
    const note = text().trim()
    if (!note) return
    props.screen.composer.setText(`Changes requested for the ${props.noun} (${props.file}):\n\n${note}\n\nPlease revise the ${props.noun} and ask me to review it again.`)
    props.screen.composer.focus()
    props.close()
    ctx.toast.show({ title: "Your note is in the message box", description: "Read it over and press Enter to send it to the agent.", variant: "default" })
  }
  return (
    <ui.Dialog title={`Request changes to the ${props.noun}`} description="Write what should change. It goes into the message box for the agent; you send it." size="fit"
      footer={<><ui.Button variant="ghost" onClick={props.close}>Cancel</ui.Button><ui.Button variant="contrast" icon="pencil-line" disabled={!text().trim()} onClick={put}>Put in the message box</ui.Button></>}>
      <div class="dridh-dialog">
        <label class="dridh-field">
          <span class="dridh-field__label">What should change, and why</span>
          <textarea class="dridh-textarea" rows={7} value={text()} onInput={(e) => setText(e.currentTarget.value)} placeholder="For example: The refund flow is missing. Add it as UC-04, with the partial-refund case." autofocus />
        </label>
      </div>
    </ui.Dialog>
  )
}

/** The feature's use cases as one connected journey (`dridh ui journeys`). Each use case is a stretch of it, laid out
 *  left to right in journey order: who starts it, its success steps in order with a decision (◆) wherever branches
 *  leave a step, and the outcome it ends in. Branches hang under the step they leave, colour-coded by kind. Arrows join
 *  the stretches exactly where the document's Journey Map (Table 1C) says (AFTER, ALWAYS_AFTER, BEFORE); nothing is
 *  placed by the panel itself. A click on a flow opens its details; a click on a link goes to the other end of it. */
export function JourneysView(props: { env: Env; project: string; state: Json; onBack: () => void; onDocument: (useCase: string) => void }) {
  const { ctx, desk } = props.env
  const ui = ctx.ui
  const [data, setData] = createSignal<Json>()
  const [error, setError] = createSignal<Failure>()
  const [folded, setFolded] = createSignal<Record<string, boolean>>({}) // use cases whose branches are hidden
  const [hidden, setHidden] = createSignal<Record<string, boolean>>({}) // branch kinds filtered out
  const [selected, setSelected] = createSignal<string>() // the flow whose details are open
  const [flash, setFlash] = createSignal<string>() // the use case or flow just jumped to
  const summary = () => props.state.documents?.use_cases
  const load = async () => {
    const reply = readReply<Json>(await desk.read({ project: props.project, args: ["ui", "journeys"] }).catch((e: unknown) => failure(e)))
    if (reply.ok) { setData(reply.data); setError(undefined) } else setError(reply.error)
  }
  // Reload when the document or anything about its flows changes (a new revision, an approval, a story's progress).
  createEffect(on(() => JSON.stringify([props.project, summary()?.sha256, summary()?.status, props.state.coverage]), () => void load()))

  const byId = createMemo(() => Object.fromEntries((data()?.use_cases ?? []).map((uc: Json) => [uc.id, uc])))
  const ordered = createMemo(() => {
    const order: string[] = data()?.journey?.order ?? (data()?.use_cases ?? []).map((uc: Json) => uc.id)
    return order.map((id) => byId()[id]).filter(Boolean)
  })
  const nodes = createMemo(() => {
    const all: Record<string, { node: Json; uc: Json }> = {}
    for (const uc of data()?.use_cases ?? []) for (const step of uc.path) for (const node of [step, ...step.branches]) all[node.id] = { node, uc }
    return all
  })
  const visible = (node: Json) => !hidden()[node.kind]
  const total = () => Object.values(data()?.counts ?? {}).reduce((sum: number, n) => sum + Number(n), 0)
  const THEN: Record<string, string> = { AFTER: "then may", ALWAYS_AFTER: "then always" }
  const focusOn = (id: string, select = false) => {
    const owner = nodes()[id]?.uc
    if (owner) setFolded((all) => ({ ...all, [owner.id]: false }))
    if (select) setSelected(id)
    setFlash(id)
    queueMicrotask(() => document.getElementById(`dridh-j-${id}`)?.scrollIntoView({ block: "nearest", inline: "center", behavior: "smooth" }))
    setTimeout(() => setFlash((now) => (now === id ? undefined : now)), 1600)
  }
  const details = () => (selected() ? nodes()[selected()!] : undefined)

  const Next = (p: { node: Json }): JSX.Element => (
    <For each={p.node.next ?? []}>
      {(link: Json) => (
        <button type="button" class={`dridh-jlink dridh-jlink--${link.relation.toLowerCase()}`}
          onClick={(e) => { e.stopPropagation(); focusOn(link.use_case) }} title={`${link.condition} · go to ${link.use_case} ${link.title}`}>
          <ui.Icon name="arrow-right" size="small" />{THEN[link.relation] ?? link.relation} <span class="dridh-mono">{link.use_case}</span>
        </button>
      )}
    </For>
  )

  const Card = (p: { node: Json; marker?: number }): JSX.Element => (
    <div id={`dridh-j-${p.node.id}`} role="button" tabIndex={0}
      class={`dridh-jcard dridh-k--${p.node.kind} ${p.marker ? "" : "dridh-jcard--branch"} ${selected() === p.node.id ? "dridh-jcard--open" : ""} ${flash() === p.node.id ? "dridh-jflash" : ""}`}
      aria-pressed={selected() === p.node.id} title={`${p.node.label} · ${p.node.id}: show the details`}
      onClick={() => setSelected(selected() === p.node.id ? undefined : p.node.id)}
      onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setSelected(selected() === p.node.id ? undefined : p.node.id) } }}>
      <div class="dridh-jcard__head">
        <Show when={p.marker}><span class="dridh-jnode__marker">{p.marker}</span></Show>
        <span class="dridh-jnode__id dridh-mono">{p.node.id}</span>
        <Show when={p.node.state}><span class={`dridh-jnode__state dridh-jnode__state--${p.node.state.tone}`}>{p.node.state.label}</span></Show>
      </div>
      <span class="dridh-jcard__title">{p.node.title}</span>
      <Show when={!p.marker}><span class="dridh-jcard__result">→ {p.node.result}</span></Show>
      <Show when={p.node.next?.length}><div class="dridh-jcard__next"><Next node={p.node} /></div></Show>
    </div>
  )

  const Stretch = (p: { uc: Json }): JSX.Element => {
    const uc = p.uc
    const flows = () => [...uc.path, ...uc.path.flatMap((s: Json) => s.branches)]
    const tracked = () => flows().filter((n: Json) => n.state)
    const last = () => uc.path[uc.path.length - 1]
    const ends = () => !last()?.next?.length // the main path ends the journey unless the map continues it
    const onward = () => {
      const next: Json[] = last()?.next ?? []
      const always = next.find((n) => n.relation === "ALWAYS_AFTER")
      if (always) return `always continues to ${always.use_case}`
      return next.length ? `may continue to ${next.map((n) => n.use_case).join(", ")}` : "journey ends"
    }
    return (
      <section id={`dridh-j-${uc.id}`} class={`dridh-jstretch ${flash() === uc.id ? "dridh-jflash" : ""}`} aria-label={`${uc.id} ${uc.title}`}>
        <header class="dridh-jstretch__head">
          <div class="dridh-jstretch__title">
            <span class="dridh-jt__uc-id dridh-mono">{uc.id}</span>
            <span class="dridh-jt__uc-title">{uc.title}</span>
            <span class="dridh-journey__counts">
              <For each={data().kinds}>
                {(kind: Json) => <Show when={uc.counts[kind.type]}><span class={`dridh-count dridh-k--${kind.kind}`} title={kind.label}>{uc.counts[kind.type]}</span></Show>}
              </For>
            </span>
          </div>
          <p class="dridh-muted dridh-small dridh-jstretch__meta">
            {uc.actor_name || uc.actor} · {uc.trigger}
            <Show when={tracked().length}> · {tracked().filter((n: Json) => n.state.tone === "ok").length} of {tracked().length} done</Show>
          </p>
          <div class="dridh-jstretch__links">
            <Show when={!uc.starts.length && !uc.after.length && !uc.before.length && data().journey?.mapped}>
              <span class="dridh-jlink">Not linked in the Journey Map</span>
            </Show>
            <For each={uc.after}>
              {(link: Json) => (
                <button type="button" class={`dridh-jlink dridh-jlink--${link.relation.toLowerCase()}`} onClick={() => focusOn(link.flow, true)}
                  title={`${link.condition} · show ${link.flow}`}>
                  {link.relation === "ALWAYS_AFTER" ? "Always after" : "After"} <span class="dridh-mono">{link.flow}</span>
                </button>
              )}
            </For>
            <For each={uc.before}>
              {(link: Json) => (
                <button type="button" class="dridh-jlink dridh-jlink--before" onClick={() => focusOn(link.flow, true)} title={`${link.condition} · show ${link.flow}`}>
                  Before <span class="dridh-mono">{link.flow}</span>
                </button>
              )}
            </For>
            <ui.Button variant="ghost" size="small" disabled={flows().length === uc.path.length}
              onClick={() => setFolded((all) => ({ ...all, [uc.id]: !all[uc.id] }))}>{folded()[uc.id] ? "Show branches" : "Hide branches"}</ui.Button>
            <ui.Button variant="ghost" size="small" onClick={() => props.onDocument(uc.id)}>In the document</ui.Button>
          </div>
        </header>
        <div class="dridh-jstretch__lane">
          <For each={uc.starts}>
            {(start: Json) => <div class="dridh-jpill dridh-jpill--start" title={start.condition}><b>{start.actor_name}</b><span>starts here</span></div>}
          </For>
          <For each={uc.path}>
            {(step: Json, i) => {
              const branches = () => (folded()[uc.id] ? [] : step.branches.filter(visible))
              return (
                <>
                  <Show when={i() > 0 || uc.starts.length}><span class="dridh-jarrow" aria-hidden="true" /></Show>
                  <div class="dridh-jcol">
                    <Card node={step} marker={step.step} />
                    <Show when={branches().length}>
                      <span class="dridh-jdecision" title={`${step.branches.length} branch${step.branches.length === 1 ? "" : "es"} leave ${step.id}`} />
                      <div class="dridh-jcol__branches"><For each={branches()}>{(branch: Json) => <Card node={branch} />}</For></div>
                    </Show>
                  </div>
                </>
              )
            }}
          </For>
          <Show when={last()}>
            <span class="dridh-jarrow" aria-hidden="true" />
            <div class={`dridh-jpill dridh-jpill--end ${ends() ? "" : "dridh-jpill--continues"}`}>
              <b>✓ {last().result}</b><span>{onward()}</span>
            </div>
          </Show>
        </div>
        <Show when={uc.unattached.length}>
          <div class="dridh-callout dridh-callout--danger">
            <strong>Branches whose origin is not a success step of {uc.id}</strong>
            <span class="dridh-mono">{uc.unattached.map((n: Json) => `${n.id} (${n.origin ?? "none"})`).join(", ")}</span>
          </div>
        </Show>
      </section>
    )
  }

  type Layout = "fit" | "across" | "down"
  const LAYOUTS: { id: Layout; label: string; hint: string }[] = [
    { id: "fit", label: "Fit", hint: "Every use case side by side, scaled to the width" },
    { id: "across", label: "Across", hint: "Side by side at full size; scroll sideways" },
    { id: "down", label: "Down", hint: "One use case under the other" },
  ]
  const stored = (() => { try { return localStorage.getItem("dridh.journey.layout") as Layout | null } catch { return null } })()
  const [layout, setLayoutRaw] = createSignal<Layout>(stored && LAYOUTS.some((l) => l.id === stored) ? stored : "fit")
  const setLayout = (next: Layout) => { setLayoutRaw(next); try { localStorage.setItem("dridh.journey.layout", next) } catch { /* not kept */ } }
  const [full, setFull] = createSignal(false) // the journey in a modal over the whole window
  const [scale, setScale] = createSignal(1) // how far Fit or Down scaled the map down
  const onKey = (e: KeyboardEvent) => { if (e.key === "Escape" && full()) { e.stopPropagation(); setFull(false) } }
  // Full screen opens in the app's own dialog layer, the one place a plugin draws above the whole window (a panel's
  // own fixed overlay stays inside the panel). The content fills the window; closing it any way returns here.
  let fullDialog: { close(): void } | undefined
  createEffect(on(full, (open) => {
    if (!open) { fullDialog?.close(); fullDialog = undefined; return }
    fullDialog = ctx.dialogs.open((dialog) => {
      onCleanup(() => { fullDialog = undefined; setFull(false) })
      return (
        <div class="dridh dridh-jfull" role="dialog" aria-modal="true" aria-label="Use case journey, full screen">
          <div class="dridh-doc__bar">
            <div class="dridh-doc__heading">
              <span class="dridh-doc__title">Use case journey · {data()?.feature?.name ?? ""}</span>
              <span class="dridh-mono dridh-muted">{data()?.path}</span>
            </div>
            <Pill status={documentStatus(summary())} env={props.env} />
            <ui.IconButton icon="close" label="Close full screen (Esc)" onClick={() => dialog.close()} />
          </div>
          <Show when={data()}><Body full={true} /></Show>
        </div>
      )
    })
  }, { defer: true }))
  onCleanup(() => fullDialog?.close())
  window.addEventListener("keydown", onKey, true)
  onCleanup(() => window.removeEventListener("keydown", onKey, true))

  /** The stretches and their joins. Fit and Down scale the map down (to half at most) so its width fits; past that, or
   *  in Across, it scrolls sideways. CSS zoom keeps clicks and focus exactly where things are drawn. */
  const JourneyMap = (): JSX.Element => {
    let outer: HTMLDivElement | undefined
    let inner: HTMLDivElement | undefined
    const fit = () => {
      if (!outer || !inner) return
      inner.style.setProperty("zoom", "1")
      const natural = inner.scrollWidth
      const s = layout() === "across" ? 1 : Math.max(0.5, Math.min(1, (outer.clientWidth - 4) / Math.max(1, natural)))
      inner.style.setProperty("zoom", String(s))
      setScale(s)
    }
    const watch = new ResizeObserver(() => fit())
    queueMicrotask(() => { if (outer) watch.observe(outer); fit() })
    void document.fonts?.ready.then(() => fit()) // text widths change once the app's fonts are in
    onCleanup(() => watch.disconnect())
    createEffect(on(() => [layout(), JSON.stringify(folded()), JSON.stringify(hidden()), data(), selected()], () => queueMicrotask(fit)))
    return (
      <div ref={outer} class="dridh-jmap-outer">
        <div ref={inner} class={`dridh-jmap dridh-jmap--${layout() === "down" ? "down" : "across"}`} role="group" aria-label={`${data().feature?.name ?? "Feature"} journey`}>
          <For each={ordered()}>
            {(uc: Json, i) => (
              <>
                <Show when={i() > 0}>
                  <div class="dridh-jjoin" aria-hidden={!uc.after.length && !uc.before.length}>
                    <For each={[...uc.after, ...uc.before.map((b: Json) => ({ ...b, relation: "BEFORE" }))]}>
                      {(link: Json) => (
                        <button type="button" class={`dridh-jjoin__link dridh-jjoin__link--${link.relation.toLowerCase()}`} onClick={() => focusOn(link.flow, true)}
                          title={`${link.condition} · show ${link.flow}`}>
                          <span class="dridh-mono">{link.relation === "BEFORE" ? `${uc.id} before ${link.flow}` : `${link.flow} → ${uc.id}`}</span>
                          <span>{link.condition}</span>
                        </button>
                      )}
                    </For>
                  </div>
                </Show>
                <Stretch uc={uc} />
              </>
            )}
          </For>
        </div>
      </div>
    )
  }

  const Body = (p: { full: boolean }): JSX.Element => (
    <div class={`dridh-journeys ${p.full ? "dridh-journeys--full" : "dridh-doc__scroll"}`}>
      <div class="dridh-journeys__tools">
        <div class="dridh-legend" role="group" aria-label="Show or hide a kind of flow">
          <For each={data().kinds}>
            {(kind: Json) => (
              <button type="button" class={`dridh-legend__item dridh-k--${kind.kind}`} aria-pressed={!hidden()[kind.kind]}
                disabled={kind.kind === "success"} title={kind.kind === "success" ? "The main path is always shown" : `Show or hide ${kind.label.toLowerCase()} flows`}
                onClick={() => setHidden((all) => ({ ...all, [kind.kind]: !all[kind.kind] }))}>
                <span class="dridh-legend__dot" />{kind.label}<span class="dridh-legend__count">{data().counts[kind.type] ?? 0}</span>
              </button>
            )}
          </For>
        </div>
        <div class="dridh-journeys__buttons">
          <span class="dridh-muted dridh-small">{data().use_cases.length} use case{data().use_cases.length === 1 ? "" : "s"} · {total()} flows<Show when={scale() < 1}>{` · shown at ${Math.round(scale() * 100)}%`}</Show></span>
          <div class="dridh-seg" role="radiogroup" aria-label="Layout">
            <For each={LAYOUTS}>
              {(item) => (
                <button type="button" role="radio" aria-checked={layout() === item.id} class="dridh-seg__item" title={item.hint}
                  onClick={() => setLayout(item.id)}>{item.label}</button>
              )}
            </For>
          </div>
          <ui.Button variant="ghost" size="small" onClick={() => setFolded({})}>Show all branches</ui.Button>
          <ui.Button variant="ghost" size="small" onClick={() => setFolded(Object.fromEntries(data().use_cases.map((uc: Json) => [uc.id, true])))}>Main paths only</ui.Button>
          <Show when={!p.full}>
            <ui.Button variant="ghost" size="small" onClick={() => setFull(true)}><ui.Icon name="expand" size="small" />Full screen</ui.Button>
          </Show>
        </div>
      </div>

      <Show when={!data().validation?.ok}>
        <div class="dridh-callout dridh-callout--danger" role="alert">
          <strong>The use cases do not validate ({data().validation.errors.length} problem{data().validation.errors.length === 1 ? "" : "s"}).</strong>
          <span>The journey shows the document as written; fix it before approving.</span>
          <ul><For each={data().validation.errors.slice(0, 5)}>{(e: Json) => <li>{typeof e === "string" ? e : e.message ?? JSON.stringify(e)}</li>}</For></ul>
        </div>
      </Show>
      <Show when={data().journey && !data().journey.mapped}>
        <div class="dridh-callout" role="note">
          <strong>This document has no Journey Map.</strong>
          <span>It was written under Standards 2.1.0, so nothing says how its use cases connect; they are shown side by side, unconnected.</span>
        </div>
      </Show>
      <Show when={data().journey?.unresolved?.length}>
        <div class="dridh-callout dridh-callout--danger" role="alert">
          <strong>Journey links that could not be placed</strong>
          <ul><For each={data().journey.unresolved}>{(row: Json) => <li><span class="dridh-mono">{row.use_case} {row.relation} {row.reference}</span>: {row.reason}</li>}</For></ul>
        </div>
      </Show>

      <JourneyMap />

      <Show when={details()}>
        {(open) => (
          <div class={`dridh-jdetails dridh-k--${open().node.kind}`} role="region" aria-label={`${open().node.id} details`}>
            <div class="dridh-jdetails__head">
              <span class="dridh-jnode__id dridh-mono">{open().node.id}</span>
              <b>{open().node.title}</b>
              <span class="dridh-muted dridh-small">{open().node.label} · {open().uc.id} {open().uc.title}</span>
              <ui.IconButton icon="close-small" label="Close the details" onClick={() => setSelected(undefined)} />
            </div>
            <dl class="dridh-jnode__facts">
              <dt>Actor</dt><dd>{open().node.actor_name || open().node.actor} <span class="dridh-mono dridh-muted">{open().node.actor}</span></dd>
              <dt>Action</dt><dd>{open().node.action}</dd>
              <dt>Result</dt><dd>{open().node.result}</dd>
              <dt>Priority</dt><dd>{open().node.priority}</dd>
              <Show when={open().node.origin}>
                <dt>Leaves</dt><dd><button type="button" class="dridh-link dridh-mono" onClick={() => focusOn(open().node.origin, true)}>{open().node.origin}</button></dd>
              </Show>
              <Show when={open().node.state}><dt>Progress</dt><dd>{open().node.state.label}</dd></Show>
              <For each={open().node.next ?? []}>
                {(link: Json) => <><dt>{link.relation === "ALWAYS_AFTER" ? "Always then" : "May then"}</dt>
                  <dd><button type="button" class="dridh-link dridh-mono" onClick={() => focusOn(link.use_case)}>{link.use_case}</button> {link.title}: {link.condition}</dd></>}
              </For>
            </dl>
            <ui.Button variant="ghost" size="small" onClick={() => { setFull(false); props.onDocument(open().uc.id) }}>Open {open().uc.id} in the document</ui.Button>
          </div>
        )}
      </Show>
      <Show when={data().orphans?.length}>
        <div class="dridh-callout dridh-callout--danger"><strong>Flows of a use case the document does not define</strong>
          <span class="dridh-mono">{data().orphans.map((n: Json) => n.id).join(", ")}</span></div>
      </Show>
    </div>
  )

  return (
    <div class="dridh-doc">
      <div class="dridh-doc__bar">
        <ui.IconButton icon="arrow-left" label="Back to the overview" onClick={props.onBack} />
        <div class="dridh-doc__heading">
          <span class="dridh-doc__title">Use case journey</span>
          <span class="dridh-mono dridh-muted">{data()?.path ?? summary()?.document}</span>
        </div>
        <Pill status={documentStatus(summary())} env={props.env} />
      </div>
      <Show when={error()}><div class="dridh-pad"><Problem error={error()!} /></div></Show>
      <Show when={!data() && !error()}><div class="dridh-center"><ui.Loader size="large" /><span>Reading the use cases…</span></div></Show>
      <Show when={data()}>
        <Show when={!full()} fallback={
          <div class="dridh-center"><span>The journey is open full screen.</span>
            <ui.Button variant="ghost" size="small" onClick={() => setFull(false)}>Show it here</ui.Button></div>
        }>
          <Body full={false} />
        </Show>
      </Show>
    </div>
  )
}
