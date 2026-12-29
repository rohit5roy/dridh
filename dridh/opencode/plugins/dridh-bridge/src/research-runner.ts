/**
 * Dridh's side of a running research in OpenCode. Dridh's records say which agent works next (research/flow.py); this opens a conversation for
 * each, with the model the person chose, gives it its task, and tells Dridh when its turn ended. No agent starts another one, and nothing here
 * decides what comes next. Pure of the host, so it is tested without one.
 */

export interface TaskToStart { task: number; session_id: string; agent: string; model: string; title: string; prompt: string; chat?: string | null; previous_chat?: string | null }
export interface Next { start: TaskToStart[]; interrupt: string[]; running?: { chat: string; starts: number; agent?: string }[]; working: number; waiting: number; progress?: { chat: string; line: string }[]; asks?: boolean }
export interface Totals { tokens: number; cost_usd: number; cache_read_tokens: number }

export interface RunnerHost {
  /** What to do next. `busy`: the conversations whose provider refuses for now, what it says, and for how many minutes nothing else came. */
  next(busy: { chat: string; why: string; minutes: number }[]): Promise<Next | undefined>
  began(agent: string, sessionID: string, task: number, previousTotals?: Totals): Promise<unknown>
  ended(agent: string, sessionID: string, outcome: string, detail: string, totals?: Totals): Promise<{ go_on?: string | null } | undefined>
  create(input: Record<string, unknown>): Promise<string>
  prompt(sessionID: string, text: string): Promise<unknown>
  interrupt(sessionID: string): Promise<unknown>
  info(sessionID: string): Promise<unknown>
  /** One line about the research in the person's chat. No model is started for it. */
  note(sessionID: string, line: string): Promise<unknown>
  /** Something changed: what waits for the person is worth asking again. */
  changed(): void
}

/** A conversation from which nothing came for this long hangs: it is ended and begins again. Each new start is given that much more, for slow models. */
export const SILENCE_MS = 5 * 60_000

/** An ended conversation says so within this time; one that does not (OpenCode could not even save that) is taken as ended. */
export const END_MS = 30_000

/** A chat woken this soon after one of its research agents ended was woken by that. */
export const WOKEN_MS = 20_000

/** The agents Dridh starts for research. */
export const RESEARCH_AGENTS: ReadonlySet<string> = new Set(["dridh/researcher", "dridh/investigator", "dridh/reviewer", "dridh/reporter"])

/** "provider/model" as OpenCode takes it; the model's own name may have slashes. */
export function modelRef(model: string): { providerID: string; id: string } | undefined {
  const at = model.indexOf("/")
  return at > 0 && at < model.length - 1 ? { providerID: model.slice(0, at), id: model.slice(at + 1) } : undefined
}

/** The model a conversation is on. */
export function modelOf(info: unknown): { providerID: string; id: string } | undefined {
  const model = (((info as { data?: unknown } | undefined)?.data ?? info) as { model?: { providerID?: unknown; id?: unknown } } | undefined)?.model
  return typeof model?.providerID === "string" && typeof model.id === "string" ? { providerID: model.providerID, id: model.id } : undefined
}

/** What the conversation has used so far, as OpenCode keeps it. */
export function totalsOf(info: unknown): Totals | undefined {
  const found = ((info as { data?: unknown } | undefined)?.data ?? info) as { tokens?: Record<string, unknown>; cost?: unknown } | undefined
  if (!found?.tokens || typeof found.tokens !== "object") return undefined
  const n = (value: unknown): number => (typeof value === "number" && Number.isFinite(value) && value > 0 ? value : 0)
  return { tokens: n(found.tokens.input) + n(found.tokens.output) + n(found.tokens.reasoning), cost_usd: n(found.cost),
    cache_read_tokens: n((found.tokens.cache as { read?: unknown } | undefined)?.read) }
}

export class ResearchRunner {
  private readonly mine = new Map<string, string>()  // conversation -> agent
  private readonly lastHeard = new Map<string, number>()  // conversation -> when something came from it
  private readonly hung = new Map<string, string>()  // conversation ended for its silence -> why
  private readonly endedAt = new Map<string, number>()  // the same conversation -> when it was ended
  private readonly noted = new Map<string, string>()  // the person's chat -> the last line written there
  private readonly parents = new Map<string, { chat: string; ended?: number }>()  // conversation -> the person's chat it belongs to
  private readonly spoken = new Set<string>()  // chats where the person, or a decision of theirs, asked for the next turn
  private readonly refused = new Map<string, { why: string; since: number }>()  // conversation -> what its provider said, and since when
  private busy: Promise<void> = Promise.resolve()
  private stopped = false
  /** Whether anything runs or waits to run: only then is Dridh asked again without a change of its records. */
  active = false

  constructor(private readonly host: RunnerHost, private readonly now: () => number = Date.now) {}

  /** The person wrote in this chat, or Dridh passes on what they decided: its next turn is wanted. */
  asked(chat: string): void {
    this.spoken.add(chat)
  }

  /** Asked before the first step of a turn. OpenCode wakes a chat each time one of its subagents ends; who works next is Dridh's to say, so
   *  such a turn would only cost and add lines nobody asked for. True when that is all that woke it, and it is being stopped. */
  wokenForNothing(chat: string): boolean {
    if (this.spoken.delete(chat)) return false
    const recent = [...this.parents.values()].some((one) => one.chat === chat && (one.ended === undefined || this.now() - one.ended < WOKEN_MS))
    if (recent) void this.host.interrupt(chat).catch(() => undefined)
    return recent
  }

  /** Something came from this conversation. `answered`: from the model itself, a word, a thought or a tool call. Before each new attempt OpenCode
   *  says that a step starts; that is no answer yet, so the provider still counts as refusing. */
  heard(sessionID: string, answered = true): void {
    if (answered) this.refused.delete(sessionID)
    if (this.lastHeard.has(sessionID)) this.lastHeard.set(sessionID, this.now())
  }

  /** The provider refused (too many requests, not reachable); OpenCode asks it again at `at`. */
  retrying(sessionID: string, why: string, at: number): void {
    if (!this.lastHeard.has(sessionID) && !this.mine.has(sessionID)) return
    this.refused.set(sessionID, { why, since: this.refused.get(sessionID)?.since ?? this.now() })
    this.lastHeard.set(sessionID, Math.max(this.now(), at))
  }

  /** Start what Dridh says. One run at a time, so two events never open two conversations for one task. */
  tick(): Promise<void> {
    this.busy = this.busy.then(() => (this.stopped ? undefined : this.run())).catch(() => undefined)
    return this.busy
  }

  private async run(): Promise<void> {
    const next = await this.host.next([...this.refused].map(([chat, { why, since }]) => ({ chat, why, minutes: Math.floor((this.now() - since) / 60_000) })))
    if (!next) return
    this.active = next.working + next.waiting > 0
    for (const sessionID of next.interrupt) { this.mine.delete(sessionID); await this.host.interrupt(sessionID).catch(() => undefined) }
    await this.tell(next.progress ?? [])
    if (next.asks) this.host.changed()  // a question for the person, although no agent ended
    await this.endHung(next.running ?? [])
    await Promise.all(next.start.map((task) => this.open(task)))
    if (next.start.length || next.interrupt.length) this.host.changed()
  }

  /** Tell the person's chat how far the research is, whenever that changed. */
  private async tell(progress: { chat: string; line: string }[]): Promise<void> {
    for (const { chat, line } of progress) {
      if (this.noted.get(chat) === line) continue
      this.noted.set(chat, line)
      await this.host.note(chat, line).catch(() => undefined)
    }
  }

  /** End what hangs. Its end is reported like any other failed turn, so Dridh begins the same try again; it does not count. */
  private async endHung(running: { chat: string; starts: number; agent?: string }[]): Promise<void> {
    const going = new Set(running.map((item) => item.chat))
    for (const chat of this.lastHeard.keys()) if (!going.has(chat)) { this.lastHeard.delete(chat); this.refused.delete(chat) }
    for (const chat of this.endedAt.keys()) if (!going.has(chat)) { this.endedAt.delete(chat); this.hung.delete(chat) }
    for (const { chat, starts, agent } of running) {
      const since = this.endedAt.get(chat)
      if (since !== undefined) {
        if (this.now() - since >= END_MS) { this.endedAt.delete(chat); void this.ended(chat, "interrupted", "", agent) }  // not awaited: it asks for the next look itself
        continue
      }
      const heard = this.lastHeard.get(chat)
      if (heard === undefined) { this.lastHeard.set(chat, this.now()); continue }
      if (this.now() - heard < SILENCE_MS * Math.max(1, starts)) continue
      this.lastHeard.delete(chat)
      const said = this.refused.get(chat)?.why
      this.hung.set(chat, said ? `The provider refused again and again: ${said}` : "The model stopped answering")
      this.endedAt.set(chat, this.now())
      await this.host.interrupt(chat).catch(() => undefined)
    }
  }

  private async open(task: TaskToStart): Promise<void> {
    let sessionID = ""
    try {
      const model = modelRef(task.model) ?? modelOf(task.chat ? await this.host.info(task.chat).catch(() => undefined) : undefined)  // none chosen yet: the chat's own
      // A subagent of the person's chat: counted and opened there, and not one more entry in their list of sessions.
      const input = { title: task.title, agent: task.agent, ...(model ? { model } : {}) }
      sessionID = task.chat ? await this.host.create({ ...input, parentID: task.chat }).catch(() => "") : ""
      if (!sessionID) sessionID = await this.host.create(input)  // their chat is gone: the research goes on all the same
      if (!sessionID) throw new Error("OpenCode opened no conversation")
      this.mine.set(sessionID, task.agent)
      if (task.chat) this.parents.set(sessionID, { chat: task.chat })
      const previous = task.previous_chat ? totalsOf(await this.host.info(task.previous_chat).catch(() => undefined)) : undefined
      await this.host.began(task.agent, sessionID, task.task, previous)
      await this.host.prompt(sessionID, task.prompt)
    } catch (error) {
      // it is taken up again a little later, as the same try
      const known = sessionID || `none-${task.task}-${Date.now()}`
      this.mine.delete(known)
      await this.host.began(task.agent, known, task.task).catch(() => undefined)
      await this.host.ended(task.agent, known, "failed", String((error as Error).message ?? error)).catch(() => undefined)
    }
  }

  /** The turn of a conversation ended (any conversation: only those of a research matter here). */
  async ended(sessionID: string, outcome: "succeeded" | "failed" | "interrupted", detail = "", agent?: string): Promise<void> {
    const who = this.mine.get(sessionID) ?? agent
    if (!who || !RESEARCH_AGENTS.has(who) || this.stopped) return
    const totals = totalsOf(await this.host.info(sessionID).catch(() => undefined))
    const why = this.hung.get(sessionID) ?? detail
    this.hung.delete(sessionID)
    this.endedAt.delete(sessionID)
    const reply = await this.host.ended(who, sessionID, outcome, why, totals).catch(() => undefined)
    if (reply?.go_on) { await this.host.prompt(sessionID, reply.go_on).catch(() => undefined); return }
    this.mine.delete(sessionID)
    const place = this.parents.get(sessionID)
    if (place) place.ended = this.now()
    for (const [id, one] of this.parents) if (one.ended !== undefined && this.now() - one.ended > 60_000) this.parents.delete(id)
    this.active = true
    await this.tick()
    this.host.changed()
  }

  stop(): void { this.stopped = true }
}
