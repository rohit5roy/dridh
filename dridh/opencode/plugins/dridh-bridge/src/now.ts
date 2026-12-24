// The one line that says what Dridh is doing now. Dridh writes its words (`now` in `dridh ui state`); this adds only the time
// that has passed, so every panel says the same. rune/model.js has the same function; tests/now.test.mjs keeps them equal.

export interface Now { kind?: string; text?: string; since?: string | null }

export function nowLine(now: Now | null | undefined, at: number = Date.now()): string {
  if (!now?.text) return ""
  const passed = now.kind === "working" && now.since ? Math.floor((at - Date.parse(now.since)) / 60_000) : 0
  return passed >= 1 ? `${now.text} · ${passed >= 60 ? `${Math.floor(passed / 60)} h ${passed % 60} min` : `${passed} min`}` : now.text
}

/** What a model costs, first on its line: a person must not find out from a bill. */
export function priceLabel(model: { free?: boolean; prompt_price?: string }): string {
  if (model.free === true) return "FREE"
  const price = model.prompt_price ? `$${(Number(model.prompt_price) * 1e6).toFixed(2)} / 1M in` : ""
  return model.free === false ? (price ? `PAID · ${price}` : "PAID") : price
}

/** An evaluator that failed its test: the first choice, which Enter takes, saves nothing. The reason is what the test said. */
export function untestedChoices(why: string): { title: string; value: string; description?: string }[] {
  return [{ title: "Don't save", value: "no", description: why.slice(0, 200) },
    { title: "Save it anyway", value: "save", description: "Jev keeps using the next provider until this one answers" }]
}

/** What a panel asked the chat to show (state/ask-forms.json, written by `dridh ui ask`), or undefined when it is not a fresh request. */
export function askedChat(text: string, last: number, at: number = Date.now()): { session: string; stamp: number; only?: string } | undefined {
  try {
    const asked = JSON.parse(text) as { session?: unknown; at?: unknown; only?: unknown }
    const stamp = Number(asked.at)
    if (typeof asked.session !== "string" || !Number.isFinite(stamp) || stamp <= last || at / 1000 - stamp > 60) return undefined
    return { session: asked.session, stamp, ...(typeof asked.only === "string" && asked.only ? { only: asked.only } : {}) }
  } catch { return undefined }
}
