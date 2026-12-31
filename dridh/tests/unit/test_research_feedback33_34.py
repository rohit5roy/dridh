"""Regression tests for FEEDBACK-033 and FEEDBACK-034 fixes."""

from __future__ import annotations

import json
import re
from types import SimpleNamespace

import pytest
from research_driver import AGENTS, CODE_PLAN, Driver, look_in_code, make_project

from dridh.common.errors import DridhError
from dridh.research import calculator, comparison, evidence, findings, flow, ready, report, review, rounds, sessions, view
from dridh.state.store import StateStore


def _start_code_research(tmp_path, monkeypatch, *, question_text: str = "can our queue send the same job twice? need to know if we fix it or replace it", extra_plan: dict | None = None):
    monkeypatch.setattr(ready, "jev_ready", lambda workspace: {"ok": True, "detail": "judge answers", "did": ""})
    monkeypatch.setattr(review, "judge", lambda workspace, claims, opener=None: {"answers": {c["finding_id"]: 0.97 for c in claims}, "by": "judge", "detail": ""})
    info = make_project(tmp_path)
    parts = {"decide": "need to know if we fix it or replace it", "area": "our queue", "change": "fix it or replace it", "limits": "need to know"}
    planned = {**CODE_PLAN, "questions": [{**q, "serves": "our queue"} for q in CODE_PLAN["questions"]], **(extra_plan or {})}
    return info, parts, planned


# ------------------------------------------------------------------------------------------------ FEEDBACK-033


def test_d58_no_third_run_via_only_wording_correction(tmp_path, monkeypatch):
    """Once a question has used 2 investigate runs, an only_wording review must never trigger a 3rd run (D58)."""
    info, parts, planned = _start_code_research(tmp_path, monkeypatch)
    driver = Driver(info, {**AGENTS, "plan": lambda call, task: call("plan", planned)})
    driver.bridge("research.start", {"kinds": ["codebase"], "person_messages": ["hello", "can our queue send the same job twice? need to know if we fix it or replace it"], "parts": parts}, agent="dridh/coordinator", session="ses_chat")
    driver.run()
    driver.answer("start")
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as conn:
        t1 = flow.add(conn, "RS-001", "investigate", question="Q1", attempt=1)
        t2 = flow.add(conn, "RS-001", "investigate", question="Q1", attempt=2)
        conn.execute("UPDATE research_task SET state='DONE', ended_at=created_at WHERE id IN (?, ?)", (t1, t2))
        r1 = flow.add(conn, "RS-001", "review", question="Q1", attempt=2)
        conn.execute("UPDATE research_task SET state='DONE', ended_at=created_at WHERE id=?", (r1,))
        review._want(conn, "RS-001", [{"place": "Q1", "what": "Tighten wording of Q1", "why": "Clarity for reader", "needs": "wording"}], r1)
        sessions._event(conn, "RS-001", rounds.WORDING, "agent:dridh/reviewer", detail={"question": "Q1", "task": r1})
        now = rounds.standing(conn, info, "RS-001")
    assert now["Q1"]["tries"] == 2
    assert now["Q1"]["next"] == "", "must not spawn a 3rd correction run when 2 tries are already used"


def test_d57_question_never_settled_while_investigator_running(tmp_path, monkeypatch):
    """A question stays 'open' while any investigator task for it is RUNNING (D57)."""
    info, parts, planned = _start_code_research(tmp_path, monkeypatch)
    driver = Driver(info, {**AGENTS, "plan": lambda call, task: call("plan", planned)})
    driver.bridge("research.start", {"kinds": ["codebase"], "person_messages": ["hello", "can our queue send the same job twice? need to know if we fix it or replace it"], "parts": parts}, agent="dridh/coordinator", session="ses_chat")
    driver.run()
    driver.answer("start")
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as conn:
        t1 = flow.add(conn, "RS-001", "investigate", question="Q1", attempt=1)
        t2 = flow.add(conn, "RS-001", "investigate", question="Q1", attempt=2)
        conn.execute("UPDATE research_task SET state='DONE', ended_at=created_at WHERE id=?", (t1,))
        conn.execute("UPDATE research_task SET state='RUNNING' WHERE id=?", (t2,))
        now = rounds.standing(conn, info, "RS-001")
    assert now["Q1"]["state"] == "open", "Q1 must remain open while task 2 is still RUNNING"


def test_whole_review_caps_doc_level_fix_rounds_at_two(tmp_path, monkeypatch):
    """Whole-document review triggers at most 2 single-agent doc-level fix rounds, then moves to report."""
    info, parts, planned = _start_code_research(tmp_path, monkeypatch)
    whole_reviews, doc_fixes = [], []

    def judges(call, task):
        if not task["title"].endswith("the whole"):
            ids = re.findall(r"Q\d+-F\d+", task["prompt"])
            call("review", {"claims": [{"finding": i, "proven": True, "why": "The line proves it"} for i in ids], "concerns": []})
            return
        whole_reviews.append(task)
        found = re.findall(r"Q\d+-F\d+", task["prompt"])
        claims = [{"finding": f, "proven": True, "why": "The line proves it"} for f in found]
        call("review", {
            "claims": claims,
            "concerns": [
                {"place": "Q1", "what": "Clarify retry behavior in Q1", "why": "Core to decision", "needs": "evidence"},
                {"place": "Q2", "what": "Verify queue storage in Q2", "why": "Core to decision", "needs": "wording"},
            ],
            "against": [
                {"question": "Q1", "what": "Check if a deduplication guard exists in queue"},
                {"question": "Q3", "what": "Check if persistence is enabled elsewhere"},
            ],
        })

    def fix_run(call, task):
        doc_fixes.append(task)
        call("note", {"kind": "dead_end", "text": "Checked all points in one doc-level pass", "question": "Q1"})
        call("done", {"answer": "All document-level checks completed."})

    driver = Driver(info, {**AGENTS, "plan": lambda call, task: call("plan", planned), "investigate": look_in_code, "review": judges, "challenge": fix_run})
    driver.bridge("research.start", {"kinds": ["codebase"], "person_messages": ["hello", "can our queue send the same job twice? need to know if we fix it or replace it"], "parts": parts}, agent="dridh/coordinator", session="ses_chat")
    driver.run()
    driver.answer("start")
    driver.run()

    assert len(whole_reviews) == 2, "at most 2 whole-document reviews"
    assert len(doc_fixes) == 2, "at most 2 single-agent doc-level fix rounds"
    assert "Q1" in doc_fixes[0]["prompt"] and "Q2" in doc_fixes[0]["prompt"] and "Q3" in doc_fixes[0]["prompt"]
    assert driver.waiting()["kind"] == "research.report"


def test_hard_caps_on_put_back_empty_retries_second_opinions_and_report_writes(tmp_path, monkeypatch):
    """put_back, empty-turn retries, second opinions, and report rewrites all stop at hard limits."""
    info, parts, planned = _start_code_research(tmp_path, monkeypatch)
    driver = Driver(info, {**AGENTS, "plan": lambda call, task: call("plan", planned)})
    driver.bridge("research.start", {"kinds": ["codebase"], "person_messages": ["hello", "can our queue send the same job twice? need to know if we fix it or replace it"], "parts": parts}, agent="dridh/coordinator", session="ses_chat")
    driver.run()
    driver.answer("start")

    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as conn:
        # 1) put_back fails task cleanly after MAX_RESTARTS
        tid = flow.add(conn, "RS-001", "investigate", question="Q1", attempt=1)
        conn.execute("UPDATE research_task SET state='RUNNING', starts=?, opencode_session_id='s_fail' WHERE id=?", (flow.MAX_RESTARTS, tid))
        res = flow.ended(conn, "s_fail", "failed", "502 bad gateway")
        assert res["failed"] is True and res["waits"] == 0
        assert flow.task(conn, tid)["state"] == "FAILED"

        # 2) empty-turn retry fails non-investigator task after MAX_EMPTY_RETRIES
        rtid = flow.add(conn, "RS-001", "review", question="Q1", attempt=1)
        conn.execute("UPDATE research_task SET state='RUNNING', starts=?, opencode_session_id='s_empty' WHERE id=?", (flow.MAX_EMPTY_RETRIES, rtid))
        for _ in range(2):
            sessions._event(conn, "RS-001", "nudged", "dridh", detail={"task": rtid})
        res2 = flow.ended(conn, "s_empty", "succeeded", "")
        assert res2["failed"] is True
        assert flow.task(conn, rtid)["state"] == "FAILED"

        # 3) second-opinion cap (MAX_SECOND_OPINIONS) stops spawning additional 'second' agents
        for i in range(review.MAX_SECOND_OPINIONS):
            flow.add(conn, "RS-001", "second", question="Q1", told=json.dumps([f"Q1-F{i+1}"]))
        rev_task = {"id": rtid, "session_id": "RS-001", "question": "Q1"}
        before_count = len(flow.tasks(conn, "RS-001", role="second"))
        review.after_jev(conn, rev_task, [{"finding_id": "Q1-F99"}], {"answers": {}, "by": "", "detail": "down"})
        after_count = len(flow.tasks(conn, "RS-001", role="second"))
        assert after_count == before_count, "must not spawn more second-opinion agents once cap is reached"

    # 4) Report writes capped at 2 for rounds-based research (not 3)
    write_count = 0

    def always_flag(call, task):
        call("report.read")
        call("report.review", {
            "understood": {"asked": "Whether a job can be sent twice", "why": "Fix or replace", "found": "Yes", "do": "Fix it"},
            "concerns": [{"what": "Add even more detail to paragraph one", "why": "Extra clarity", "needs": "wording"}],
        })

    def counting_write(call, task):
        nonlocal write_count
        write_count += 1
        AGENTS["write"](call, task)

    info2, parts2, planned2 = _start_code_research(tmp_path / "r2", monkeypatch)
    d2 = Driver(info2, {**AGENTS, "plan": lambda call, task: call("plan", planned2), "write": counting_write, "review-report": always_flag})
    d2.bridge("research.start", {"kinds": ["codebase"], "person_messages": ["hello", "can our queue send the same job twice? need to know if we fix it or replace it"], "parts": parts2}, agent="dridh/coordinator", session="ses_chat")
    d2.run()
    d2.answer("start")
    d2.run()
    assert write_count == 2, f"rounds report should be written at most 2 times, got {write_count}"
    assert d2.waiting()["kind"] == "research.report"


def test_total_agent_cap_and_start_form_and_reopen_status(tmp_path, monkeypatch):
    """Total agent cap is shown on Start form, tracked in progress, and stops spawning when reached; reopen reason is shown (D25)."""
    info, parts, planned = _start_code_research(tmp_path, monkeypatch)
    driver = Driver(info, {**AGENTS, "plan": lambda call, task: call("plan", planned)})
    driver.bridge("research.start", {"kinds": ["codebase"], "person_messages": ["hello", "can our queue send the same job twice? need to know if we fix it or replace it"], "parts": parts}, agent="dridh/coordinator", session="ses_chat")
    driver.run()

    start_card = driver.waiting()["detail"]
    assert "Limits: at most 2 tries per question" in start_card
    driver.answer("start")

    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as conn:
        t1 = flow.add(conn, "RS-001", "investigate", question="Q1", attempt=1)
        conn.execute("UPDATE research_task SET state='RUNNING', owner='w1' WHERE id=?", (t1,))
        sessions._event(conn, "RS-001", "reopened", "agent:dridh/reviewer", detail={"question": "Q1", "concerns": 3, "task": 99})
        progress = flow._progress(conn, info, "w1")
        assert progress and "Q1 reopened: 3 concerns" in progress[0]["line"]
        assert "agents:" in progress[0]["line"] and "used" in progress[0]["line"] and " of " not in progress[0]["line"].split("agents:")[1]

        summary = view.summary(conn, info, "RS-001")
        assert summary["agents_max"] >= 12 and summary["agents_used"] >= 1
        assert "Q1 reopened: 3 concerns" in summary["reopened"]

        # Exhaust agent cap and verify rounds.advance moves to write-up instead of spawning more investigations
        conn.execute("UPDATE research_task SET state='DONE', ended_at=created_at WHERE id=?", (t1,))
        limit = flow.max_agents(conn, "RS-001")
        while flow.agents_used(conn, "RS-001") < limit - 2:
            tid = flow.add(conn, "RS-001", "investigate", question="Q2", attempt=1)
            conn.execute("UPDATE research_task SET state='DONE', ended_at=created_at WHERE id=?", (tid,))
        rounds.advance(conn, info, "RS-001")
        open_tasks = flow._open(conn, "RS-001")
        assert [t["role"] for t in open_tasks] == ["write"], "when agent cap is reached, stop investigating and move directly to report write"


def test_d51_d54_d55_comparison_guards(tmp_path, monkeypatch):
    """D54 sort summary logged; D55 blocks assumption-based rejections and out->short; D51 blocks exemplar scoring."""
    info, parts, planned = _start_code_research(tmp_path, monkeypatch, extra_plan={
        "options_are": "Managed email delivery providers",
        "must_haves": ["Supports SMTP and REST API"],
        "criteria": [{"id": "cost", "name": "Monthly cost", "weight": 100, "why": "Budget", "based_on": "judgement",
                      "kind": "numeric", "direction": "lower", "unit": "USD/month", "definition": "Price at 100k", "evidence": "Pricing page"}],
    })
    driver = Driver(info, {**AGENTS, "plan": lambda call, task: call("plan", planned)})
    driver.bridge("research.start", {"kinds": ["codebase"], "person_messages": ["hello", "can our queue send the same job twice? need to know if we fix it or replace it"], "parts": parts}, agent="dridh/coordinator", session="ses_chat")
    driver.run()
    driver.answer("start")

    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as conn:
        for name in ("Amazon SES", "Resend", "Use one external email infrastructure"):
            comparison.add_candidate(conn, "RS-001", name=name, url=f"https://{comparison.key_of(name)}.example" if "Amazon" in name or "Resend" in name else "", line="Email option", actor="agent:dridh/investigator")
        # D54: finish_sort records sort_summary when options are deferred or excluded
        sessions._event(conn, "RS-001", "sorted", "agent:dridh/reviewer", detail={"task": 1, "marks": {"amazon-ses": 9, "resend": 8, "use-one-external-email-infrastructure": 0}})
        comparison.finish_sort(conn, "RS-001", 1, ["amazon-ses"])
        sort_ev = conn.execute("SELECT detail_json FROM research_session_event WHERE session_id='RS-001' AND event='sort_summary'").fetchone()
        assert sort_ev is not None
        detail = json.loads(sort_ev[0])
        assert "Resend" in detail["deferred"] and "Use one external email infrastructure" in detail["excluded"]

        # Capture real code evidence for findings
        pricing_file = info.project_root / "orders" / "pricing.txt"
        pricing_file.write_text("Resend Scale costs 90 USD/month for 100,000 emails.\nAmazon SES supports SMTP and REST API.\n", encoding="utf-8")
        ev = evidence.capture_code(conn, info, session_id="RS-001", repository="main", root=info.project_root, path="orders/pricing.txt", lines=(1, 2), excerpts=[], actor="agent:dridh/investigator")
        quote_price = {"source": ev["evidence_id"], "words": "Resend Scale costs 90 USD/month for 100,000 emails."}
        quote_ses = {"source": ev["evidence_id"], "words": "Amazon SES supports SMTP and REST API."}

        # D55: reject ruling out on a calculation with assumed retail price
        f_assumed = findings.record_finding(conn, info, session_id="RS-001", question="Q1", claim="Resend has negative margin at assumed retail price.",
                                            proves="Margin below zero", about="product", classification="INFERRED", reasoning="Assumed retail plan",
                                            assumptions=["Retail Growth plan priced at $79/month"], quotes=[quote_price], actor="agent:dridh/investigator")
        with pytest.raises(DridhError, match="cannot be ruled out on a must-have using assumptions"):
            comparison.decide(conn, "RS-001", name="Resend", stage="out", misses="M1", why="Margin is negative", finding=f_assumed["finding_id"])

        f_calc_src = findings.record_finding(conn, info, session_id="RS-001", question="Q1", claim="Resend Scale costs 90 USD/month.",
                                             proves="Published price", about="product", classification="VERIFIED",
                                             numbers=[{"value": "90", "unit": "USD/month", "observation": 1}],
                                             quotes=[quote_price], actor="agent:dridh/investigator")
        calc = calculator.record_calculation(conn, info, session_id="RS-001", record={
            "metric": "gross_margin", "formula": "retail - cost", "unit": "USD/month",
            "inputs": [
                {"name": "retail", "value": "79", "unit": "USD/month", "assumption": True, "rationale": "Hypothetical plan"},
                {"name": "cost", "value": "90", "unit": "USD/month", "finding": f_calc_src["finding_id"]},
            ],
        }, actor="agent:dridh/investigator")
        f_with_calc = findings.record_finding(conn, info, session_id="RS-001", question="Q1", claim="Resend has a negative monthly gross margin under the assumed plan.",
                                              proves="Negative margin", about="product", classification="INFERRED", reasoning="From calc",
                                              numbers=[{"value": "-11", "unit": "USD/month", "calculation": calc["calculation_id"]}],
                                              quotes=[quote_price], actor="agent:dridh/investigator")
        with pytest.raises(DridhError, match="calculation with assumed values"):
            comparison.decide(conn, "RS-001", name="Resend", stage="out", misses="M1", why="Negative margin", finding=f_with_calc["finding_id"])

        # D51: reject scoring an approach using another shortlisted option as its exemplar
        for extra_name in ("Resend", "Postmark", "Mailgun", "Brevo"):
            comparison.add_candidate(conn, "RS-001", name=extra_name, url=f"https://{extra_name.lower()}.example", line="Email provider", actor="agent:dridh/investigator")
            f_ex = findings.record_finding(conn, info, session_id="RS-001", question="Q1", claim=f"{extra_name} supports SMTP and REST API.",
                                           proves="Meets M1", about="product", classification="VERIFIED", quotes=[quote_ses], actor="agent:dridh/investigator")
            comparison.decide(conn, "RS-001", name=extra_name, stage="meets", meets="M1", why="Supports SMTP", finding=f_ex["finding_id"])
        f_ses = findings.record_finding(conn, info, session_id="RS-001", question="Q1", claim="Amazon SES supports SMTP and REST API.",
                                        proves="Meets M1", about="product", classification="VERIFIED", quotes=[quote_ses], actor="agent:dridh/investigator")
        comparison.decide(conn, "RS-001", name="Amazon SES", stage="meets", meets="M1", why="Supports SMTP", finding=f_ses["finding_id"])
        f_path = findings.record_finding(conn, info, session_id="RS-001", question="Q1",
                                         claim="Use one external email infrastructure is scored using Amazon SES as its single-provider exemplar.",
                                         proves="Same as SES", about="product", classification="INFERRED", reasoning="Exemplar", quotes=[quote_ses], actor="agent:dridh/investigator")
        comparison.decide(conn, "RS-001", name="Use one external email infrastructure", stage="meets", meets="M1", why="Supports SMTP", finding=f_path["finding_id"])
        comparison.decide(conn, "RS-001", name="Amazon SES", stage="short", why="Lowest delivery cost", finding=f_ses["finding_id"])
        with pytest.raises(DridhError, match="cannot be scored using another shortlisted option"):
            comparison.decide(conn, "RS-001", name="Use one external email infrastructure", stage="short",
                              why="Scored using Amazon SES as its single-provider exemplar", finding=f_path["finding_id"])


# ------------------------------------------------------------------------------------------------ FEEDBACK-034


def test_d60_rejects_paraphrased_quotes(tmp_path, monkeypatch):
    """Paraphrased text labeled as a quote is refused at quote() and record_finding() (D60)."""
    info, parts, planned = _start_code_research(tmp_path, monkeypatch)
    driver = Driver(info, {**AGENTS, "plan": lambda call, task: call("plan", planned)})
    driver.bridge("research.start", {"kinds": ["codebase"], "person_messages": ["hello", "can our queue send the same job twice? need to know if we fix it or replace it"], "parts": parts}, agent="dridh/coordinator", session="ses_chat")
    driver.run()
    driver.answer("start")

    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as conn:
        ev = evidence.capture_code(conn, info, session_id="RS-001", repository="main", root=info.project_root, path="orders/queue.py", lines=(1, 6), excerpts=[], actor="agent:dridh/investigator")
        with pytest.raises(DridhError, match="never a paraphrase"):
            evidence.quote(conn, info, ev["evidence_id"], "Paraphrased from the source: jobs are stored in a list.")
        with pytest.raises(DridhError, match="never a paraphrase"):
            findings.record_finding(conn, info, session_id="RS-001", question="Q1",
                                    claim="Paraphrased from the source: jobs live in memory.",
                                    proves="In-memory queue", about="code", classification="UNVERIFIED",
                                    why_unverified="Not verified", quotes=[], actor="agent:dridh/investigator")


def test_d59_footnote_prefers_substantive_quote_over_page_header():
    """Report footnotes pick the substantive sentence instead of a short page title/header (D59)."""
    dossier = {
        "findings": [{
            "finding_id": "Q1-F1", "claim": "SES costs $0.10 per 1,000 emails.", "classification": "VERIFIED",
            "evidence": [
                {"evidence_id": "EV-001", "revision": 1, "ref": "EV-001.1@1"},
                {"evidence_id": "EV-001", "revision": 1, "ref": "EV-001.2@1"},
            ],
        }],
        "evidence": [{
            "evidence_id": "EV-001", "revision": 1, "type": "WEB",
            "source": {"title": "Amazon SES Pricing", "url": "https://aws.amazon.com/ses/pricing/"},
            "excerpts": [
                {"id": "EV-001.1", "text": "Amazon SES Pricing"},
                {"id": "EV-001.2", "text": "You pay $0.10 for every 1,000 emails you send with Amazon SES."},
            ],
        }],
        "calculations": [],
    }
    rendered = report._numbered("SES is cheap [^Q1-F1].", dossier, {"estimates": []})
    assert "You pay $0.10 for every 1,000 emails you send with Amazon SES." in rendered
    assert "“Amazon SES Pricing”" not in rendered


def test_d61_rejects_handwave_for_multi_item_asked_sections():
    """Multi-item requested report sections cannot be dismissed as 'covered across its parts' (D61)."""
    specs = [{
        "part": "20. Final Questions the Research Must Answer",
        "as": "content",
        "their_words": "1. Is the market attractive?\n2. How large are the markets?\n3. What are the growth trends?\n4. Who are the leaders?",
    }]
    problems = report._check_asked_sections(specs, {
        "20. Final Questions the Research Must Answer": "All 4 questions are covered across the report's parts [Q1-F1].",
    })
    assert problems and "do not claim they are covered across other parts" in problems[0]

    good = report._check_asked_sections(specs, {
        "20. Final Questions the Research Must Answer": (
            "1. Yes, attractive for a focused niche [Q1-F1].\n"
            "2. Global email API market is $X billion [Q2-F1].\n"
            "3. Growing at Y% CAGR [Q2-F2].\n"
            "4. Not found: exact share per category is not publicly disclosed."
        ),
    })
    assert good == []


def test_d62_huge_query_is_summarized_in_report_not_repeated():
    """Huge queries are summarized in the report with a pointer to the verbatim dossier (D62); short queries stay verbatim."""
    short = "Can our queue send the same job twice?"
    assert report._asked_block(short) == [f"> {short}"]

    huge = "\n".join(f"{i}. Detailed requirement line number {i} covering B2B SaaS workflows and compliance." for i in range(1, 120))
    block = report._asked_block(huge)
    joined = "\n".join(block)
    assert len(joined) < 1200, "huge query must not bloat the report"
    assert "001-RESEARCH-DOSSIER.md" in joined
    assert "kept word for word" in joined


def test_d63_deduplicates_search_warnings_and_chunks_long_jev_claims(tmp_path, monkeypatch):
    """Repeated search engine refusal warnings collapse to one line; long multi-quote claims fit Jev by chunking (D63)."""
    info, parts, planned = _start_code_research(tmp_path, monkeypatch)
    driver = Driver(info, {**AGENTS, "plan": lambda call, task: call("plan", planned)})
    driver.bridge("research.start", {"kinds": ["codebase"], "person_messages": ["hello", "can our queue send the same job twice? need to know if we fix it or replace it"], "parts": parts}, agent="dridh/coordinator", session="ses_chat")
    driver.run()

    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as conn:
        for engines in ("bing, duckduckgo", "bing, google", "duckduckgo, google", "bing, duckduckgo, google", "bing, yahoo"):
            ready.record(conn, "RS-001", "search", True, f"works, but these engines refuse now: {engines}", did=f"fewer engines answer ({engines} refuse now), so less is found")
        troubles = ready.troubles(conn, "RS-001")
    assert len(troubles) == 1, f"expected 1 consolidated search warning, got {len(troubles)}: {troubles}"
    assert "bing, duckduckgo, google, yahoo" in troubles[0]

    # Jev chunking: 3 quotes that together exceed MAX_STATE_CHARS (4000) still get evaluated by Jev without falling back
    monkeypatch.undo()
    evaluated: list[int] = []

    class FakeChain:
        enabled = True

        def evaluate(self, state, questions_list, fallback):
            evaluated.append(len(state))
            assert len(state) <= 4000
            return SimpleNamespace(decided_by_jev=True, answers={"proves": {"noul": 0.91}}, provider="jev", model="jev-1.13-free", detail="")

    from dridh.jev import providers

    monkeypatch.setattr(providers, "build_chain", lambda workspace, opener=None: FakeChain())
    long_quote = "A" * 1600
    claim = {
        "finding_id": "Q1-F1",
        "claim": "The service supports webhooks and retries.",
        "reasoning": None,
        "quotes": [
            {"place": "Docs 1", "text": long_quote, "around": long_quote + " " * 200},
            {"place": "Docs 2", "text": long_quote, "around": long_quote + " " * 200},
            {"place": "Docs 3", "text": long_quote, "around": long_quote + " " * 200},
        ],
    }
    res = review.judge(info, [claim])
    assert res["answers"]["Q1-F1"] == pytest.approx(0.91)
    assert len(evaluated) >= 2, "quotes were chunked so Jev evaluated all of them under MAX_STATE_CHARS"


def test_failed_plan_does_not_respawn_infinitely_until_reentered(tmp_path, monkeypatch):
    """When a plan task fails after MAX_RESTARTS, advance() stops spawning new plan tasks until PLANNING is re-entered."""
    info, parts, _ = _start_code_research(tmp_path, monkeypatch)
    driver = Driver(info, {})
    driver.bridge(
        "research.start",
        {"kinds": ["codebase"], "person_messages": ["hello", "can our queue send the same job twice? need to know if we fix it or replace it"], "parts": parts},
        agent="dridh/coordinator",
        session="ses_chat",
    )
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as conn:
        t1 = flow.tasks(conn, "RS-001", role="plan")[0]
        conn.execute("UPDATE research_task SET state='RUNNING', starts=?, opencode_session_id='ses_plan_1' WHERE id=?", (flow.MAX_RESTARTS, t1["id"]))
        res = flow.ended(conn, "ses_plan_1", "failed", "upstream invalid_request_error")
        assert res["failed"] is True
        flow.advance(conn, info, "RS-001")
        flow.advance(conn, info, "RS-001")
        assert len(flow.tasks(conn, "RS-001", role="plan")) == 1
        # Pausing and resuming re-enters PLANNING and allows a fresh plan attempt.
        sessions.stop(conn, "RS-001", "person")
        sessions.resume(conn, "RS-001", "person")
        flow.advance(conn, info, "RS-001")
        assert len(flow.tasks(conn, "RS-001", role="plan")) == 2


def test_tool_schema_omits_empty_property_anyof_branches():
    """Grammar compilers reject empty properties: {} branches or bare type=object nodes without additionalProperties."""
    from dridh.research import operations

    def _check_objects(node: object, path: str) -> None:
        if isinstance(node, dict):
            if node.get("type") == "object" and not node.get("properties"):
                assert node.get("additionalProperties"), f"{path}: bare object without properties or additionalProperties breaks xgrammar"
            for key, value in node.items():
                _check_objects(value, f"{path}.{key}")
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                _check_objects(item, f"{path}[{idx}]")

    for agent in (None, *operations.agents()):
        schema = operations.tool_schema(agent)
        payload = schema["properties"]["payload"]
        for branch in payload.get("anyOf", []):
            assert branch.get("properties"), f"{agent or 'all'}: empty properties branch {branch.get('title')} breaks xgrammar"
        _check_objects(schema, agent or "all")
    assert "research.capabilities" in operations.tool_schema("dridh/researcher")["properties"]["operation"]["enum"]
    assert "research.report.read" in operations.tool_schema("dridh/reviewer")["properties"]["operation"]["enum"]

