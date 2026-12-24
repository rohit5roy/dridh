# Flow coverage and the deviation ledger

Every approved use-case flow ends in one of two ways before a feature may leave execution:

- **Proven:** the story that owns the flow is complete, its Executor reported the flow `IMPLEMENTED`, and a passing test
  whose name carries the flow ID proves it.
- **Explained:** the feature's ledger (`007-LEDGER.md`) has a `DEVIATED`, `NOT_DONE` or `WONT_DO` entry for the flow, with a current human approval.

A plan may give one flow to several stories, for example a store, a service and a command-line story that together
serve a use case. Then proof by any of them proves the flow, and a `NOT_DONE` entry for that flow from another of them is
**superseded**: it needs no decision and does not block. A `DEVIATED` or `WONT_DO` entry is never superseded, since a
behaviour change or a decision not to build is a person's call even when a test passes.

Scripts decide all of this from the approved documents, the plan and the test results. No model call is involved
beyond the Executor's own run, whose flow report is a claim that the scripts check.

## The Executor's flow report

The Executor's prompt lists the story's approved flows (type and text, from the approved Use Case rows). Its reply adds
one entry per flow:

```json
{"status": "DONE", "summary": "...", "files_changed": ["..."],
 "flows": [{"id": "EF-01.1", "status": "IMPLEMENTED", "note": ""},
           {"id": "BE-01.1", "status": "NOT_DONE", "note": "the basket screen ships next release"}]}
```

`executor/flow_coverage.py` checks it: every flow listed exactly once, no unknown flow, a valid status, and a note for
`CHANGED` and `NOT_DONE`. An invalid report goes back to the Executor through the usual repair loop.

## Proving a flow

A test proves a flow when its name contains the flow ID (`test_ef_01_1_payment_declined`,
`@DisplayName("EF-01.1 payment declined")`, `it("[EF-01.1] payment declined")`) and it ran and passed. Per-test
results come from fresh JUnit XML reports (Maven, Gradle) or the runner's output (pytest `-rA`, `go test -v`, node,
Jest/Vitest). Dridh's default commands add `-rA` for pytest and `-v` for Go.

When a runner names no tests, a flow still counts as proven when a test file names it, the suite passed and nothing was
skipped (`method: static`). A flow reported `IMPLEMENTED` without proof fails the story's checks.

## Draft deviation entries

For each flow reported `CHANGED` or `NOT_DONE` in a story that passed its checks, `ledger/drafts.py` appends an entry
to the ledger of the feature in progress, `docs/dridh/NNN-FEATURE/007-LEDGER.md` (created with Table 14 when missing), and imports it:

- `CHANGED` becomes `DEVIATED` and `NOT_DONE` stays `NOT_DONE`;
- the original requirement is copied from the approved Use Case rows;
- the approver is left empty. The same flow and story never get a second entry;
- the result is validated before it is written, so a failed draft never leaves a broken ledger behind.

A story owns the flows its card names; only a card that names a use case and no flow owns all of them.

A story's `NOT_DONE` or `CHANGED` is not drafted while another story that owns the same flow is unfinished or already proves it:
a store story need not build its command-line flows, and the last owner's report decides. The attempt's evidence lists
these flows under `deferred_to_other_stories`.

A `BLOCKED` story's flows are recorded only when a human decides to drop it:
`dridh ledger draft --story ST-1.2 --reason "..."`.

`dridh ledger approve LDG-01 --reviewer <name>` (interactive) writes the reviewer into an empty Approved By cell, then
records the decision bound to the entry's hash. Editing an approved entry makes the approval stale.

## Leaving execution

`coordinator/delivery_check.py` (`dridh feature check-delivery`) is the gate. A feature may leave execution only when:

- every story is `COMPLETED`, or `BLOCKED` with all its flows explained;
- every approved flow is proven or explained;
- the ledger reconciles without errors, and every non-`DONE` entry has a current human approval;
- the stories work **together** (unless pull requests on GitHub deliver them): `executor/combine.py` merges the approved stories in
  the plan's order on the branch `dridh/combined/<feature>` and runs every test there. A failure is repaired by the Executor within
  the usual limit, or shown with its reason.

Two stories that changed the same lines are reconciled by the Executor, which may change only the files in conflict; when it cannot,
the story says which files need a person. In delivery review "Put the program in my folder" merges the combined branch into the
branch you have checked out. Your uncommitted changes are never overwritten, a conflict with your own commits is undone and
said, and nothing is pushed.

### Worked examples

Each approved business rule and limit has a worked example in the design (`How Each Business Rule Is Met`). The Executor's test
for that rule uses the example's values; a test that does not is named on the checkpoint lot.

Each blocker is named, for example "BE-01.1 (ST-1.1) is not proven by a passing test named for it". The OpenCode panel
shows pending approvals as the next action. Stories delivered before flow reports existed have no evidence: they block
with a message saying how to re-run the story or record the flow in the ledger.

## Seeing it

`dridh coverage` (or the Coverage tab in the OpenCode panel, `/dridh-coverage`) shows every approved flow with its
story, its state, the test that proves it or the ledger entry that explains it, and its code, grouped by use case.

The Code column shows the files mapped to the story once its code is delivered and mapped. Before that it shows the
files the story owns in the plan, marked `owns`, so a flow's future location is visible from the start.

In the panel, `j`/`k` selects a flow and its detail opens above the matrix: the flow text, the approved contract, the
proving tests, the code, the story's execution lot and the ledger entry. `enter` opens the story's lot, with its diff,
in the Lots tab. `g` shows the whole ledger entry: the original requirement, the actual behaviour, the reason, and the
decision with its reviewer. `a` says the deviation waits for the person's approval in the chat, where it is approved or rejected with one click.

## The feature-wide engineering scan

Stories run in parallel worktrees and never see each other's unmerged code, so the per-story checks
(`dridh/src/dridh/executor/engineering_checks.py`) cannot see what two stories did together. After every story of
the run is merged, and before the documents merge and the review completes, delivery scans the integrated feature
diff once (`dridh/src/dridh/delivery/feature_scan.py`) against the design's engineering rules:

- **Architecture:** every dependency edge between components is checked against the forbidden rules, the layer order
  and each bounded context's contract, exactly as a story is checked.
- **Duplicates:** each entity of the feature is compared with the integration index and with every other entity of
  the feature, at the `standards` thresholds.

Each finding has a stable ID (`ENG-...`). A blocking finding without an unexpired exception stops delivery and says
which one; warnings are recorded in the delivery review. When Jev is configured, it is asked a few typed questions
about the same diff (possible semantic duplication, design concerns); its answers are advice in that review and can
hold work for a person, never pass or fail it. The result is kept in the `FEATURE_ENGINEERING` gate of the
run's last story. A design that predates Standards 2.4.0 defines no rules: the scan reports that and neither passes
nor blocks.

## Accepting an exception

A person may accept one finding, with a reason, a scope (`story` or `feature`) and an expiry:

```bash
dridh quality accept ENG-1a2b3c4d5e --reviewer "Your Name" --reason "..." --scope feature --expires 2027-01-31
```

It shows what is being accepted and asks for one confirmation (in the chat, one click on the form), like the other decisions. The
exception is an `EXCEPTION_APPROVAL` human decision (attribution is the reviewer name, not an authenticated
identity); the Executor and Jev can never record one, and it is refused in an agent session or without a terminal.
`dridh quality findings` lists the recorded findings and `dridh quality exceptions` lists the exceptions and whether
each is still in force. After the expiry the finding is a failure again.
