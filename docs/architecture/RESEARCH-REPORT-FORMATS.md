# Research report formats

Status: mostly built. This began as the proposal for the report-generation step in [Research gaps](RESEARCH-GAPS.md)
(items 5, 8 and 17).

- **Built:** a report for each of the eight kinds of research with its required parts; the Report Writer and Dridh's
  checks of its synthesis; question coverage computed by Dridh; charts drawn from recorded data; report revisions kept
  as written, with out-of-date reports said to be so; private browser sources marked.
- **Not built yet:** export to HTML or PDF; versions for different readers; following a claim to its evidence from
  the panels; removing private sources from an exported report.

Where this document describes something not built, read it as the proposal it was.

The dossier Dridh writes today is a record: complete, checkable and bound to a hash, so a person can approve it. It is
not a document anyone wants to read. Its headings are reasonable, but what sits under each heading is a register: rows
of findings, rows of sources, rows of calculations, the same boilerplate repeated for every finding. This document
proposes **a report for each kind of research**, generated from the dossier, whose structure, wording and charts follow
what a reader of that kind of research needs to decide.

## Principles

1. **The report is not the record.** The dossier stays as it is: every finding, excerpt, hash and calculation. The report
   is generated from it at one revision, adds no facts, and links to it for the evidence.
2. **Answer first.** The first screen holds the answer, how sure it is, and what the reader should do. Nothing about
   method or evidence comes before that.
3. **The structure follows the questions asked, not a fixed template.** If the person asked for six things, the report
   has six parts, in that order, each answering one. A kind of research adds its own parts around them.
4. **Write claims as sentences, cite them as footnotes.** "Vendor A's API does not support bulk export.[^F-001]" instead of a table row with an ID, a confidence column and a source column. The finding ID, class
   and excerpt live in the footnote and the appendix.
5. **The words carry the confidence.** A verified finding is stated as what the source says ("A's documentation
   states…"). An inferred one is stated as a conclusion ("This suggests…"). An unverified one never appears as a
   statement: it goes to "What we could not confirm". No confidence column is needed.
6. **Charts from recorded data, never drawn by the model.** Every chart is built by Dridh from findings, calculations,
   the scorecard or the code graph. A chart with no data behind it is not drawn.
7. **Group by what the reader compares, not by ID.** Findings are arranged by question, by option, by component or by
   step in a cause chain, whichever the kind calls for. IDs never set the order.
8. **Show a thing once.** No section repeats another; the appendix is where completeness lives.
9. **One voice.** "We" throughout; no "I".
10. **Progressive detail.** Summary, then the body, then the appendix (findings in full, sources, calculations, method,
    hashes), collapsed in the HTML report.

## What one real dossier showed

One build-versus-buy dossier produced in hands-on use was reviewed to find what makes the current output hard to read.
It is an illustration only: it is not kept in the repository, not a benchmark, and not a test fixture. The problems,
stated generally:

| # | What the reader met | Why it happens | What the report does instead |
|---|---|---|---|
| 1 | The title and the "Question" row are the whole multi-part question, several lines long | The heading is the question verbatim | A short title; the question once, in full, under "What we were asked" |
| 2 | "Questions answered: 0 of 8" although 58 findings answer them; every plan question "Still open" | A question counts as answered only when a finding's `question` text exactly matches the plan's text | Findings link to a question **ID** (Q1, Q2 …), checked when recorded; a finding with no valid question is refused |
| 3 | Plan questions numbered twice ("Q1: Q2: Which vendor…") and out of the order the person asked | The Researcher's own numbering is kept inside the text and the plan reorders them | Dridh numbers questions; the report keeps the person's order |
| 4 | The "how we reached the answer" flowchart has one node per finding, each drawn straight from the problem to the answer, and question nodes connected to nothing | Built from the broken question links, and drawn for every finding | One small diagram per question showing only the findings that decide it, or no diagram |
| 5 | A pie chart of finding classes | The only chart Dridh had data for | Charts about the subject (scores, costs, options, causes) |
| 6 | A 47-row source table whose "Why we can rely on it" column says only "Fetched from X on date", with duplicate rows and "owner unknown" for half | Reliability is not recorded; the table lists every capture | Sources grouped by type (vendor documentation, third-party data, standards, code), with a reliability tier, in the appendix; the body cites them in footnotes |
| 7 | 58 findings in one table ordered by ID, mixing options, prices, licences and legal points | No grouping data on findings | Findings grouped by the part of the answer they serve (an option, a criterion, a question) |
| 8 | Each finding in detail repeats "Verified: the captured source says this / Support: direct: the cited source states it" | Boilerplate printed per finding | Confidence expressed in the sentence; detail in the appendix only |
| 9 | Two sets of cost estimates for the same thing with different methods and different totals, both shown | Each calculation is independent; nothing groups or reconciles them | Calculations grouped as one estimate with named scenarios (low, mid, high); a superseded estimate is withdrawn like a finding |
| 10 | Seventeen calculation rows with formulas like `yrs*annual + (integ + run)*loaded` and inputs crammed in a cell | The record format is shown to the reader | A cost chart and one table of totals; formulas and inputs in the appendix |
| 11 | A scorecard of internal IDs (`build_l1`, `cost3y`) with ranges like 8.75–53.75 and ten sensitivity lines that all say the same leader | Dridh's scorecard data printed raw | Option and criterion labels; a range chart; one sentence on sensitivity, or a tornado chart when the leader changes |
| 12 | Unverified findings listed three times (in the classification table, "Needs your attention", and again in the notes) | Each section is generated separately | One "What we could not confirm" list, each item with who could confirm it |
| 13 | Forty-four search queries in the body | The discovery log is printed in full | Appendix only |
| 14 | Deliverables the person asked for (a design with pseudo-code and schemas, a corrections list for a document, a phased roadmap) appear only as scattered sentences inside findings | The dossier has no place for requested work products | **Deliverables** are first-class parts of the report, written by the Researcher, with each factual statement in them cited |
| 15 | Bare figures listed under a finding as "Numbers: …, read in an evidence record not in this dossier" | Numeric values carried without their context | Numbers appear in the sentence that uses them, cited |
| 16 | The answer and recommendations, the most useful parts, start after six sections | Fixed section order | Answer and recommendations first |

What the dossier did well, and the report keeps: a direct short answer with its condition, recommendations that are
concrete actions, an honest "what we do not know", and the person-confirmed scorecard computed by Dridh rather than the
model.

## The report: common parts

Every report has the same frame; the body depends on the kind of research.

```
Title                        short, proposed by the Researcher with the plan, editable by the person
Answer box                   the answer in 2-3 sentences · how sure (high / medium / low, with the one reason)
                             · what would change it
What to do                   the recommendations, as numbered actions, each with who and when if known
Key numbers                  3-6 headline figures, each cited (a cost range, a count, a measured value)
--- body: by kind of research (below) ---
Requested deliverables       one part per thing the person asked for, in their order
What we could not confirm    each open point once: what is unknown, why, who could settle it
What we were asked           the question verbatim, and the scope
Appendix (collapsed)         findings in full · sources by tier · calculations · method and searches · hashes
```

Rules the generator enforces:

- **One policy for every field.** Each string in the synthesis is checked by what it is:
  - **Facts** (the answer, why it is that sure, part paragraphs, option facts, risks, deliverables) must cite what
    they rest on, never an unverified or contested finding, and word an inference as a conclusion (principle 5).
  - **Judgements** (what would change the answer, actions, what reduces a risk, a deliverable marked as a proposal)
    may cite, never an unverified or contested finding.
  - **Open points** (and the reasons a part or a question is incomplete) may cite any recorded finding.
  - **Labels** (the title, who, when, a key number's label) cite nothing.

  A field not in the shape is refused, so nothing reaches the report unchecked.
- **Numbers are typed.** A number in any sentence must match a number *recorded* for what that sentence cites: a
  finding's `numbers`, a calculation's result or an estimate's scenarios. Each has a value and a unit. The currency
  (or %) and the period written beside the number must agree with the record, so "6000 USD a year [EST-001]" is
  refused when EST-001 records 6000 USD/month. A calculation's inputs are not its result. A bare number (a year, a
  version) may match what a finding's claim says.

  Key numbers name the record by `ref` (and `metric` when it has one), and the report shows the record's own value
  and unit. A number in the title must repeat one the report supports. The regular-expression reading of prose is a
  safeguard, not proof: what a number *means* is carried by the record it must match.
- **Question coverage is Dridh's reading of the records**, not a count of findings:

  | State | When |
  |---|---|
  | Answered | Verified or corroborated findings, and nothing below |
  | Partly answered | It rests only on inferred findings, or some of its findings are unconfirmed |
  | Contradicted | A contested finding, a `contradicts` link, or a recorded contradiction its findings cite |
  | Not answered | No verified, corroborated or inferred finding |
  | Blocked | Said by the writer, with why: a source was out of reach |

  The writer may report a question as answered less well (partial with what is missing; unanswered or blocked with
  why), never better. Every question not answered needs a coverage entry or an open point naming it. While one is not
  answered, the answer cannot be "high". "What we were asked" is a table of each question's state, findings and what
  is missing. The dossier's "Questions answered" uses the same reading.
- **Every required part appears.** The extra views (sensitivity, positioning, timeline, phases, a step-by-step
  sequence, and cost for a comparison) are left out when nothing is recorded for them. Every other part of the kind
  appears: written, drawn from records, or marked *Not applicable* or *Not available* with why. A part that is only
  partly covered says so above its content. A part with recorded data cannot be called empty.
- Unverified findings appear only under "What we could not confirm".
- A chart is drawn only from recorded data (see [Charts](#charts)).

## Formats by kind of research

Dridh has eight kinds of research. Each format below names the reader's question, the body's parts in order, and the
charts and tables that carry it.

### Build versus buy, and comparison

**The reader's question:** which option should we choose, on what conditions, and what would change the choice?

| Part | Content | Charts and tables |
|---|---|---|
| The options | One short card per option: what it is, verdict (fits / fits with conditions / does not fit / unknown), the one or two deciding facts, cost range | Option cards |
| How we compared | The criteria the person confirmed, each with one line on why it matters, and their weights | Weights as a bar chart |
| Option against criteria | A matrix: options as columns, criteria as rows; each cell a short phrase with a footnote, marked supported, assumed or missing | Evidence matrix (✓ / ~ / ✗ / ?) |
| Scores | Each option's score range, the leader, and how firm the lead is | **Range chart** (low–high bar per option); **tornado chart** when a weight change moves the leader, else one sentence |
| Cost | Each option's cost over the horizon, split into licence, build, integration and run, with low, mid and high | **Stacked bars** per option; **cumulative line** over years when the horizon is more than one year |
| Blockers and conditions | What rules an option out or must be true for it, per option | Table per option |
| Risks | Per option, with likelihood and what reduces it | Risk table |
| Phasing (build options) | Stages, what each adds, when to decide on the next | **Timeline** or **Gantt** |

### Codebase investigation

**The reader's question:** how does this part of the code work, and where would I change it?

| Part | Content | Charts and tables |
|---|---|---|
| Overview | What the area does, in a paragraph | — |
| Architecture | The components involved and how they connect | **Component diagram** from Code Reacher's graph |
| How it flows | The path through the code step by step, each step a file and function with a footnote | **Sequence diagram** or numbered walk-through |
| Where to change things | For each likely change: the place, what else it touches, tests that cover it | Table with code links |
| Surprises | Behaviour that differs from documentation or expectation | Callouts |

### Problem investigation

**The reader's question:** what causes this, how sure are we, and how do we fix it?

| Part | Content | Charts and tables |
|---|---|---|
| What happens | The symptom, when and how often | Timeline of observed events, when dated |
| Why it happens | The cause chain, from trigger to symptom, each link cited | **Cause chain** (flowchart), with rejected hypotheses shown struck through |
| Where | The code or configuration at fault | Code excerpt |
| Hypotheses tested | Each hypothesis and the evidence that kept or ruled it out | Table |
| How to fix | Options, with effort and risk | Table |
| How to confirm the fix | The test or observation that would show it worked | — |

### Technology assessment

**The reader's question:** should we adopt this technology, and what does it cost us to?

| Part | Content | Charts and tables |
|---|---|---|
| What it is | In a paragraph, for this project | — |
| Fit | Compatibility with the stack, licence, maintenance and community activity | **Fit matrix**; activity over time when recorded |
| Limitations | What it cannot do that we need | List |
| Cost of adoption | Learning, migration, running | Stacked bar |
| Alternatives | The closest alternatives, briefly | Comparison table |

### Feasibility study

**The reader's question:** can we do this, what will it take, and what is the smallest next step?

| Part | Content | Charts and tables |
|---|---|---|
| Verdict | Feasible / feasible with conditions / not feasible | Answer box |
| What it takes | Effort and dependencies | **Dependency diagram**; effort as low-mid-high bars |
| Risks and unknowns | Each with impact and what would retire it | **Risk matrix** (likelihood × impact quadrant) |
| Cost assumptions | The inputs and their sources | Table |
| Smallest next step | A step that retires the largest unknown | — |

### Market research

**The reader's question:** how big is the opportunity, for whom, and how sure are the numbers?

| Part | Content | Charts and tables |
|---|---|---|
| Segments | Who the market is, by segment | **Segment bar chart** |
| Size and growth | Estimates with ranges and the assumptions behind them | Range bars; growth line with low-mid-high |
| Demand signals | What shows demand, by strength | Table |

### Competitive analysis

**The reader's question:** who else does this, how do they differ, and where is the gap?

| Part | Content | Charts and tables |
|---|---|---|
| Landscape | Who the competitors are, by segment | **Positioning chart** (a quadrant on two confirmed axes) |
| Who does what | Capabilities by competitor | Feature matrix |
| Gaps | What no one does well | List with citations |

## Charts

Every chart is generated by Dridh from recorded data. The Markdown report uses Mermaid where it has a fitting chart; the
HTML report (desktop reader and export) renders the same data as SVG, which also covers the charts Mermaid lacks.

| Chart | Data it is built from | Mermaid | Used by |
|---|---|---|---|
| Weights bar | Confirmed comparison | `xychart-beta` | Comparison, build versus buy |
| Evidence matrix | Comparison cells | Table | Comparison, build versus buy |
| Score ranges (low–high per option) | Scorecard | `xychart-beta`, two bars per option, and a text range bar in the table | Comparison, build versus buy |
| Sensitivity (tornado) | Scorecard sensitivity: the leader's lead when each weight moves 10 points | `xychart-beta horizontal` | Comparison, build versus buy |
| Mid estimates | Current estimates | `xychart-beta` | Every kind with estimates |
| What an estimate is made of | An estimate's `parts` | `pie` | Every kind with estimates |
| Cost year by year and in total | An estimate's `years` | `xychart-beta`, bars and a line | Every kind with estimates |
| Timeline | `research.events`: dated events, each citing a finding that states the year | `timeline` | Problem, technology, market, competitive, comparison |
| Gantt and what each phase waits for | `research.phases` | `gantt` and `flowchart` | Feasibility, technology, comparison, build versus buy |
| Positioning, risk matrix | `research.positions`: items on two named axes, each citing findings | `quadrantChart` | Comparison, technology, feasibility, market, competitive |
| Component diagram | Findings tagged with a component, and links between them | `flowchart` | Codebase |
| Sequence | `research.walkthrough`: who calls whom, step by step | `sequenceDiagram` | Codebase, problem |
| Cause chain | Findings linked as cause and effect | `flowchart` | Problem |

A chart appears only when its records exist; nothing is drawn from the model's text. Under each chart the report lists
the findings or calculations it rests on, as footnotes, so every point is checkable.

**Where they are drawn.** The desktop app draws every Mermaid chart with its own Markdown renderer. The terminal panel
draws them as text (`dridh/ui/mermaid.py` and `mermaid_charts.py`): flowcharts, sequence and data-model diagrams, bar
and line charts (with negative values for the sensitivity chart), pies, timelines, Gantt charts and quadrant charts.
Anything else stays as its Mermaid source. The report file keeps the Mermaid source, which GitHub also draws.

## What Dridh needs to record for this

The report can only be as good as the structure behind it. These changes to what the Researcher records make the
formats possible:

1. **Question IDs.** Plan questions get IDs assigned by Dridh; a finding names one (`question: "Q3"`), checked when
   recorded. Fixes "0 of 8 answered".
2. **What a finding is about.** Optional tags on a finding: the option, the criterion, the component, or the step in a
   cause chain it concerns. These drive grouping and the matrices.
3. **Links between findings.** "Causes", "contradicts", "supersedes", so the cause chain and conflicts can be drawn.
4. **Estimates with scenarios.** A calculation group (one metric, low, mid and high, the same formula) instead of loose
   calculations, and the ability to withdraw a superseded estimate.
5. **Requested deliverables.** The plan lists what the person asked for (a design, a list of corrections, a roadmap, a
   schema); the Researcher writes each as a deliverable section. Factual statements in it carry footnotes, and Dridh
   checks them like any other claim. Design content that is the Researcher's own proposal is marked as a proposal.
6. **Source tiers.** Each capture records what kind of source it is (the owner's documentation, a standard or
   regulator, third-party data, a forum, code) so sources can be grouped and weighed.
7. **A title.** Proposed with the plan, editable by the person.

## How it fits the decision

As proposed in [Research gaps](RESEARCH-GAPS.md):

- The report is written by a separate report agent (owner's decision) that sees only the recorded dossier at one
  revision: it cannot add anything that was not recorded. Dridh stores what it writes and composes the report from it
  the same way every time.
- The report is generated from one dossier revision and records that revision's hash.
- The person reads the report and decides on the dossier; approval binds both hashes (owner's decision).
- Request changes can target the report (wording, emphasis) without new research, or the dossier (the facts).

## Testing

Each format is tested with small synthetic dossiers written for the tests, one per kind, covering the rules above:
footnotes resolve, numbers match their records in unit and period, every field is checked by what it is, question
coverage cannot be raised, required parts always appear, unverified findings appear only in "What we could not
confirm", and charts are drawn only from recorded data. No dossier from real use, including the one reviewed above, is used as a
fixture or benchmark.
