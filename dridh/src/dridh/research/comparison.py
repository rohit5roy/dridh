"""Comparing options, from wide to narrow.

1. **Wide**: every candidate that is found is written down; there is no most. It ends when two searches in a row bring no new name.
2. **Sorted**: when there are many, the strong model marks each by its name and line, and picks the best twenty. The others are "not looked at closely", never "ruled out".
3. **Must-haves**: each of the best is in or out, with the reason and the finding that proves it. When fewer than two are in, the next ten follow.
4. **Short list**: the few that fit the person's case best, with why.
5. **Deep**: for each of them, one cell per criterion: a proven value, or why it is missing.
6. **Scores**: computed here, never by an agent, from the weights the person saw when they started the research.

A missing value is never guessed: it counts from worst to best in the option's range. Currencies are never converted.
"""

from __future__ import annotations

import json
import re
import sqlite3
from decimal import Decimal
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.research import question as questions
from dridh.research.calculator import parse_unit, parse_value
from dridh.state.store import utc_now

SENSITIVITY_POINTS = Decimal(10)
_UNSEEN = re.compile(r"\b(?:not|never) (?:yet )?(?:been )?(?:evaluated|assessed|examined|investigated|looked (?:at|into)|checked)\b|\bout of (?:the )?scope\b", re.IGNORECASE)
_NOT_SEEN = re.compile(r"\b(?:not|never|cannot|no|without|only)\b[^.;]{0,80}\b(?:documented|proven|evidenced|found|shown|stated|mentioned|confirm(?:ed)?|verif(?:y|ied|iable)|described|listed)\b"
                       r"|\bdoes not (?:mention|document|show|describe|say|evidence|state)\b", re.IGNORECASE)
_STEPS = re.compile(r"\bQ\d+(?!-F)\b|\bslots?\b|\b(?:returns?|back|added|moved) to the short[- ]list\b|\b(?:has |was )?replaced? by\b.{0,40}\bshort[- ]list\b", re.IGNORECASE)
_COMMON = frozenset({"queue", "job", "jobs", "task", "tasks", "the", "simple", "python", "module", "app", "tool", "open", "source"})
REVIEWER = "agent:dridh/reviewer"
SHORT_LIST = 5  # options that are looked at closely; more would make every one of them shallow
BEST, MORE, ENOUGH = 20, 10, 2  # options that are looked into; how many follow when fewer than ENOUGH of them meet every must-have
FITTING = 40  # options that do what the person asks for: then enough are known, and collecting ends
GROUP = 15  # new options that are looked at together, each by what its own page says
FROM_ONE_PLACE = 5  # names taken from one search or one list
SORT_PAGE = 100  # options in one answer to who sorts them
_OWN = re.compile(r"\b(?:ourselves|in-house|our own|self-built)\b", re.IGNORECASE)
# Shown beside each option of the short list, with its source or "not known". No points: the person saw the weights at the start and these are not among them.
ESTABLISHED = {"since": "Since when it exists", "maintainers": "Who maintains it, and how many", "users": "Who uses it"}
QUIET_SEARCHES = 2  # searches in a row that bring no new name: the wide search is done
# Criteria a plan can start from: it may name one (``template``) and change any field.
TEMPLATES: dict[str, dict[str, Any]] = {
    "price": {"kind": "numeric", "direction": "lower", "definition": "The price at the stated volume",
              "evidence": "a published price list or a quote; 'on request' is MISSING"},
    "licence": {"kind": "categorical", "direction": "higher", "mapping": {"permissive": "1", "copyleft": "0.5", "proprietary": "0.5", "none": "0"},
                "definition": "The licence terms for using it", "evidence": "the licence file or terms page"},
    "maintenance": {"kind": "categorical", "direction": "higher", "mapping": {"active": "1", "slowing": "0.5", "stale": "0"},
                    "definition": "Whether it is actively maintained", "evidence": "release history or repository activity"},
    "integration_effort": {"kind": "numeric", "direction": "lower", "unit": "person_day",
                           "definition": "Effort to integrate with our system", "evidence": "code findings or a confirmed estimate"},
    "data_location": {"kind": "categorical", "direction": "higher", "mapping": {"our_region": "1", "configurable": "0.75", "elsewhere": "0"},
                      "definition": "Where the data is stored and processed", "evidence": "documentation or the contract"},
    "lock_in": {"kind": "categorical", "direction": "higher", "mapping": {"low": "1", "medium": "0.5", "high": "0"},
                "definition": "How hard it is to leave", "evidence": "export formats, contract terms, open standards"},
}


def _error(message: str, *details: str, code: ErrorCode = ErrorCode.VALIDATION_FAILED, recovery: str | None = None) -> DridhError:
    return DridhError(code, message, details=details, recovery=recovery)


def rules(connection: sqlite3.Connection, session_id: str) -> tuple[int, int, int]:
    """(options that are looked into, how many follow when too few fit, finalists). A research that began before the funnel keeps its numbers."""
    from dridh.research import plan

    return (10, 5, 3) if plan.funnel(connection, session_id) else (BEST, MORE, SHORT_LIST)


def with_template(criterion: dict[str, Any]) -> dict[str, Any]:
    name = criterion.pop("template", None)
    if name is None:
        return criterion
    return {"id": name, "name": str(name).replace("_", " "), **TEMPLATES.get(str(name), {}), **criterion}


def check_criterion(criterion: dict[str, Any]) -> None:
    if criterion.get("direction") not in ("higher", "lower"):
        raise _error("Each criterion says whether higher or lower is better.", str(criterion.get("id")))
    if criterion.get("kind") not in ("numeric", "categorical"):
        raise _error("Each criterion is numeric or categorical.", str(criterion.get("id")))
    if not str(criterion.get("definition", "")).strip() or not str(criterion.get("evidence", "")).strip():
        raise _error("Each criterion has a definition and says what counts as evidence for it.", str(criterion.get("id")))
    if criterion["kind"] == "numeric":
        try:
            parse_unit(str(criterion.get("unit", "")))
        except DridhError as wrong:
            raise _error(wrong.message, str(criterion.get("id")), *wrong.details, "for example percent, INR/month or USD") from None
        bounds = criterion.get("bounds")
        if bounds is not None:
            low, high = parse_value(bounds)
            if low == high:
                raise _error("Fixed bounds must differ.", str(criterion["id"]))
    else:
        mapping = criterion.get("mapping")
        if not isinstance(mapping, dict) or not mapping or not all(0 <= Decimal(str(v)) <= 1 for v in mapping.values()):
            raise _error("A categorical criterion maps each answer to a score from 0 to 1.", str(criterion["id"]))


# ------------------------------------------------------------------------------------------------ candidates


def key_of(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")[:60]


_STANDS = "NOT EXISTS (SELECT 1 FROM research_finding_withdrawal w WHERE w.session_id=t.session_id AND w.finding_id=t.finding)"  # what rested on a withdrawn finding is open again


def candidates(connection: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    """Every option found, with where it stands: ``new`` (to look into), ``out``, ``in`` or ``short``; and, once they were sorted, ``later`` (others fit better, by name
    and description) or ``other`` (something else altogether) for those nobody looks into."""
    stands = {r["key"]: r for r in connection.execute(f"SELECT * FROM research_candidate_verdict t WHERE session_id=? AND {_STANDS} ORDER BY id", (session_id,))}
    listed = [{"key": r["key"], "name": r["name"], "url": r["url"], "line": r["line"], "found_in": r["found_in"], "recorded_at": r["recorded_at"],
             "stage": stands[r["key"]]["stage"] if r["key"] in stands else "new", "why": stands[r["key"]]["why"] if r["key"] in stands else "",
             "finding": stands[r["key"]]["finding"] if r["key"] in stands else ""}
            for r in connection.execute("SELECT * FROM research_candidate WHERE session_id=? ORDER BY recorded_at, key", (session_id,))]
    marks, best = _marks(connection, session_id)
    from dridh.research import plan

    if marks and plan.funnel(connection, session_id):
        for option in listed:
            if option["stage"] == "new" and marks.get(option["key"]) == 0:
                option["stage"] = "other"
    if best:
        chosen = _chosen(listed, marks, best, rules(connection, session_id))
        for option in listed:
            if option["stage"] == "new" and option["key"] in marks and option["key"] not in chosen:
                option["stage"] = "later" if marks[option["key"]] else "other"
    return listed


# ------------------------------------------------------------------------------------------------ sorting many options


def _marks(connection: sqlite3.Connection, session_id: str) -> tuple[dict[str, int], list[str]]:
    """How well each option seems to fit (0: something else altogether), and the best ones, best first; empty until the sorting is finished."""
    marks: dict[str, int] = {}
    best: list[str] = []
    for row in connection.execute("SELECT detail_json FROM research_session_event WHERE session_id=? AND event='sorted' ORDER BY id", (session_id,)):
        said = json.loads(row[0])
        marks.update(said.get("marks") or {})
        best = said.get("best") or best
    return marks, best


def _chosen(listed: list[dict[str, Any]], marks: dict[str, int], best: list[str], numbers: tuple[int, int, int]) -> set[str]:
    stages = {c["key"]: c["stage"] for c in listed}
    order = [*best, *sorted((c["key"] for c in listed if marks.get(c["key"]) and c["key"] not in best), key=lambda k: -marks[k])]
    inside, number = sum(stage in ("in", "short") for stage in stages.values()), numbers[0]
    while inside < ENOUGH and number < len(order) and not any(stages.get(k) == "new" for k in order[:number]):
        number += numbers[1]
    return set(order[:number])


def to_sort(connection: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    """The options nobody placed yet, each with its number; empty when so few are undecided that all of them are looked into."""
    marks, _ = _marks(connection, session_id)
    left = [{"number": n, **c} for n, c in enumerate(candidates(connection, session_id), start=1) if c["stage"] != "out" and c["key"] not in marks]
    from dridh.research import plan

    if plan.funnel(connection, session_id):  # each was marked at the door: only the best ones are still to be chosen
        undecided = [{"number": n, **c} for n, c in enumerate(candidates(connection, session_id), start=1) if c["stage"] == "new"]
        return undecided if len(undecided) > rules(connection, session_id)[0] and not _marks(connection, session_id)[1] else []
    return left if sum(c["stage"] == "new" for c in left) > BEST else []


def not_seen(connection: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    """The options nobody has looked at yet to see whether they do what the person asks for (funnel)."""
    from dridh.research import plan

    if not plan.funnel(connection, session_id):
        return []
    marks, _ = _marks(connection, session_id)
    return [c for c in candidates(connection, session_id) if c["stage"] == "new" and c["key"] not in marks]


def fitting(connection: sqlite3.Connection, session_id: str) -> int:
    return sum(c["stage"] != "other" for c in candidates(connection, session_id))


def seen_at_the_door(connection: sqlite3.Connection, session_id: str, name: str, page: str, note: str) -> None:
    """What Dridh found when it opened the option's own page. That none was found decides nothing: whoever looks at the new names is told, and judges."""
    from dridh.research import sessions

    sessions._event(connection, session_id, "door", "dridh", detail={"key": key_of(name), "page": page, "note": note})


def _doors(connection: sqlite3.Connection, workspace: Any, session_id: str) -> dict[str, str]:
    """What each option's own page says of it, in short."""
    from dridh.research import evidence

    out = {}
    for row in connection.execute("SELECT detail_json FROM research_session_event WHERE session_id=? AND event='door' ORDER BY id", (session_id,)):
        seen = json.loads(row[0])
        out[seen["key"]] = seen["note"] if not seen["page"] else " ".join(evidence.get(connection, workspace, seen["page"], with_text=True)["text"].split())[:500]
    return out


def how_it_goes(connection: sqlite3.Connection, session_id: str) -> str:
    """For whoever collects: how many of the names so far are options at all, and when to turn round."""
    marks, _ = _marks(connection, session_id)
    listed = candidates(connection, session_id)
    seen = [c for c in listed if c["key"] in marks]
    wrong = [c["name"] for c in seen[-GROUP:] if marks[c["key"]] == 0]
    said = f"{sum(marks[c['key']] > 0 for c in seen)} fit, {sum(marks[c['key']] == 0 for c in seen)} are something else, {len(listed) - len(seen)} not looked at yet."
    if len(wrong) * 2 > min(GROUP, len(seen)) and len(seen) >= 4:
        said += f" Most of the last ones are something else ({', '.join(wrong[:4])}): look in another kind of place, for what the plan calls an option."
    return said

def sort(connection: sqlite3.Connection, workspace: Any, session_id: str, task_id: int, *, choose: bool = True, marks: dict[str, Any] | None = None, best: list[int] | None = None) -> dict[str, Any]:
    """``research.sort``: the marks of a page of options, and at the end the best of all. Each answer has what comes next."""
    from dridh.research import plan, sessions

    listed, before = candidates(connection, session_id), _marks(connection, session_id)[0]
    if wrong := [n for n in marks or {} if not n.isdigit() or not 1 <= int(n) <= len(listed)]:
        raise _error("There are no options with these numbers.", ", ".join(wrong[:20]), f"1 to {len(listed)}")
    if marks:
        sessions._event(connection, session_id, "sorted", "agent:dridh/reviewer", detail={"task": task_id, "marks": {
            (option := listed[int(n) - 1])["key"]: max(int(mark), int(_named_by_person(connection, session_id, option))) for n, mark in marks.items()}})
    given, _ = _marks(connection, session_id)
    open_ones = [(n, c) for n, c in enumerate(listed, start=1) if c["stage"] != "out"]
    if left := [(n, c) for n, c in open_ones if c["key"] not in given]:
        body = plan.current(connection, session_id) or {}
        must, doors = body.get("must_haves") or [], _doors(connection, workspace, session_id) if plan.funnel(connection, session_id) else {}
        if doors:
            left = [(n, {**c, "line": f"{c['line']} | Its own page: {doors.get(c['key'], 'not opened')}"}) for n, c in left[:GROUP]] + left[GROUP:]
        width, page = (700, GROUP) if doors else (160, SORT_PAGE)
        return {**({"an_option_is": body["options_are"]} if body.get("options_are") else {}),"done": False, **({} if before or marks else {"the_person_asked": sessions.words(connection, session_id)["question"]["words"][:6000]}), "options": "\n".join(f"{n}. {c['name']}: {c['line'][:width] or 'nothing is said about it'}" for n, c in left[:page]), "still_to_place": len(left),
                "must_haves": [m["text"] for m in must], "next": "Mark every one of these with research.sort {marks: {\"number\": mark}}: 0 when it is something else altogether, is at another level than an_option_is (a single product or provider when it names approaches, or an approach when it names products), does not do what the "
                "person asks for, or plainly misses a must-have; else 1 to 10, how well it seems to fit their must-haves and their case. Judge by the name, the line and what you know. The next page follows."}
    if not choose:
        return {"done": True, "next": "All are placed. End your turn."}
    at_most = rules(connection, session_id)[0]
    fitting = sorted(((n, c) for n, c in open_ones if given[c["key"]]), key=lambda item: (not _named_by_person(connection, session_id, item[1]), -given[item[1]["key"]]))
    many = min(at_most, len(fitting))
    if not many:
        raise _error("Every option is marked as something else, so nothing would be left to compare.", recovery="Mark those that come closest again, from 1 to 10.")
    if not best and many == len(fitting):
        best = [n for n, _ in fitting]
    if not best:
        return {"done": False, "seem_to_fit_best": "\n".join(f"{n}. {c['name']} ({given[c['key']]}): {c['line'][:160]}" for n, c in fitting[:2 * at_most]),
                "next": f"All are placed. Now choose the {many} that are looked into, best first: research.sort {{best: [numbers]}}. Not several of the same kind when that would leave out another way "
                        "to solve it. Options that the person named come first anyway."}
    known = {n: c for n, c in fitting}
    if len(set(best)) != many or (wrong := [str(n) for n in best if n not in known]):
        raise _error(f"Choose exactly {many} different ones among those that seem to fit.", *([f"not among them: {', '.join(wrong)}"] if set(best) - set(known) else []))
    first = [c["key"] for _, c in fitting if _named_by_person(connection, session_id, c)]
    finish_sort(connection, session_id, task_id, [*first, *(known[n]["key"] for n in best if known[n]["key"] not in first)][:at_most])
    return {"done": True, "looked_into": many, "not_looked_into": len(open_ones) - many, "next": "The options are sorted. End your turn."}


def finish_sort(connection: sqlite3.Connection, session_id: str, task_id: int, best: list[str] | None = None) -> None:
    """Keep the best ones. Without ``best`` (who sorted them did not come to an end): by the marks there are; what nobody placed comes last."""
    from dridh.research import sessions

    marks, extra = _marks(connection, session_id)[0], {}
    listed = candidates(connection, session_id)
    if best is None:
        open_ones = [c for c in listed if c["stage"] != "out"]
        extra = {c["key"]: 1 for c in open_ones if c["key"] not in marks}
        marks = {**marks, **extra}
        ranked = sorted((c for c in open_ones if marks[c["key"]]), key=lambda c: (not _named_by_person(connection, session_id, c), -marks[c["key"]]))
        best = [c["key"] for c in ranked or open_ones][:rules(connection, session_id)[0]]
    sessions._event(connection, session_id, "sorted", "dridh", detail={"task": task_id, "marks": extra, "best": best})
    best_set = set(best)
    deferred = [c["name"] for c in listed if c["stage"] == "new" and marks.get(c["key"], 0) > 0 and c["key"] not in best_set]
    excluded = [c["name"] for c in listed if c["stage"] in ("new", "other") and marks.get(c["key"]) == 0]
    if deferred or excluded:
        sessions._event(connection, session_id, "sort_summary", "dridh", detail={"task": task_id, "kept": len(best_set), "deferred": deferred[:40], "excluded": excluded[:40]})


def is_ours(name: str) -> bool:
    """Building it ourselves: an option without a page."""
    return bool(_OWN.search(name))


def _named_by_person(connection: sqlite3.Connection, session_id: str, option: dict[str, Any]) -> bool:
    """What the person named themselves, and building it ourselves, is always looked into."""
    from dridh.research import trust

    if not option["url"] and _OWN.search(option["name"]):
        return True
    said = " ".join(r[0] for r in connection.execute("SELECT words FROM research_words WHERE session_id=?", (session_id,)))
    return trust.named(option["name"], said) >= 0


def add_candidate(connection: sqlite3.Connection, session_id: str, *, name: str, url: str = "", line: str = "", found_in: str = "", actor: str) -> dict[str, Any]:
    name = questions.flat(name)
    if not name:
        raise _error("A candidate has a name.")
    known = connection.execute("SELECT name FROM research_candidate WHERE session_id=? AND key=?", (session_id, key_of(name))).fetchone()
    if known is not None:
        return {"candidate": known["name"], "new": False, "next": "It is on the list already."}
    connection.execute("INSERT INTO research_candidate (session_id, key, name, url, line, found_in, recorded_by, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       (session_id, key_of(name), name, questions.flat(url), questions.flat(line)[:300], found_in, actor, utc_now()))
    return {"candidate": name, "new": True, "candidates": connection.execute("SELECT COUNT(*) FROM research_candidate WHERE session_id=?", (session_id,)).fetchone()[0]}


def names_it(finding: dict[str, Any], name: str) -> bool:
    called = [w for w in re.split(r"[^a-z0-9]+", name.casefold()) if len(w) > 1 and w not in _COMMON]
    said = json.dumps(finding, default=str).casefold()
    return not called or any(w in said for w in called)


def about_it(connection: sqlite3.Connection, session_id: str, finding: str, name: str) -> None:
    """Refuse a finding that never names the option it is used for. An option without a page of its own (building it ourselves) is not checked."""
    from dridh.research.findings import get_finding

    page = connection.execute("SELECT url FROM research_candidate WHERE session_id=? AND key=?", (session_id, key_of(name))).fetchone()
    if page and page[0] and not names_it(get_finding(connection, session_id, finding), name):
        raise _error(f"{finding} says nothing about {name}.", recovery=f"Record a finding about {name} itself.")


_EXEMPLAR = re.compile(r"\b(?:exemplar|proxy|stand[- ]in|scored using|modeled? (?:on|using|via)|representative provider|single-provider exemplar|same (?:thing )?as)\b", re.IGNORECASE)


def _check_not_exemplar(connection: sqlite3.Connection, session_id: str, option_key: str, option_name: str, text: str, finding_id: str = "") -> None:
    """Prevent scoring an approach/path alongside a specific provider it uses as its exemplar (D51)."""
    from dridh.research.findings import get_finding

    combined = text
    if finding_id:
        f = get_finding(connection, session_id, finding_id)
        combined = " ".join(x for x in (text, f.get("claim") or "", f.get("proves") or "", f.get("notes") or "", f.get("reasoning") or "") if x)
    if not _EXEMPLAR.search(combined):
        return
    for other in short_list(connection, session_id):
        if other["key"] != option_key and other["name"].casefold() in combined.casefold():
            raise _error(
                f"{option_name} cannot be scored using another shortlisted option ({other['name']}) as its exemplar or proxy.",
                recovery="Options on the short list must be at the same level and replace one another; do not score the same provider twice under two names.",
            )


def _check_no_assumed_out(connection: sqlite3.Connection, session_id: str, name: str, finding_id: str) -> None:
    """Prevent ruling an option out on a must-have using assumed/invented numbers or retail prices (D55)."""
    from dridh.research.calculator import get_calculation
    from dridh.research.findings import get_finding

    f = get_finding(connection, session_id, finding_id)
    if f.get("assumptions"):
        raise _error(
            f"{name} cannot be ruled out on a must-have using assumptions ({finding_id}).",
            recovery="Rule an option out only on sourced facts that directly miss a must-have; move margin or price comparisons to scored criteria.",
        )
    for num in f.get("numbers") or []:
        calc_id = num.get("calculation")
        if calc_id and get_calculation(connection, session_id, str(calc_id)).get("uses_assumption"):
            raise _error(
                f"{name} cannot be ruled out on a must-have using a calculation with assumed values ({calc_id}).",
                recovery="Rule an option out only on sourced facts that directly miss a must-have; do not reject options using an invented retail price or modelled margin.",
            )


def decide(connection: sqlite3.Connection, session_id: str, *, name: str, stage: str, why: str, finding: str = "", misses: str = "", meets: str = "") -> dict[str, Any]:
    """An option goes out only for a must-have it misses, and every verdict rests on a finding about that very option. With the funnel it is asked one must-have after the
    other; after the first it misses, nothing more is spent on it."""
    from dridh.research import plan

    if stage not in ("meets", "out", "in", "short"):
        raise _error("An option meets a must-have, is out, in, or on the short list.", stage, "one of meets, out, in, short")
    if not questions.flat(why):
        raise _error("Say why: the must-have it misses or meets, or why it fits the person's case best.")
    if connection.execute("SELECT 1 FROM research_candidate WHERE session_id=? AND key=?", (session_id, key_of(name))).fetchone() is None:
        raise _error("No such candidate.", name, recovery="Add it first with research.candidate.")
    must = {m["id"]: m["text"] for m in (plan.current(connection, session_id) or {}).get("must_haves") or []}
    now = next(c for c in candidates(connection, session_id) if c["key"] == key_of(name))
    asked = plan.funnel(connection, session_id) and bool(must)
    if now["stage"] == "out" and (asked or stage == "short"):
        raise _error(f"{name} is out already: {now['why']}", recovery="Spend nothing more on it. Go on with the next option.")
    left = open_must_haves(connection, session_id, now["key"]) if asked else []
    if asked and stage in ("in", "meets") and (meets not in must or (left and meets != left[0])):
        raise _error("Must-haves are checked one after the other, in the order of the plan.", *(f"{i}: {must[i]}" for i in left[:1]),
                     recovery=f"Send stage \"meets\" with meets \"{left[0]}\", or stage \"out\" with misses when it misses one." if left else "It meets them all already.")
    if stage == "meets" and not asked:
        stage = "in"
    if stage == "out" and must and misses not in must:
        raise _error("An option goes out only for a must-have that it misses (`misses`).", *(f"{i}: {text}" for i, text in must.items()),
                     recovery="Look into it first. If it meets them all, it is in. How many options there are is no reason.")
    if _UNSEEN.search(why):
        raise _error("This option was not looked into yet, so it is neither in nor out.", f"{name}: {questions.flat(why)[:160]}", recovery="Look into it (its own page or repository), then decide.")
    if _STEPS.search(why):
        raise _error("The person reads this reason in the report and knows nothing of the steps that led to it.", questions.flat(why)[:160],
                     recovery="Say only what about this option fits the person's case or does not. Leave out question numbers and which option was on the short list before.")
    if not finding:
        raise _error("Name the finding that shows it.", recovery="Record it first with research.finding.")
    about_it(connection, session_id, finding, name)
    if stage == "out":
        _check_no_assumed_out(connection, session_id, name, finding)
        _looked_for(connection, session_id, name, finding, why, must.get(misses, misses))
    if asked and stage in ("in", "meets"):
        from dridh.research import sessions

        sessions._event(connection, session_id, "meets", "agent:dridh/investigator", detail={"key": now["key"], "must": meets, "finding": finding, "why": questions.flat(why)})
        if rest := open_must_haves(connection, session_id, now["key"]):
            return {"candidate": name, "meets": meets, "next": f"Now {rest[0]}: {must[rest[0]]}"}
        stage, why = "in", "It meets every must-have."  # the reason for the last one alone would read as if it were all
    if asked and stage == "short" and left:
        raise _error(f"{name} is not through the must-haves yet.", ", ".join(left))
    if asked and stage == "short" and (waiting := [c["name"] for c in candidates(connection, session_id) if c["stage"] == "new"]):
        raise _error("The finalists are chosen when every option was checked, from all that are left.", f"not checked yet: {', '.join(waiting)}",
                     recovery="Go on with your own options and call research.done. Dridh has the finalists chosen afterwards.")
    if stage == "short":
        _check_not_exemplar(connection, session_id, now["key"], name, why, finding)
    others, at_most = [c["name"] for c in short_list(connection, session_id) if c["key"] != key_of(name)], rules(connection, session_id)[2]
    if stage == "short" and len(others) >= at_most:
        raise _error(f"The short list is full: {at_most} at most.", ", ".join(others),
                     recovery=f"Leave {name} as \"in\". If it fits the person's case clearly better than one of these, put that one back to \"in\" first, each with why.")
    if stage == "out" and misses:
        why = re.sub(r"\b(M\d+)\b", lambda m: f"\u201c{must[m.group(1)]}\u201d" if m.group(1) in must else m.group(0), why)
        missing = must.get(misses, misses)
        if missing and missing.lower() not in why.lower():
            why = f"{why} (misses: {missing})"
    was_short = now["stage"] == "short"
    connection.execute("INSERT INTO research_candidate_verdict (session_id, key, stage, why, finding, recorded_at) VALUES (?, ?, ?, ?, ?, ?)",
                       (session_id, key_of(name), stage, questions.flat(why), finding, utc_now()))
    if was_short and stage == "out":
        from dridh.research import sessions

        sessions._event(connection, session_id, "shortlist_changed", "dridh", detail={"removed": name, "remaining": len(short_list(connection, session_id))})
    if asked and stage in ("in", "out") and not any(c["stage"] == "new" for c in candidates(connection, session_id)):
        few_enough(connection, session_id)
    return {"candidate": name, "stage": stage}


def open_must_haves(connection: sqlite3.Connection, session_id: str, key: str) -> list[str]:
    """The must-haves an option was not asked yet, in the order of the plan (funnel). What rested on a withdrawn finding is asked again."""
    from dridh.research import plan

    gone = {r[0] for r in connection.execute("SELECT finding_id FROM research_finding_withdrawal WHERE session_id=?", (session_id,))}
    met = {d["must"] for r in connection.execute("SELECT detail_json FROM research_session_event WHERE session_id=? AND event='meets' AND json_extract(detail_json, '$.key')=?", (session_id, key))
           if (d := json.loads(r[0]))["finding"] not in gone}
    return [m["id"] for m in (plan.current(connection, session_id) or {}).get("must_haves") or [] if m["id"] not in met]


def few_enough(connection: sqlite3.Connection, session_id: str) -> bool:
    """When no more are left than there may be finalists, they are the finalists: nobody has to choose. Says whether that was so."""
    left = [c for c in candidates(connection, session_id) if c["stage"] == "in"]
    if not left or len(left) + len(short_list(connection, session_id)) > rules(connection, session_id)[2]:
        return False
    for c in left:
        connection.execute("INSERT INTO research_candidate_verdict (session_id, key, stage, why, finding, recorded_at) VALUES (?, ?, 'short', ?, ?, ?)",
                           (session_id, c["key"], c["why"], c["finding"], utc_now()))
    return True


def _looked_for(connection: sqlite3.Connection, session_id: str, name: str, finding: str, why: str, missed: str) -> None:
    """That one page does not mention something does not show that it is missing. An option goes out for that only after a search for this very option and what it seems to lack."""
    from dridh.research import plan, ready, trust
    from dridh.research.findings import get_finding

    if get_finding(connection, session_id, finding)["claim_kind"] != "ABSENCE" and not _NOT_SEEN.search(why):
        return
    web = any(s.get("kind") == "web" for s in (plan.current(connection, session_id) or {}).get("sources") or [])
    if not web or ready.latest(connection, session_id).get("search", {}).get("ok") is False:
        return
    asked = [r[0] for r in connection.execute("SELECT query FROM research_discovery WHERE session_id=?", (session_id,))]
    about = {w[:4] for w in re.findall(r"[a-z]{4,}", missed.casefold())}
    if not any(trust.named(name, query) >= 0 and (not about or about & {w[:4] for w in re.findall(r"[a-z]{4,}", query.casefold())}) for query in asked):
        raise _error(f"That it was not seen does not show that {name} lacks it: a page rarely says everything.",
                     recovery=f"Search for it first (research.search with \"{name}\" and the must-have), open what fits, such as its documentation, and then decide.")


def short_list(connection: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    return [c for c in candidates(connection, session_id) if c["stage"] == "short"]


def quiet_searches(connection: sqlite3.Connection, session_id: str) -> int:
    """Searches since the last new name. A name the Reviewer adds does not start the count again."""
    from dridh.research import plan

    if plan.funnel(connection, session_id):  # a name that turned out to be something else brought nothing new
        else_ = {c["key"] for c in candidates(connection, session_id) if c["stage"] == "other"}
        last = max((r[1] for r in connection.execute("SELECT key, recorded_at FROM research_candidate WHERE session_id=? AND recorded_by<>?", (session_id, REVIEWER)) if r[0] not in else_), default="")
    else:
        last = connection.execute("SELECT MAX(recorded_at) FROM research_candidate WHERE session_id=? AND recorded_by<>?", (session_id, REVIEWER)).fetchone()[0] or ""
    return int(connection.execute("SELECT COUNT(DISTINCT lower(query)) FROM research_discovery WHERE session_id=? AND searched_at>?", (session_id, last)).fetchone()[0])


# ------------------------------------------------------------------------------------------------ cells


def cells(connection: sqlite3.Connection, session_id: str) -> dict[tuple[str, str], dict[str, Any]]:
    return {(r["option"], r["criterion"]): dict(r) for r in connection.execute(
        f"SELECT * FROM research_cell t WHERE session_id=? AND {_STANDS} ORDER BY id", (session_id,))}


def criteria(connection: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    from dridh.research import plan

    return list((plan.current(connection, session_id) or {}).get("criteria") or [])


def record_cell(connection: sqlite3.Connection, session_id: str, *, option: str, criterion: str, value: Any = None, unit: str = "", finding: str = "",
                calculation: str = "", why: str = "") -> dict[str, Any]:
    """One cell: a value with the finding that proves it, or why there is none."""
    chosen = {c["key"]: c for c in short_list(connection, session_id)}
    known = {c["id"]: c for c in criteria(connection, session_id)}
    key = key_of(option)
    if criterion in ESTABLISHED and criterion not in known and _has_a_past(chosen.get(key)):
        known[criterion] = {"id": criterion, "kind": "text"}
    if not chosen:
        raise _error("There is no short list yet, so there are no details to fill in.", recovery="Go on with the must-haves (research.decide). The details are a later step, only for the finalists.")
    if key not in chosen or criterion not in known:
        raise _error("A cell is for an option on the short list and a criterion of the plan.", f"options: {', '.join(c['name'] for c in chosen.values()) or 'none yet'}",
                     f"criteria: {', '.join([*known, *(e for e in ESTABLISHED if e not in known)])}")
    _check_not_exemplar(connection, session_id, key, chosen[key]["name"], why, finding)
    if str(value if value is not None else "").strip().casefold() in ("", "?", "unknown", "not stated", "not known", "n/a", "none") and not calculation and "none" not in {str(a).casefold() for a in known[criterion].get("mapping") or {}}:
        value = None
    if known[criterion].get("kind") == "numeric" and value is not None and not unit:
        unit = str(known[criterion].get("unit") or "")
    if value in (None, "") and not calculation:
        if not questions.flat(why):
            raise _error("A missing value says why there is none.")
        state, value, unit, finding = "MISSING", "", "", ""
    else:
        state = "SUPPORTED"
        if not finding:
            raise _error("A value needs the finding that proves it.", recovery="Record it with research.finding first, then give its number here (Q3-F2).")
        about_it(connection, session_id, finding, chosen[key]["name"])
        cell = {"value": value, "unit": unit, "calculation": calculation}
        _check_value(connection, session_id, known[criterion], cell)
        value, unit = cell["value"], cell["unit"]
    connection.execute("INSERT INTO research_cell (session_id, option, criterion, state, value, unit, finding, why, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (session_id, key, criterion, state, str(value), unit or "", finding, questions.flat(why), utc_now()))
    return {"option": chosen[key]["name"], "criterion": criterion, "state": state, "left": missing_cells(connection, session_id)}


def _check_value(connection: sqlite3.Connection, session_id: str, criterion: dict[str, Any], cell: dict[str, Any]) -> None:
    if criterion["kind"] == "text":
        if len(questions.flat(str(cell.get("value") or ""))) > 120:
            raise _error("Say it in a few words (at most 120 characters).", criterion["id"])
        cell["value"], cell["unit"] = questions.flat(str(cell.get("value") or "")), ""
        return
    if criterion["kind"] == "categorical":
        if str(cell.get("value")) not in criterion["mapping"]:
            raise _error("The value must be one of the criterion's answers.", str(cell.get("value")), f"{criterion['id']}: {', '.join(criterion['mapping'])}")
        return
    if cell.get("calculation"):
        from dridh.research.calculator import get_calculation

        output = get_calculation(connection, session_id, cell["calculation"])["output"]
        cell["value"], cell["unit"] = output["value"], output["unit"]
    parse_value(cell.get("value"))
    if parse_unit(str(cell.get("unit", ""))) != parse_unit(str(criterion.get("unit", ""))):
        raise _error("The value's unit is not the criterion's (a price in another currency is a missing value, never a converted one).",
                     f"{cell.get('unit')} instead of {criterion.get('unit')}")


def _has_a_past(option: dict[str, Any] | None) -> bool:
    """Something that exists already. What we would build ourselves has no users yet."""
    return bool(option and option["url"])


def asked_of(option: dict[str, Any], rules: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """(id, name) of everything that is filled in for an option of the short list: the criteria, and how established it is."""
    named = [(str(c["id"]), str(c["name"])) for c in rules]
    return named + [(e, f"{text} (criterion \"{e}\")") for e, text in ESTABLISHED.items() if rules and _has_a_past(option) and e not in {i for i, _ in named}]


def missing_cells(connection: sqlite3.Connection, session_id: str) -> list[str]:
    have, rules = cells(connection, session_id), criteria(connection, session_id)
    return [f"{o['name']}: {name}" for o in short_list(connection, session_id) for i, name in asked_of(o, rules) if (o["key"], i) not in have]


def answers_of(connection: sqlite3.Connection, session_id: str) -> str:
    """Each criterion with the answers it takes, for whoever fills in the details."""
    return "\n".join(f"- {c['id']} ({c['name']}): " + (f"one of {' | '.join(c['mapping'])}" if c.get("mapping") else f"a number in {c.get('unit') or 'units'}") for c in criteria(connection, session_id))


def shares(connection: sqlite3.Connection, session_id: str, aspect: str) -> list[list[str]]:
    """The options that still need work in this step, split so that several can work side by side: a third of them each for the must-haves, one or two options for the details."""
    from dridh.research import plan

    if aspect == "must":
        left, size = [c["name"] for c in candidates(connection, session_id) if c["stage"] == "new"], 10 // (1 + (rules(connection, session_id)[0] == 10))
        if plan.rounds(connection, session_id):  # all three work, also on the few that are left for the second try
            size = max(2, -(-len(left) // 3))
    else:
        have, asked = cells(connection, session_id), criteria(connection, session_id)
        left = [o["name"] for o in short_list(connection, session_id) if any((o["key"], i) not in have for i, _ in asked_of(o, asked))]
        size = 1 if len(left) <= 6 else 2
    return [left[at:at + size] for at in range(0, len(left), size)]


# ---------------------------------------------------------------------------------------------- scoring


def _clip(value: Decimal) -> Decimal:
    return max(Decimal(0), min(Decimal(1), value))


def _score_numeric(criterion: dict[str, Any], values: dict[str, tuple[Decimal, Decimal]]) -> tuple[dict[str, tuple[Decimal, Decimal]], str]:
    higher = criterion["direction"] == "higher"
    if criterion.get("bounds") is not None:
        low, high = parse_value(criterion["bounds"])
        best, worst = (high, low) if higher else (low, high)
        note = "fixed bounds"
    else:
        ends = [v for pair in values.values() for v in pair]
        if not ends or min(ends) == max(ends):
            return {option: (Decimal(1), Decimal(1)) for option in values}, "did not separate the options"
        best, worst = (max(ends), min(ends)) if higher else (min(ends), max(ends))
        note = "scaled between the best and worst values found"

    def s(v: Decimal) -> Decimal:
        return _clip((v - worst) / (best - worst)) if higher else _clip((worst - v) / (worst - best))

    out = {}
    for option, (lo, hi) in values.items():
        out[option] = (s(lo), s(hi)) if higher else (s(hi), s(lo))
    return out, note


def score(connection: sqlite3.Connection, session_id: str) -> dict[str, Any] | None:
    """The scores of the short list from its cells; None while there is nothing to compare."""
    options = short_list(connection, session_id)
    rules, have = criteria(connection, session_id), cells(connection, session_id)
    if not options or not rules or not any(cell["state"] == "SUPPORTED" for cell in have.values()):
        return None
    keys = [o["key"] for o in options]
    totals = {key: [Decimal(0), Decimal(0)] for key in keys}
    per_criterion, scored = [], Decimal(0)
    for rule in rules:
        weight = Decimal(rule["weight"])
        present = {key: have[(key, rule["id"])] for key in keys if have.get((key, rule["id"]), {}).get("state") == "SUPPORTED"}
        if not present:
            per_criterion.append({"criterion": rule["id"], "weight": str(weight), "unscored": True})
            continue
        scored += weight
        if rule["kind"] == "numeric":
            scores, note = _score_numeric(rule, {key: parse_value(cell["value"]) for key, cell in present.items()})
        else:
            scores, note = {key: (Decimal(str(rule["mapping"][cell["value"]])),) * 2 for key, cell in present.items()}, "by the answers the plan names"
        row = {}
        for key in keys:
            low, high = scores.get(key, (Decimal(0), Decimal(1)))  # missing: from worst to best, never guessed
            totals[key][0] += weight * low
            totals[key][1] += weight * high
            row[key] = {"score": [str(low), str(high)], "state": "SUPPORTED" if key in present else "MISSING"}
        per_criterion.append({"criterion": rule["id"], "weight": str(weight), "note": note, "scores": row})
    ranked = sorted(keys, key=lambda key: totals[key][0] + totals[key][1], reverse=True)
    leader = ranked[0]
    results = [{"option": key, "total": [str(value.quantize(Decimal("0.01"))) for value in totals[key]],
                "missing": [c["criterion"] for c in per_criterion if c.get("unscored") or c["scores"][key]["state"] == "MISSING"],
                "close_to_leader": key != leader and totals[key][1] >= totals[leader][0]} for key in ranked]
    return {"names": {o["key"]: o["name"] for o in options}, "criteria": per_criterion, "results": results, "leader": leader, "out_of": str(scored),
            "sensitivity": _sensitivity(per_criterion, keys, leader)}


def _sensitivity(per_criterion: list[dict[str, Any]], options: list[str], leader: str) -> list[dict[str, Any]]:
    """Whether the leader changes when one criterion's weight moves by 10 points either way, the other scored weights
    absorbing the difference in proportion. Compared on range midpoints; missing cells count at 0.5."""
    scored = [c for c in per_criterion if not c.get("unscored")]
    weights = {c["criterion"]: Decimal(c["weight"]) for c in scored}
    mid = {c["criterion"]: {o: (Decimal(c["scores"][o]["score"][0]) + Decimal(c["scores"][o]["score"][1])) / 2 for o in options}
           for c in scored}
    out = []
    for target in weights:
        for delta in (-SENSITIVITY_POINTS, SENSITIVITY_POINTS):
            moved = max(Decimal(0), weights[target] + delta)
            rest = sum(w for k, w in weights.items() if k != target)
            remaining = sum(weights.values()) - moved
            adjusted = {k: (moved if k == target else (w * remaining / rest if rest else Decimal(0))) for k, w in weights.items()}
            totals = {o: sum(adjusted[k] * mid[k][o] for k in weights) for o in options}
            top = max(options, key=lambda o: totals[o])
            runner_up = max((totals[o] for o in options if o != leader), default=totals[leader])
            out.append({"criterion": target, "weight_change": str(delta), "leader": top, "leader_changes": top != leader,
                        # how far the leader is ahead of the next option after the change, in points (negative: behind)
                        "lead": str((totals[leader] - runner_up).quantize(Decimal("0.01")))})
    return out


