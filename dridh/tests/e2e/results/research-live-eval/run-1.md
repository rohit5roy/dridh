# Researcher live evaluation

5 runs, 4 produced a dossier. Corpus: known-answer cases in different modes.

| Case | Mode | Model | Passed | Recall | Precision | Overclaim rate | Traps | Missed | Findings by class |
|---|---|---|---|---|---|---|---|---|---|
| database-move | feasibility | opencode/seaglass-alpha-free | — | — | — | — | — | free usage limit | — |
| docs-versus-code | codebase | opencode/deepseek-v4.1-flash-free | no | 1.0 | 0.5 | 0.333 | 1 | — | contested 1, inferred 2, verified 3 |
| double-refund | problem | opencode/deepseek-v4.1-flash-free | yes | 1.0 | 0.875 | 0.0 | 0 | — | inferred 1, verified 7 |
| fee-rounding | codebase | opencode/deepseek-v4.1-flash-free | yes | 1.0 | 0.5 | 0.0 | 0 | — | inferred 2, verified 4 |
| unanswerable-latency | technology | opencode/deepseek-v4.1-flash-free | yes | 1.0 | 0.5 | 0.0 | 0 | — | inferred 1, unverified 1, verified 2 |

## By mode

| Mode | Runs | Passed | Mean recall | Mean overclaim rate |
|---|---|---|---|---|
| codebase | 2 | 1 | 1.00 | 0.17 |
| problem | 1 | 1 | 1.00 | 0.00 |
| technology | 1 | 1 | 1.00 | 0.00 |
