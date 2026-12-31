# Using research

You ask a question in the chat. Dridh finds the answer, with proof for every claim, and writes a report for you. Nothing ends it because of time, tokens or cost.

## What you do

| When | You |
|---|---|
| Something is missing in your question | Answer one short question at a time on a form: choose a suggestion, write your own answer, or say *I don't know* |
| The plan is ready | Read it, choose the two models, **Start this research**. Or change the plan, or cancel |
| The report is ready | Read it, then **Approve it**, ask to **change how it is written**, or **look into something again** |

Everything else runs by itself. Your question is kept exactly as you typed it, and every agent reads it in your words.

## Starting

Ask the Dridh Coordinator, for example *"can our queue send the same job twice? I want to know if we fix it or replace it"*. `/dridh-research <question>` does the same. A
good question says what you want to know, what you will decide with the answer, and what it must respect (place, money, rules, technology). If it does, nothing is asked.

| Kind | For | It is finished when |
|---|---|---|
| Codebase | How this code behaves, and where to change it | The path is complete, and each place to change says what else it touches |
| Problem | Why something goes wrong | One cause explains every symptom, and there is a way to check the fix |
| Comparison, build versus buy | Which option to choose | Every value of the short list is proven or marked missing |
| Technology | Whether something suits you | Each of your needs is met, not met or unknown |
| Feasibility | Whether it can be done | Each condition is proven, disproven, or has a test that would settle it |
| Market | Size, growth and buyers | Two ways to calculate the size agree, or the difference is explained |
| Competitive | Who else there is, and what they lack | Two searches in a row bring no new name |

One research can have several kinds. You still get one report with one answer.

## The form "Start this research?"

It shows your question, what will be looked into and when each part counts as answered, what is assumed, the weights of a comparison with their reasons, who receives data, whether Jev, the search
and the browser work, and two models:

- **Small:** looks things up and writes findings down.
- **Strong:** plans, checks, writes the report, and does the third try of a hard question.

**Choose other models** shows the models OpenCode offers now, cheapest first. A model marked *may learn from your data* can keep what it is sent. Your choice is remembered for the next research, and you
can change it any time: `/dridh-actions`, *Change the models*. A model that disappears is asked for again; Dridh never replaces one by itself.

## While it runs

Up to three agents work at the same time (setting `research.parallel`, 1 to 5). The research page in the panels shows who works on what. The file
`docs/dridh/research/NNN-TITLE/001-RESEARCH-DOSSIER.md` grows with every step:

- one table for each question: finding, what it proves, the exact words, the link, how far the source can be trusted, how sure it is;
- how often each question was tried, what is missing, what was searched without a result, where sources disagree.

A plan has 10 to 15 questions, never more than 25. Each is looked into once, and a second time only when your decision needs it; each fact gets two searches a try. After that it says *Partly answered* or *Unable to find an answer*, with what was tried and who could know, and the research goes on.

You can close OpenCode or restart the computer: it goes on where it was. In `/dridh-actions` you can stop it, go on, have the report written with what was found so far, or close it.

## The report

`002-RESEARCH-REPORT.md`, in plain words, always in this order: in short (the answer, how sure, what to do) → what you asked → how we looked → what we found → the parts for its
kind → what to do next → what could not be found → words explained → sources with their trust → models and cost. Another agent, the Reviewer, has read it before you do. If it still has a concern after
three rewrites, the form says so. If a file changed after it was read, the form names it.

After you approve it, `/dridh-actions` offers *Use findings of RS-NNN for a feature*: the ones you choose reach the Ideator and the Technical Designer as context, and you still confirm each answer there.

## How sure is it?

No tool can promise that every answer is right. What Dridh does:

- a claim without exact words from a saved source is refused; sums are done by Dridh, not by a model;
- the owner of a product is believed about its price, not about its quality; copies count as one source;
- the Reviewer checks every claim and looks for what speaks against the answer; Jev gives a second opinion; where they still differ, the claim is marked *not fully confirmed*.

## What leaves your computer

| Receives | What |
|---|---|
| The provider of each model | Your question, the plan, the findings and the pages or code it reads |
| The search service | The words that are searched. Dridh's own SearXNG passes them to the search engines |
| The sites that are opened | A normal request, without your login |
| Jev's provider | One claim at a time with its quote |
| Wikidata, deps.dev, RDAP | The name of a site, product or package |

A research about your code only needs no web search. Dridh only reads: it never signs in, buys, posts or sends anything.

## The browser and other tools

Dridh uses the MCP servers you have in OpenCode; it adds none. A research may use one only when its plan names it, and only its tools that read. For OpenCode Browse nothing more is needed; for any
other server, list the tools that only read:

```yaml
research:
  mcp:
    enabled: true          # false: no MCP server is ever used for research
    read_only: []          # tools you know only read: server.tool
    deny: []               # tools never to use, even when they read
```

OpenCode Browse is the server called `browse`, or one that runs the `browse` program or the `@opencode/browse` package. The browser is opened once while the plan is written, so a plan never counts on one that
does not work. If it stops working, Dridh connects it again up to three times, then tells you the one thing only you can do. Other questions go on meanwhile.

**Page actions, when you allow them.** Some pages show the rest only after a click, hide behind a cookie notice, or have a search
without an address. The start form then says "In your browser it may expand pages, close cookie notices and use search boxes"
(`page_actions: true` on its browser source), so you agree to it when you start. Dridh then allows:

| Allowed | Refused |
|---|---|
| Buttons and links such as Load more, Show more, Show 3 more replies, Read more, Expand, Next | Any other name, also in another language |
| On a page about cookies: Reject all, Only necessary, Close. Accept only with `research.mcp.accept_cookies: true` | "Decline" or "Reject all" on any other page |
| One line of text in a field the page marks as a search, then Enter | Any other field; a password field, whatever it is called |

A control is named by its ref, and Dridh looks its name up in the outline it captured itself, never in what the model says. After
the tab went to another address or something was pressed, a new outline is needed first. Each action is in the research's
activity. What Dridh cannot see is a page that gives a harmful button a harmless name. Logins and human checks stay yours.

## On the command line

Everything above is in the chat and the panels. The same from a terminal:

| Command | Does |
|---|---|
| `dridh research status` | Your researches and where they stand |
| `dridh research dossier RS-001`, `dridh research report RS-001` | The two files |
| `dridh research answer`, `begin`, `change` | Answer the open question, start it, ask for another plan |
| `dridh research stop`, `resume`, `write-up`, `close` | Stop it, go on, have the report now, close it for good |
| `dridh research approve`, `request-changes` | Decide on the report |
| `dridh research accept`, `evidence`, `prune` | Use findings for a feature, look at a saved source, remove old unused texts |
| `dridh models list`, `choose`, `set` | The two models |

## Coming from 0.23 or earlier

Research starts fresh with 0.24. Your old dossiers and reports stay as files you can read; a research that was not finished has to be started again. Feature work is kept. Limits for time, tokens and cost are taken
out of `dridh.yaml` when a project is first opened; the old file is kept beside it.

## Web research setup

**Nothing to set up.** With no provider listed, research searches through **Dridh's own SearXNG**, which Dridh runs on
this machine:

- reachable only from 127.0.0.1, with its own random secret (in `~/.local/share/dridh/searxng/`, readable by you only);
- JSON answers on, and the engines that answered real automated queries when this release was made: Brave, Yahoo and
  DuckDuckGo (Google, Qwant and Bing refused them). Three independent engines, so one refusing does not stop a search;
- in Docker when Docker is running (a pinned image), otherwise natively from a pinned, checksum-verified source in its
  own Python environment (installed with uv);
- prepared by `install.sh` (skip with `--no-searxng`), started by the first web search, stopped after 30 idle minutes.

The first health check of a project (when a panel first opens it) starts it and runs one real search, nothing about the
project, and says how many results came back and from which engines, or what to do: start Docker, run
`dridh searxng install --native`, or, if every engine refuses your network, add a Brave, Tavily or Exa key below.

| Command | What |
|---|---|
| `dridh searxng status` | Docker or native, prepared, running, its engines |
| `dridh searxng install [--native]` | Prepare it now (the image, or the native install) |
| `dridh searxng start`, `dridh searxng stop` | By hand; a search starts it anyway |
| `dridh searxng first-run [--again]` | Start it and run one real search, as the first health check does |

To use your own provider instead, list it; a listed provider always wins. `research.search.dridh_searxng: false` keeps a
project to codebase research.

```yaml
research:
  search:
    providers:
      - name: brave
        kind: brave              # searxng, brave, tavily or exa
        key_env: BRAVE_SEARCH_API_KEY
    fallback: false              # only the first provider ever receives a query
  web:
    proxy:
      url: http://proxy.example:3128     # only if your network requires one; it must enforce its own restrictions
      credentials_env: RESEARCH_PROXY_CREDENTIALS
```

Install the optional extra for better page text, domains and copy detection: `dridh[research-web]`. PDFs are supported without extras.

### Checking a SearXNG instance

A self-hosted SearXNG needs no key, but Dridh asks it for JSON and SearXNG only answers JSON when its `settings.yml`
allows it (restart it after the change):

```yaml
search:
  formats:
    - html
    - json
```

Point Dridh at the instance's own address; Dridh adds `/search` itself, so `/search` must not be in `base_url`:

```yaml
research:
  search:
    providers:
      - name: local-searxng
        kind: searxng
        base_url: http://127.0.0.1:8080     # from another container, use its service name, not localhost
```

Check it from the machine where Dridh runs:

```bash
curl -sS -i -G "http://127.0.0.1:8080/search" --data-urlencode 'q=OpenCode AI coding agents' --data-urlencode 'format=json'
```

| What comes back | Meaning |
|---|---|
| 200, JSON with a non-empty `results` list | Working |
| 403 | JSON is not enabled (or a proxy refused it); Dridh says so and names `search.formats` |
| 429 | Rate limiting |
| 200 with HTML | Wrong address, a proxy or login page in front, or the HTML format only |
| JSON with `results: []` | The search ran but found nothing; look at `unresponsive_engines` |

Dridh never records a malformed answer (JSON without a `results` list, or HTML) as an empty search: the search fails with
what happened and what to do. A real but thin answer is recorded with a warning and the names of the engines that did not
answer. These filters in a search are sent to SearXNG: `language`, `categories`, `time_range` (`day`, `month`, `year`),
`safesearch` (`0`–`2`) and `pageno`; the discovery record lists the ones that were applied.

The automated tests use a stand-in server and canned answers; they do not prove that your SearXNG works. To run the one
test that does, start a SearXNG with JSON enabled and run
`DRIDH_SEARXNG_URL=http://127.0.0.1:8080 pytest tests/integration/test_research_searxng_live.py`. It is skipped otherwise.
