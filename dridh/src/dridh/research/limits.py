"""So that a research digs where it matters and does not collect what nobody needs. All of it only for research planned with the funnel (plan.py).

* **Search**: the five best results, at least three words, and two different searches for each fact in a try: never more, and not fewer before it "cannot be found".
* **Depth**: the search result itself. One more page to check an option (its price page), and two for each value of a finalist that is still open.
* **Findings**: each says which need it answers; a need that is met takes no more, except what speaks against it.
* **Collecting**: names are written down after at most two searches, and two searches without a new one end it.
* **Options**: at most five names from one place, and none any more when forty that fit are known.

Research planned before the rounds (``plan.rounds``) has three searches as the least, no most, and two more pages from every result.
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any
from urllib.parse import urlparse

from dridh.common.errors import DridhError, ErrorCode
from dridh.research import comparison, coverage, flow, plan, sessions, trust
from dridh.research import question as questions

RESULTS, WORDS, SEARCHES, FURTHER = 5, 3, 3, 2
_SHARED = {"pypi.org", "npmjs.com", "crates.io", "pkg.go.dev", "packagist.org", "rubygems.org", "nuget.org", "libraries.io", "hub.docker.com"}  # each package there is a place of its own
_LISTS = re.compile(r"^https?://(?:www\.)?github\.com/(?:search|topics|trending|explore|collections|marketplace)\b|^https?://[^/]+/search\b|[?&](?:q|query|search)=", re.IGNORECASE)


def _error(message: str, *details: str, recovery: str | None = None) -> DridhError:
    return DridhError(ErrorCode.VALIDATION_FAILED, message, details=details, recovery=recovery)


def place_of(url: str) -> str:
    """Whose pages belong together: a repository, a package, or a site."""
    if repository := trust.repository_of(url):
        return f"repository {repository}"
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower().removeprefix("www.")
    if host in _SHARED:
        return "/".join([host, *[p for p in parsed.path.lower().split("/") if p][:2]])
    return trust.site_of(url)


def _same(url: str) -> str:
    parsed = urlparse(url)
    return (parsed.hostname or "").lower().removeprefix("www.") + parsed.path.rstrip("/") + (f"?{parsed.query}" if parsed.query else "")


def _limited(connection: sqlite3.Connection, task: dict[str, Any]) -> bool:
    return task["role"] in flow.LOOKING and bool(task["question"]) and plan.funnel(connection, task["session_id"])


# ------------------------------------------------------------------------------------------------ searching


def searches(connection: sqlite3.Connection, session_id: str) -> int:
    return 2 if plan.rounds(connection, session_id) else SEARCHES


def _searched(connection: sqlite3.Connection, task: dict[str, Any]) -> list[dict[str, Any]]:
    """The searches of this try, by everyone who works on the question; of one who looks for the opposite, or has options of its own, only its own."""
    alone = task["role"] == "challenge" or bool(flow.share_of(task))
    rows = [json.loads(r[0]) for r in connection.execute("SELECT detail_json FROM research_session_event WHERE session_id=? AND event='searched' AND json_extract(detail_json, '$.question')=?",
                                                          (task["session_id"], task["question"]))]
    return [r for r in rows if (r.get("task") == task["id"] if alone else r.get("attempt") == task["attempt"] and r.get("by") != "challenge")]


def _used_up(connection: sqlite3.Connection, task: dict[str, Any], need: str) -> None:
    """Two searches for a fact, then it is not found: looking a third time costs more than the fact is worth."""
    if not plan.rounds(connection, task["session_id"]):
        return
    each = searches(connection, task["session_id"])
    done, mine = _searched(connection, task), flow.share_of(task)
    if task["role"] == "challenge":
        facts = max(1, len([q for q in str(task["question"]).split("+") if q]))
    else:
        question = plan.find(connection, task["session_id"], task["question"])
        if question["kind"] in questions.WIDE and question["aspect"] == "wide":
            return  # it ends when search after search brings no new name
        needs = [n["id"] for n in question.get("needs") or []]
        if question["kind"] in questions.COMPARES and question["aspect"] in ("must", "deep"):
            facts = max(1, len(mine)) * (1 if question["aspect"] == "must" else max(1, len(comparison.criteria(connection, task["session_id"]))))
        else:
            facts = max(1, len(needs))
            if need in needs and sum(r["need"] == need for r in done) >= each:
                raise _error(f"{each} searches for {need} are done, the most for one fact.", recovery="Record what you have for it. If that is nothing, it is not found: go on with the next need, or call research.done and say so.")
    if len(done) >= each * facts:
        raise _error(f"{len(done)} searches are done, the most for this step.", recovery="Record what you have and call research.done. What was not found stays open, and the report says so.")


def _open_needs(connection: sqlite3.Connection, workspace: Any, task: dict[str, Any]) -> list[dict[str, Any]]:
    return [n for n in coverage.needs(connection, workspace, task["session_id"], plan.find(connection, task["session_id"], task["question"])) if not n["met"]]


def _satisfied(connection: sqlite3.Connection, workspace: Any, task: dict[str, Any]) -> bool:
    """Every need of the question is met and the Reviewer wants nothing more: looking further would only cost."""
    if "+" in str(task["question"]):
        return False
    question = plan.find(connection, task["session_id"], task["question"])
    return (task["role"] == "investigate" and bool(question.get("needs")) and not _open_needs(connection, workspace, task)
            and not flow.concerns(connection, task["session_id"], task["question"]))


def search(connection: sqlite3.Connection, workspace: Any, task: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """The search as it is done: the five best results. Refused when it is too short, or when nothing is left to look for."""
    if not _limited(connection, task):
        return payload
    query = questions.flat(payload["query"])
    if len(query.split()) < WORDS and not re.fullmatch(r'"[^"]+"', query):
        raise _error(f"A search has at least {WORDS} words.", query, recovery="Say what you want to know about it, for example \"celery retry failed jobs\". Only an exact name in quotation marks may be shorter.")
    if _satisfied(connection, workspace, task):
        raise _error("Everything this question needs is known.", recovery="Call research.done with the answer. If you know of something that speaks against it, search for that with contradicts in the finding.")
    _collecting(connection, task)
    _used_up(connection, task, str(payload.get("need") or ""))
    filters = {k: v for k, v in (payload.get("filters") or {}).items() if k != "pageno"}
    return {**{k: v for k, v in payload.items() if k != "filters"}, "query": query, "limit": min(int(payload.get("limit") or RESULTS), RESULTS), **({"filters": filters} if filters else {})}


def _collecting(connection: sqlite3.Connection, task: dict[str, Any]) -> None:
    """Names are written down as they are seen, not looked up one by one: Dridh opens each one's page itself. And when search after search brings nothing new, the list is done."""
    if "+" in str(task["question"]):
        return
    question = plan.find(connection, task["session_id"], task["question"])
    if question["kind"] not in questions.WIDE or question["aspect"] != "wide" or flow.concerns(connection, task["session_id"], task["question"]):
        return
    quiet = comparison.quiet_searches(connection, task["session_id"])
    if quiet < searches(connection, task["session_id"]):
        return
    if not comparison.candidates(connection, task["session_id"]):
        raise _error(f"{quiet} searches, and no name is written down yet.", recovery="Add every name you saw that fits, with research.candidate. You need not look any of them up first: Dridh opens each one's own page, "
                     "and finds it when you do not have it. Then search on.")
    raise _error(f"{quiet} searches in a row brought no new name.", recovery="If you saw names that are not on the list, add them now (research.candidate). Otherwise the list is complete: call research.done.")


def searched(connection: sqlite3.Connection, task: dict[str, Any], payload: dict[str, Any]) -> None:
    if _limited(connection, task):
        sessions._event(connection, task["session_id"], "searched", "dridh", detail={"question": task["question"], "need": str(payload.get("need") or ""), "query": questions.flat(payload["query"]).casefold(),
                                                                                       "task": task["id"], "attempt": task["attempt"], "by": task["role"]})


def searched_enough(connection: sqlite3.Connection, workspace: Any, task: dict[str, Any]) -> list[str]:
    """The open needs that were not searched for in enough ways; none when the research has no web search, or it does not work now."""
    from dridh.research import ready

    if not _limited(connection, task) or task["role"] != "investigate" or task["told"].startswith(flow.CORRECT):
        return []
    web = any(s.get("kind") == "web" for s in (plan.current(connection, task["session_id"]) or {}).get("sources") or [])
    if not web or ready.latest(connection, task["session_id"]).get("search", {}).get("ok") is False:
        return []
    asked: dict[str, set[str]] = {}
    least = searches(connection, task["session_id"])
    done = _searched(connection, task) if plan.rounds(connection, task["session_id"]) else [json.loads(r[0]) for r in connection.execute(
        "SELECT detail_json FROM research_session_event WHERE session_id=? AND event='searched' AND json_extract(detail_json, '$.question')=?", (task["session_id"], task["question"]))]
    if plan.rounds(connection, task["session_id"]) and len(done) >= least * max(1, len(plan.find(connection, task["session_id"], task["question"]).get("needs") or [])):
        return []  # there are no more
    for seen in done:
        asked.setdefault(seen["need"], set()).add(seen["query"])
    unnamed = len(asked.get("", set()))  # a search that names no need counts for each
    few = [(n, len(asked.get(n["id"], set())) + unnamed) for n in _open_needs(connection, workspace, task)]
    return [f"{n['id']}, {n['text']}: {count} of {least} searches" for n, count in few if count < least]


# ------------------------------------------------------------------------------------------------ opening pages


def opening(connection: sqlite3.Connection, workspace: Any, task: dict[str, Any], url: str, *, from_result: bool) -> dict[str, Any] | None:
    """Whether this page may be read, and what it counts for: ``{"depth": 1}`` for a result or an option's own page, ``{"depth": 2, "under": place}`` for a further one.
    None: it counts for nothing (it was read already)."""
    from dridh.research import board

    session_id, question = task["session_id"], task["question"]
    if not _limited(connection, task):
        return None
    if _LISTS.search(url) and not from_result:
        raise _error("This is a list of search results, not a source.", url, recovery="Use research.search in other words: it gives you the five best.")
    if board.saved_page(connection, session_id, url):
        return None
    wanted, place = _same(url), place_of(url)
    read, roots, options = _reached(connection, task)
    results = {_same(r["url"]) for row in connection.execute("SELECT results_json FROM research_discovery WHERE session_id=?", (session_id,)) for r in json.loads(row[0])}
    said = " ".join(sessions.everything_said(connection, session_id))
    if from_result or wanted in results or url.rstrip("/") in said or wanted in {_same(u) for u in options.values()}:
        return {"depth": 1}
    if trust.facts(connection, trust.site_of(url)).get("official"):
        roots.setdefault(place, 1)
    if plan.rounds(connection, session_id) and _of_options(connection, task):  # its repository or its other address is the option's own page too
        names = [c["name"] for c in comparison.candidates(connection, session_id) if c["stage"] not in ("other", "out", "later")]
        repository = trust.repository_of(url)
        if place not in roots and any(trust._carries(url, n) or (repository and comparison.key_of(repository.split("/")[1]) == comparison.key_of(n.split("(")[0])) for n in names):
            return {"depth": 1}
    under = place if place in roots else _linked_from(connection, session_id, trust.site_of(url), set(roots))
    if not under:
        raise _error("Nothing you opened leads to this page." if not any(i["place"] == place for i in read) else "This page is too deep: a search result, and two more pages from it, is as far as it goes.",
                     url, recovery="Search for what you need in other words and open a result.")
    allowed = _further(connection, task, under, options) * roots[under] + _for_finalist(connection, session_id, question, under, options)
    if not allowed:
        raise _error("For this question only the search result itself is read, no further page.", url, recovery="Take what the result says. For what is still missing, search in other words and open a result.")
    if sum(i["depth"] == 2 and i["under"] == under for i in read) >= allowed:
        raise _error(f"{allowed} more page{'s' if allowed > 1 else ''} from here {'were' if allowed > 1 else 'was'} read already.", under, recovery="Search for what is still missing in other words; a new result opens new pages.")
    return {"depth": 2, "under": under}


def _of_options(connection: sqlite3.Connection, task: dict[str, Any]) -> bool:
    """Whether the question looks at the options themselves."""
    if "+" in str(task["question"]):
        return False
    asked = plan.find(connection, task["session_id"], task["question"])
    return asked["kind"] in questions.WIDE and asked["aspect"] not in ("wide", questions.ASKED)


def _further(connection: sqlite3.Connection, task: dict[str, Any], place: str, options: dict[str, str]) -> int:
    """How many more pages may be read from a place. An option's price or terms stand on another page than its first one; anything else is found by searching."""
    if not plan.rounds(connection, task["session_id"]):
        return FURTHER
    return 1 if _of_options(connection, task) and place in {place_of(url) for url in options.values()} else 0


def _reached(connection: sqlite3.Connection, task: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, int], dict[str, str]]:
    """(the pages opened for a question, the places reached with how many pages began there, the options that are left with their address). Whoever looks for what speaks against
    an answer counts its own further pages: what was read to find the answer must not stop it."""
    session_id, question = task["session_id"], task["question"]
    options = {c["name"]: c["url"] for c in comparison.candidates(connection, session_id) if c["url"] and c["stage"] not in ("other", "out")}
    read = [json.loads(r[0]) for r in connection.execute("SELECT detail_json FROM research_session_event WHERE session_id=? AND event='opened' AND json_extract(detail_json, '$.question')=?", (session_id, question))]
    roots: dict[str, int] = {}
    for item in read:
        if item["depth"] == 1:
            roots[item["place"]] = roots.get(item["place"], 0) + 1
    for option in options.values():
        roots.setdefault(place_of(option), 1)
    against = task["role"] == "challenge"
    return [i for i in read if (i.get("by") == "challenge") == against], roots, options


def pages_left(connection: sqlite3.Connection, task: dict[str, Any], url: str, reached: dict[str, Any]) -> str:
    """Said with each page, so that nobody learns it only from a refusal: how many more can be read from here."""
    read, roots, options = _reached(connection, task)
    under = reached.get("under") or place_of(url)
    left = _further(connection, task, under, options) * roots.get(under, 1) + _for_finalist(connection, task["session_id"], task["question"], under, options) - sum(i["depth"] == 2 and i["under"] == under for i in read)
    return f"{left} more page{'s' if left > 1 else ''} of {under} can be read" if left > 0 else f"No more pages of {under}: for what is still missing, search in other words"


def _linked_from(connection: sqlite3.Connection, session_id: str, site: str, roots: set[str]) -> str:
    """A place already reached with a page that links to this site."""
    for row in connection.execute("SELECT json_extract(f.facts_json, '$.path'), json_extract(f.facts_json, '$.links') FROM research_evidence_fact f JOIN research_evidence_revision r "
                                  "ON r.evidence_id=f.evidence_id AND r.revision=f.revision WHERE r.session_id=? AND r.type='WEB'", (session_id,)):
        if (place := place_of(str(row[0] or ""))) in roots and site in json.loads(row[1] or "[]"):
            return place
    return ""


def _for_finalist(connection: sqlite3.Connection, session_id: str, question: str, place: str, options: dict[str, str]) -> int:
    if "+" in question:
        return 0
    asked = plan.find(connection, session_id, question)
    if asked["aspect"] != "deep" or asked["kind"] not in questions.COMPARES:
        return 0
    empty = comparison.missing_cells(connection, session_id)
    return FURTHER * sum(line.startswith(f"{name}: ") for name, url in options.items() if place_of(url) == place for line in empty)


def opened(connection: sqlite3.Connection, task: dict[str, Any], url: str, reached: dict[str, Any]) -> None:
    sessions._event(connection, task["session_id"], "opened", "dridh", detail={"question": task["question"], "url": url, "place": place_of(url), "by": task["role"], **reached})


# ------------------------------------------------------------------------------------------------ findings and options


def finding(connection: sqlite3.Connection, workspace: Any, task: dict[str, Any], asked: dict[str, Any], *, contested: bool) -> str:
    """The need a finding answers. Refused when that is known already, unless it speaks against it or the Reviewer asked."""
    session_id = task["session_id"]
    if not _limited(connection, task):
        return ""
    question, need = plan.find(connection, session_id, task["question"]), str(asked.get("need") or "").strip()
    free = contested or asked.get("contradicts") is True or task["role"] == "challenge" or bool(flow.concerns(connection, session_id, task["question"]))
    if question["kind"] in questions.WIDE and question["aspect"] == "wide":
        raise _error("Here only names are collected; Dridh reads each one's own page itself.", recovery="Add the name with research.candidate. What it can do is the next question.")
    if question["kind"] in questions.COMPARES and question["aspect"] in ("must", "deep"):
        return need if free else _of_an_option(connection, session_id, question, need, str(asked.get("option") or ""), str(asked.get("claim") or ""))
    known = question.get("needs") or []
    if not known:
        return need
    if len(known) == 1 and not need:
        need = known[0]["id"]
    if need not in {n["id"] for n in known}:
        raise _error("Say which need it answers (`need`).", *(f"{n['id']}: {n['text']}" for n in known), recovery="What answers none of them is not needed here. If it fits another question, use research.tip.")
    if not free and next(n for n in coverage.needs(connection, workspace, session_id, question) if n["id"] == need)["met"]:
        left = _open_needs(connection, workspace, task)
        raise _error(f"{need} is known well enough already.", *(f"still needed: {n['id']}: {n['text']}" for n in left),
                     recovery=("Go on with what is still needed. " if left else "Nothing is needed any more: call research.done. ") + "If this speaks against what is recorded, send it with contradicts true.")
    return need


def _of_an_option(connection: sqlite3.Connection, session_id: str, question: dict[str, Any], need: str, name: str, claim: str) -> str:
    option = next((c for c in comparison.candidates(connection, session_id) if c["key"] == comparison.key_of(name)), None) if name else None
    if option is None:  # the claim names it: that is as good as saying it
        named = [c for c in comparison.candidates(connection, session_id) if c["stage"] not in ("other", "later") and re.search(rf"(?<!\w){re.escape(c['name'].casefold())}(?!\w)", claim.casefold())]
        option = named[0] if len(named) == 1 else None
    if option is None:
        raise _error("Say which option it is about (`option`), as it is named in the list, and what of it (`need`).", name)
    if option["stage"] in ("out", "other", "later"):
        raise _error(f"{option['name']} is not looked into any more.", option["why"], recovery="Spend nothing more on it. Go on with the options that are left.")
    if question["aspect"] == "must":
        left = comparison.open_must_haves(connection, session_id, option["key"])
        if left and need not in left:
            raise _error("Say which must-have it is about (`need`).", f"still open for {option['name']}: {', '.join(left)}")
        if not left:
            raise _error(f"{option['name']} is through all must-haves.", recovery="Go on with the next option.")
        return need
    rules = comparison.asked_of(option, comparison.criteria(connection, session_id))
    filled = {criterion for key, criterion in comparison.cells(connection, session_id) if key == option["key"]}
    if need not in {i for i, _ in rules}:
        raise _error("Say which criterion it is about (`need`).", *(f"{i}: {text}" for i, text in rules if i not in filled))
    if need in filled:
        raise _error(f"{need} of {option['name']} is filled in already.", *(f"still open: {i}" for i, _ in rules if i not in filled))
    return need


def seen_in(connection: sqlite3.Connection, task: dict[str, Any], said: str) -> str:
    """Where a name was seen: the search or page an agent wrote somewhere in its words, else the last search of its own."""
    if named := re.search(r"(?:D|EV)-\d{3,}(?:[.@#]\d+)*", said):
        return named.group(0)
    if not _limited(connection, task) or not plan.rounds(connection, task["session_id"]):
        return said
    row = connection.execute("SELECT id FROM research_discovery WHERE session_id=? ORDER BY searched_at DESC LIMIT 1", (task["session_id"],)).fetchone()
    return str(row[0]) if row else said


def candidate(connection: sqlite3.Connection, task: dict[str, Any], found_in: str) -> None:
    if not _limited(connection, task):
        return  # the Reviewer adds what is missing
    if comparison.fitting(connection, task["session_id"]) >= comparison.FITTING:
        raise _error(f"{comparison.FITTING} options that fit are known. That is enough to choose from.", recovery="Add no more. Call research.done.")
    if not re.fullmatch(r"(?:D|EV)-\d{3,}(?:[.@#]\d+)*", found_in):
        raise _error("Say where you saw it (`found_in`): the search (D-002) or the page (EV-007).")
    source = re.split(r"[.@#]", found_in)[0]
    taken = sum(re.split(r"[.@#]", c["found_in"])[0] == source for c in comparison.candidates(connection, task["session_id"]))
    if taken >= comparison.FROM_ONE_PLACE:
        raise _error(f"{taken} names came from {source} already, the most from one place.", recovery="A long list is no better than a search: search in other words, and take the best from there.")
