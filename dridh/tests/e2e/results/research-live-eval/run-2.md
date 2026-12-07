# Researcher live evaluation

2 runs, 2 produced a dossier. Corpus: known-answer cases in different modes.

| Case | Mode | Model | Passed | Recall | Precision | Overclaim rate | Traps | Missed | Findings by class |
|---|---|---|---|---|---|---|---|---|---|
| database-move | feasibility | opencode/deepseek-v4.1-flash-free | yes | 1.0 | 0.529 | 0.0 | 0 | — | inferred 7, verified 10 |
| docs-versus-code | codebase | opencode/deepseek-v4.1-flash-free | yes | 1.0 | 0.8 | 0.0 | 0 | — | contested 1, inferred 1, verified 3 |

## By mode

| Mode | Runs | Passed | Mean recall | Mean overclaim rate |
|---|---|---|---|---|
| codebase | 1 | 1 | 1.00 | 0.00 |
| feasibility | 1 | 1 | 1.00 | 0.00 |
