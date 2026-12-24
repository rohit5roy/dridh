# Jev providers

Jev is Dridh's advisory evaluator. At each checkpoint (use cases, design, plan, each story) Dridh sends it a short summary and a few typed questions, and records what it says. Jev never approves, releases or blocks anything: people and Dridh's own checks decide. If Jev does not answer, Dridh uses a fixed fallback and carries on.

Which service answers is configurable, per project, in `dridh.yaml`.

There are two kinds of model in Dridh:

- **The language models the agents run on** (Coordinator, Researcher, Report Writer, ...). These come from OpenCode and
  are chosen there, like any OpenCode model.
- **Decision models**, such as Jev (OpenCode SystemOne) or another decision model. They answer typed questions with real
  probabilities and are configured in Dridh: an address, a **path** under it, a model and a key. SystemOne answers at
  `/inference/systemone/v1/systemone`, the default path. A decision model served at another path gets that path set.

A chat model can also stand in for Jev when no decision model is available. Its answers are advice only: no probabilities,
and no threshold is ever passed on them.

## Providers

`jev.providers` is a priority list. The first provider that answers is used; if it does not, the next one is tried; if none does, the fixed fallback is used and the evaluation records why.

```yaml
jev:
  providers:
    - name: openrouter
      kind: openai_compatible
      base_url: https://openrouter.ai/api/v1
      model: vendor/model-name
      key_env: OPENROUTER_API_KEY
    - name: opencode
      kind: systemone
      base_url: https://opencode.ai
      model: jev-1.13-free
      key_env: OPENCODE_PROVIDER_CREDENTIAL
    - name: decider               # another decision model, at its own path
      kind: systemone
      base_url: https://decisions.example.com
      path: /v2/decide            # Dridh calls https://decisions.example.com/v2/decide
      model: decision-model-name
      key_env: DECIDER_API_KEY
  thresholds: {}        # unchanged: per-checkpoint readiness thresholds
```

| Field | Meaning |
|---|---|
| `name` | 1-32 lowercase letters, digits, `-` or `_`. Unique in the list. |
| `kind` | `systemone`: a **decision model**, answering typed questions with real probabilities, at any address. `openai_compatible`: a **chat model** behind any chat-completions endpoint (OpenRouter, Ollama, ...), whose answers are advice only. `auto` (a LiteLLM proxy, another address): the decision API is tried first, then chat. |
| `base_url` | `https` only; plain `http` is accepted for `localhost`, `127.0.0.1`, `::1` and `host.docker.internal`. No credentials, query or fragment. For a chat model it ends where `/models` and `/chat/completions` begin (usually `…/v1`). A pasted endpoint path (`/chat/completions`, `/inference/systemone/v1/systemone`) is removed: Dridh adds it. |
| `path` | Decision models only: where the model answers under `base_url`. Default `/inference/systemone/v1/systemone` (SystemOne), and not written when it is the default. Segments of letters, digits, `.`, `_`, `~` or `-`; no query and no `..`. A chat model is always called at `/chat/completions`, so a `path` on one is refused. The built-in SystemOne takes it from `DRIDH_JEV_PATH`. |
| `model` | The model name, 1-120 characters, no spaces. |
| `api_key` | The key, in the same forms OpenCode's config allows: `{env:NAME}` reads an environment variable, `{file:path}` reads a file, anything else is the key itself. A key itself is not used from a `dridh.yaml` that Git tracks, so it is never committed: keep it in your own file (below) or use `{env:…}`. |
| `key_env` | The **name** of an environment variable that holds the key (the older form of `{env:NAME}`). |
| `timeout_seconds` | Optional, up to 30. |

### Your own file

`~/.config/dridh/dridh.yaml` (or `$XDG_CONFIG_HOME/dridh/dridh.yaml`), readable only by you, holds settings for every
project on this computer:

```yaml
jev:
  keys:
    openrouter: "sk-or-…"           # the key itself, {env:NAME} or {file:path}, by provider name
  providers: []                     # used only when a project lists none
```

A project provider with no key takes the key saved under its name here, whatever its `key_env` says.

**One credential resolver** serves every provider (built-in, preset and custom) and every reader of a key (the check, the status, the health line, the doctor, the client and the evaluation). It looks, in this order, at: the provider's explicit `api_key` reference (`{env:NAME}`, `{file:PATH}`), the key saved under its name (`jev.keys`), its `key_env`, and for the built-in provider `DRIDH_JEV_API_KEY`, `OPENCODE_PROVIDER_CREDENTIAL`, `OPENCODE_API_KEY`; otherwise none. It returns the key and its **source** (`reference`, `saved`, `env:NAME`, `none`); only the source is ever shown ("key: saved in your Dridh settings", "key: from OPENCODE_API_KEY"), never the key.

**OpenCode Go.** The `opencode-go` preset points at the decision models of the paid plan, at `https://opencode.ai/zen/go/v1/systemone`, with
`OPENCODE_API_KEY`. In the pickers every model says FREE or PAID first, and a model that fails its test shows why; "Don't save" is
the first choice.

**OpenRouter decision models.** OpenRouter lists decision models (output modality `decisions`) that speak SystemOne's format at
`https://openrouter.ai/api/v1/decisions`; the "OpenRouter decision models" preset points at it (`dridh jev add --preset
openrouter-decision --model perplexity/pplx-decider-v1.3:free`) and `dridh jev models --preset openrouter-decision` lists them,
free ones first. Every model there needs an OpenRouter key, free ones too (`OPENROUTER_API_KEY`, or `dridh jev key`).
OpenRouter adds `id` and `provider` fields to the answer; Dridh accepts them. Checked live against the six free models:
`nvidia/nemotron-3.5-decision-8b:free`, `antdigital/lingdt-decision-fast-1.0:free`, `perplexity/pplx-decider-flash-v1.3:free` and
`perplexity/pplx-decider-v1.3:free` answer Jev's questions. `langchain/raven-1:free` takes its state as chat messages (Dridh sends
text) and `respan/span-01-lite:free` answers only noul and predicate questions (Jev asks a choice question), so both refuse and the
picker marks them. The opt-in live test (`DRIDH_LIVE_OPENROUTER=1`) asks the four that work.

**Which models need a key** is one table (`KEY_POLICY` in `jev/providers.py`): for OpenCode SystemOne, models ending in `-free` take an optional key and send no `Authorization` header without one (a wrong key is answered 401, so a stray environment key is named in the error); every other model needs one (`KEY_MISSING`, with no call made). OpenRouter needs one; LiteLLM, Ollama and custom addresses take an optional one (a local address reads "optional until tested", and "the proxy needs a key" after a 401 or 403). `dridh jev key NAME` saves a key, `dridh jev check` records its result, and the panels show two separate facts: the key (saved or not, from where) and the check (passed, refused, unreachable, not run). `dridh jev add --no-key-env` (or `--key-env ''`) saves a provider with no key variable. `dridh jev key <name>` saves one (it asks for
the key without showing it, or reads it from standard input; `--env NAME` or `--file PATH` saves a reference instead;
`--clear` forgets it). The panels' Set key action does the same. Dridh never prints a key, never writes one to the
ledger, and leaves it out of every error message.

With no list at all, the built-in default is used: OpenCode SystemOne, configured by the `DRIDH_JEV_URL`, `DRIDH_JEV_PATH`, `DRIDH_JEV_MODEL`, `DRIDH_JEV_API_KEY`, `OPENCODE_PROVIDER_CREDENTIAL` and `OPENCODE_API_KEY` environment variables, as in earlier releases. The built-in default always has its address, but nothing from a project is sent to opencode.ai until the person chooses it (saves a key, sets `DRIDH_JEV_URL`, or picks "OpenCode SystemOne, free model, no key" in a panel, `/dridh-evaluator`, or `dridh jev add --preset opencode --model jev-1.13-free --no-key-env`). Until then the fixed fallback is used; a connection test with sample text can still try it.

## Decision models and chat models

**A decision model** (`systemone`) returns typed answers with real probabilities. Jev's readiness thresholds were tuned
on it, and only a decision model's readiness is compared with them. It can be at any address: choose "Another
address" and let the test find out, or give `--kind decision`. SystemOne publishes no model list, so the model is typed
or the known one is offered.

**A chat model** (`openai_compatible`) gets the same questions as a chat completion with `response_format: json_object`
and `temperature: 0`. It answers with a value and a confidence it states for each question. Dridh checks the shape
strictly; anything that does not fit is `MALFORMED` and the next provider is tried. Its numbers are its own statement,
not probabilities, so **its answers are advice only** (owner's decision):

- Dridh never turns its stated confidence into probabilities;
- its readiness is recorded as `stated_readiness` with the decision `ADVICE_ONLY`: no threshold applies, it never passes
  and never flags, and post-approval automation holds the work for a person;
- each evaluation records `confidence_basis: self_reported` (a decision model records `model_probabilities`).

**Testing another address** (`--kind auto`, the default for "Another address") tries the decision API first and the
chat endpoint second, and saves the kind that answered. When a test fails, the message names the exact URL Dridh called
and how to fix the address or the kind; a timeout says how long each attempt waited.

## Set up at the first health check

The first time a panel opens a project, Dridh sets Jev up from what already works on this machine
(`dridh jev first-run`). A SystemOne key in the environment (`OPENCODE_PROVIDER_CREDENTIAL` or `DRIDH_JEV_API_KEY`) is
tested with sample text and, when it answers, saved as the first choice. A provider that needs a model chosen
(`OPENROUTER_API_KEY`, or Ollama or LiteLLM running on this machine) is found and offered, never chosen for you. When
nothing answers, the desktop app opens the evaluator picker once, listing what was found, and the terminal panel shows
the same as a notice with `/dridh-evaluator`. "Not now" keeps the fixed fallback; the health check keeps the way to
choose. `dridh jev first-run --again` looks again. Only sample text is ever sent while setting up.

## Changing it

| Where | What |
|---|---|
| `dridh jev status` | The list in priority order, each key's source, and the last check. |
| `dridh jev setup` | Guided: choose a provider, pick a model from the provider's list, test it, choose first choice or fallback, save. |
| `dridh jev add --preset openrouter --model <name>` | The same without prompts. `--kind decision\|chat\|auto` chooses the kind (needed with `--no-test` for another address). `--test-only` tests and saves nothing; `--no-test` skips the test; `--fallback` adds it after the current first choice. |
| `dridh jev key <name>` | Save the provider's key in your own file (see above). |
| `dridh jev models --preset openrouter` | The models a provider offers (`--contains` filters). |
| `dridh jev check` | Sends each provider a tiny sample question. No project data is sent. |
| `dridh jev use <name> [--model <m>]`, `dridh jev remove <name>` | Reorder or remove. |
| Desktop app | Overview → Evaluator (Jev) → **Change...**: a two-step dialog with a model filter, a test and the first-choice or fallback choice. |
| Terminal panel | `/dridh-evaluator` (or the command palette): the same steps as dialogs. |

`dridh doctor` reports the first choice and warns when it has not been answering.

## When the first choice is not reachable

After three evaluations in a row where the first provider did not answer, the panels show a warning and `jev.status` reports `needs_choice`. The Coordinator then asks the person once which evaluator to use (one option per configured provider, plus "keep the fixed fallback") and applies the answer with `jev.select`. Reviews keep working in the meantime, without Jev's advice.

## Who may change what

Changing the list changes where project summaries are sent, so it is a person's action:

- `dridh jev setup|add|use|remove` refuse to run inside an agent session (`DRIDH_AGENT_SESSION`).
- The bridge has three operations. `jev.status` is read-only. `jev.check` is read-only too: a live test of the chosen evaluator with sample text (passed or not, the key's source and what to do; no key in the result), which the Coordinator uses to check a condition such as "only research if Jev works". `jev.select {provider, model?}` is Coordinator-only and can only move a provider a person already configured to the first place, optionally with another model name. It cannot add a provider, an address or a key, and each use is recorded in the ledger as `JEV_PROVIDER_SELECTED`.
- The desktop panel may run `jev add`, `jev use` and the read-only views; it cannot run `jev remove` or `jev setup`.
- A test sends fixed sample text only.

## What is recorded

Every evaluation stores the provider, the model and the confidence basis in its record and in the provider-health table. The default keeps its historical label `opencode-system-one` so earlier records stay comparable. The configured evaluators (name, kind, model, address) are part of the automation qualification fingerprint: changing the evaluator makes `post_approval` mode require a new pilot and sign-off.
