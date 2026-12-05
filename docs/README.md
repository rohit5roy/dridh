# Documentation

Design notes and reference for the parts of Dridh that are not obvious from the code. The user guide is the [README](../README.md); contributing rules are in [CONTRIBUTING.md](../CONTRIBUTING.md).

## Architecture

- [Bridge protocol](architecture/BRIDGE-PROTOCOL.md): the JSON envelope between the OpenCode plugin and the Python runtime, with the operations, error codes and exit-code rules.
- [Error classification](architecture/ERROR-CLASSIFICATION.md): the error categories at each layer, and the retry policy.
- [TypeScript plugin](architecture/TYPESCRIPT-PLUGIN.md): the OpenCode plugin and terminal UI: tool input, how `dridh` is found, hooks, and tests.
- [Agent runner](architecture/AGENT-RUNNER.md): how Dridh runs OpenCode agents: invocation, which model a run uses, failure categories, timeouts, and the live tests.
- [Flow coverage and the deviation ledger](architecture/DELIVERY-COVERAGE.md): how every approved use-case flow is proven by a passing test or explained by an approved ledger entry before a feature leaves execution.
- [Story cards](architecture/STORY-CARDS.md): the approved contract Python attaches to each story, the check that cards do not contradict it, and what a file ownership entry may be.
- [Code summaries](architecture/CODE-SUMMARIES.md): `dridh code summarize`, model-written one-sentence summaries that make code with few doc comments findable by what it does.
- [Features across several repositories](architecture/MULTI-REPOSITORY.md): the repository list, per-repository planning, execution and delivery, and the ordered merge.
- [Post-approval automation](architecture/POST-APPROVAL-AUTOMATION.md): the `manual` and `post_approval` modes, the human and `DRIDH-AUTO` decision paths, the risk rules, dependency and ownership pauses, budgets, the shipped qualification pilot, running the supervisor, and what this mode does not do.
- [Jev providers](architecture/JEV-PROVIDERS.md): which service gives Jev's advice (SystemOne, OpenRouter, LiteLLM, a local server), how to choose and test one from the CLI, the terminal panel or the desktop app, and what an agent may and may not change.
- [Health check, activity and discovery status](architecture/HEALTH-AND-ACTIVITY.md): what Dridh checks when it becomes active (workspace, model credentials, Jev, the code index), how the panels show what it is doing, and what starts discovery (nothing, until you say so).
- [Updates](architecture/UPDATES.md): how Dridh keeps itself up to date: safe releases install by themselves, one that cannot open your current projects waits for you, the off switch and rollback.
- [Research (proposed)](architecture/RESEARCH.md): the proposed design for evidence-first research: forward-only migrations first, Dridh captures the evidence, a read-only Researcher analyses it through its own restricted tool, every quote and number is checked, and a person approves the dossier. Not built yet.
- [Recovery scenarios](architecture/RECOVERY-SCENARIOS.md): seventeen failure scenarios, how Dridh recovers from each, and the tests that cover them.

## Benchmarks

- [Code Reacher at scale](benchmarks/CODE-REACHER-AT-SCALE.md): indexing time and memory on large public repositories (a 36,000-entity Java project takes about 22 minutes), with the defects those runs found.
- [Search models](benchmarks/SEARCH-MODELS.md): 19 local embedding models compared on CodeSearchNet, and why `gte-small` with richer text is shipped.
- [Code summaries](benchmarks/CODE-SUMMARIES.md): what `dridh code summarize` changes for code without doc comments (top-1 68% → 84% in Python).
- [A real feature on a free model](benchmarks/REAL-MODEL-RUN.md): one feature through every stage with `opencode/big-pickle`, its numbers, and the defects it found.

## Security

- [Redaction](security/REDACTION.md): what is removed from errors, logs and diagnostics, and how the redaction tests run.
