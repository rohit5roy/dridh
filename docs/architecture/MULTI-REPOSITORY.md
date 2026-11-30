# Features across several repositories

A feature may change code in more than one repository. One of them, the **anchor**, is the repository the person
started in. The anchor keeps:

- the feature's documents (`docs/dridh/NNN-FEATURE/`);
- Dridh's records (`.opencode/dridh/`);
- the list of the other repositories (`repositories:` in `.opencode/dridh/dridh.yaml`).

The other repositories get nothing from Dridh except its story branches and pull requests.

## The repository list

```yaml
repositories:
  - name: payments                 # used by the design; lowercase letters, digits, hyphens
    url: git@github.com:acme/payments.git
    path: ../payments              # relative to the anchor, or absolute; no common parent is needed
    base_branch: main              # what its pull requests target
    test_command: [pytest, -q]     # optional; detected in the repository otherwise
```

A repository is known by its **name and remote URL**, not by its folder. SSH and https spellings of one GitHub
repository count as the same remote. If a folder moves, `dridh repo move` records the new path, and the folder's remote
must still match.

- **Add** (`dridh repo add <name> <folder or URL>`):
  - Given a folder, it must be the top of a Git repository, and it must lie outside the anchor's folder.
  - Given a URL, Dridh first checks access with `git ls-remote`, using the person's own Git access and never prompting
    for a password. Then it clones into a folder the person confirms. The proposed folder is `<anchor's parent>/<name>`.
  - Without a terminal, the URL form needs `--into <folder>`; Dridh never picks the folder itself.
  - Adding indexes the repository for full-text search.
- **Clone** (`dridh repo clone <name>`): for a listed repository that is missing on this computer. The same access check
  and folder confirmation apply.
- **Remove** (`dridh repo remove <name>`): refused while Dridh has worktrees in that repository. The folder is left alone.

`dridh repo list`, and `dridh ui repositories` for the panels, show each repository's state:

- `ready`;
- `missing` (with the proposed clone folder);
- `not_git`;
- `different_remote`.

## Code search

Each repository has its own Code Reacher index (`code_index_run.repository_path` is `.` for the anchor, and the
repository's name for the others):

- `dridh index --repository <name>` indexes a listed repository;
- `dridh code search --repository <name>`, and `code_reacher.lookup {repository}` for agents, search it.

The anchor's change detection and story map cover the anchor only. The Planner receives the other repositories' file
lists as `code_index.repositories`.

## Design

When the project lists other repositories, the design's document generator is given their names. Each component must
then:

- name its `repository`;
- list in `uses` the contracts (APIs, events, schemas) it takes from components in other repositories.

The design document records both under the component:

```
- Repository: shop
- Uses across repositories: CMP-02 (payments): POST /charges
```

The Planner reads them back from the approved revision. A single-repository design carries neither line.

Adding a repository later does not change approved work. The design is revised to assign components to the new
repository, and the revision is reviewed and approved again, as with any other change.

## Plan

- Each story belongs to its component's repository. Its `file_ownership` paths are relative to that repository's
  root, and a story never changes two repositories.
- When a story's component uses a contract from a component in another repository, Python makes the story depend on
  every story of that provider component, and records the reason in `dependency_rationale`. A cycle is refused, like any
  other.
- Ownership conflicts between parallel stories are checked only within one repository.

## Execution

- Each story runs in a worktree of its own repository. The worktree lives under the anchor, in
  `.opencode/dridh/worktrees/repos/<name>/`, so the repository's own working tree stays clean.
- The story's tests run with its repository's `test_command`, or the command detected there.
- Only dependencies in the same repository are merged into a story's base. A dependency in another repository only
  has to be finished, and integrated when delivery is on.

## Delivery

The anchor's delivery engine routes each story to the engine of its repository. Each repository uses its own:

- remote and target branch (`base_branch`);
- integration branch (`dridh/integration/<feature>`) and integration worktree;
- GitHub adapter and index.

Stacked pull-request bases follow dependencies within the repository only. A pull request in another repository
links to the anchor's documents folder. Only the anchor's integration branch carries the documents. The
`pull_request` table is unique by URL (schema v17), because each repository has its own PR #1.

`dridh deliver merge` works through all repositories in one dependency order. Each pull request is merged on its own
repository's GitHub, only after the pull requests it depends on (in any repository) are merged, and only with its
checks green for the head Dridh checked. Last comes the anchor's documents pull request. The first problem stops the run
and says why; nothing merged is reverted, nothing is force-pushed, and a re-run continues from where it stopped.

## In the panels

- **Terminal panel:** the overview's `REPOSITORIES` section shows each repository's state. `PULL REQUESTS` shows how
  many are merged. The commands are `/dridh-repo-add`, `/dridh-repo-clone` (folder confirmed in a prompt) and
  `/dridh-merge` (typed confirmation in the terminal). Lot stories show their repository.
- **Desktop panel:**
  - The *Repositories* section has *Add a repository* (a folder, or a URL with a proposed folder you can edit) and
    *Clone…* for a missing repository.
  - The *Pull requests* card has *Merge in order…*, with the typed confirmation in a dialog. The panel's main process
    allows `repo add|clone|move` as records and `deliver merge` as a typed decision, and nothing else new.

## Automation

Features across several repositories work in `manual` mode. `post_approval` automation is qualified on a single
repository (the pilot corpus); running a multi-repository feature unattended is not qualified, so keep its plan, run and
lots with a person.
