# Dridh (दृढ़)

**Steady hands for AI-built software.**

**Dridh runs a feature through fixed stages inside [OpenCode](https://opencode.ai): use cases, technical design, plan, execution, delivery.** Each stage produces a validated document. **You** approve the use cases and the technical design; by default (`manual` mode) you also approve the plan, start the run and review each checkpoint. An optional, qualified `post_approval` mode lets Dridh take those later steps itself when its checks pass, and hands anything it cannot prove back to you.


```bash
# Install Dridh
curl -fsSL https://github.com/rohit5roy/dridh/releases/latest/download/install.sh | bash
```

![Dridh inside an OpenCode session: the conversation on the left, and the Dridh panel beside it with the stages, documents, a run paused by the person, automation, and the next step](docs/site/assets/img/opencode-session-sidebar.png)

## The problem

AI coding agents can produce a lot of code quickly, but on real features the work tends to drift:

- **Context is lost.** Requirements, decisions and project knowledge live in a chat window that is small, gets compacted, and is gone in the next session.
- **Output is not checked.** Use cases, designs and plans arrive as prose that nobody validates, so gaps reach the code.
- **The agent approves its own work.** Nothing stops it from declaring a stage finished.
- **Parallel work collides.** Several stories changing one repository at once are hard to coordinate and hard to trace back to the requirement they serve.

Dridh keeps project knowledge in validated documents and a local database outside the model's context, runs every stage in a fixed order, and never lets an agent approve anything: decisions belong to a person or, where you allow it, to Dridh's own checks. It is built to work with models that have small context windows or weaker reasoning: the harness supplies the memory, the next-step guidance and the checks.

## Install

You need **OpenCode 2.6 or later** (`npm install -g @opencode/cli@latest`) on Linux or macOS. Then:

```bash
curl -fsSL https://github.com/rohit5roy/dridh/releases/latest/download/install.sh | bash
```

The installer checks everything first and shows its plan, then installs what is missing: the `dridh` command (through
[uv](https://docs.astral.sh/uv/), with Python 3.13), local embeddings for code search (the model comes with the
release, checksum-verified, into `~/.cache/dridh/fastembed`, so it needs no Hugging Face access), and
[glow](https://github.com/charmbracelet/glow) for rendered documents (`dridh install` also installs glow, pinned and
checksum-verified, whenever it is missing, however Dridh was installed). It adds the Dridh plugin and agents to your
OpenCode configuration, backing up every file it changes, and never changes your default agent. It finishes with
`dridh doctor`. Add `--check` (after `bash -s --`) to see the plan without changing anything.

<details>
<summary>Other ways to install</summary>

- A specific release, including release candidates: `bash install.sh --release vX.Y.Z` with a tag from [Releases](https://github.com/rohit5roy/dridh/releases) (the default installs the latest stable release)
- From a clone (needs Node.js 24 and npm to build the plugin): `git clone https://github.com/rohit5roy/dridh && cd dridh && ./install.sh`
- Offline: download `dridh-embedding-model.tar.gz` and its `.sha256` from a release, then `bash install.sh --model dridh-embedding-model.tar.gz`; `--no-embeddings` skips code-search embeddings entirely
</details>

## Quick start

Open OpenCode in your project and type `/dridh`. The first time, it asks whether this is a new or an existing
codebase and sets the project up. Then press Shift+Tab until the agent reads Dridh/Coordinator. From a terminal, the same is:

```bash
cd your-project
dridh init --mode existing      # or --mode new for an empty project
dridh start                     # opens OpenCode with the Dridh Coordinator selected
```

Tell the Coordinator what you want to build. It asks questions, writes the documents and stops each time it needs you.
Dridh uses the model OpenCode is set to; to pin one for a project, set `models.provider` and `models.default` in
`.opencode/dridh/dridh.yaml`. Real runs used the free `beam-free` and `big-pickle` models (OpenCode Zen and OpenCode Go).

## How a feature moves

```mermaid
flowchart LR
    A[Idea] --> B[Use Cases]
    B -->|you approve| C[Technical design]
    C -->|you approve| D[Plan and story cards]
    D -->|"manual: you approve<br/>post_approval: Dridh, when its checks pass"| E[Execution in Git worktrees]
    E -->|"manual: you review each checkpoint<br/>post_approval: Dridh releases eligible lots"| F[Delivery review]
    F -->|you complete| G[Done]
```

In both modes the use cases, the technical design, merging and completing the feature are yours. `manual` is the
default; [post-approval automation](#after-the-two-approvals-optional) is opt-in.

| Stage | What Dridh produces | Your step |
|---|---|---|
| Use Cases | Actors, flows and business rules (`001-USE-CASES.md`) | Three questions on its form in the chat; all three ticked approves it. "Request changes" sends it back with your words |
| Technical design | A validated technical design document (`002-TECHNICAL-DESIGN.md`) | The same form; contradictions Dridh found are at its top |
| Plan | Central plan, component plans, story cards, test plan (`003-` to `006-`, and `components/`) | The same form (in `post_approval`, Dridh checks the plan instead) |
| Execution | One Git worktree and branch per story; each story's tests run in their own Docker container (in `manual` mode, on the host when Docker is missing; `post_approval` requires Docker). Every use-case flow must be proven by a passing test named for it, or recorded in the ledger (`007-LEDGER.md`) as a deviation | "Start the run" (it makes the first Git commit when there is none), a verdict per checkpoint lot, a decision on each deviation, then "Put the program in my folder" once every story passes its tests together with the others: each a form in the chat. In `post_approval`, Dridh starts the run and releases eligible lots; deviations stay yours |
| Delivery | Optional stacked pull requests on GitHub (off by default). With `delivery.merge: true`, `dridh deliver merge` merges them in dependency order after you type a confirmation, then a last PR with the feature's documents | `dridh feature complete` |

### Where the documents are

Each feature has its own folder in your repository, numbered in the order features are created. File names are upper
case and numbered in the order the stages write them:

```
docs/dridh/
├── 001-ORDER-INTAKE/
│   ├── 001-USE-CASES.md
│   ├── 002-TECHNICAL-DESIGN.md
│   ├── 003-CENTRAL-PLAN-INDEX.md
│   ├── 004-TEST-PLAN.md
│   ├── 005-PROJECT-STRUCTURE-PLAN.md
│   ├── 006-PLANNING-REVIEW-CHECKLIST.md
│   ├── 007-LEDGER.md
│   └── components/CMP-01/
│       ├── 001-COMPONENT-MASTER.md
│       └── 002-PHASE-1-ORDER-SERVICE.md
└── 002-REFUNDS/
```

**Use case journeys.** A use case is a set of journeys: its success path (SF-NN.N, in step order) and the branches that
leave it at a step (AF alternative, EF exception, BE boundary, BR business rule, each naming its Origin Step). In the
desktop panel, *Visualise* on the Use Cases document draws every use case of the feature as one tree: the feature, its
use cases, each one's numbered success steps, and each branch under its step in its own colour. Every level folds open
and closed, a kind of branch can be hidden, and a node shows its actor, action, result and, once stories run, its proof.
`dridh usecases tree` prints the same tree. It is read from the document by the same parser and rules the validator applies; a branch whose origin is not a
success step is listed as such, never placed by guesswork.

`dridh documents tree` prints this tree with each document's status (approved, waiting for review, changed since
approval, edited outside Dridh). The same tree is `/dridh-files` (or `t`) in the OpenCode terminal panel and *All
documents* in the desktop panel. With delivery on, Dridh commits the feature's folder to its integration branch, so the
documents arrive in the same pull request as the code; a document edited since Dridh recorded it is left out and listed.

### Features across several repositories

The repository you start in is the **anchor**: it keeps the feature's documents and Dridh's records. List the other
repositories a feature may change; they can live anywhere on disk, with no common parent folder.

```bash
dridh repo add payments ../payments                      # a folder that is already a Git repository
dridh repo add billing git@github.com:acme/billing.git   # a URL: Dridh proposes a folder and you confirm it
dridh repo list                                          # each repository, and whether it is on this computer
```

On a computer without one of them, `dridh repo list` says so and `dridh repo clone <name>` clones it, with your own Git
access, into a folder you confirm. Then:

- **Design:** each component names its repository, and the contracts it uses from other repositories.
- **Plan:** each story belongs to its component's repository; a story that uses another repository's contract waits
  for the stories that provide it.
- **Execution:** each story runs in a worktree of its own repository, with that repository's tests
  (`test_command` per repository in `dridh.yaml`). The other repositories get only Dridh's branches.
- **Delivery:** each repository gets its own pull requests and integration branch; each pull request links to the
  anchor's documents. `dridh deliver merge` merges across repositories in dependency order, with the anchor's
  documents last.

Adding a repository later does not change approved work: the design is revised to use it and reviewed again. The
terminal panel shows the repositories on the overview (`/dridh-repo-add`, `/dridh-repo-clone`), and the desktop panel
has a *Repositories* section with *Add a repository* and *Clone…*.

### Merging in order

Dridh opens stacked pull requests and never merges them unless you turn it on (`delivery.merge: true` and, optionally,
`delivery.merge_method: merge | squash | rebase` in `.opencode/dridh/dridh.yaml`). Then `dridh deliver merge <run_id>`
lists the pull requests in the order they will merge and asks you to type a confirmation. Each one merges only after the
pull requests it depends on, with its required checks green for the exact commit Dridh checked; a stacked pull request
is moved onto the target branch first. Last, one pull request brings the feature's documents folder to the target
branch. The first problem (a failing check, a moved branch, a required review, a conflict) stops the run and says why.
In OpenCode it is `/dridh-merge` in the terminal panel, and *Merge in order…* in the desktop panel.
Nothing merged is reverted, nothing is force-pushed, branch protection applies as usual, and running the command again
continues where it stopped.

Each approval shows what you are approving and asks you to type a confirmation. If a document changes afterwards, the
approval goes stale and Dridh sends the feature back for review.

### After the two approvals (optional)

By default every step waits for you. With `workflow.automation.mode: post_approval` you still approve the Use Cases and
the Technical Design yourself; after that Dridh may mark the plan ready, start the run and release lots, each recorded
as a `DRIDH-AUTO` decision, and only when its checks pass: tests, Jev, the risk rules over the actual change and the
design's risk flags. Anything else, such as a dependency change, a file outside the story or a repeated failure, stops
and notifies you. Agents never approve anything. Three things must be true first:

1. **Docker** for story tests (`execution.containers.mode: docker`).
2. **A qualification you signed off.** Run the shipped pilot with your models (about 20 to 45 minutes and 60k to 150k
   tokens), then sign its report off:

   ```bash
   dridh automation pilot --output pilot-report.json
   dridh automation qualify pilot-report.json
   dridh automation signoff <qualification_id> --reviewer "Your Name"
   ```

3. **The supervisor running:** `dridh automation run` (or `--once` from a scheduler). `dridh automation status` and
   `dridh automation notifications` show what it is doing and what waits for you; both panels show it too, with the
   recent decisions, each with who made it: a person by name, or Dridh.

Story tests run in containers, but the agents run as ordinary processes of your user; token and cost limits are
observed from Dridh's usage log, not enforced by the provider; unattended runs across several repositories are not
qualified. See [Post-approval automation](docs/architecture/POST-APPROVAL-AUTOMATION.md).

Design rules can be checked too: Dridh enforces what a design states deterministically (layering and dependencies, bounded-context contracts, aggregate invariants, interface contracts, near-identical code), measures what can only be approximated (size, coupling, likely duplicates) and leaves the rest to review. A design written before Standards 2.4.0 defines no such rules, and the checks say so rather than passing. See [Engineering standards](docs/architecture/ENGINEERING-STANDARDS.md).

### Upgrading from 0.10

Dridh 0.11 supports workspaces created by this version only. A workspace from an earlier version is refused, with no
change to it: back up the project, move `.opencode/dridh` aside and run `dridh init`. Your code and the documents under
`docs/dridh/` are kept; earlier approvals and runs are not carried over. The generic `dridh workflow` commands and
`dridh migrate` are gone: the feature lifecycle is the only workflow.

## Inside OpenCode

The plugin adds Dridh to OpenCode's terminal interface without modifying OpenCode:

- **Sidebar** (in a session): stage, documents and their reviews, the open checklist, the next step, clickable actions.
- **Panel** beside the conversation: `/dridh` (overview), `/dridh-review [use|tdd|plan]` (document reviewer),
  `/dridh-checklist`, `/dridh-lot` (execution lots with diffs), `/dridh-coverage` (the completion matrix: every
  approved flow with its story, state, test proof or deviation, and code; `enter` opens the story's lot and `g` its
  ledger entry), `/dridh-metrics` (tables of stories, repairs, model tokens and cost, and which model each agent uses
  and why). The overview's `MODELS` line says which model the agents run on. `f` full screen, `esc` closes it.
  OpenCode shows either its sidebar or a panel, not both.
- **Reviewer**: documents rendered with glow; Mermaid flowcharts, sequence and ER diagrams drawn as text; `r` shows the
  stored source.
- `/dridh-evaluator` chooses which provider and model give Jev's advice: pick, test, save. The overview warns when the first choice has stopped answering.
- `/dridh-health` shows what is wrong and how to fix it. `/dridh-feature` starts a feature or its discovery on purpose: nothing starts by itself, and the panel says what Dridh is doing and how far discovery is.
- `/dridh-next` does the next human step. Approvals still use the typed confirmation, in Dridh's own terminal prompt.

![The document reviewer in OpenCode's session panel, rendered by glow](docs/site/assets/img/opencode-panel-reviewer.png)

**In the OpenCode desktop app** (2.4 or later; 2.6 and later use the native app's own plugin folder, which `dridh install` picks for you), the same plugin adds a *Dridh* tab to each session's side panel: the
feature's stages and documents, a reading view with an outline and real Mermaid diagrams, the review checklist, and
*Approve* and *Request changes*. Approving still needs the typed confirmation, typed by you in a dialog. The panel
follows the app's light and dark themes. OpenCode's browser version does not load plugin screens yet.

![Dridh in the OpenCode desktop app: the feature overview beside the conversation](docs/site/assets/img/desktop-overview-window.png)

![Approving the technical design: Dridh shows what is approved and the phrase you type](docs/site/assets/img/desktop-approve-window.png)

![The Coverage view: every approved flow with its story, state, the test that proves it and its code, and the selected flow's details above](docs/site/assets/img/opencode-coverage-ledger.png)

![The Metrics view: stories and runs, and the Models by agent table showing which model each agent uses and why](docs/site/assets/img/opencode-metrics-models.png)

![The Dridh panel in post_approval mode: the recent decisions, each with who made it: Dridh (a robot) for its own plan-ready, run-start and lot-release decisions, and a person by name for approvals](docs/site/assets/img/panel-automation.png)

## Everyday commands

| | |
|---|---|
| Where am I? | `dridh feature status`, `dridh execute status`, `dridh feature check-delivery` |
| Pause and resume a run | `dridh execute pause <run>` (no story starts; the agents at work stop within seconds, their worktrees kept), `dridh execute resume <run>` (continues where it stopped), `dridh execute stop <run>` (for good). In the panels: `/dridh-run-pause`, `/dridh-run-resume`, `/dridh-run-stop`, and the Execution card's buttons in the desktop app; automation likewise (`/dridh-automation-pause`, …) |
| Is every flow done? | `/dridh-coverage` in OpenCode (or `v` in the Dridh panel), `dridh coverage` in a terminal: each approved flow, its story, whether a passing test proves it or an approved deviation explains it, and its code |
| How is it going? | `/dridh-metrics` in OpenCode (or `m` in the Dridh panel), `dridh observe` in a terminal: stories, repairs, which model each agent uses and why, model tokens and cost by stage, model and story, reviews, deviations, code index |
| Search your code | `dridh index`, `dridh code search "<query>"`, `dridh code for <story>` (in OpenCode the index is updated on its own when files change); `dridh code summarize` adds one-sentence summaries for code with few doc comments, so search finds it by what it does |
| Deviations | `dridh ledger approve LDG-NN --reviewer <name>`, `dridh ledger reject`, `dridh ledger draft --story <blocked story>` |
| Other repositories | `dridh repo list`, `dridh repo add <name> <folder or URL>`, `dridh repo clone <name>`, `dridh repo move <name> <folder>`, `dridh code search "<query>" --repository <name>` |
| Merge | `dridh deliver merge <run_id>` (with `delivery.merge: true`): dependency order across repositories, documents last |
| Web search | Nothing to set up: Dridh runs its own SearXNG (Docker, or natively) on 127.0.0.1 and starts it when research searches. `dridh searxng status`; your own provider goes under `research.search` in `dridh.yaml` |
| Which evaluator gives Jev's advice | Set up at the first health check from what already works here (a SystemOne key that answers is saved; otherwise the picker asks). `dridh jev status`; `dridh jev setup` picks a provider (OpenCode SystemOne, OpenRouter, LiteLLM, a local server) and a model, tests it and saves it. `/dridh-evaluator` in OpenCode, or **Evaluator (Jev) → Change...** in the desktop panel, does the same. See [Jev providers](docs/architecture/JEV-PROVIDERS.md) |
| Is Dridh ready here? | `dridh health` (add `--live` to test Jev). The panels show the same, and warn once when something needs attention. See [Health and activity](docs/architecture/HEALTH-AND-ACTIVITY.md) |
| Check the setup | `dridh doctor` |
| Safety | `dridh backup`, `dridh restore`, `dridh integrity`, `dridh recovery` |
| Updates | automatic: a release that opens the same projects installs itself (at most once a day, when OpenCode starts and no Dridh work is running); one that would not waits for you: `dridh update`. `dridh update status`, `dridh update off`, `dridh update rollback`. See [Updates](docs/architecture/UPDATES.md) |
| Remove | `dridh uninstall` (restores your original OpenCode configuration if you have not edited it since) |

Commands print readable text in a terminal and JSON when piped; add `--json` to force JSON.

## Troubleshooting

- **`dridh doctor` fails on OpenCode**: install or upgrade OpenCode to 2.6 or later and make sure `opencode` is on PATH.
- **An automatic update failed or waits**: `dridh update status` says why; the install output is in `dridh/update.log` in the OpenCode configuration. Run `dridh update` to try again.
- **"modified" managed files**: you or another tool edited a Dridh file in the OpenCode configuration; run `dridh upgrade --force` (originals are backed up first).
- **The model stops with a free-tier limit**: start a new session (`dridh start`); Dridh continues from its own saved state.
- **The reviewer shows raw Markdown**: glow could not be found; run `dridh install` again (it installs glow when missing), or set `DRIDH_GLOW` to its path.

## Licence

Dridh is free software under the [GNU Affero General Public License v3.0](LICENSE) (AGPL-3.0-only): you may use,
study, change and share it, and if you distribute a modified version, or let others use one over a network, you must
publish your changes under the same licence. For use in closed-source products or services, a commercial licence is
available from the copyright holder, Rohit Roy. Contributors accept the [Contributor License Agreement](CLA.md) once.

## Learn more

- [Benchmarks](docs/README.md#benchmarks): search models, code at scale, code summaries, a real feature on a free model
- [Documentation](docs/README.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [AGPL-3.0 licence](LICENSE)
