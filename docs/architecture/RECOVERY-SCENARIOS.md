# Recovery scenarios

> **Status date:** 2026-11-30. For each scenario, Dridh records the current state before recovering and never deletes or resets evidence blindly. **VERIFIED** means an automated test exercises the behaviour. **NOT BUILT** means there is no implementation to test. **NOT VERIFIED** means the behaviour is built but no test exercises it.

Test paths are relative to `dridh/`. Scenarios marked as Docker tests need a Docker daemon; they run in CI's Python job.

| # | Scenario | Status | Behaviour and evidence |
|---|---|---|---|
| 1 | OpenCode process exits during an interactive conversation | VERIFIED | A session is only resumed when it is provably safe; otherwise a fresh session is started (`SESSION_UNSAFE`). Docker end-to-end scenario E2E-28 covers session resume and refusal of unknown sessions |
| 2 | Agent session exists but the Python process dies | VERIFIED | A per-run driver lock is held while a run is driven. If the process is killed the operating system drops the lock, `dridh execute resume` recovers the `RUNNING` run (audit event `execution.recover`), resets stories left `IN_PROGRESS` and continues from their worktrees. A live driver is never taken over. `tests/integration/test_executor_controller.py`: `test_killing_the_driving_process_releases_the_run`, `test_a_run_whose_driver_died_is_recovered_and_finishes`, `test_a_run_with_a_live_driver_is_not_taken_over` |
| 3 | Python tool subprocess exits unexpectedly | VERIFIED | Non-zero exit, timeout and cancellation are classified and reported; workers are terminated with their process group. Docker end-to-end scenario E2E-29 covers timeout and cancellation. `tests/unit/test_watchdog.py` |
| 4 | SQLite lock or contention | VERIFIED | A blocked writer waits up to `DRIDH_SQLITE_BUSY_TIMEOUT_MS` (default 10 s, bounded), then gets a retryable `DEPENDENCY_UNAVAILABLE` ("the workspace database is busy"), exit code 3, with nothing changed. A lock while opening is not reported as corruption. Readers are not blocked (WAL). `tests/integration/test_sqlite_contention.py` |
| 5 | Corrupt or incomplete Markdown output | VERIFIED | Ideator, Designer and Planner write documents atomically (temporary file, fsync, rename). A writer killed with SIGKILL after writing but before the rename leaves the previous document intact; the stray temporary file does not affect the next write. A canonical document truncated on disk afterwards is caught: a table row cut off mid-cell fails validation (`TABLE_ROW_UNTERMINATED`), and the hash check re-locks the next stage. `tests/integration/test_half_written_markdown.py` |
| 6 | Failed document correction attempt | VERIFIED | The repair loop is bounded at three and ends `BLOCKED` for a human. `tests/integration/test_planner_repair.py`, `tests/unit/test_stage_repair.py` |
| 7 | Jev timeout or invalid response | VERIFIED | Falls back to the deterministic path and records `FALLBACK_DETERMINISTIC`. `tests/unit/test_jev_checkpoints.py` |
| 8 | Embedding model missing or unavailable | VERIFIED | A labelled hashing embedder is used and reported as degraded. `tests/integration/test_code_reacher.py` |
| 9 | SQLite extension load failure | VERIFIED | Vector search falls back to an exact scan. `tests/integration/test_code_reacher.py` |
| 10 | Docker container fails to start | VERIFIED | Story tests run in a per-story container. A container that cannot be created or started (Docker exit 125), Compose services that do not become healthy, a network that cannot be created or an image that cannot be pulled are recorded as an infrastructure failure: the finding says the environment failed, not the code, and everything created so far is removed. With `execution.containers.mode: docker` and no Docker, Dridh refuses instead of running on the host. `tests/integration/test_story_containers.py`: `test_scenario_10_a_container_that_cannot_start_is_an_infrastructure_failure` (Docker test) |
| 11 | Compose network collision | VERIFIED | Each story gets its own Compose project, network and container, named from the workspace, run and story (with a hash) and labelled `io.dridh.workspace`, `io.dridh.run` and `io.dridh.story`; two stories never share one. Everything is removed after the tests whatever happened, and a crashed drive's leftovers are removed by label and project name when the run is driven again. `tests/integration/test_story_containers.py`: `test_scenario_11_parallel_stories_get_their_own_compose_project_network_and_service`, `test_stale_resources_of_a_crashed_run_are_removed_by_label_and_project_name` (Docker tests) |
| 12 | Worktree has uncommitted changes during cleanup | VERIFIED | Cleanup refuses a dirty worktree unless forced, and a forced removal first saves the whole working tree (tracked changes and untracked files) on `refs/dridh/recovery/...`. `dridh execute discard` also pins the story branch's tip before deleting it. `dridh recovery list` and `restore` bring the work back. `tests/unit/test_worktree_recovery.py`; `tests/integration/test_executor_controller.py`: `test_discarding_a_story_keeps_its_uncommitted_work_and_its_branch_tip` |
| 13 | PR head SHA changes after checks passed | VERIFIED | Eligibility is withdrawn. `tests/integration/test_delivery_engine.py`: `test_a_moved_pr_head_withdraws_eligibility` |
| 14 | Local integration conflict | VERIFIED | The PR and worktree are kept; nothing unlocks. `tests/integration/test_delivery_engine.py`: `test_a_merge_conflict_blocks_without_unlocking` |
| 15 | Code Reacher index fails after local integration | VERIFIED | An indexer exception after the push is recorded: the `INDEXED` gate is recorded as failed with the reason, dependents stay locked, the push stands, and a retry is idempotent. `tests/integration/test_delivery_engine.py`: `test_an_index_failure_after_integration_is_recorded_blocks_the_unlock_and_can_be_retried` |
| 16 | A human edits a reviewed document, making approval stale | VERIFIED | The review reopens; the plan approval is bound to a definition digest. `tests/integration/test_feature_lifecycle.py`: `test_changing_an_approved_document_reopens_the_review_and_recovers_when_restored` |
| 17 | An advisory worker fails after a document is written | VERIFIED | The Designer writes the technical design and records it `IN_REVIEW` first; the Handoff review and the Jev checkpoint that follow are advisory. A provider error, quota or timeout there is recorded on the review ("Automated Handoff review did not complete", with the error code) and the document stays; the gate stays locked until a human approves. Only a failure while writing or recording the document itself restores the previous one. `tests/unit/test_designer_service.py`: `test_a_provider_failure_in_the_advisory_handoff_keeps_the_generated_tdd`, `test_an_interrupted_document_write_still_restores_the_previous_tdd` |
| 18 | A supervisor process dies mid-job | VERIFIED | Jobs are leased; the next pass finds the expired lease, records the recovery and runs the job again (at least once). A failing job is retried up to its limit, then stays failed and notifies. `tests/integration/test_automation_runtime.py`: `test_jobs_run_once_retry_on_failure_and_recover_after_a_dead_driver` |
| 19 | Two supervisors start on one workspace | VERIFIED | One holds the leader lease; the other does nothing until the lease expires. `tests/integration/test_automation_runtime.py`: `test_one_supervisor_leads_a_workspace` |
| 20 | A system decision is replayed after a crash | VERIFIED | Each decision has an idempotency key: a replay returns the recorded decision and writes nothing new. `tests/integration/test_automation_runtime.py`: `test_a_hold_is_recorded_as_dridh_auto_with_its_marker_and_replays_once` |
| 21 | Jev is missing, unavailable or flags the work | VERIFIED | Jev can only hold: anything but a passing result keeps the lot for a person. `tests/integration/test_automation_runtime.py`: `test_jev_can_only_hold_never_pass_what_is_missing` |
| 22 | The runtime changes after qualification (Dridh, OpenCode, models, instructions, standards or policies) | VERIFIED | The fingerprint no longer matches, so automation stops and says why until a new pilot is signed off. `tests/integration/test_automation_runtime.py`: `test_a_qualification_stops_counting_when_the_runtime_changes`; `tests/integration/test_pilot_corpus.py`: `test_a_passing_report_is_usable_only_after_sign_off_and_only_for_its_runtime` |
| 23 | A run exceeds its time, token or cost budget | VERIFIED | The supervisor pauses the run and notifies; the limits are observed from the usage log between passes (a request already sent is not stopped). `tests/integration/test_automation_runtime.py`: `test_token_and_cost_budgets_are_read_from_the_usage_log`, `test_the_supervisor_pauses_a_run_whose_recorded_usage_passes_the_budget` |
| 24 | A notification cannot reach the desktop | VERIFIED | It stays in Dridh's inbox with its delivery status, once per key, and is retried; nothing is lost. `tests/integration/test_automation_runtime.py`: `test_notifications_are_durable_idempotent_and_keep_their_delivery_status` |
| 25 | A feature is stopped | VERIFIED | Pause, resume and stop are recorded per feature; a stopped feature is never resumed automatically. `tests/integration/test_automation_runtime.py`: `test_pause_and_stop_are_recorded_per_feature` |
| 26 | A workspace from an earlier Dridh version is opened | VERIFIED | It is refused before anything writes to it (read-only version check), with a recovery that re-creates the workspace; the file is left byte for byte unchanged. `tests/unit/test_latest_only_workspace.py`: `test_any_other_version_is_refused_and_left_byte_for_byte_unchanged` |
| 27 | A process dies after a model reply but before Dridh records it | NOT VERIFIED | The job is recovered and runs again, so the model call can be made twice (cost); Dridh's own effects stay idempotent. There is no test that kills the process at exactly that point. |
| 28 | A person pauses a running execution run | VERIFIED | `dridh execute pause` (or Pause in either panel) records the pause; the process driving the run sees it within seconds (`STATUS_POLL_SECONDS`), interrupts the agents at work (their processes are killed), marks the interrupted attempts as such, and returns their stories to not started; worktrees and commits are kept. `dridh execute resume` continues in the same worktrees (`--background` drives it in a detached process for the desktop app). A stop also takes effect within seconds and stays final. `tests/integration/test_executor_controller.py`: `test_a_person_pauses_a_running_run_and_resume_continues_where_it_stopped`, `test_a_stop_also_takes_effect_while_an_agent_is_working`; both real-app smokes (`21a`–`21f`, `18b`–`18h`) |

Scenarios 1 to 26 and 28 are covered by automated tests; 27 is described, not tested.

## Diagnose, rebuild in place, and move a workspace

`dridh workspace diagnose [--json]` only reads. It reports the resolved project root and the descriptor's recorded root, the
descriptor and database schemas, the workspace ID, the integrity and foreign-key checks, and one verdict with the exact next
command:

| Verdict | Meaning | Next |
|---|---|---|
| `ok` | healthy | none |
| `migratable` | schema 20–23: upgraded on open, after a verified backup | any Dridh command |
| `too_old` | older than 20, or no version | `dridh workspace recreate` |
| `too_new` | a newer Dridh wrote it | `dridh update` (never reset) |
| `corrupt_descriptor`, `corrupt_database` | unreadable descriptor, failed integrity checks, or a database of another workspace | `dridh workspace recreate` |
| `root_mismatch` | the project moved or was renamed (its own error code, `WORKSPACE_ROOT_MISMATCH`) | `dridh workspace relocate` |

`dridh workspace recreate [--force]` (one confirmation, or the repair form in the chat; refused in an agent session): makes a verified backup outside the
project (the normal backup, or a file-by-file verified copy when the database cannot be snapshotted), **moves** `.opencode/dridh`
to `.opencode/dridh-archive-<time>/` (never deleted) and creates a fresh workspace at the same root. It never touches source
files, `.git`, `docs/dridh/`, settings or other repositories, and refuses `too_new`. A journal outside the project records the
stage, so a run interrupted after archiving is finished by running the command again, with the same backup.

`dridh workspace relocate [--accept-unverified]` (one confirmation, or the repair form in the chat): for `root_mismatch`. It checks the database and the
descriptor name the same workspace and the project's Git root commit (or origin) equals the one recorded at `init`; a workspace
copied from a different project is refused. After a verified backup only the recorded root changes. A workspace made before
Dridh recorded a Git identity, or a project with no Git history, needs `--accept-unverified`.

The panels show the verdict as the Workspace item of the status row, with this command as its action, when the workspace cannot
be opened.
