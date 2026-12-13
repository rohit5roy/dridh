// The engineering checks as both panels show them (ENGINEERING-STANDARDS.md). Python computes the
// groups, states and counts once (`dridh ui state`, `dridh ui lot`); this module only decides how a
// card presents them: at most three findings per check, accepted and expired exceptions said in
// words, blocking delivery findings first, and one plain line when a design defines no rules.

export interface EngineeringCheck {
  check: string
  state: string
  label: string
  reason: string
  findings: string[]
}

export interface EngineeringGroups {
  enforced: EngineeringCheck[]
  measured: EngineeringCheck[]
  reviewed: EngineeringCheck[]
}

export interface EngineeringCard {
  defined: boolean
  groups: EngineeringGroups
  counts: Record<string, string>
}

export interface EngineeringException {
  reviewer: string
  expires: string
  reason: string
  expired?: boolean
}

export interface DeliveryFinding {
  id: string
  check: string
  rule: string
  message: string
  path?: string
  lines?: number[] | null
  evidence?: string
  blocking: boolean
  exception?: EngineeringException
}

export const MAX_ON_CARD = 3
export const GROUP_ORDER = ["enforced", "measured", "reviewed"] as const
export type Group = (typeof GROUP_ORDER)[number]

export const EMPTY_STATE = "This design does not define engineering rules; the checks that need them did not run."

const LABELS: Record<string, string> = {
  passed: "passed",
  failed: "failed",
  warning: "warning",
  not_defined: "not defined in the design",
  not_run: "not run yet",
  advisory: "advised",
}

/** A state as a person reads it. */
export function checkLabel(state: string): string {
  return LABELS[state] ?? state
}

/** At most three findings on a card, then how many are left for the detail view. */
export function shownFindings(findings: readonly string[], limit: number = MAX_ON_CARD): { shown: string[]; more: number } {
  return { shown: findings.slice(0, limit), more: Math.max(0, findings.length - limit) }
}

/** The one-line count of a group, for example "Enforced: 1 failed · 2 passed". */
export function groupSummary(counts: Record<string, string>): string {
  return Object.entries(counts)
    .filter(([, text]) => Boolean(text))
    .map(([group, text]) => `${group.charAt(0).toUpperCase()}${group.slice(1)}: ${text}`)
    .join(" · ")
}

/** An accepted exception in words, or that it expired (the finding fails again). */
export function exceptionLine(exception?: EngineeringException | null): string {
  if (!exception) return ""
  return exception.expired
    ? `exception expired on ${exception.expires}: ${exception.reason}`
    : `accepted by ${exception.reviewer} until ${exception.expires}: ${exception.reason}`
}

/** Delivery findings with blocking ones first (stable otherwise). */
export function blockingFirst<T extends { blocking?: boolean }>(findings: readonly T[]): T[] {
  return [...findings].sort((a, b) => Number(Boolean(b.blocking)) - Number(Boolean(a.blocking)))
}

/** The one plain line for a project whose design predates the engineering rules, or null when it defines them. */
export function emptyState(engineering?: { defined?: boolean } | null): string | null {
  return engineering && engineering.defined === false ? EMPTY_STATE : null
}

/** The findings of a check that a person should see first: failed checks before warnings. */
export function checksNeedingAttention(card: EngineeringCard): EngineeringCheck[] {
  return [...card.groups.enforced, ...card.groups.measured].filter((c) => c.state === "failed" || c.state === "warning")
}
