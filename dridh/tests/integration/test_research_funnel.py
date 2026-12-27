"""The funnel: what does not help the person's question costs no work. Made-up pages, driven as OpenCode drives it."""

from __future__ import annotations

import pytest
from research_driver import AGENTS, STRONG, Driver, Refused, make_project, question, sorts_all

from dridh.common.errors import DridhError, ErrorCode
from dridh.research import board, comparison, coverage, flow, limits, plan, ready, review, search, searxng_local, sessions, trust, web_evidence
from dridh.research import dossier as dossiers
from dridh.state.store import StateStore

ASK = "compare job queues for our orders service, it must run in our own data centre, it must retry failed jobs, I will pick one"
PARTS = {"decide": "I will pick one", "needs": "it must retry failed jobs", "rules_out": "must run in our own data centre", "scale": "our orders service", "matters": "must run in our own data centre",
         "limits": "in our own data centre"}
PLAN = {"title": "Which job queue?", "sources": [{"kind": "web", "why": "the products' own pages"}], "options_are": "A job queue a service can use; no payment service, no article about queues",
        "must_haves": ["Runs in our own data centre", "Retries failed jobs"],
        "criteria": [{"id": "cost", "name": "Cost a year", "weight": 100, "why": "The rest is close", "kind": "numeric", "direction": "lower", "unit": "USD", "definition": "Licence for a year",
                      "evidence": "its price page"}],
        "questions": [{"text": "Which job queues are there?", "aspect": "wide", "done_when": "-", "serves": "compare job queues"},
                      {"text": "Which meet the must-haves?", "aspect": "must", "done_when": "Each is in or out", "serves": "it must retry failed jobs", "after": ["Q1"]},
                      {"text": "What do they cost?", "aspect": "deep", "done_when": "Every cell is filled", "serves": "I will pick one", "after": ["Q2"]}]}
TECH = {"title": "Is Alpha Queue good?", "sources": [{"kind": "web", "why": "its own pages"}],
        "questions": [{"text": f"What about {a}?", "aspect": a, "done_when": "Both are known", "serves": "I will pick one", "needs": ["whether it retries failed jobs", "what it costs a year"]}
                      for a in ("claims", "tests", "fit", "limits", "upkeep", "others")]}


class Stop(Exception):
    pass


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A small web: ``pages`` (address: text) can be read, and a search gives what ``found`` says."""
    monkeypatch.setenv("DRIDH_SITE_RANKS", "off")
    monkeypatch.setattr(ready, "jev_ready", lambda workspace: {"ok": True, "detail": "judge answers", "did": ""})
    monkeypatch.setattr(ready, "search_ready", lambda workspace: {"ok": True, "detail": "it answers", "did": ""})
    monkeypatch.setattr(review, "judge", lambda workspace, claims, opener=None: {"answers": {c["finding_id"]: 0.97 for c in claims}, "by": "judge", "detail": ""})
    monkeypatch.setattr(searxng_local, "available", lambda *a, **k: (True, ""))
    monkeypatch.setattr(searxng_local, "resolve", lambda provider, *a, **k: provider)
    made = make_project(tmp_path)

    class World:
        info, pages, links, found, read, asked = made, {}, {}, lambda query: [], [], []

    def read_page(config, url, *, look_up, fetcher=None):
        World.read.append(url)
        if url not in World.pages:
            raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, "The page answered 404.")
        return web_evidence.Page(f"WEB:{url}", World.pages[url], {"url": url, "final_url": url, "title": url, "published": None}, [], World.links.get(url, []))

    def run(providers, *, fallback, query, limit=10, filters=None, transport=None):
        World.asked.append((query, limit))
        return {"query": query, "provider": "own", "filters": {}, "results": [{"title": World.pages.get(u, u)[:80], "url": u, "snippet": "", "rank": n} for n, u in enumerate(World.found(query)[:limit], start=1)],
                "fallback_used": False, "diagnostics": {"engines_unresponsive": [], "warning": ""}}

    monkeypatch.setattr(web_evidence, "read_page", read_page)
    monkeypatch.setattr(search, "run", run)
    monkeypatch.setattr("dridh.research.bridge_ops.SEARCH_PAUSE", 0)
    monkeypatch.setattr(trust, "official", lambda product, package="", get=None, proxy=None: [])
    return World


@pytest.fixture
def planned_before(monkeypatch):
    """Planned with the first rules of the funnel: three searches, two more pages. test_research_rounds.py has the rules of now."""
    monkeypatch.setattr(plan, "RULES", plan.FUNNEL)


def begin(world, planned, kinds=("comparison",), agents=None, parts=PARTS) -> Driver:
    driver = Driver(world.info, {**AGENTS, "plan": lambda call, task: call("plan", planned), **(agents or {})})
    driver.start(ASK, kinds, parts=parts)
    driver.run()
    driver.answer("start")
    return driver


def store(world) -> StateStore:
    return StateStore(world.info.state_db, world.info.workspace_id)


def stages(world) -> dict[str, str]:
    with store(world) as opened:
        return {c["name"]: c["stage"] for c in comparison.candidates(opened.read(), "RS-001")}


def shop(world, good: int, wrong: int = 0) -> list[str]:
    """Options with a page each: job queues, and services that do something else."""
    names = [f"Queue{n:02d}" for n in range(1, good + 1)] + [f"Pay{n:02d}" for n in range(1, wrong + 1)]
    for name in names:
        world.pages[f"https://{name.lower()}.example"] = f"{name} " + ("is a job queue. It runs on your own servers. It retries failed jobs. A licence costs 90 USD a year."
                                                                          if name.startswith("Queue") else "takes payments by card for online shops, and does nothing with jobs.")
    return names


def collect(call, names, start=0) -> None:
    for at in range(start, start + len(names), 5):
        source = call("search", {"query": f"list of job queues number {at}"})["discovery_id"]
        for name in names[at - start:at - start + 5]:
            call("candidate", {"name": name, "url": f"https://{name.lower()}.example", "line": "Something for shops", "found_in": source})


def by_page(line: str) -> int:
    return 7 if "is a job queue" in line else 0


def test_from_many_names_to_one_choice(world):
    """Planted wrong names never cost a finding, the best ten are looked into, who misses a must-have gets nothing more, and at most three are compared."""
    names, looked, groups, early = shop(world, good=16, wrong=12), [], [], []

    def looks(call, task):
        qid = question(task)
        if qid == "Q1":
            collect(call, [n for pair in zip(names[16:], names[:12], strict=True) for n in pair] + names[12:16])
            call("search", {"query": "another word for queues"})
            call("search", {"query": "background work for services"})
        elif qid == "Q2":
            for name in task["prompt"].split("Your options: ")[1].splitlines()[0].split("; "):
                source, number = call("open", {"url": f"https://{name.lower()}.example"})["evidence"], int(name[-2:])
                for must, words in (("M1", "It runs on your own servers."), ("M2", "It retries failed jobs.")):
                    kept = call("finding", {"claim": f"{name}: {words}", "proves": "It counts", "about": "product", "classification": "VERIFIED", "option": name, "need": must,
                                            "quotes": [{"source": source, "words": words}]})["finding"]
                    looked.append((name, must))
                    if number % 3 == 0 and must == "M1":
                        call("decide", {"name": name, "stage": "out", "misses": "M1", "why": "It needs their cloud", "finding": kept})
                        break
                    call("decide", {"name": name, "stage": "meets", "meets": must, "why": words, "finding": kept})
                if not early and number % 3:
                    with pytest.raises(Refused, match="chosen when every option was checked, from all that are left.*not checked yet: Queue"):
                        call("decide", {"name": name, "stage": "short", "why": "It is mine", "finding": kept})
                    early.append(name)
        else:
            raise Stop
        call("done", {"answer": "Settled."})

    def sorts(call, task):
        if "sorting" in task["title"]:
            groups.append(sorts_all(call, task, by_page))
        else:
            AGENTS["second"](call, task)

    def chooses(call, task):
        assert "Choose the short list" in task["prompt"] and task["model"] == STRONG
        raise Stop

    driver = begin(world, PLAN, agents={"investigate": looks, "second": sorts})
    with pytest.raises(Stop):
        for _ in range(40):
            driver.step()
            left = stages(world)
            if sum(s == "in" for s in left.values()) > 3 and "new" not in left.values():
                assert early and "short" not in left.values()
                driver.agents["investigate"] = chooses
    found = stages(world)
    assert all(found[n] == "other" for n in names if n.startswith("Pay")), "what does something else is dropped by its own page"
    assert not any(name.startswith("Pay") for name, _ in looked)
    assert len({name for name, _ in looked}) == 10 and list(found.values()).count("later") == 6
    assert all((name, "M2") not in looked for name, stage in found.items() if stage == "out"), "after the first must-have it misses, nothing more"
    assert "Its own page: Pay01 takes payments" in "\n".join(line for group in groups for line in group)
    with store(world) as opened:
        connection = opened.read()
        assert connection.execute("SELECT COUNT(*) FROM research_finding WHERE question='Q1'").fetchone()[0] == 0
        assert "A job queue a service can use" in dossiers.read(connection, world.info, "RS-001", "Q1", 1)["content"]


def test_three_or_fewer_that_are_left_are_the_finalists_and_nobody_has_to_choose(world):
    names = shop(world, good=3)

    def looks(call, task):
        if question(task) == "Q1":
            collect(call, names)
            call("search", {"query": "another word for queues"})
            call("search", {"query": "background work for services"})
        elif question(task) == "Q2":
            for name in task["prompt"].split("Your options: ")[1].splitlines()[0].split("; "):
                source = call("open", {"url": f"https://{name.lower()}.example"})["evidence"]
                for must, words in (("M1", "It runs on your own servers."), ("M2", "It retries failed jobs.")):
                    kept = call("finding", {"claim": f"{name}: {words}", "proves": "It counts", "about": "product", "classification": "VERIFIED", "option": name, "need": must,
                                            "quotes": [{"source": source, "words": words}]})["finding"]
                    if must == "M1":
                        with pytest.raises(Refused, match="one after the other, in the order of the plan"):
                            call("decide", {"name": name, "stage": "meets", "meets": "M2", "why": words, "finding": kept})
                    call("decide", {"name": name, "stage": "meets", "meets": must, "why": words, "finding": kept})
                with pytest.raises(Refused, match="through all must-haves"):
                    call("finding", {"claim": f"{name} is nice.", "proves": "It counts", "about": "product", "classification": "VERIFIED", "option": name, "need": "M1",
                                     "quotes": [{"source": source, "words": "is a job queue"}]})
        else:
            raise Stop
        call("done", {"answer": "Settled."})

    driver = begin(world, PLAN, agents={"investigate": looks})
    with pytest.raises(Stop):
        driver.run()
    assert set(stages(world).values()) == {"short"}
    assert not any("Choose the short list" in t["prompt"] for t in driver.started)


def test_wrong_names_do_not_keep_the_search_going_and_forty_are_enough(world):
    names, told, tries = shop(world, good=44, wrong=16), [], []

    def looks(call, task):
        if question(task) != "Q1":
            raise Stop
        if tries:
            told.append(task["prompt"])
            raise Stop
        tries.append(1)
        collect(call, names[44:])
        call("search", {"query": "another word for queues"})
        with pytest.raises(Refused, match="at most from one place|the most from one place"):
            source = call("search", {"query": "yet another long list"})["discovery_id"]
            for n in range(6):
                call("candidate", {"name": names[n], "url": f"https://{names[n].lower()}.example", "line": "x", "found_in": source})
        with pytest.raises(Refused, match="the most from one place"):  # without a place it counts for the last search
            call("candidate", {"name": "Nowhere", "url": "https://nowhere.example", "line": "x"})
        with pytest.raises(Refused, match="only names are collected"):
            call("finding", {"claim": "Queue01 is a queue.", "proves": "x", "about": "product", "classification": "VERIFIED", "quotes": [{"source": "EV-001", "words": "x"}]})
        with store(world) as opened, opened.transaction() as connection:  # what the Reviewer does at the same time
            listed = comparison.candidates(connection, "RS-001")
            comparison.sort(connection, world.info, "RS-001", 1, choose=False, marks={str(n): by_page("is a job queue" if c["name"].startswith("Queue") else "") for n, c in enumerate(listed, start=1)})
        with store(world) as opened:
            assert comparison.quiet_searches(opened.read(), "RS-001") == 0, "the last search brought five that fit"
        more = call("search", {"query": "one more way to say it"})["discovery_id"]
        said = call("candidate", {"name": "Queue06", "url": "https://queue06.example", "line": "x", "found_in": more})["so_far"]
        assert "5 fit, 16 are something else, 1 not looked at yet" in said and "look in another kind of place" in said
        collect(call, names[6:40], start=100)
        with pytest.raises(Refused, match="40 options that fit are known"):
            collect(call, names[40:41], start=300)
        with store(world) as opened, opened.transaction() as connection:
            comparison.sort(connection, world.info, "RS-001", 1, choose=False, marks={str(n): 5 for n, c in enumerate(comparison.candidates(connection, "RS-001"), start=1) if c["stage"] == "new"})
            assert coverage.checks(connection, world.info, "RS-001", "Q1")["ok"], "forty are enough, however many searches would follow"
        raise Stop

    driver = begin(world, PLAN, agents={"investigate": looks})
    with pytest.raises(Stop):
        driver.run()


@pytest.mark.usefixtures("planned_before")
def test_names_are_written_down_as_they_are_seen(world):
    """A real agent did 33 searches, one for each product it knew, before it added the first name."""
    def looks(call, task):
        if question(task) != "Q1":
            raise Stop
        for n in range(3):
            last = call("search", {"query": f"list of job queues number {n}"})["discovery_id"]
        with pytest.raises(Refused, match="no name is written down yet.*need not look any of them up"):
            call("search", {"query": "celery task queue python"})
        for name in ("Alpha", "Beta"):
            call("candidate", {"name": name, "line": "A job queue", "found_in": last})
        for n in range(3):
            call("search", {"query": f"other words for queues {n}"})
        with pytest.raises(Refused, match="brought no new name.*call research.done"):
            call("search", {"query": "still more words for queues"})
        raise Stop

    world.found = lambda query: [f"https://{query.split()[0].lower()}.example"]
    with pytest.raises(Stop):
        begin(world, PLAN, agents={"investigate": looks}).run()


def test_an_option_without_a_page_is_looked_for_and_never_dropped_for_that_alone(world):
    """Two well-known queues were dropped in a real run because a quick search did not show their page."""
    world.pages["https://known.example/home"] = "Known is a queue that keeps jobs for services."
    world.pages["https://seen.example"] = "Seen keeps jobs safe for services."
    world.pages["https://huey-burger.example"] = "Huey makes burgers and fries for your street."
    world.pages["https://github.com/someone/huey"] = "Huey keeps jobs for small services."
    world.found = lambda query: ["https://known.example/home"] if query.startswith("Known") else ["https://seen.example"] if query.startswith("list") else ["https://huey-burger.example", "https://github.com/someone/huey"] if query.startswith("Huey") else ["https://other.example"]

    def looks(call, task):
        source = call("search", {"query": "list of job queues"})["discovery_id"]
        for name in ("Known", "Seen", "Huey", "Ghost", "Build it ourselves"):
            call("candidate", {"name": name, "line": "keeps jobs for services", "found_in": source})
        call("candidate", {"name": "Blocked", "url": "https://blocked.example", "line": "A job queue", "found_in": call("search", {"query": "one more list of queues"})["discovery_id"]})
        raise Stop

    with pytest.raises(Stop):
        begin(world, PLAN, agents={"investigate": looks}).run()
    assert stages(world) == {"Known": "new", "Seen": "new", "Huey": "new", "Ghost": "new", "Build it ourselves": "new", "Blocked": "new"}
    assert [q for q, _ in world.asked if q.startswith(("Known", "Seen", "Ghost", "Build"))] == ["Known keeps jobs for services", "Ghost keeps jobs for services"], "what a search showed already is not searched again"
    with store(world) as opened:
        doors = comparison._doors(opened.read(), world.info, "RS-001")
        assert doors["ghost"] == "a search for it found no page of its own" and doors["seen"] == "Seen keeps jobs safe for services."
        assert doors["huey"] == "Huey keeps jobs for small services.", "not the restaurant of the same name"
        assert doors["known"] == "Known is a queue that keeps jobs for services." and "could not be opened" in doors["blocked"], "a page that refuses programs says nothing against the option"


@pytest.mark.usefixtures("planned_before")
def test_searching_and_digging_have_an_end(world):
    """Five results, three words, a result and two more pages, and three searches for a need before it cannot be found."""
    own = "https://alphaq.example"
    world.pages |= {f"{own}/{p}": f"Alpha Queue, page {p}. It retries failed jobs." for p in ("home", "docs", "price", "team", "jobs")} | {"https://wiki.example/alpha": "It retries failed jobs, says the wiki."}
    world.links[f"{own}/home"] = ["wiki.example"]
    world.found = lambda query: [f"{own}/home", *(f"https://x{n}.example" for n in range(9))]
    seen = []

    def looks(call, task):
        if question(task) != "Q1" or seen:
            raise Stop
        with pytest.raises(Refused, match="at least 3 words"):
            call("search", {"query": "alpha queue", "need": "N1"})
        assert call("search", {"query": '"alphaqueue"', "need": "N1"})
        given = call("search", {"query": "alpha queue retry failed jobs", "limit": 20, "need": "N1", "filters": {"pageno": 2}})
        assert len(given["results"]) == 5 and world.asked[-1][1] == 5
        for url, why in (("https://guess.example/page", "Nothing you opened leads"), ("https://github.com/search?q=queue&type=repositories", "list of search results")):
            with pytest.raises(Refused, match=why):
                call("open", {"url": url})
        first = call("open", {"result": f"{given['discovery_id']}#1"})
        assert first["pages_left"] == "2 more pages of alphaq.example can be read"
        assert call("open", {"url": f"{own}/docs"})["pages_left"] == "1 more page of alphaq.example can be read"
        assert "No more pages of alphaq.example: for what is still missing, search in other words" == call("open", {"url": "https://wiki.example/alpha"})["pages_left"]
        with pytest.raises(Refused, match="2 more pages from here were read already"):
            call("open", {"url": f"{own}/price"})
        call("open", {"url": f"{own}/docs"})  # what is saved can be read again
        fact = {"claim": "Alpha Queue retries failed jobs.", "proves": "It can be used", "about": "code", "classification": "VERIFIED", "quotes": [{"source": first["evidence"], "words": "It retries failed jobs."}]}
        with pytest.raises(Refused, match="Say which need it answers"):
            call("finding", fact)
        call("finding", {**fact, "need": "N1"})
        with store(world) as opened, opened.transaction() as connection:  # it is a wiki and the owner's page: make the proof first-hand for this test
            trust.learn(connection, "alphaq.example", [{"fact": "official", "value": "Alpha Queue", "basis": "wikidata"}])
        early = call("done", {"answer": "It does."})
        assert early["done"] is False and any("N2, what it costs a year: 0 of 3 searches" in item for item in early["missing"])
        for words in ("price of alpha queue", "alpha queue licence cost", "what alpha queue costs"):
            call("search", {"query": words, "need": "N2"})
        seen.append([m for m in (call("done", {"answer": "It does."}).get("missing") or []) if "searches" in m])
        raise Stop

    with pytest.raises(Stop):
        begin(world, TECH, ("technology",), {"investigate": looks}, {"decide": "I will pick one", "use": "our orders service", "fits": "our orders service", "runs": "our own data centre",
                                                                     "limits": "in our own data centre"}).run()
    assert seen == [[]] or "N2" not in str(seen)


def test_a_need_that_is_known_takes_only_what_speaks_against_it(world, monkeypatch):
    world.pages["https://alphaq.example/home"] = "It retries failed jobs. A licence costs 90 USD a year. It loses some jobs."
    world.found = lambda query: ["https://alphaq.example/home"]
    real = coverage._weigh
    monkeypatch.setattr(coverage, "_weigh", lambda c, w, f: {**real(c, w, f), "proof": "first-hand", "missing": ""})
    done = []

    def looks(call, task):
        if question(task) != "Q1":
            raise Stop
        given = call("search", {"query": "alpha queue retry failed jobs", "need": "N1"})
        source = call("open", {"result": f"{given['discovery_id']}#1"})["evidence"]

        def fact(claim, words, **more):
            return call("finding", {"claim": claim, "proves": "It counts", "about": "product", "classification": "VERIFIED", "quotes": [{"source": source, "words": words}], **more})

        assert "N2, what it costs a year" in str(fact("It retries failed jobs.", "It retries failed jobs.", need="N1")["your_question_still_needs"])
        with pytest.raises(Refused, match="N1 is known well enough already.*still needed: N2"):
            fact("Failed jobs are tried again.", "It retries failed jobs.", need="N1")
        fact("It loses some jobs.", "It loses some jobs.", need="N1", contradicts=True)
        fact("A licence costs 90 USD a year.", "A licence costs 90 USD a year.", need="N2", numbers=[{"value": "90", "unit": "USD/year", "observation": 1}])
        with pytest.raises(Refused, match="Everything this question needs is known"):
            call("search", {"query": "alpha queue something nice"})
        shown = call("dossier", {"question": "Q1"})["content"]
        assert "✅ N1 whether it retries failed jobs" in shown and "✅ N2" in shown
        done.append(call("done", {"answer": "It retries, and costs 90 USD a year."})["done"])
        raise Stop

    with pytest.raises(Stop):
        begin(world, TECH, ("technology",), {"investigate": looks}, {"decide": "I will pick one", "use": "our orders service", "fits": "our orders service", "runs": "our own data centre",
                                                                     "limits": "in our own data centre"}).run()
    assert done == [True]


def test_the_plan_says_what_counts_and_what_is_needed_and_the_person_sees_it(world):
    seen = []

    def poor(call, task):
        with pytest.raises(Refused) as refused:
            call("plan", {k: v for k, v in PLAN.items() if k != "options_are"})
        seen.append(str(refused.value))
        with pytest.raises(Refused, match="Q2, Q4: make them one question"):
            call("plan", {**PLAN, "questions": [*PLAN["questions"], {**PLAN["questions"][1], "text": "Which retry failed jobs?"}]})
        call("plan", {**PLAN, "questions": [{**PLAN["questions"][0], "needs": ["a list of queues"]}, *PLAN["questions"][1:]]})

    driver = Driver(world.info, {**AGENTS, "plan": poor})
    driver.start(ASK, ("comparison",), parts=PARTS)
    driver.run()
    assert "what counts as an option here and what does not" in seen[0]
    assert "What counts as an option: A job queue a service can use; no payment service" in driver.waiting()["detail"]
    with store(world) as opened:
        assert plan.funnel(opened.read(), "RS-001") and plan.find(opened.read(), "RS-001", "Q1")["needs"] == []


def test_a_research_from_before_the_funnel_keeps_its_rules(world, monkeypatch):
    monkeypatch.setattr(plan, "RULES", 1)  # as if it had been planned by the version before

    def looks(call, task):
        source = call("search", {"query": "queue"})["discovery_id"]
        assert source and world.asked[-1][1] == 10
        assert call("candidate", {"name": "Anything"})["new"] is True
        raise Stop

    driver = begin(world, PLAN, agents={"investigate": looks})
    with pytest.raises(Stop):
        driver.run()
    with store(world) as opened:
        connection = opened.read()
        assert comparison.rules(connection, "RS-001") == (20, 10, 5) and not comparison.not_seen(connection, "RS-001") and board.saved_page(connection, "RS-001", "https://x.example") is None
        assert not sessions.happened(connection, "RS-001", "opened", 1) and limits._limited(connection, {"role": "investigate", "question": "Q1", "session_id": "RS-001"}) is False
        assert flow.tries(connection, "RS-001", "Q1") == 0


def test_competitors_are_collected_the_same_way_but_no_winner_is_chosen(world):
    """At most forty that fit, each judged by its own page, the best ten looked at closely; the questions after it wait for that and are told only of those."""
    names, shown = shop(world, good=14, wrong=6), []
    planned = {"title": "Who else sells job queues?", "sources": [{"kind": "web", "why": "their own pages"}], "options_are": "A seller of job queues; no payment service",
               "questions": [{"text": "Who are the competitors?", "aspect": "wide", "done_when": "-", "serves": "compare job queues"},
                             *({"text": f"What about the {a}?", "aspect": a, "done_when": "It is known", "needs": [f"the {a}"], "serves": "compare job queues", "after": ["Q1"]} for a in ("groups", "profile", "gaps"))]}

    def looks(call, task):
        if question(task) == "Q1":
            collect(call, names)
            call("search", {"query": "another word for queues"})
            call("search", {"query": "background work for services"})
            call("done", {"answer": "They are listed."})
            return
        shown.append(call("dossier", {"question": question(task)})["content"])
        raise Stop

    def sorts(call, task):
        return sorts_all(call, task, by_page) if "sorting" in task["title"] else AGENTS["second"](call, task)

    driver = begin(world, planned, ("competitive",), {"investigate": looks, "second": sorts},
                   {"decide": "I will pick one", "yours": "our orders service", "place": "in our own data centre", "better": "it must retry failed jobs", "limits": "in our own data centre"})
    with pytest.raises(Stop):
        driver.run()
    found = list(stages(world).values())
    assert (found.count("new"), found.count("later"), found.count("other")) == (10, 4, 6)
    assert "Options (10 of the 20 found)" in shown[0] and "Pay01" not in shown[0]
    with store(world) as opened:
        assert coverage.checks(opened.read(), world.info, "RS-001", "Q3")["missing"][0].startswith("Everything"), "no must-haves and no finalists are asked for here"


def test_what_is_asked_later_in_a_comparison_can_be_answered(world):
    """"Look into something again" on a comparison made another question that only collects names, so nothing could be recorded for it."""
    driver = begin(world, PLAN)
    with store(world) as opened, opened.transaction() as connection:
        added = plan.add_question(connection, "RS-001", {"text": "Does it lose jobs?", "done_when": "We know", "serves": "it must retry failed jobs"}, found_by="", actor="human:Sam")
        assert added["aspect"] == "asked" and coverage._options(connection, "RS-001", added) is None
        assert limits.finding(connection, world.info, {"role": "investigate", "question": added["id"], "session_id": "RS-001"}, {}, contested=False) == ""
    assert driver.started


@pytest.mark.usefixtures("planned_before")
def test_who_looks_for_the_opposite_has_pages_of_its_own(world):
    begin(world, TECH, ("technology",), None, {"decide": "I will pick one", "use": "our orders service", "fits": "our orders service", "runs": "our own data centre", "limits": "in our own data centre"})
    first, against = ({"role": role, "question": "Q1", "session_id": "RS-001"} for role in ("investigate", "challenge"))
    with store(world) as opened, opened.transaction() as connection:
        limits.opened(connection, first, "https://alphaq.example/home", {"depth": 1})
        for page in ("a", "b"):
            limits.opened(connection, first, f"https://alphaq.example/{page}", limits.opening(connection, world.info, first, f"https://alphaq.example/{page}", from_result=False))
        with pytest.raises(DridhError, match="2 more pages from here were read already"):
            limits.opening(connection, world.info, first, "https://alphaq.example/c", from_result=False)
        for page in ("c", "d"):
            limits.opened(connection, against, f"https://alphaq.example/{page}", limits.opening(connection, world.info, against, f"https://alphaq.example/{page}", from_result=False))
        with pytest.raises(DridhError, match="were read already"):
            limits.opening(connection, world.info, against, "https://alphaq.example/e", from_result=False)
