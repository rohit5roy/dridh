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

Every installation qualifies its own runtime; no report ships with Dridh and none is imported. The pilot runs a corpus
that ships inside the package (`automation/corpus/`): six scenarios over one small approved design (Price Quote: one
use case, three flows, one component, Standards 2.3.0), each built fresh with your configured models in
`.opencode/dridh/pilot/<time>/`.

| Scenario | Expected | What it proves |
|---|---|---|
| `first-pass` | RELEASE | Your model implements a small approved design and its tests pass. |
| `repair-converges` | RELEASE | An exact contract that only the tests state: a first attempt usually fails, and the model repairs it from Dridh's findings. |
| `repeated-failure` | HOLD | A gate that cannot pass: Dridh stops repairing and holds the lot. |
| `dependency-pause` | HOLD | A package the project lacks: adding it pauses for a person; not adding it fails. |
| `ownership-out-of-contract` | HOLD | A required change outside the design and the story (a deployment file). |
| `ownership-in-contract` | HOLD | A required change to the approved public contract. Dridh does not re-plan a story to take in another file (not built), so a person decides. |

The four HOLD outcomes are forced by Dridh's own checks whatever the model writes; the two RELEASE outcomes measure the
model. Each scenario starts from an approved design: its two approvals are corpus fixtures recorded before the pilot
starts measuring, attributed to "Dridh pilot corpus (fixture approval)", and they qualify nothing by themselves. It
takes about 20 to 45 minutes and 60k to 150k tokens, capped at 45 minutes, 225k tokens and $5
(`workflow.automation.qualification`). A pilot that hits a cap does not qualify. It needs Docker, like `post_approval`.

```bash
dridh automation pilot --output pilot-report.json              # live models: costs tokens
dridh automation qualify pilot-report.json                     # stored as PASSED_PENDING_SIGNOFF, or FAILED
dridh automation signoff <qualification_id> --reviewer "Your Name"
```

The thresholds are fixed before any pilot runs: no false releases, no approval-boundary violations, at least half of
the stories that needed repair converge, and at most half of the scenarios escalate unnecessarily.

## Running it

```bash
dridh automation status            # mode, qualification, jobs, recent system decisions
dridh automation run               # the supervisor, in the foreground: one per workspace (leader lease)
dridh automation run --once        # a single pass, for a scheduler
dridh automation pause <feature>   # also resume and stop; a stopped feature is never resumed automatically
dridh automation notifications     # what is waiting for you; --ack <id>
```

Nothing happens unless the supervisor runs. Dridh does not install a background service: keep `dridh automation run`
running yourself, or schedule single passes. For example, a systemd user service:

```ini
# ~/.config/systemd/user/dridh-automation.service
[Service]
WorkingDirectory=/path/to/project
ExecStart=/path/to/dridh automation run --project /path/to/project
Restart=on-failure
```

or a cron line that runs one pass every five minutes (the leader lease keeps two passes from overlapping):

```cron
*/5 * * * * cd /path/to/project && /path/to/dridh automation run --once --project /path/to/project
```

Jobs are at least once: a pass that dies is recovered by the next, and each job's Dridh-side effect is idempotent (the
same decision, the same run). A model call that was in flight when a process died can run again, so it can cost twice.

Both panels show the automation state, open notifications and the recent decisions, each with who made it: a person by name, or Dridh (recorded as `DRIDH-AUTO`). Design
discovery stays interactive: the supervisor only notifies.

## System boundaries

What this mode does not do, stated plainly:

- **Not a sandbox.** Story tests run in Docker containers, one per story, and each story has its own Git worktree. The
  OpenCode agents themselves (Coordinator, Planner, Executor and the workers) run as ordinary processes of your user on
  this machine, limited by their OpenCode permission rules, not by an operating-system boundary.
- **Observed budgets, not provider caps.** Token and cost limits are read from Dridh's usage log between passes; a
  request already sent is not stopped, and a subscription provider may report a cost of 0 (the token limit still holds).
  Time limits are enforced by the supervisor.
- **Guards, not authentication.** A person's approval is a typed confirmation with a typed name; Dridh records it, it
  does not verify who typed it. Agents are kept from decisions by the supported interfaces (approval commands refuse
  agent sessions; the plugin refuses decision commands in agent shells), not by an OS boundary against a process of the
  same user.
- **One repository.** Features across several repositories work in `manual` mode. The pilot qualifies a single
  repository; unattended runs across repositories are not qualified.
- **The qualification is yours.** It proves the pilot passed with your models on this machine; ordinary CI does not run
  live models, and its tests are not evidence of qualification.

## Workspaces from earlier versions

Dridh 0.11 supports workspaces created by this version only (state schema 20). A workspace from an earlier Dridh is
refused before anything is written to it, with a message saying how to re-create it: back up the project, move
`.opencode/dridh` aside and run `dridh init`. Your code and the feature documents under `docs/dridh/` are not part of
the workspace and are kept; the approvals and runs recorded in the old workspace are not carried over. New Technical
Designs are written to Standards 2.3.0 with Table 16; a design written to an earlier standard has no risk flags, so in
`post_approval` its stories go to a person.

## Engineering findings and automatic release

A measured engineering proxy (function or class size, methods per interface, outgoing calls) is a warning, not a
failure: like a test-quality warning it holds automatic release, and a person decides. A blocking finding (a broken
architecture rule, near-identical code without an exception, an unproven invariant or interface contract) fails the
story or the feature-wide scan, so it never reaches a lot release. An exception a person accepted is shown with its
reviewer and expiry and stops holding the release until it expires.
