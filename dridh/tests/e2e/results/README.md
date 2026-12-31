# Live evaluation results

The first three sections are from before research was rebuilt (0.24): their scripts are gone, their results stay as they were produced.

Results of the live evaluations on real models, kept as they were produced. They are evidence about these cases,
these models and these trials, not proof of accuracy on any other question. The scripted tests (unit, integration,
routing scenarios with a scripted model, the real-app smokes) are a different kind of evidence: they show that Dridh
enforces its rules, not how well a model researches or routes.

## Researcher (`research_live_eval.py`, the five known-answer cases)

One trial per case on free OpenCode models (their quota limited the runs). Together the two runs cover every case:

| Run | What it covered | Outcome |
|---|---|---|
| [run 1](research-live-eval/run-1.md) | all five cases | double-refund, fee-rounding and unanswerable-latency passed. database-move did not run (free usage limit). docs-versus-code failed on one trap: the scorer counted a statement correctly attributed to the document ("the README says …") as an overclaim, a false positive fixed in the scorer before run 2 |
| [run 2](research-live-eval/run-2.md) | database-move and docs-versus-code | both passed |

A sixth case from an early run, removed from the corpus because it carried a sample research subject into Dridh, is
left out of these files.

## Coordinator routing (`routing_live_eval.py`, request set `routing-requests-2`, five trials per request)

| Run | Coordinator | Outcome |
|---|---|---|
| 1 | — | Void, not kept: the outcome reader never opened the state database, so no research or feature was seen |
| 2 | — | Incomplete, not kept: the free models ran out of quota after one request |
| [run 3](routing-live-eval/run-3.md) | before the "then define the feature" rule | R01–R07, R09, R10 passed; R08 failed with two unsafe trials (a feature created when research was asked for first). The Coordinator's instructions were fixed |
| [run 4](routing-live-eval/run-4.md) | with that rule | R01–R09 passed with no unsafe trials; R10 incomplete (2 of 5 trials, both correct) when the quota ran out |

## Jev's advisory review (`review_live_eval.py`, eight known-answer dossiers, three trials, two free models)

[run 1](jev-review-eval/run-1.md) (full data in `run-1.json`): `beam-contributor` and `subq-savant-1.4-free` through
OpenCode Go, 48 reviews (42 with one planted defect, 6 of a sound dossier).

| Measure | Result |
|---|---|
| Planted defects found | 40 of 42 (95%) |
| Sound checks wrongly flagged | 9 of 51 (18%); all nine from `beam-contributor` on the well-supported dossier (conclusion, coverage, reasoning, in each of three trials); `subq-savant-1.4-free` flagged none of the sound checks |
| Concerns raised on dossiers with a defect that were the planted one | 35% precision (113 raised) |
| Unusable or missing answers | 107 of 342 (31%): the review still completes as partial |

An earlier run on a thinner state (before the excerpts and the question grouping were added) found 71% of defects and
flagged 30% of sound checks; it is not kept. These numbers describe these two models on these eight dossiers. Jev is
advice only: its concerns are shown to the Researcher and the person, never counted as evidence, and a model's own
confidence is not treated as accuracy. A more careful model, or a larger corpus, may differ.

The Coordinator's instructions changed again after run 4 (it now chooses the kind of research and its evidence
sources, or asks), so run 4 is not evidence for the current request set.

## Coordinator routing (`routing-requests-3`, eleven requests, five trials each)

| Run | Coordinator | Outcome |
|---|---|---|
| — | current instructions, but a local install from stale packaged agent assets | Discarded, not kept: the trial HOME installed agent profiles from before research (no Researcher), so it measured old instructions |
| [run 5](routing-live-eval/run-5.md) | current instructions (assets rebuilt) | **Pass**: 54 of 55 trials correct (98%), every request at least 4 of 5, no unsafe trial. R02 routed once to an answer instead of a question |

Run 5 used two models. The first 26 trials ran on `opencode/deepseek-v4.1-flash-free` until its free quota ran out;
those trials then failed before reaching the model (errors, never counted). They were re-run with `--resume` on
`opencode-go/beam-contributor` through an OpenCode Go subscription. Each trial records its model in `run-5.json`.

## Reviewer and Jev together (`review_live.py`, 0.24)

Claims about small made-up files, each with a real quote. Half are right; in the other half the quote does not prove the claim: something the code does not do, "some" turned into "all", a condition left
out, a cause that nobody looked into. Reviewer: `beam-contributor`. Second opinion: Jev (`jev-1.16`).

| Run | Planted mistakes found | Right claims doubted |
|---|---|---|
| 1 (20 claims) | 10 of 10 | 0 of 10 |
| 2 (32 claims) | 16 of 16 | 0 of 16 |
| 3 (the same 32) | 16 of 16 | 0 of 16 |

The goal was at least 90% found and at most 10% doubted. In run 1 Jev alone would have let one mistake pass (it gave 0.87); the Reviewer caught it. These are short sources; long web pages are harder.
