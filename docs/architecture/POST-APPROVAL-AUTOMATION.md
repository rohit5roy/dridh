# Post-approval automation

Dridh is a harness: scripts decide, agents propose. Automation does not change that. It lets Dridh's own scripts take
the steps after the two document approvals that a person used to take by hand, only when the evidence for each step is
complete, and stops for a person otherwise.

## Two modes

| `workflow.automation.mode` | What waits for a person |
|---|---|
| `manual` (default) | Every approval: Use Cases, Technical Design, plan, run start, each lot, merge, feature completion. |
| `post_approval` | The Use Cases and the Technical Design, always. After those, Dridh may mark the plan ready, start the run and release lots. Anything its checks cannot prove goes back to a person. |

`post_approval` also needs `execution.containers.mode: docker` (story tests run in containers) and a signed-off
qualification (below). Without both, Dridh stays manual and says why (`dridh automation status`).

```yaml
# .opencode/dridh/dridh.yaml
execution:
  containers:
    mode: docker
workflow:
  automation:
    mode: post_approval
    budgets:
      max_run_duration_minutes: 240
      max_stage_duration_minutes: 90
      max_total_tokens: 2000000
      max_model_cost_usd: 10
```

## Two decision paths that never mix

| | Human decision | System decision |
|---|---|---|
| Table | `human_decision` | `system_decision` |
| Who | The typed reviewer name. Attribution, not authentication. | `DRIDH-AUTO`, a reserved identity no person can use. |
| Written by | The interactive commands (CLI, terminal panel, desktop panel), after a typed confirmation. | Only `automation/system_approval.py`, from evidence it loads itself. |
| Types | `HUMAN_APPROVAL` (Use Cases and Technical Design only, bound to revision and SHA-256), plan, run start, lot review, merge, deploy, dependency, exception, feature completion, qualification sign-off. | `PLAN_EXECUTION_READY`, `LOT_RELEASE`, `AUTOMATION_HOLD`, `AUTOMATION_BLOCK`. |

Both tables are append-only (triggers refuse updates and deletes). A system decision carries the marker
`DRIDH-AUTO/SYSTEM/<type>` and the writer module's name, checked by the table itself. A human decision cannot name
`DRIDH-AUTO`. Agents have no approval authority: approval commands refuse to run when `DRIDH_AGENT_SESSION` is set
(the OpenCode plugin sets it for every agent call), the plugin refuses decision commands typed into an agent's shell,
and a static test keeps the system writer reachable only from the supervisor and the two policy services. These are
guards on the supported interfaces; the boundary is the database and the code, not a password.

## What Dridh checks before each step

- **Plan ready:** the planner's own gate checks pass, the documents match their stored revisions, and Jev did not flag
  the plan. Otherwise: `AUTOMATION_HOLD` and a notification.
- **Run start:** a `PLAN_EXECUTION_READY` decision for the exact plan digest. Replaying it returns the same run.
- **Lot release:** every story has a passing attempt with a commit, no warnings (skipped tests, test-quality findings),
  Jev passing, and a risk decision of `AUTO_ELIGIBLE`. Otherwise the lot waits for a person.

**Risk** (`risk/engine.py`, policy 1.0) is computed from the actual change and the approved design's Table 16 flags
(Standards 2.3.0): secrets or a destructive migration block; security paths, schema and migrations, public contracts,
infrastructure and CI, dependency manifests and lockfiles, Dridh's own control files, deletions, renames, symlinks and
mode changes, or any design flag answered `YES`, need a person. A design written before 2.3.0 has no flags, which
counts as unknown, never as "no risk".

**Repair:** in `post_approval`, the Executor's repair loop stops when the same failure repeats or an attempt makes no
progress, instead of spending every attempt.

**Dependencies:** a changed manifest or lockfile stops the story before its tests install anything, and asks for review:

```bash
dridh automation dependency <run_id> <story_id>                       # show the diff
dridh automation dependency <run_id> <story_id> --reviewer "Your Name" # approve it (typed confirmation)
```

The approval covers that exact diff (SHA-256). Rework the story afterwards.

**Ownership:** an Executor that needs a file outside its story reports `BLOCKED` with an `ownership_request`; Dridh
records it and notifies. It is never granted automatically.

**Journey Map:** `ALWAYS_AFTER` and `BEFORE` rows order the stories; every hand-off must be exercised by a test phase.

## Qualification

`post_approval` runs only on a runtime that a real-model pilot proved and a person signed off. The qualification is
bound to a fingerprint of the Dridh version, the pinned OpenCode version, the models, the shipped agent instructions,
the standards and the risk and automation policies. Changing any of them makes it unusable until it is renewed.

- **Reference:** maintainers run the full pilot for each release on the reference models and ship it; it is imported
  when the fingerprint matches.
- **Local:** on other models, run the short pilot: about 20 to 45 minutes and 60k to 150k tokens, capped at 45 minutes,
  225k tokens and $5 (`workflow.automation.qualification`). A pilot that hits a cap does not qualify.

```bash
dridh automation pilot <corpus> --output pilot-report.json   # live models: costs tokens
dridh automation qualify pilot-report.json                     # stored as PASSED_PENDING_SIGNOFF, or FAILED
dridh automation signoff <qualification_id> --reviewer "Your Name"
```

The thresholds are fixed before any pilot runs: no false releases, no approval-boundary violations, at least half of
the stories that needed repair converge, and at most half of the scenarios escalate unnecessarily.

## Running it

```bash
dridh automation status            # mode, qualification, jobs, recent system decisions
dridh automation run               # the supervisor: one per workspace (leader lease); --once for a single pass
dridh automation pause <feature>   # also resume, stop
dridh automation notifications     # what is waiting for you; --ack <id>
```

Both panels show the automation state and open notifications. Design discovery stays interactive: the supervisor only
notifies.

## Upgrading

Schema 19 adds the decision, job, event, notification, qualification, risk and repair tables. `dridh migrate` applies it;
nothing existing changes. New Technical Designs are written to Standards 2.3.0 with Table 16; older approved designs stay
valid and their stories go to a person in `post_approval`.
