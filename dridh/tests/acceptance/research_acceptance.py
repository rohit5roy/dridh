#!/usr/bin/env python3
"""The research acceptance report: every §14 item of the research design (docs/architecture/RESEARCH.md, revision 29)
mapped to the code and the tests that prove it, with the result of actually running those tests.

    python3 tests/acceptance/research_acceptance.py --out RESEARCH-ACCEPTANCE.md [--desktop steps.json] [--tui dir]

Status: PASS (every referenced automated test passed in this run), FAIL (one did not), PASS (real app) (proved by a
real-app smoke whose steps passed; given with --desktop/--tui, else NOT VERIFIED), PARTIAL (some of the item is
proved; the rest is said), NOT BUILT (not implemented, said why), DESIGN (an agreement about the design, with the
modules that follow it and the tests that hold them to it).
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
F = {  # short names for test files
    "M": "tests/unit/test_migrations.py", "RB": "tests/unit/test_rollback_projects.py", "UP": "tests/unit/test_updates.py",
    "EV": "tests/unit/test_research_evidence.py", "FI": "tests/unit/test_research_findings.py",
    "CA": "tests/unit/test_research_calculator.py", "SE": "tests/unit/test_research_sessions.py",
    "DO": "tests/unit/test_research_dossier.py", "BR": "tests/integration/test_research_bridge.py",
    "CO": "tests/integration/test_research_codebase.py", "HO": "tests/integration/test_research_handoff.py",
    "WE": "tests/integration/test_research_web.py", "SEC": "tests/security/test_research_web_capture.py",
    "BE": "tests/integration/test_research_benchmark.py",
}
PLUGIN = "opencode/plugins/dridh-bridge/tests/research-events.test.mjs"


def t(short: str, *names: str) -> list[str]:
    return [f"{F[short]}::test_{n}" for n in names]


# (status override or None, proof: python tests, plugin tests, real-app steps, note)
ITEMS: list[tuple[str | None, list[str], list[str], list[str], str]] = [
    # --- R0 design agreements (1-28): what follows each, and the tests that hold it -------------------------------
    ("DESIGN", t("M", "crash_after_the_backup_leaves_the_original_and_the_next_open_migrates", "crash_after_commit_before_step_6_is_finished_on_the_next_open"), [], [], "state/migrations.py"),
    ("DESIGN", t("UP", "the_update_decision_matrix"), [], [], "updates.py compatibility()"),
    ("DESIGN", t("RB", "every_entry_point_refuses_a_project_with_an_unfinished_rollback", "an_interruption_after_each_sub_step_resumes_to_the_restored_state"), [], [], "updates.py rollback"),
    ("DESIGN", t("M", "the_lock_file_is_created_once_and_never_replaced", "continue_needs_the_typed_confirmation_then_keeps_both_backups"), [], [], "workspace/lock.py, state/fingerprint.py"),
    ("DESIGN", t("BR", "the_researcher_reaches_nothing_but_research_and_read_only_code", "every_operation_has_an_allow_list_and_the_plugin_tool_sends_exactly_these"), [], [], "research/bridge_ops.py"),
    ("DESIGN", t("BR", "researcher_only_operations_are_refused_to_the_coordinator", "requests_without_a_plugin_agent_are_refused"), [], [], "bridge_ops.ALLOWED"),
    ("DESIGN", t("EV", "backup_and_restore_keep_evidence_and_provenance"), [], [], "research/evidence.py"),
    ("DESIGN", t("EV", "a_clean_capture_records_the_full_commit_blob_and_content_hash", "an_uncommitted_capture_is_marked_and_never_presented_as_the_committed_blob"), [], [], "research/gitbind.py"),
    ("DESIGN", t("EV", "freshness_is_recomputed_per_revision_and_independent_of_succession") + t("FI", "superseded_and_stale_evidence_lists_the_findings_that_cite_it"), [], [], "evidence.py"),
    ("DESIGN", t("FI", "related_sources_are_never_independent"), [], [], "research/relationships.py"),
    ("DESIGN", t("CA", "unsupported_expressions_are_refused_at_parse_time", "units_follow_the_rules_and_the_declared_unit_is_verified"), [], [], "research/calculator.py"),
    ("DESIGN", t("DO", "the_research_group_shows_document_status_including_stale"), [], [], "research/dossier.py, ui/documents.py"),
    ("DESIGN", t("DO", "approval_is_bound_to_the_revision_and_its_hash"), [], [], "state/decisions.py RESEARCH_DECISION"),
    ("DESIGN", [], [], [], "One commit per increment on the branch (M, R1 … R11); R1 captures code only, R7 adds call paths and history"),
    ("DESIGN", t("SE", "an_unavailable_mode_is_refused"), [], [], "sessions.capabilities: web modes need a provider"),
    ("DESIGN", t("BE", "the_cli_scores_a_dossier"), [], [], "dossier VALIDATION_NOTE; Jev is not wired into research"),
    ("DESIGN", t("BR", "the_researcher_profile_is_deny_by_default_with_exactly_its_tools"), [], [], "agents/dridh/researcher.md + bridge_ops"),
    ("DESIGN", t("DO", "request_changes_reopens_and_the_next_dossier_is_a_new_revision_needing_its_own_decision", "a_new_session_reusing_evidence_keeps_its_original_provenance_and_rechecks_freshness"), [], [], ""),
    ("PARTIAL", t("SE", "start_lists_open_sessions_and_creates_another_only_when_told", "an_unavailable_mode_is_refused") + t("HO", "an_approved_dossier_never_creates_a_feature"), [], [], "Coordinator prompt carries the routing; its scripted-model scenario tests are not built (item 29)"),
    ("DESIGN", t("SE", "after_stop_every_operation_is_refused_earlier_work_stays_and_resume_continues", "status_is_the_one_payload_both_panels_show"), [], [], ""),
    ("DESIGN", t("SE", "b_missed_then_c_live_is_not_paired_with_b_but_replay_recovers_both"), ["the idle observation contract classifies each case exactly"], [], "research/executions.py"),
    ("DESIGN", [], [], ["desktop:23-research-card", "tui:23-research-status"], "Both panels; decisions in both (revision 29)"),
    ("DESIGN", t("BR", "a_codebase_research_session_end_to_end_through_the_tool"), [], [], "First release adds no required dependency; research-web is an optional extra"),
    # --- agreed before R8 (24-28)
    ("DESIGN", t("WE", "only_the_first_provider_is_asked_unless_fallback_is_on", "a_discovery_record_can_never_be_cited"), [], [], "research/search.py"),
    ("DESIGN", t("SEC", "dns_rebinding_cannot_redirect_the_connection", "a_configured_proxy_is_used_marked_and_still_refuses_private_destinations"), [], [], "research/web_capture.py"),
    ("DESIGN", t("WE", "unknown_owners_never_corroborate_and_copied_text_is_one_source"), [], [], "web_independence.py"),
    ("DESIGN", t("WE", "github_metadata_is_public_by_default"), [], [], ""),
    ("DESIGN", t("WE", "the_scorecard_follows_the_rules", "scoring_needs_the_persons_confirmation_of_the_exact_comparison"), [], [], "research/comparison.py"),
    # --- tests the increments ship with (29-77)
    ("NOT BUILT", t("HO", "an_approved_dossier_never_creates_a_feature") + t("SE", "an_unavailable_mode_is_refused"), [], [], "The 24 routing scenarios with a scripted model are not built; a few rows are covered by Dridh-side tests"),
    ("NOT BUILT", [], [], [], "The routing live evaluation is not built. The Researcher's own live evaluation is (tests/e2e/research_live_eval.py)"),
    ("PARTIAL", t("SE", "after_stop_every_operation_is_refused_earlier_work_stays_and_resume_continues", "stop_resume_and_close_are_refused_to_agents") + t("EV", "an_interrupted_capture_leaves_no_record_and_no_temporary_file"), [], [], "No background Researcher process exists to terminate in this release; stop interrupts the conversation"),
    (None, t("BR", "a_changed_model_is_disclosed_again_before_it_receives_anything", "the_model_opencode_actually_calls_is_disclosed_before_it_receives_anything", "locality_is_never_overstated"), [], [], ""),
    (None, t("BR", "a_tool_abort_pauses_the_session_as_interrupted"), [], [], ""),
    (None, t("SE", "events_pause_only_the_bound_session_with_the_right_reason"), [], [], ""),
    (None, t("SE", "a_failed_turn_pauses_with_the_redacted_error"), [], [], ""),
    (None, t("SE", "a_late_interrupted_after_stop_does_not_overwrite_stopped"), [], [], ""),
    (None, t("SE", "a_tool_abort_then_the_turns_interrupted_and_a_repeated_event_are_one_transition"), [], [], ""),
    (None, t("SE", "session_summaries_never_establish_an_outcome", "a_gap_means_the_terminal_is_not_paired_and_the_outcome_is_unknown"), [], [], ""),
    ("PARTIAL", [], ["after a re-subscription the next event starts a new continuous run", "a skipped number in the all-events cursor is a gap and restarts continuity"], [], "The plugin reconciles bound sessions on start and after each re-subscription (index.ts); covered by unit tests of the cursor, not by a test of the plugin loop"),
    (None, [], ["execution events separated by other durable events are not a gap", "a skipped number in the all-events cursor is a gap and restarts continuity"], [], ""),
    (None, t("SE", "b_missed_then_c_live_is_not_paired_with_b_but_replay_recovers_both", "known_unset_then_a_value_then_replay_supplies_the_real_outcome"), [], [], ""),
    (None, [], ["interleaved conversations each keep their own cursor and never see a false gap"], [], ""),
    (None, [], ["supported OpenCode versions and growing re-subscription delays"], [], ""),
    (None, t("SE", "reconcile_with_idle_unchanged_waits_and_with_idle_changed_is_unknown"), [], [], ""),
    (None, t("SE", "an_operation_with_the_recorded_idle_keeps_the_execution_running", "reconcile_with_idle_unchanged_waits_and_with_idle_changed_is_unknown"), [], [], ""),
    (None, t("SE", "b_missed_then_c_live_is_not_paired_with_b_but_replay_recovers_both", "reconcile_with_a_changed_busy_or_no_recorded_values_is_unknown"), [], [], ""),
    (None, t("SE", "b_missed_then_c_live_is_not_paired_with_b_but_replay_recovers_both"), [], [], ""),
    (None, t("SE", "b_missed_then_c_live_is_not_paired_with_b_but_replay_recovers_both"), [], [], ""),
    (None, t("SE", "a_succeeded_turn_keeps_the_session_open_and_pairs_only_once"), [], [], ""),
    (None, t("SE", "an_operation_with_the_recorded_idle_keeps_the_execution_running", "a_different_or_unavailable_idle_settles_the_execution_and_refuses_the_operation"), [], [], ""),
    (None, t("SE", "a_different_or_unavailable_idle_settles_the_execution_and_refuses_the_operation"), ["the idle observation contract classifies each case exactly"], [], ""),
    (None, t("SE", "known_unset_then_a_value_then_replay_supplies_the_real_outcome"), [], [], ""),
    (None, t("SE", "outcome_unknown_is_refined_only_by_a_paired_terminal_of_that_execution", "an_unpaired_terminal_leaves_outcome_unknown", "after_resume_a_late_terminal_of_the_old_execution_changes_only_its_history", "a_late_interrupted_after_stop_does_not_overwrite_stopped"), [], [], ""),
    (None, t("SE", "session_summaries_never_establish_an_outcome"), [], [], ""),
    (None, t("SE", "reconcile_with_idle_unchanged_waits_and_with_idle_changed_is_unknown"), [], [], ""),
    (None, t("SE", "reconcile_past_the_turn_time_limit_is_unknown", "an_operation_with_the_recorded_idle_keeps_the_execution_running"), [], [], ""),
    (None, t("SE", "reconcile_with_idle_unchanged_waits_and_with_idle_changed_is_unknown"), [], [], ""),
    (None, t("SE", "reconcile_with_a_changed_busy_or_no_recorded_values_is_unknown"), [], [], ""),
    (None, t("SE", "reconcile_with_a_changed_busy_or_no_recorded_values_is_unknown"), [], [], ""),
    (None, t("SE", "after_resume_a_late_terminal_of_the_old_execution_changes_only_its_history", "a_terminal_older_than_the_active_start_is_ignored"), [], [], ""),
    (None, t("BR", "locality_is_never_overstated"), [], [], ""),
    ("PARTIAL", t("SE", "the_cli_stop_and_resume_work_for_a_person"), [], ["desktop:25-research-stopped"], "Stop is recorded and the conversation interrupted; the smokes have no live Researcher turn to interrupt"),
    (None, t("SE", "stop_resume_and_close_are_refused_to_agents") + t("BR", "human_commands_are_not_operations_at_all"), [], [], ""),
    (None, t("SE", "an_unavailable_mode_is_refused") + t("WE", "market_and_competitive_modes_need_web_research"), [], [], ""),
    (None, t("BR", "the_researcher_profile_is_deny_by_default_with_exactly_its_tools", "the_researcher_reaches_nothing_but_research_and_read_only_code"), [], [], ""),
    (None, t("DO", "request_changes_reopens_and_the_next_dossier_is_a_new_revision_needing_its_own_decision"), [], [], ""),
    (None, t("DO", "a_new_session_reusing_evidence_keeps_its_original_provenance_and_rechecks_freshness"), [], [], ""),
    (None, t("WE", "a_discovery_record_can_never_be_cited"), [], [], ""),
    (None, t("WE", "the_scorecard_follows_the_rules"), [], [], ""),
    (None, t("WE", "the_scorecard_follows_the_rules") + t("CA", "ranges_use_interval_arithmetic_and_say_the_bounds_are_conservative"), [], [], ""),
    (None, t("WE", "the_scorecard_follows_the_rules"), [], [], ""),
    (None, t("WE", "a_price_in_another_currency_is_refused_unless_calculated_with_a_confirmed_rate"), [], [], ""),
    (None, t("CA", "ranges_use_interval_arithmetic_and_say_the_bounds_are_conservative", "division_by_zero_or_a_range_containing_zero_is_refused"), [], [], ""),
    (None, t("WE", "the_scorecard_follows_the_rules"), [], [], ""),
    (None, t("WE", "scoring_needs_the_persons_confirmation_of_the_exact_comparison", "the_confirmation_is_refused_to_agents"), [], [], ""),
    (None, t("WE", "the_scorecard_follows_the_rules"), [], [], ""),
    (None, t("WE", "the_scorecard_follows_the_rules", "scoring_needs_the_persons_confirmation_of_the_exact_comparison"), [], [], ""),
    # --- R1 (78-86)
    (None, t("EV", "a_clean_capture_records_the_full_commit_blob_and_content_hash"), [], [], ""),
    (None, t("EV", "an_uncommitted_capture_is_marked_and_never_presented_as_the_committed_blob"), [], [], ""),
    (None, t("EV", "evidence_records_cannot_be_modified_or_deleted"), [], [], ""),
    (None, t("EV", "a_capture_changed_outside_dridh_is_detected_on_every_read", "dridh_integrity_checks_every_capture"), [], [], ""),
    (None, t("FI", "prune_removes_only_uncited_captures_of_sessions_closed_over_30_days"), [], [], ""),
    (None, t("EV", "recapturing_a_source_creates_a_new_revision_and_keeps_history"), [], [], ""),
    (None, t("EV", "a_capture_changed_outside_dridh_is_detected_on_every_read"), [], [], ""),
    (None, t("EV", "an_interrupted_capture_leaves_no_record_and_no_temporary_file"), [], [], ""),
    (None, t("EV", "backup_and_restore_keep_evidence_and_provenance"), [], [], ""),
    # --- R2 (87-94)
    (None, t("FI", "verified_needs_an_excerpt_found_in_its_capture", "inferred_needs_evidence_and_reasoning", "contested_needs_a_contradiction_naming_the_opposing_evidence", "unverified_needs_a_reason", "the_database_enforces_the_required_fields_too"), [], [], ""),
    (None, t("FI", "related_sources_are_never_independent", "lines_from_the_same_commit_are_one_change"), [], [], ""),
    (None, t("FI", "an_implementation_and_its_test_corroborate_behaviour_but_never_intent"), [], [], ""),
    (None, t("FI", "an_implementation_and_its_documentation_are_independent_when_not_one_change", "documentation_written_in_the_same_change_is_not_independent"), [], [], ""),
    (None, t("FI", "two_repositories_are_independent_unless_one_vendors_or_copies_the_other"), [], [], ""),
    (None, t("WE", "unknown_owners_never_corroborate_and_copied_text_is_one_source", "different_owners_corroborate_and_the_same_owner_does_not"), [], [], ""),
    (None, t("FI", "unknown_or_unresolvable_references_are_rejected"), [], [], ""),
    (None, t("DO", "the_research_group_shows_document_status_including_stale") + t("FI", "superseded_and_stale_evidence_lists_the_findings_that_cite_it"), [], [], ""),
    # --- R3 (95-100)
    (None, t("CA", "unsupported_expressions_are_refused_at_parse_time"), [], [], ""),
    (None, t("CA", "unknown_names_and_wrong_argument_counts_or_types_are_refused"), [], [], ""),
    (None, t("CA", "decimal_precision_and_half_to_even_rounding"), [], [], ""),
    (None, t("CA", "division_by_zero_or_a_range_containing_zero_is_refused"), [], [], ""),
    (None, t("CA", "units_follow_the_rules_and_the_declared_unit_is_verified", "conversions_only_through_the_fixed_table_and_never_between_currencies"), [], [], ""),
    (None, t("CA", "formulas_are_parsed_never_executed"), [], [], ""),
    # --- R4-R6 (101-109)
    (None, t("SE", "each_budget_limit_pauses_at_the_limit_and_refuses_until_resumed", "captures_and_captured_size_and_duration_count_towards_the_budget"), [], [], ""),
    (None, t("DO", "the_same_json_gives_byte_identical_markdown"), [], [], ""),
    (None, t("DO", "a_dossier_is_generated_written_registered_and_in_review"), [], [], ""),
    (None, t("DO", "approval_is_bound_to_the_revision_and_its_hash"), [], [], ""),
    (None, t("DO", "decisions_are_refused_to_agents") + t("BR", "human_commands_are_not_operations_at_all"), [], [], ""),
    (None, t("DO", "the_cli_needs_an_interactive_terminal_and_records_nothing_otherwise", "approval_is_bound_to_the_revision_and_its_hash", "decisions_are_refused_to_agents"), [], [], ""),
    ("PARTIAL", t("DO", "approval_is_bound_to_the_revision_and_its_hash"), [], ["desktop:29-research-approved-in-app"], "Both panels run the same `dridh research` command; no field-by-field comparison test of the two routes"),
    (None, t("DO", "approval_is_bound_to_the_revision_and_its_hash", "a_file_edited_outside_dridh_cannot_be_decided_on"), [], [], ""),
    (None, t("DO", "no_dossier_without_passing_validation_required_sections_or_from_a_paused_session"), [], [], ""),
    # --- R8 security (110-114)
    (None, t("SEC", "private_loopback_link_local_metadata_and_mapped_addresses_are_forbidden", "dangerous_urls_are_refused_before_any_connection", "a_name_resolving_to_any_private_address_is_refused", "dns_rebinding_cannot_redirect_the_connection", "every_redirect_is_checked_again_and_a_redirect_to_a_private_address_is_refused"), [], [], ""),
    (None, t("SEC", "environment_proxies_are_ignored", "a_configured_proxy_is_used_marked_and_still_refuses_private_destinations"), [], [], ""),
    (None, t("SEC", "oversized_and_wrong_type_and_slow_responses_are_cut_off"), [], [], ""),
    (None, t("WE", "only_the_first_provider_is_asked_unless_fallback_is_on"), [], [], ""),
    (None, t("WE", "a_discovery_record_can_never_be_cited") + t("BR", "a_model_supplied_observation_never_reaches_dridh_as_evidence"), [], [], ""),
    # --- UI terminal panel (115-120)
    ("PARTIAL", [], [], ["tui:23-research-status"], "The smoke seeds the session; it does not type /dridh-research and watch the disclosure before a Researcher turn"),
    ("PARTIAL", [], [], ["tui:23-research-status", "tui:26-research-stopped"], "Open, in review and stopped are shown; not every pause reason is photographed"),
    (None, [], [], ["tui:26-research-stopped"], ""),
    (None, [], [], ["tui:24-research-documents"], ""),
    (None, [], [], ["tui:25-research-dossier"], ""),
    ("PARTIAL", t("DO", "the_cli_needs_an_interactive_terminal_and_records_nothing_otherwise", "decisions_are_refused_to_agents"), [], ["tui:25-research-dossier"], "The reader offers a/c/x and runs the same command; the smoke does not press them"),
    # --- UI desktop (121-126)
    ("NOT BUILT", [], [], ["desktop:23-research-card"], "The desktop smoke has no model, so the Coordinator's suggestion is not driven"),
    ("PARTIAL", t("SE", "status_is_the_one_payload_both_panels_show"), [], ["desktop:23-research-card"], "Open, stopped and in review are shown; outcome_unknown, awaiting_resume and failed are not photographed"),
    (None, [], [], ["desktop:24-research-resumed", "desktop:25-research-stopped", "desktop:26-research-close-asks", "desktop:26a-research-kept"], ""),
    (None, [], [], ["desktop:27-research-dossier-reader"], ""),
    (None, t("DO", "stale_evidence_blocks_approval_but_not_request_changes_or_reject", "the_cli_refuses_a_stale_approval_before_asking_for_a_confirmation"), [], ["desktop:27-research-dossier-reader", "desktop:28-research-changes-requested-in-app", "desktop:29a-research-wrong-confirmation", "desktop:29-research-approved-in-app", "desktop:30-research-rejected-in-app"], ""),
    (None, t("SE", "the_panels_show_what_the_research_established_by_classification", "one_budget_shows_only_when_it_matters") + t("DO", "an_unverified_finding_does_not_resolve_its_question"), [], ["desktop:26b-research-in-review-card"], ""),
    # --- both (127-128)
    ("PARTIAL", t("SE", "both_panels_read_the_same_research_status_from_ui_state"), [], ["desktop:31-research-decisions-shown"], "Both panels read one payload; they are not compared side by side in one run"),
    ("PARTIAL", t("SE", "events_pause_only_the_bound_session_with_the_right_reason", "a_failed_turn_pauses_with_the_redacted_error", "each_budget_limit_pauses_at_the_limit_and_refuses_until_resumed", "outcome_unknown_is_refined_only_by_a_paired_terminal_of_that_execution"), [], [], "Every transition is tested in Dridh; the panels are not photographed in each"),
    # --- M (129-156)
    (None, t("M", "every_supported_version_upgrades_to_this_dridh_preserving_everything", "an_upgrade_backs_up_checks_logs_and_preserves_every_record"), [], [], ""),
    (None, t("M", "a_failure_at_each_step_leaves_the_database_usable_and_unchanged"), [], [], ""),
    (None, t("M", "a_failing_check_inside_the_transaction_rolls_back", "the_real_checks_catch_a_broken_ledger_and_a_foreign_key_violation"), [], [], ""),
    (None, t("M", "a_backup_that_fails_verification_stops_the_migration_and_is_removed"), [], [], ""),
    (None, t("M", "crash_after_the_backup_leaves_the_original_and_the_next_open_migrates", "crash_after_the_intent_record_restarts_from_a_fresh_backup", "crash_after_commit_before_step_6_is_finished_on_the_next_open"), [], [], ""),
    (None, t("M", "recovery_refuses_a_database_that_changed_after_the_intent", "continue_needs_the_typed_confirmation_then_keeps_both_backups"), [], [], ""),
    (None, t("M", "same_content_gives_the_same_fingerprint_whatever_the_layout_or_wal_state", "any_change_changes_the_fingerprint"), [], [], ""),
    (None, t("M", "a_database_newer_than_this_dridh_is_refused_untouched"), [], [], ""),
    (None, t("M", "two_processes_upgrading_one_workspace_one_migrates_the_other_waits"), [], [], ""),
    (None, t("RB", "rollback_restores_an_unchanged_project_exactly"), [], [], ""),
    (None, t("RB", "rollback_refuses_when_a_project_changed_since_the_upgrade"), [], [], ""),
    (None, t("RB", "discard_changes_needs_the_typed_confirmation_and_keeps_the_newer_state"), [], [], ""),
    (None, t("UP", "the_update_decision_matrix"), [], [], ""),
    (None, t("RB", "one_changed_project_out_of_several_blocks_all_of_them"), [], [], ""),
    (None, t("RB", "a_missing_or_corrupt_backup_for_one_project_refuses_everything"), [], [], ""),
    (None, t("RB", "an_interruption_after_some_projects_resumes_and_completes_all"), [], [], ""),
    (None, t("RB", "an_interruption_after_each_sub_step_resumes_to_the_restored_state"), [], [], ""),
    (None, t("RB", "every_entry_point_refuses_a_project_with_an_unfinished_rollback", "an_unfinished_rollback_record_alone_also_refuses"), [], [], ""),
    (None, t("RB", "rollback_stops_before_changing_anything_when_a_project_is_in_use"), [], [], ""),
    (None, t("RB", "two_rollbacks_at_once_one_runs_the_other_is_told"), [], [], ""),
    (None, t("M", "any_change_changes_the_fingerprint", "the_connection_foreign_keys_setting_is_not_part_of_the_fingerprint"), [], [], ""),
    (None, t("M", "a_large_table_fingerprints_with_bounded_memory_and_leaves_nothing_behind", "the_fingerprint_matches_an_in_memory_reference"), [], [], ""),
    (None, t("M", "the_fingerprint_refuses_when_temporary_storage_is_memory"), [], [], ""),
    (None, t("M", "the_fingerprint_keeps_temporary_files_out_of_the_workspace", "a_failed_fingerprint_removes_its_scratch_directory", "the_fingerprint_refuses_a_scratch_directory_inside_the_workspace"), [], [], ""),
    (None, t("M", "foreign_keys_must_read_back_on"), [], [], ""),
    (None, t("RB", "the_lock_stays_held_while_a_project_is_restored"), [], [], ""),
    (None, t("M", "backups_never_contain_the_lock_the_marker_or_an_intent"), [], [], ""),
    (None, t("M", "continue_refuses_on_each_failed_check_and_changes_nothing"), [], [], ""),
]


def items_from_design(design: Path) -> list[str]:
    text = design.read_text()
    section = text[text.index("## 14."):text.index("## 15.")]
    items: list[str] = []
    for line in section.splitlines():
        found = re.match(r"\s*- \[ \] (.*)", line)
        if found:
            items.append(found.group(1))
        elif items and line.startswith("      ") and line.strip() and not line.strip().startswith("|"):
            items[-1] += " " + line.strip()
    return items


def run_python(nodes: list[str]) -> dict[str, bool]:
    report = ROOT / ".acceptance-junit.xml"
    subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={report}", *sorted(set(nodes))],
                   cwd=ROOT, capture_output=True, text=True, check=False)
    passed: dict[str, bool] = {}
    xml = report.read_text()
    for case in re.finditer(r'<testcase classname="([^"]+)" name="([^"]+)"[^>]*?(/>|>(.*?)</testcase>)', xml, re.S):
        module = case.group(1).replace(".", "/") + ".py"
        name = re.sub(r"\[.*\]$", "", case.group(2))
        ok = case.group(3) == "/>" or not re.search(r"<(failure|error)", case.group(4) or "")
        key = f"{module}::{name}"
        passed[key] = passed.get(key, True) and ok
    report.unlink()
    return passed


def run_plugin() -> dict[str, bool]:
    out = subprocess.run(["node", "--test", "--test-reporter=tap", PLUGIN], cwd=ROOT, capture_output=True, text=True,
                         check=False).stdout
    return {m.group(2): m.group(1) == "ok" for m in re.finditer(r"^(ok|not ok) \d+ - (.+)$", out, re.M)}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--design", default=str(ROOT.parent / "docs/architecture/RESEARCH.md"))
    parser.add_argument("--out", required=True)
    parser.add_argument("--desktop", help="steps.json of a desktop smoke run")
    parser.add_argument("--tui", help="folder of a terminal-panel smoke run's screens (names of the passed steps)")
    args = parser.parse_args()
    texts = items_from_design(Path(args.design))
    if len(texts) != len(ITEMS):
        print(f"the design has {len(texts)} items, the map {len(ITEMS)}", file=sys.stderr)
        return 2
    py = run_python([n for _, nodes, _, _, _ in ITEMS for n in nodes])
    plugin = run_plugin()
    desktop = {s["step"]: s["passed"] for s in json.loads(Path(args.desktop).read_text())["steps"]} if args.desktop else {}
    tui = {p.stem: True for p in Path(args.tui).glob("*.png")} if args.tui else {}
    rows, counts = [], {}
    for number, (text, (override, nodes, plugs, steps, note)) in enumerate(zip(texts, ITEMS, strict=True), start=1):
        results = [py.get(n) for n in nodes] + [plugin.get(p) for p in plugs]
        app = [(desktop if s.startswith("desktop:") else tui).get(s.split(":", 1)[1]) for s in steps]
        if any(r is False for r in results + app) or any(r is None for r in results):
            status = "FAIL" if any(r is False for r in results + app) else "FAIL (test not found)"
        elif override:
            status = override
        elif steps and any(a is None for a in app):
            status = "NOT VERIFIED"
        else:
            status = "PASS" if not steps else ("PASS" if nodes or plugs else "PASS (real app)")
        counts[status] = counts.get(status, 0) + 1
        proof = [f"`{n.split('::')[0].split('/')[-1]}::{n.split('::test_')[1]}`" for n in nodes]
        proof += [f"plugin: {p}" for p in plugs] + [f"real app: {s}" for s in steps]
        rows.append(f"| {number} | {text[:220].replace('|', '/')}{'…' if len(text) > 220 else ''} | **{status}** | "
                    f"{'<br>'.join(proof) or '—'} | {note} |")
    summary = " · ".join(f"{k}: {v}" for k, v in sorted(counts.items()))
    Path(args.out).write_text("\n".join([
        "# Research acceptance report", "",
        "Every item of the research design's §14 (revision 29), the proof for it, and the result of running that proof.",
        "PASS means every referenced test passed in this run; DESIGN items are agreements, shown with the code that "
        "follows them and tests that hold it; PARTIAL and NOT BUILT say what is missing.", "",
        f"**{summary}**", "",
        "| # | Acceptance item | Status | Proof | Note |", "|---|---|---|---|---|", *rows, ""]))
    print(summary)
    return 0 if not any(k.startswith("FAIL") for k in counts) else 1


if __name__ == "__main__":
    sys.exit(main())
