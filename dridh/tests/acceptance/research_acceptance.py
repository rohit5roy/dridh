#!/usr/bin/env python3
"""The research acceptance report: every §14 item of the research design (docs/architecture/RESEARCH.md, revision 35)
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
    "BE": "tests/integration/test_research_benchmark.py", "RO": "tests/integration/test_research_routing.py",
    "CR": "tests/integration/test_research_code_relationships.py", "RV": "tests/unit/test_research_review.py",
    "BF": "tests/integration/test_research_brief.py", "OP": "tests/integration/test_research_operations.py",
    "VW": "tests/integration/test_research_view.py", "RP": "tests/integration/test_research_report.py",
    "RPP": "tests/unit/test_research_report_parts.py", "RCV": "tests/unit/test_research_coverage.py", "MCP": "tests/integration/test_research_mcp.py",
    "M22": "tests/unit/test_migration_22.py", "JK": "tests/unit/test_jev_kinds_and_keys.py",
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
    ("DESIGN", t("FI", "related_sources_are_never_independent") + t("CR", "a_test_that_calls_the_symbol_exercises_it_by_the_call_graph", "near_identical_code_is_a_copy_found_by_duplicate_detection"), [], [], "research/relationships.py with Code Reacher's call graph and duplicate detection"),
    ("DESIGN", t("CA", "unsupported_expressions_are_refused_at_parse_time", "units_follow_the_rules_and_the_declared_unit_is_verified"), [], [], "research/calculator.py"),
    ("DESIGN", t("DO", "the_research_group_shows_document_status_including_stale"), [], [], "research/dossier.py, ui/documents.py"),
    ("DESIGN", t("DO", "approval_is_bound_to_the_revision_and_its_hash"), [], [], "state/decisions.py RESEARCH_DECISION"),
    ("DESIGN", [], [], [], "One commit per increment on the branch (M, R1 … R11); R1 captures code only, R7 adds call paths and history"),
    ("DESIGN", t("SE", "an_unavailable_mode_is_refused"), [], [], "sessions.capabilities: web modes need a provider"),
    ("DESIGN", t("BE", "the_cli_scores_a_dossier") + t("SE", "the_disclosure_lists_jev_only_when_its_advisory_review_applies"), [], [], "dossier VALIDATION_NOTE keeps mechanical validation apart from Jev's advice (R12)"),
    ("DESIGN", t("BR", "the_researcher_profile_is_deny_by_default_with_exactly_its_tools"), [], [], "agents/dridh/researcher.md + bridge_ops"),
    ("DESIGN", t("DO", "request_changes_reopens_and_the_next_dossier_is_a_new_revision_needing_its_own_decision", "a_new_session_reusing_evidence_keeps_its_original_provenance_and_rechecks_freshness"), [], [], ""),
    (None, t("SE", "start_lists_open_sessions_and_creates_another_only_when_told", "an_unavailable_mode_is_refused") + t("RO", "yes_to_research_starts_a_research_session_only", "a_research_problem_described_is_asked_about_and_nothing_is_created", "the_scenarios_cover_the_design_table", "an_explicit_comparison_from_the_codebase_starts_a_comparison_session", "a_comparison_needing_the_web_without_a_provider_opens_nothing_and_says_how_to_add_one") + t("SE", "the_cli_needs_the_kind_of_research_and_lists_what_is_available", "a_comparison_needing_the_web_without_a_search_provider_is_refused_with_how_to_set_one_up", "a_comparison_from_the_codebase_or_what_the_person_provides_works_without_a_search_provider"), [], [], "agents/dridh/coordinator.md; every routing row runs against the real OpenCode with a scripted model"),
    ("DESIGN", t("SE", "after_stop_every_operation_is_refused_earlier_work_stays_and_resume_continues", "status_is_the_one_payload_both_panels_show"), [], [], ""),
    ("DESIGN", t("SE", "b_missed_then_c_live_is_not_paired_with_b_but_replay_recovers_both"), ["the idle observation contract classifies each case exactly"], [], "research/executions.py"),
    ("DESIGN", [], [], ["desktop:23a-research-summary-on-overview", "desktop:23-research-card", "tui:23a-research-summary-on-overview", "tui:23-research-status"], "Both panels, each with its own Research tab (revision 33); decisions in both (revision 29)"),
    ("DESIGN", t("BR", "a_codebase_research_session_end_to_end_through_the_tool"), [], [], "First release adds no required dependency; research-web is an optional extra"),
    # --- agreed before R8 (24-28)
    ("DESIGN", t("WE", "only_the_first_provider_is_asked_unless_fallback_is_on", "a_discovery_record_can_never_be_cited"), [], [], "research/search.py"),
    ("DESIGN", t("SEC", "dns_rebinding_cannot_redirect_the_connection", "a_configured_proxy_is_used_marked_and_still_refuses_private_destinations"), [], [], "research/web_capture.py"),
    ("DESIGN", t("WE", "unknown_owners_never_corroborate_and_copied_text_is_one_source"), [], [], "web_independence.py"),
    ("DESIGN", t("WE", "github_metadata_is_public_by_default"), [], [], ""),
    ("DESIGN", t("WE", "the_scorecard_follows_the_rules", "scoring_needs_the_persons_confirmation_of_the_exact_comparison"), [], [], "research/comparison.py"),
    # --- tests the increments ship with (29-77)
    (None, t("RO", "a_simple_question_starts_nothing", "a_potential_feature_described_is_asked_about_and_nothing_is_created", "yes_to_a_feature_creates_it_and_starts_the_ideator", "a_research_problem_described_is_asked_about_and_nothing_is_created", "yes_to_research_starts_a_research_session_only", "research_is_handed_to_the_researcher_which_records_its_plan", "research_then_implementation_starts_research_first_and_no_feature", "an_approved_dossier_creates_no_feature", "a_declined_suggestion_starts_nothing", "the_research_command_starts_a_session_without_a_routing_question", "the_feature_command_creates_a_feature_without_a_routing_question", "the_ideators_own_research_start_is_refused", "mid_feature_research_declined_records_the_topic_as_unresolved", "a_matching_open_session_is_resumed_not_duplicated", "an_ambiguous_request_creates_nothing", "web_research_without_a_provider_is_refused_and_codebase_research_offered", "an_interest_starts_nothing", "an_unambiguous_research_request_starts_and_is_announced", "a_matching_active_feature_is_continued_not_duplicated", "a_question_about_an_active_features_subject_is_answered_without_resuming", "a_matching_paused_session_is_offered_back_not_duplicated", "a_matching_dossier_in_review_continues_its_review", "a_matching_approved_dossier_creates_nothing_until_the_person_answers", "no_research_capability_offers_nothing_and_start_refuses", "the_scenarios_cover_the_design_table"), [], [], "test_research_routing.py: the real OpenCode, a scripted model, outcomes read from persisted state"),
    ("ROUTING", [], [], [], "tests/e2e/routing_live_eval.py with the versioned request set tests/e2e/routing_requests.json"),
    (None, t("SE", "after_stop_every_operation_is_refused_earlier_work_stays_and_resume_continues", "stop_resume_and_close_are_refused_to_agents", "a_turn_that_starts_before_its_first_research_call_is_paired_when_it_ends") + t("EV", "an_interrupted_capture_leaves_no_record_and_no_temporary_file"), [], ["tui:31-research-live-stopped"], "Revision 30: a live Researcher turn is interrupted from the panel; the stored state is stopped and the turn is recorded as interrupted"),
    (None, t("BR", "a_changed_model_is_disclosed_again_before_it_receives_anything", "the_model_opencode_actually_calls_is_disclosed_before_it_receives_anything", "locality_is_never_overstated") + t("SE", "the_disclosure_lists_jev_only_when_its_advisory_review_applies"), [], [], ""),
    (None, t("BR", "a_tool_abort_pauses_the_session_as_interrupted"), [], [], ""),
    (None, t("SE", "events_pause_only_the_bound_session_with_the_right_reason"), [], [], ""),
    (None, t("SE", "a_failed_turn_pauses_with_the_redacted_error"), [], [], ""),
    (None, t("SE", "a_late_interrupted_after_stop_does_not_overwrite_stopped"), [], [], ""),
    (None, t("SE", "a_tool_abort_then_the_turns_interrupted_and_a_repeated_event_are_one_transition"), [], [], ""),
    (None, t("SE", "session_summaries_never_establish_an_outcome", "a_gap_means_the_terminal_is_not_paired_and_the_outcome_is_unknown"), [], [], ""),
    (None, [], ["after a re-subscription the next event starts a new continuous run", "a skipped number in the all-events cursor is a gap and restarts continuity", "the subscription loop reconciles at the start and after every re-subscription, with growing delays"], [], "research-events.ts subscriptionLoop, the loop index.ts runs"),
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
    (None, t("SE", "the_cli_stop_and_resume_work_for_a_person"), [], ["desktop:25-research-stopped", "tui:31-research-live-stopped"], "A live Researcher turn, handed over by the Coordinator, is stopped from the terminal panel"),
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
    (None, t("DO", "approval_is_bound_to_the_revision_and_its_hash"), [], ["desktop:29-research-approved-in-app", "tui:34-research-approved", "tui:37-decision-records-compared"], "The terminal panel's decision and a direct command-line decision are compared field by field (37-decision-records-compared.json)"),
    (None, t("DO", "approval_is_bound_to_the_revision_and_its_hash", "a_file_edited_outside_dridh_cannot_be_decided_on"), [], [], ""),
    (None, t("DO", "no_dossier_without_passing_validation_required_sections_or_from_a_paused_session"), [], [], ""),
    # --- R8 security (110-114)
    (None, t("SEC", "private_loopback_link_local_metadata_and_mapped_addresses_are_forbidden", "dangerous_urls_are_refused_before_any_connection", "a_name_resolving_to_any_private_address_is_refused", "dns_rebinding_cannot_redirect_the_connection", "every_redirect_is_checked_again_and_a_redirect_to_a_private_address_is_refused"), [], [], ""),
    (None, t("SEC", "environment_proxies_are_ignored", "a_configured_proxy_is_used_marked_and_still_refuses_private_destinations"), [], [], ""),
    (None, t("SEC", "oversized_and_wrong_type_and_slow_responses_are_cut_off"), [], [], ""),
    (None, t("WE", "only_the_first_provider_is_asked_unless_fallback_is_on"), [], [], ""),
    (None, t("WE", "a_discovery_record_can_never_be_cited") + t("BR", "a_model_supplied_observation_never_reaches_dridh_as_evidence"), [], [], ""),
    # --- UI terminal panel (115-120)
    (None, t("SE", "the_cli_needs_the_kind_of_research_and_lists_what_is_available"), [], ["tui:28c-research-kind-asked", "tui:28d-research-needs-a-search-provider", "tui:28-research-start-disclosure", "tui:28b-research-disclosed-in-status"], "/dridh-research asks the kind of research when none is given, refuses web research without a provider, and shows the disclosure before any Researcher turn"),
    (None, [], [], ["tui:26-research-stopped", "tui:29-research-pause-reasons", "tui:31-research-live-stopped"], "Every pause reason, each reached through the product's own code (research_fixture.py lifecycle)"),
    (None, [], [], ["tui:26-research-stopped"], ""),
    (None, [], [], ["tui:24-research-documents"], ""),
    (None, [], [], ["tui:25-research-dossier"], ""),
    (None, t("DO", "the_cli_needs_an_interactive_terminal_and_records_nothing_otherwise", "decisions_are_refused_to_agents"), [], ["tui:33-research-wrong-confirmation", "tui:34-research-approved", "tui:35-research-changes-requested", "tui:36-research-rejected"], "a, c and x pressed; a wrong confirmation records nothing"),
    # --- UI desktop (121-126)
    (None, [], [], ["desktop:32-research-suggested-by-coordinator", "desktop:33-research-started-on-yes"], "The app's own conversation with the Dridh Coordinator on a scripted model: a suggestion starts nothing; the yes starts research with the disclosure on its card"),
    (None, t("SE", "status_is_the_one_payload_both_panels_show"), [], ["desktop:23-research-card", "desktop:34a-research-paused-budget", "desktop:34b-research-paused-interrupted", "desktop:34c-research-paused-failed", "desktop:34d-research-paused-outcome-unknown", "desktop:34e-research-paused-awaiting-resume", "desktop:34f-research-paused-researcher-paused", "desktop:34-research-paused-cards"], "Open, stopped, in review, and each paused card on its own screen: budget, interrupted, failed, outcome_unknown and awaiting_resume"),
    (None, [], [], ["desktop:24-research-resumed", "desktop:25-research-stopped", "desktop:26-research-close-asks", "desktop:26a-research-kept"], ""),
    (None, [], [], ["desktop:23b-research-in-all-documents", "desktop:27-research-dossier-reader"], "All documents keeps the Research group; the dossier opens from the Research tab"),
    (None, t("DO", "stale_evidence_blocks_approval_but_not_request_changes_or_reject", "the_cli_refuses_a_stale_approval_before_asking_for_a_confirmation"), [], ["desktop:27-research-dossier-reader", "desktop:28-research-changes-requested-in-app-dialog", "desktop:28-research-changes-requested-in-app-challenge", "desktop:28-research-changes-requested-in-app", "desktop:29a-research-wrong-confirmation", "desktop:29-research-approved-in-app-challenge", "desktop:29-research-approved-in-app", "desktop:30-research-rejected-in-app"], "Each decision's dialog, Dridh's challenge and the result on the dossier's row are saved as screenshots"),
    (None, t("SE", "the_panels_show_what_the_research_established_by_classification", "one_budget_shows_only_when_it_matters") + t("DO", "an_unverified_finding_does_not_resolve_its_question"), [], ["desktop:26b-research-in-review-card"], ""),
    # --- both (127-128)
    (None, t("SE", "both_panels_read_the_same_research_status_from_ui_state"), [], ["tui:29-research-pause-reasons", "desktop:34-research-paused-cards"], "The same seeded state (research_fixture.py lifecycle) read on both panels against the one payload"),
    (None, t("SE", "events_pause_only_the_bound_session_with_the_right_reason", "a_failed_turn_pauses_with_the_redacted_error", "each_budget_limit_pauses_at_the_limit_and_refuses_until_resumed", "outcome_unknown_is_refined_only_by_a_paired_terminal_of_that_execution"), [], ["tui:29-research-pause-reasons", "desktop:34-research-paused-cards", "tui:31-research-live-stopped"], "Every transition tested in Dridh and shown on both panels"),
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
    # --- R12: Jev's advisory review (revision 32)
    (None, t("RV", "each_typed_answer_becomes_a_concern_in_dridhs_words_with_a_suggestion", "a_malformed_answer_is_rejected_recorded_and_never_used"), [], [], "research/review.py: typed `choice` questions only; Dridh's fixed wording"),
    (None, t("RV", "jev_receives_the_claims_their_excerpts_and_the_conclusions_and_nothing_else", "a_claim_that_tries_to_instruct_jev_is_only_more_text_to_judge", "findings_are_batched_within_jevs_limits"), [], [], ""),
    (None, t("RV", "a_new_dossier_revision_needs_a_new_review_and_the_old_one_is_not_carried_forward", "a_review_of_a_revision_is_not_repeated_automatically", "reviews_and_responses_are_immutable_records"), [], [], ""),
    (None, t("RV", "the_review_is_advice_it_cannot_approve_reject_or_change_anything", "jev_cannot_be_reached_through_a_bridge_operation_that_decides_and_only_the_researcher_responds", "the_researcher_answers_a_concern_and_both_positions_are_kept_for_the_person"), [], [], ""),
    (None, t("RV", "when_jev_is_unavailable_research_continues_and_the_review_says_so", "a_malformed_answer_is_rejected_recorded_and_never_used", "a_second_provider_answers_when_the_first_does_not_and_it_is_disclosed", "without_a_jev_provider_there_is_no_review_and_nothing_goes_to_jev"), [], [], ""),
    (None, t("RV", "automatic_reviews_are_bounded_per_session_and_a_person_can_ask_for_one_more", "a_paused_or_over_budget_session_is_not_reviewed", "only_the_most_consequential_findings_up_to_the_cap_are_sent_and_the_rest_are_listed"), [], [], ""),
    (None, t("RV", "jev_is_disclosed_as_a_recipient_with_its_purpose_and_scope_before_it_receives_anything", "jev_enabled_after_the_session_started_is_not_sent_anything_until_it_has_been_shown", "a_model_change_for_jev_is_a_new_disclosure") + t("SE", "the_disclosure_lists_jev_only_when_its_advisory_review_applies"), [], [], "the dossier's Appendix D names the reviewer"),
    (None, t("RV", "generating_a_dossier_through_the_bridge_returns_the_review_for_the_researcher", "a_new_dossier_revision_needs_a_new_review_and_the_old_one_is_not_carried_forward"), [], [], "agents/dridh/researcher.md: what to do with a concern"),
    (None, t("RV", "research_status_without_a_session_lists_the_projects_research_for_the_coordinator"), [], ["tui:23-research-status", "tui:25b-research-evidence-in-reader", "desktop:26b-research-in-review-card", "desktop:27a-research-jev-review-in-reader", "desktop:27-research-dossier-reader"], "One stored review, read by both panels: the card's headline and the reader's separate section (research_fixture.py seed_review)"),
    (None, t("RV", "the_review_corpus_can_be_answered_correctly_and_is_not_passed_by_calling_everything_fine"), [], [], "The live run on a real provider is recorded apart (tests/e2e/results/jev-review-eval); a scripted oracle shows the corpus can be answered, not that a model does"),
    # --- added by revision 34 (R8)
    (None, t("WE", "a_comparison_dossier_is_refused_until_the_person_confirmed_it_and_dridh_scored_it",
             "a_scorecard_from_an_older_evidence_map_or_comparison_does_not_count",
             "the_scorecard_and_sensitivity_are_dridhs_even_when_the_model_writes_its_own"), [], [], "research/dossier.py, research/comparison.py: current_scorecard"),
    # --- added by revision 35 (RESEARCH-GAPS.md)
    (None, t("BF", "a_new_session_waits_for_a_brief_and_gathers_nothing_before_it_is_agreed", "the_person_can_ask_for_changes_and_the_agreement_binds_the_revision_they_read",
             "cancelling_closes_the_session_and_nothing_is_gathered", "an_incomplete_brief_is_refused_with_what_is_missing", "with_auto_the_brief_is_agreed_at_once",
             "findings_name_brief_questions_by_id_so_every_answer_counts", "steering_during_the_research_records_a_new_revision_and_continues",
             "the_commands_refuse_an_agent_and_work_for_a_person"), [], [], "research/brief.py"),
    (None, t("OP", "every_research_operation_has_a_schema_and_a_valid_example", "the_tool_schema_offers_one_typed_branch_per_operation",
             "a_guessed_field_name_is_refused_with_its_path_and_a_valid_example", "a_nested_problem_names_its_full_path", "a_refused_payload_is_counted_in_the_ledger",
             "a_dry_run_checks_and_computes_but_records_nothing", "dry_run_is_not_a_field_of_operations_that_do_not_offer_it",
             "the_plugins_schema_file_matches_the_python_schemas"), [], [], "research/operations.py, plugin src/research-schema.ts"),
    (None, t("VW", "the_view_asks_for_the_brief_then_shows_progress_and_findings", "the_stamp_changes_when_research_changes",
             "both_panels_get_the_same_view_from_the_command") + t("BF", "a_checkpoint_is_recorded_for_the_panels"), [], [], "research/view.py; the live run's terminal screens (tests/e2e/live_research.py)"),
    (None, t("RP", "the_report_agent_sees_the_dossier_and_writes_a_report_dridh_composes", "a_synthesis_that_breaks_a_rule_is_refused_naming_where",
             "only_the_report_writer_may_write_a_report", "the_decision_binds_the_report_read", "estimates_never_leave_two_current_versions")
     + t("RPP", "scores_are_drawn_as_ranges_with_the_leader_and_sensitivity", "the_matrix_marks_supported_assumed_and_missing_cells",
         "the_weights_are_charted_from_the_confirmed_comparison", "a_cause_chain_is_drawn_only_from_recorded_causes",
         "cost_shows_current_estimates_and_names_superseded_ones", "architecture_needs_at_least_two_components", "numbers_are_read_with_their_shown_precision")
     + t("RCV", "one_finding_is_not_always_an_answer", "a_question_is_contradicted_by_a_contested_finding_a_link_or_a_recorded_contradiction",
         "the_writer_may_lower_coverage_but_never_raise_it"),
     [], [], "research/report.py, agents/dridh/reporter.md"),
    (None, t("MCP", "capabilities_list_opencodes_mcp_servers_and_the_browser", "nothing_runs_before_the_brief_is_agreed", "only_named_servers_and_only_tools_that_read",
             "a_result_becomes_evidence_the_researcher_quotes_and_cites", "a_refused_tool_is_never_captured"), [], [], "research/mcp.py, the plugin's execute hooks"),
    (None, t("JK", "a_chat_model_is_advice_only_and_never_passes_a_threshold", "testing_another_address_finds_out_which_kind_it_is",
             "an_http_error_names_the_url_called_and_how_to_fix_it", "a_chat_model_that_does_not_answer_in_json_is_told_apart",
             "a_key_itself_is_refused_in_a_file_git_tracks", "a_key_saved_in_your_own_file_is_used_by_name_and_kept_private",
             "an_invalid_key_is_never_echoed_in_the_error"), [], [], "jev/client.py, jev/providers.py, config/dridh_yaml.py"),
    (None, t("M22", "a_0_13_database_upgrades_keeping_every_research_row"), [], [], "state/migrations.py _rebuild_research_22"),
]


AS_BUILT = [
    "## As built", "",
    "Where the implementation's order or method differs from the design's plan, and why:", "",
    "- `dridh research prune` arrived with R2, not R1: it removes captures that were never cited, and citations exist "
    "only once findings do (R2). Its behaviour is as §6 and §15 decision 1 say.",
    "- Stopping follows revision 30: the Researcher is an OpenCode agent with no process of its own, so a stop is "
    "stored first and the running turn is interrupted natively; the turn is then recorded as interrupted.",
    "- The routing scenarios (item 29) script the model's choices. They prove that every route ends in the right "
    "persisted state, that Dridh enforces it (refusals, consent, no duplicate sessions or features) and that the agents "
    "can reach the tools they need. Whether the Coordinator's own instructions choose the right route is proved by the "
    "routing live evaluation on real models (item 30), with its versioned request set, trials and threshold.",
    "- A test that names code without an index of the repository is recorded as related but is never a second source; "
    "only Code Reacher's call graph makes a test a second source for behaviour (§5.4).",
    "- Revision 31: every research start names its kind (no silent codebase default); comparison, technology and "
    "feasibility name their evidence sources, and research needing the web is refused before a session opens when no "
    "search provider is configured.",
    "- Revision 32 builds Jev's advisory review of each dossier (R12): typed questions only, bound to the revision and hash, bounded, "
    "optional and never a decision, with the Researcher's feedback loop and a known-answer review corpus. It reverses revision 31, "
    "which had left Jev out; Jev is disclosed as a recipient only when its review applies.",
    "- Revision 33 gives research its own Research tab in both panels (terminal key e; a side-panel tab beside Dridh in the "
    "desktop app), with or without a feature; the Dridh overview keeps one summary line that opens it, and All documents "
    "keeps the Research group. The real-app smokes save a screenshot of every research step, including each decision's "
    "dialog and Dridh's typed confirmation.",
    "- Revision 34 makes a comparison's scorecard and sensitivity Dridh's alone and refuses a comparison dossier until "
    "Dridh has scored the comparison the person confirmed. The live research run found the Researcher's own guesses "
    "standing in for both before the comparison was confirmed.",
    "- Evidence views (R10): in the panels the evidence is shown inside the dossier (Appendix A, the evidence register; "
    "Appendix B, the evidence map), which the terminal smoke reaches in the reader; `dridh research evidence-view` gives "
    "the same as data with relationships and the graph. There is no separate evidence screen in the panels.",
    "", "## What this report does and does not show", "",
    "- **Scripted tests** (unit, integration, the routing scenarios with a scripted model, the real-app smokes) prove that "
    "Dridh enforces its rules and that each journey ends in the right stored state. They say nothing about how well a "
    "real model researches or routes.",
    "- **Live evaluations** on real models (the routing evaluation, item 30, and the Researcher's known-answer benchmark) "
    "measure behaviour on a fixed, versioned set of cases with a stated number of trials. They are evidence about those "
    "cases and models, not proof of accuracy on any other question.",
    "- Neither is proof of universal research accuracy. Dridh checks that evidence exists, matches and is quoted "
    "exactly; whether a conclusion is right stays the reviewer's judgement.",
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


def routing_status(results: Path) -> str:
    """The routing live evaluation's verdict from its results, by its own versioned threshold."""
    sys.path.insert(0, str(ROOT / "tests" / "e2e"))
    import routing_live_eval

    spec = json.loads((ROOT / "tests" / "e2e" / "routing_requests.json").read_text())
    recorded = json.loads(results.read_text())
    if recorded.get("spec") != spec["version"]:
        return f"FAIL (results are for {recorded.get('spec')}, the request set is {spec['version']})"
    overall = re.search(r"\*\*Overall: ([a-z]+)", routing_live_eval.summary(spec, recorded["results"])).group(1)
    return {"pass": "PASS (live)", "fail": "FAIL"}.get(overall, "NOT VERIFIED (live run incomplete)")


def run_python(nodes: list[str]) -> dict[str, bool]:
    report = ROOT / ".acceptance-junit.xml"
    collected = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", *sorted(set(nodes))],
                               cwd=ROOT, capture_output=True, text=True, check=False)
    missing = re.findall(r"ERROR: not found: (\S+)", collected.stdout + collected.stderr)
    if missing:  # one unknown test makes pytest run none: say which, rather than report everything as not found
        raise SystemExit("the acceptance map names tests that do not exist:\n" + "\n".join(missing))
    subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={report}", *sorted(set(nodes))],
                   cwd=ROOT, capture_output=True, text=True, check=False)
    passed: dict[str, bool] = {}
    xml = report.read_text()
    for case in re.finditer(r'<testcase classname="([^"]+)" name="([^"]+)"[^>]*?(/>|>(.*?)</testcase>)', xml, re.S):
        module = case.group(1).replace(".", "/") + ".py"
        name = re.sub(r"\[.*\]$", "", case.group(2))
        ok = case.group(3) == "/>" or not re.search(r"<(failure|error|skipped)", case.group(4) or "")  # a skip is no proof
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
    parser.add_argument("--routing", help="results.json of a routing live evaluation (tests/e2e/routing_live_eval.py)")
    args = parser.parse_args()
    texts = items_from_design(Path(args.design))
    if len(texts) != len(ITEMS):
        print(f"the design has {len(texts)} items, the map {len(ITEMS)}", file=sys.stderr)
        return 2
    py = run_python([n for _, nodes, _, _, _ in ITEMS for n in nodes])
    plugin = run_plugin()
    desktop = {s["step"]: s["passed"] for s in json.loads(Path(args.desktop).read_text())["steps"]} if args.desktop else {}
    tui = {p.stem: True for pattern in ("*.png", "*.json") for p in Path(args.tui).glob(pattern)} if args.tui else {}
    routing = routing_status(Path(args.routing)) if args.routing else "NOT VERIFIED (no routing results given)"
    rows, counts = [], {}
    for number, (text, (override, nodes, plugs, steps, note)) in enumerate(zip(texts, ITEMS, strict=True), start=1):
        results = [py.get(n) for n in nodes] + [plugin.get(p) for p in plugs]
        app = [(desktop if s.startswith("desktop:") else tui).get(s.split(":", 1)[1]) for s in steps]
        if any(r is False for r in results + app) or any(r is None for r in results):
            status = "FAIL" if any(r is False for r in results + app) else "FAIL (test not found)"
        elif override == "ROUTING":
            status = routing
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
        "Every item of the research design's §14 (revision 35), the proof for it, and the result of running that proof.",
        "PASS means every referenced test passed in this run; DESIGN items are agreements, shown with the code that "
        "follows them and tests that hold it; PARTIAL and NOT BUILT say what is missing.", "",
        f"**{summary}**", "", *AS_BUILT, "",
        "| # | Acceptance item | Status | Proof | Note |", "|---|---|---|---|---|", *rows, ""]))
    print(summary)
    return 0 if not any(k.startswith("FAIL") for k in counts) else 1


if __name__ == "__main__":
    sys.exit(main())
