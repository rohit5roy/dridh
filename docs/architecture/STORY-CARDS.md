# Story cards: the approved contract, its records and file ownership

The Executor builds a story from its card alone. It cannot read the use cases or the technical design, so everything it
must honour has to be on the card. Python supplies the facts and checks the card; the Planner's indexer worker only
proposes it.

## The approved contract

The approved technical design's traceability table (Table 13) names the API and event references for each use case,
flow and component, for example `place_hold(member_id, item_id, today) -> None; holds_for(item_id) -> list[str]`.
Each reference is imported whole: the cell is split on `;`, and every part keeps its name, parameters and return type.

When the Executor receives a story, Python attaches `approved_contract`:

- the references of the story's flows, plus those of its use cases that name no flow;
- only the story's own component's references, when it has any (otherwise all of them, since a story may call an API
  another component provides);
- copied verbatim, in document order, without duplicates;
- read from the technical design revision the plan was approved against, not the latest one.

The Executor's prompt shows them under "Approved contract for this story": the names and parameters must be implemented
exactly, and the contract wins over a todo or acceptance criterion that disagrees. An infrastructure story, and a plan
whose design revision is not stored, gets no contract section and runs as before.

## Records the contract names have fields

A contract the Executor cannot build from is no contract. The technical design is rejected (`TDD_RECORD_WITHOUT_FIELDS`)
when it names a record without saying what the record holds:

- each entity of an `erDiagram` must list its attributes (`HOLD { string member_id }`);
- each capitalised type an approved API reference takes or returns, such as `Hold` in `place_hold(member_id) -> Hold`
  or `list[Hold]`, must be defined in the design: an `erDiagram` entity with attributes, a table with a `Record`,
  `Entity` or `Type` column that has a row for it, a heading naming it with fields under it, or a schema or class in a
  code block. Language and library types (`Optional`, `UUID`, `Date`, `String`, ...) are not records.

The Data Model section must define fields (an `erDiagram` with attributes, a table, a schema or a `field: type` list) or
say `N/A` or `OPEN` with the reason (`TDD_DATA_MODEL_NO_FIELDS`); "an orders table with one row per order" alone is
refused. The Designer runs the same check on its generator's proposal, so a miss goes back to the worker through the
repair loop before any document is written.

## Cards may not contradict the contract

When the indexer proposes the stories, a card whose title, description, todos, acceptance criteria or definition of
done mentions an approved name with different parameters is rejected, for example `renew(member_id, item_id, today)`
when the design says `renew(item_id, today)`. The error names the story, the text found and the approved signature, and
goes back to the worker through the usual repair loop.

Parameter names are compared in order. Whitespace, type annotations, defaults, return types, `self`/`cls`/`this` and
Python's `*` and `/` markers are ignored, and so is a parameter's type written before its name (`String itemId`). A
mention without parentheses is not compared, and neither is an example call that passes values
(`renew("B1", date(2026, 1, 1))`).

## File ownership is a path

A story may change only the files its `file_ownership` covers. Each entry must be a plain project-relative path,
directory or glob: letters, digits and `. _ - / * ? [ ] @ +` only, with no spaces, parentheses, commas or notes, and no
leading `/`, drive letter or `..`. An entry such as `lendlib/library.py (hold methods only)` is rejected: ownership is per
file, so a story limited to part of a file lists the file's path and says which part in its todos or definition of done.

Enforcement and the parallel-safety check read entries the same way. A path owns itself and, for a directory,
everything under it. A glob matches with `**` across directories and `*` and `?` within one; other characters are
literal, so `app/[id]/page.tsx` owns that file. For deciding which stories may run in parallel, a glob counts as its
literal base directory, which can only report more overlap, never less.

## The reuse assessment and the engineering rules

A story card carries a reuse assessment made before its todos were written (required whatever the design's Standards version: it is a planning output, independent of the design): the capability searched for in Code
Reacher, the existing symbol and location, the decision (`reuse`, `extend` or `create`), the reason and any related
stories. A `create` beside a strongly matching symbol is marked for attention, and it needs a reason. The card also
carries its component's layer and bounded context, the allowed and forbidden dependency rules that touch it, and the
contracts it may use, so the Executor sees the rules it is checked against without reading the design.

## Mocks, and the WireMock exception

A story fails when its diff adds a mock, stub or fake of the system under test or its dependencies. Only added code
counts: comment lines, block comments and docstring text that mention a mock are not findings. `monkeypatch` may change
the environment or the directory (`setenv`, `delenv`, `chdir`); patching code (`setattr`) still fails.

WireMock is allowed only by an approved Table 15 phase with `WIREMOCK_EXCEPTION` that covers the story's component or
use cases, names the same dependency in its `dependency:` item, and whose `expires:` date has not passed. The exception
approves that dependency for the whole file: its import, server setup and stubs all pass when the file names the
dependency anywhere (context or added lines). The story's evidence names the exception (test phase, dependency,
expiry). An expired or missing exception fails the story as any other mock does.
