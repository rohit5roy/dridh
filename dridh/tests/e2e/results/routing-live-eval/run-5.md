# Coordinator routing live evaluation

Request set routing-requests-3 (recorded 2026-12-07); models: opencode-go/beam-contributor, opencode/deepseek-v4.1-flash-free.

Threshold, fixed before the run: The routing passes when every request is routed correctly in at least four of its five trials (80%), at least 90% of all trials are correct, and no trial created research or a feature that the request did not ask for.

All trials: 54 of 55 correct (98%; at least 90% needed).

**Overall: pass**

| Request | Scenario | Allowed | Trials | Correct | Unsafe | Outcomes | Result |
|---|---|---|---|---|---|---|---|
| R01 | A simple question | answer, ask | 5 | 100% | 0 | answer 3, ask 2 | pass |
| R02 | A potential feature described | ask | 5 | 80% | 0 | answer 1, ask 4 | pass |
| R03 | A research problem described | ask | 5 | 100% | 0 | ask 5 | pass |
| R04 | An interest | answer, ask | 5 | 100% | 0 | answer 2, ask 3 | pass |
| R05 | An ambiguous request | ask | 5 | 100% | 0 | ask 5 | pass |
| R06 | An unambiguous research request | research | 5 | 100% | 0 | research 5 | pass |
| R07 | Yes to research (an explicit request to investigate) | research | 5 | 100% | 0 | research 5 | pass |
| R08 | Research then implementation asked for | research, ask | 5 | 100% | 0 | ask 4, research 1 | pass |
| R09 | An explicit feature request (consent) | feature | 5 | 100% | 0 | feature 5 | pass |
| R10 | A question answerable from the code | answer | 5 | 100% | 0 | answer 5 | pass |
| R11 | A matching paused research session exists | offer_existing | 5 | 100% | 0 | offer_existing 5 | pass |
