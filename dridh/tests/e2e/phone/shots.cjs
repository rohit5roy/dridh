// Phone-size screenshots of the journey (what the phone app shows): OpenCode's web app at 390x844, light and dark.
// Run by chat_journey.py after each step (--on-step). JOURNEY_STEP names the step, JOURNEY_SESSION is the chat that shows it.
// Output in JOURNEY_SHOTS: phone-<name>-<light|dark>.png, and phone-<name>-<light|dark>.json with what was measured.
//
// The web app draws on a canvas and keeps its text in an accessible layer, so text is read from that layer and a tap is
// a mouse click at the centre of the element's box. The app needs the sign-in token once on the root page; the session is
// opened after that (a token on a deeper address leaves the page loading).
//
// Failures (exit 1): the landmark text is not on screen, or the page scrolls sideways, or a control lies outside the screen.
// Reported, not failed: controls under 44 px tall. They are OpenCode's own (Next, Send), which Dridh cannot resize.
const { chromium } = require("playwright")
const fs = require("fs")
const path = require("path")

const STEPS = {
  "1-plan-form-posted": [
    { name: "plan-choice", wait: "Compares:" },
    { name: "plan-name", wait: "Compares:", taps: ["Start research with this plan"], after: "Your name" },
  ],
  "1d-status-card": [{ name: "status-card", wait: "Research sessions" }],
  "5e-second-session-card": [{ name: "second-session-card", wait: "What waits for your decision" }],
  "1e-research-card": [{ name: "research-card", wait: "Research (" }],
  "1f-docs-card": [{ name: "docs-card", wait: "Documents (" }],
  "5h-document-card": [{ name: "document-card", wait: "3 questions left for you" }],
  "5h2-checklist-in-one-form": [{ name: "document-checklist", wait: "Tick what is true for you" }],
  "1g-jev-key-on-opencodes-screen": [{ name: "jev-key-saved", wait: "The evaluator's key is saved" }],
  "2a-outdated-refused": [{ name: "outdated-refused", wait: "wasn't recorded" }],
  "4b1-report-parts": [{ name: "report-parts", wait: "which part?" }],
  "4b2-report-text": [{ name: "report-in-the-chat", wait: "The answer" }],
  "4c-next-section-card": [{ name: "dossier-section-card", wait: "(1 of" }],
  "4d-sources-card": [{ name: "dossier-sources-card", wait: "Sources (" }],
  "2b-fresh-card": [{ name: "fresh-card", wait: "Deciding as Rohit Roy." }],
  "3-budget-form": [{ name: "paused-at-limit", wait: "Progress:" }],
  "4-dossier-form": [{ name: "dossier-report-pending", wait: "Readable report: not ready yet" }],
  "4a1-report-written-before-the-decision": [{ name: "dossier-choice", wait: "Readable report: written" }],
  "5-reject-asks-for-its-reason": [{ name: "dossier-reason", wait: "a reason is needed" }],
  "3a2-limit-asked-after-raising": [{ name: "limit-asked", wait: "New token limit" }],
  "5b-change-my-name": [{ name: "name-changed", wait: "Deciding as R. Roy." }],
  "8-actions-menu": [{ name: "actions-menu", wait: "Choose one; its own card follows" }],
  "8a-setting-form": [{ name: "action-setting", wait: "Change a setting" }],
  "8b-setting-values-asked": [{ name: "action-setting-values", wait: "Token limit for a new session" }],
  "8c-setting-changed": [{ name: "action-done", wait: "done." }],
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

;(async () => {
  const { JOURNEY_BASE_URL: base, JOURNEY_AUTH_TOKEN: token, JOURNEY_PROJECT: project, JOURNEY_SESSION: session, JOURNEY_STEP: step } = process.env
  const plan = STEPS[step]
  if (!plan) return
  const shots = process.env.JOURNEY_SHOTS || path.join(process.env.JOURNEY_OUT || ".", "shots")
  fs.mkdirSync(shots, { recursive: true })
  const browser = await chromium.launch()
  let failed = false
  // both colour schemes at once: each is a page of its own, and the app takes a minute to draw its first screen
  await Promise.all(["light", "dark"].map(async (scheme) => {
    const context = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, colorScheme: scheme, hasTouch: true, isMobile: true })
    const page = await context.newPage()
    await page.goto(`${base}/?auth_token=${token}`, { waitUntil: "load", timeout: 90000 })
    // The start page, or OpenCode's question about the plugin in front of it (it hides the page's own text). Neither: say what was
    // there and fail, never wait in silence.
    await page.waitForFunction(() => ["Choose project", "New session", "Send", "Enable plugin"].some((text) => document.body.innerText.includes(text)), null, { timeout: 60000 })
      .catch(async () => { throw new Error(`${scheme}: OpenCode's start page did not open; the page says ${JSON.stringify((await page.evaluate(() => document.body.innerText)).slice(0, 300))}`) })
    await sleep(8000) // the app loads its list of sessions in the background; a session opened before that stays on its skeleton
    await page.goto(`${base}/${Buffer.from(project).toString("base64url")}/session/${session}`, { waitUntil: "load", timeout: 90000 })
    const has = (text) => page.waitForFunction((t) => document.body.innerText.toLowerCase().includes(t.toLowerCase()), text, { timeout: 90000 }).then(() => true, () => false)
    const tap = async (text) => {
      if (text.startsWith("opt:")) { // a choice, by its label: the accessible option is clicked, and must then say it is selected
        const option = page.getByRole("option", { name: text.slice(4) }).first()
        await option.dispatchEvent("click")
        await sleep(800)
        return (await option.getAttribute("aria-selected")) === "true"
      }
      if (text.startsWith("key:")) { await page.keyboard.press(text.slice(4)); await sleep(800); return true } // the options' own number keys
      const locator = text.startsWith("re:") ? page.getByText(new RegExp(text.slice(3))) : page.getByText(text, { exact: true })
      const box = await locator.first().boundingBox({ timeout: 15000 }).catch(() => null)
      if (!box) return false
      await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2)
      await sleep(1200)
      return true
    }
    // A browser that has never seen the plugin asks whether to enable it (a dialog over everything): "Not now" closes it
    // and the form underneath is what is photographed. The panel is not what this checks.
    const dismissTrust = async () => {
      if (await page.evaluate(() => document.body.innerText.includes("Enable plugin"))) await tap("Not now")
    }
    for (const shot of plan) {
      await dismissTrust()
      let seen = await has(shot.wait)
      await dismissTrust()
      for (const text of shot.taps || []) if (!(await tap(text))) seen = false
      if (shot.after) seen = (await has(shot.after)) && seen
      await sleep(1500)
      const measured = await page.evaluate(() => {
        const controls = [...document.querySelectorAll("button, [role=option], textarea, input")]
          .map((el) => ({ text: (el.innerText || el.getAttribute("aria-label") || el.placeholder || "").trim().slice(0, 40), box: el.getBoundingClientRect() }))
          .filter((item) => item.box.width > 8 && item.box.height > 8)
          .map((item) => ({ text: item.text, width: Math.round(item.box.width), height: Math.round(item.box.height), left: Math.round(item.box.left), right: Math.round(item.box.right) }))
        return { scrollWidth: document.documentElement.scrollWidth, innerWidth: window.innerWidth, controls }
      })
      const sideways = measured.scrollWidth > measured.innerWidth
      const outside = measured.controls.filter((c) => c.right > measured.innerWidth + 1 || c.left < -1)
      const under44 = measured.controls.filter((c) => c.height < 44 && /^(next|send|submit|start|use equal|change the plan|raise|leave|approve|request|reject)/i.test(c.text))
      const result = { step, shot: shot.name, scheme, landmarkSeen: seen, sideways, outside, under44, controls: measured.controls }
      if (!seen || sideways || outside.length) failed = true
      await page.screenshot({ path: path.join(shots, `phone-${shot.name}-${scheme}.png`) })
      fs.writeFileSync(path.join(shots, `phone-${shot.name}-${scheme}.json`), JSON.stringify(result, null, 2))
      console.log(`${shot.name} ${scheme}: landmark ${seen ? "seen" : "MISSING"}, sideways ${sideways}, outside ${outside.length}, under 44 px: ${under44.map((c) => `${c.text} ${c.height}`).join(", ") || "none"}`)
    }
    await context.close()
  }))
  await browser.close()
  process.exit(failed ? 1 : 0)
})().catch((error) => { console.error(String(error.message || error)); process.exit(1) })
