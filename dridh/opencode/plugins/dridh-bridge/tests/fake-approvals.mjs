#!/usr/bin/env node
// A stand-in for `dridh bridge` that knows the approval operations only. Its state is the JSON file FAKE_STATE names:
// { decisions, reviewer, secrets, refuse, job } in; every call is added to `calls`.
import { readFileSync } from "node:fs"
import { changeState } from "./fake-state.mjs"

if (process.argv.includes("--serve")) process.exit(2)  // as a dridh that has no helper: each question gets its own process

const request = JSON.parse(readFileSync(0, "utf8"))
const { operation, payload = {} } = request
let data = {}
let error
changeState(process.env.FAKE_STATE, (state) => {
  state.calls = [...(state.calls ?? []), { operation, payload }]
  state.secrets ??= []
  if (operation === "approval.secret") state.secrets.push(payload.secret)
  else if (operation === "approval.pending") data = { decisions: state.decisions ?? [], reviewer: state.reviewer ?? "" }
  else if (operation === "approval.job") data = state.job ?? { status: "RUNNING" }
  else if (operation === "approval.card") data = payload.which === "decisions" && (state.decisions ?? []).length
    ? { title: "1 waiting for you", text: "What waits", items: state.decisions.map((d) => ({ subject: d.subject, what: d.title })) } : { title: "The full plan", text: "Everything" }
  else if (operation === "approval.record") {
    if (state.forgetSecrets) { state.secrets = []; state.forgetSecrets = false }
    if (!state.secrets.includes(payload.form_secret)) error = "approval.record needs the form handler's secret."
    else if (payload.answer === "change-name") { state.reviewer = payload.reviewer; data = { renamed: true } }
    else if (state.refuse) { error = state.refuse; state.refuse = "" }
    else { state.recorded = [...(state.recorded ?? []), payload]; state.decisions = state.next ?? []; state.next = []; data = { recorded: true, ...(state.queued ? { job: state.queued } : {}) } }
  }
})
process.stdout.write(JSON.stringify({ protocol_version: 1, request_id: request.request_id,
  ...(error ? { ok: false, error: { code: "AUTHORIZATION_DENIED", message: error, details: [], retryable: false } } : { ok: true, data }) }) + "\n")
