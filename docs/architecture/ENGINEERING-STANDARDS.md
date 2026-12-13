# Engineering standards: what Dridh enforces, measures and leaves to review

Dridh supports good design. This is what it can actually check, kept apart in three groups because they carry
different weight. Nothing here claims more than it proves.

- **Enforced**: a story fails, and the Executor repairs it within the existing attempts.
- **Measured**: a warning that holds automatic release; a person decides.
- **Reviewed**: advisory only, by a person and (optionally) Jev; it never passes or fails anything.

A Technical Design written with an older template (before Standards 2.4.0) defines none of the rules. Then every
check that needs them reports **"not defined in the design"**: never a pass, and never a block.

## The design states the rules (Standards 2.4.0)

The approved Technical Design carries these sections, with stable IDs: layers (`LAY-NN`), architecture rules
(`AR-NN`, allowed or forbidden), bounded contexts (`BC-NN`) with their public contracts, aggregates (`AGG-NN`) and
invariants (`INV-NN`), interfaces (`IF-NN`) with their contract test suites, a glossary, and engineering standards.
Each `CMP-NN` belongs to one layer and one context. A dependency between contexts goes only through the target
context's contract.

The Designer checks the rules against each other and the design's own components: every component placed once, every
rule naming existing components and layers, allowed edges not pointing outward without a reasoned exception, every
invariant owned by exactly one aggregate, every interface naming its suite. An inconsistent design is refused before a
person approves it.

The Planner's reuse assessment per story is required whatever the design's version: it is a planning output (what
Code Reacher already has), not a design rule, so a feature whose design predates 2.4.0 still gets one per story. A
missing assessment goes back to the Planner's worker through the repair path with a clear message.

## What each group checks

### Enforced (a story fails)

| Check | Rule | Where |
|---|---|---|
| Architecture | A dependency edge breaks a forbidden `AR-NN`, points outward in the layer order without an exception, or reaches another context without its contract | Executor, and feature-wide in delivery |
| Duplicates | Near-identical code at or above `duplicate_blocking`, unless the Executor justified it | Executor, and feature-wide in delivery |
| Invariants | Every `INV-NN` assigned to the story is proven by a passing test whose name contains it | Executor |
| Interface contracts | Every `IF-NN` implementation passes its contract test, named for the interface and the implementation | Executor |

Dependencies are found by parsing the story's changed files with Code Reacher's own extractors, in memory: the shared
index is never written while stories run in parallel. An edge that cannot be resolved is a warning, never a silent
pass. Existing duplication the story did not touch is ignored.

### Measured (a warning; a person decides)

Function length, class size and method count, methods per interface, and outgoing calls per entity, for the entities
the story added or changed. Likely duplicates between `duplicate_warning` and `duplicate_blocking`. These join the
test-quality warnings and hold automatic release.

### Reviewed (never pass or fail)

Possible semantic duplication (the same idea written differently), open/closed design, naming, and whether the domain
model is right. A person decides; Jev may advise and hold work for a person, never pass or fail it.

Jev's advisory review of a feature asks a few typed questions about the integrated diff (are two spans the same
idea; does an area hide a design concern), at most eight, each with the path it is about. Its answers are kept with the
feature-wide findings: a raised concern makes the delivery review a warning, not a failure. If Jev is not configured
or does not answer, delivery continues and says so. Jev can never accept a finding.

## IDs

`LAY-NN` layer · `AR-NN` architecture rule · `BC-NN` bounded context · `AGG-NN` aggregate · `INV-NN` invariant ·
`IF-NN` interface · `ENG-<10 hex>` a finding (stable: the same check on the same code gives the same ID).

## Thresholds and where they come from

Defaults live in the `standards:` section of `dridh.yaml`:

```yaml
standards:
  style: mixed                 # object_oriented, functional or mixed
  duplicate_blocking: 0.95     # token similarity that fails a story
  duplicate_warning: 0.90      # below it, nothing is reported
  max_function_lines: 80
  max_class_lines: 400
  max_methods_per_class: 15
  max_methods_per_interface: 10
  max_outgoing_calls: 25
```

A design may override one in its Engineering Standards table, with a reason. The panels show each value in force and
where it comes from; they never edit it.

## Accepting an exception

A person may accept one finding, with a reason, a scope and an expiry:

```bash
dridh quality accept ENG-1a2b3c4d5e --reviewer "Your Name" --reason "..." --scope feature --expires 2027-01-31
```

It shows what is being accepted and asks for the exact typed confirmation. The exception is an `EXCEPTION_APPROVAL`
human decision: the reviewer name is attribution, not an authenticated identity.

What an exception covers, exactly:

- **Architecture findings** are identified by the source component, the target component and the relation type. One
  accepted forbidden import therefore covers every later dependency of that kind between those two components, not a
  single line. Accept narrowly, with a short expiry.
- **Duplicate findings** are identified by the new span and the existing symbol it matches; moving the code does not
  change the ID.
- **Invariant and interface findings** are identified by the ID and (for an interface) the implementation.

An interface contract is proven by **one** passing test whose name carries both the interface ID and the
implementation (`IF-01` and `CMP-02`), not by two separate tests that each mention one. The Executor and Jev can never
record one, and it is refused in an agent session or without a terminal. `dridh quality findings` lists the recorded
findings; `dridh quality exceptions` lists the exceptions and whether each is still in force. After the expiry the
finding is a failure again.

## Where you see it

The story card in both panels groups its checks as **Enforced**, **Measured** and **Reviewed**, one line per check
with its state and the first finding: `passed`, `failed` (file:line, the rule or ID, what it matched), `warning`,
`not defined in the design` or `not run yet`. At most three findings appear per check, with "n more" in the lot's
detail view. The card also shows the story's reuse decision (`reuse`, `extend` or `create`, the existing symbol and
location, the reason), with a `create` beside a strong match marked. The delivery review shows the feature-wide
findings, blocking first, and the rules in force are a read-only view from the story detail and the feature overview.

## What Dridh does not check

It does not decide whether the domain model is right, whether a name is good, whether a design is open for extension,
or whether two differently-written pieces mean the same thing. It does not prove that an excerpt fully supports a
claim, that a test is meaningful beyond its assertions, or that an invariant statement is the right invariant. A
mechanical pass is not a proof of quality: a person reviews.
