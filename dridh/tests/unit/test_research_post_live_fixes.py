"""Unit tests for all 9 fixes uncovered during the live RS-001 study."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from research_driver import AGENTS, CODE_PLAN, Driver, make_project

from dridh.common.errors import DridhError
from dridh.research import findings, flow, question, ready, report, structure, trust, web_evidence
from dridh.research.web_capture import Fetched
from dridh.state.store import StateStore


def _start_code_session(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(ready, "jev_ready", lambda workspace: {"ok": True, "detail": "judge answers", "did": ""})
    info = make_project(tmp_path)
    parts = {"decide": "need to know if we fix it or replace it", "area": "our queue", "change": "fix it or replace it", "limits": "need to know"}
    planned = {**CODE_PLAN, "questions": [{**q, "serves": "our queue"} for q in CODE_PLAN["questions"]]}
    driver = Driver(info, {**AGENTS, "plan": lambda call, task: call("plan", planned)})
    driver.bridge(
        "research.start",
        {"kinds": ["codebase"], "person_messages": ["hello", "can our queue send the same job twice? need to know if we fix it or replace it"], "parts": parts},
        agent="dridh/coordinator",
        session="ses_chat",
    )
    driver.run()
    driver.answer("start")
    return info


def test_fix1_calculation_inputs_allowed_in_prose_but_not_key_numbers():
    """Cited calculation inputs work in report prose, while key_numbers stays restricted to outputs (and accepts % for ratios)."""
    dossier = {
        "findings": [],
        "calculations": [
            {
                "calculation_id": "CAL-001",
                "metric": "Proposed tier mix blended ARPU",
                "formula": "starter_share * starter_price + growth_share * growth_price + scale_share * scale_price",
                "output": {"value": "53", "unit": "USD/month"},
                "inputs": [
                    {"name": "starter_price", "value": "19", "unit": "USD/month"},
                    {"name": "growth_price", "value": "49", "unit": "USD/month"},
                    {"name": "scale_price", "value": "149", "unit": "USD/month"},
                    {"name": "starter_emails", "value": "10000", "unit": "email/month"},
                    {"name": "growth_emails", "value": "50000", "unit": "email/month"},
                    {"name": "scale_emails", "value": "250000", "unit": "email/month"},
                ],
            },
            {
                "calculation_id": "CAL-002",
                "metric": "Growth tier gross margin on raw SES",
                "formula": "(price - cost) / price",
                "output": {"value": "0.8558", "unit": "ratio"},
                "inputs": [{"name": "price", "value": "49", "unit": "USD/month"}],
            },
        ],
    }
    sentence = "Proposed tiers are Starter $19/month for 10,000 emails, Growth $49/month for 50,000, and Scale $149/month for 250,000 [CAL-001]."
    assert report._check_numbers("parts.verdict", sentence, ["CAL-001"], dossier, {}, []) == []
    # An unrecorded number is still rejected.
    assert report._check_numbers("parts.verdict", "Starter is $99/month [CAL-001].", ["CAL-001"], dossier, {}, [])
    # key_numbers must not surface an input-only number as a recorded key output.
    assert report.key_record(dossier, {}, {"ref": "CAL-001", "value": "19", "unit": "USD/month"}) is None
    assert report.key_record(dossier, {}, {"ref": "CAL-001", "value": "53", "unit": "USD/month"}) is not None
    # Dimensionless ratio output <= 1 accepts percentage representation in key_numbers.
    ratio_rec = report.key_record(dossier, {}, {"ref": "CAL-002", "value": "85.6", "unit": "%"})
    assert ratio_rec is not None and str(ratio_rec["value"]) == "0.8558"


def test_fix2_rejects_meta_editorial_claims_but_allows_fiscal_quarters(tmp_path, monkeypatch):
    """findings.record_finding blocks internal edit directives and record IDs in claim while permitting fiscal quarters."""
    info = _start_code_session(tmp_path, monkeypatch)
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as conn:
        from dridh.research import evidence

        saved = evidence.capture_code(conn, info, session_id="RS-001", repository="project", root=info.project_root, path="orders/queue.py", lines=(1, 5), excerpts=[(1, 5)], actor="agent:dridh/investigator")
        excerpt = saved["excerpts"][0]["text"]
        for bad_claim in (
            "Q14's #1 gap must be reworded as a candidate hypothesis to test later.",
            "Q5 must report developer practitioner evidence without claiming a buyer persona.",
            "On the raw-SES stack, CAL-051 governs founder operability.",
            "This claim must be aligned with the chosen single stack.",
            "See EV-001 for the earlier pricing snapshot.",
        ):
            with pytest.raises(DridhError, match="not an internal edit instruction or record ID"):
                findings.record_finding(
                    conn,
                    info,
                    session_id="RS-001",
                    question="Q1",
                    claim=bad_claim,
                    proves="test",
                    about="code",
                    classification="VERIFIED",
                    quotes=[{"source": saved["evidence_id"], "words": excerpt}],
                    actor="agent:dridh/investigator",
                )
        # Fiscal quarter mentions must continue to pass.
        ok = findings.record_finding(
            conn,
            info,
            session_id="RS-001",
            question="Q1",
            claim="Revenue grew 32% in Q3 2026 according to the filing.",
            proves="Growth evidence",
            about="market",
            classification="UNVERIFIED",
            why_unverified="Placeholder for fiscal quarter wording check",
            quotes=[],
            actor="agent:dridh/investigator",
        )
        assert ok["finding_id"].startswith("Q1-F")


def test_fix3_blocks_dotted_part_keys_bare_q_tags_and_sanitizes_unable():
    """from_inside catches dotted section keys and stray [Q7]; _unable strips internal IDs, error codes, and private IPs."""
    for bad in ("See market.size for details.", "Inputs live in feasibility.assumptions.", "The directory is broad [Q7].", "See [Q1, Q2]."):
        assert question.from_inside(bad), f"expected leak detected in: {bad}"
    for good in ("Revenue grew in Q3 2026.", "It keeps records of each job [Q2-F1].", "See [Q1-F1, CAL-002]."):
        assert question.from_inside(good) == "", f"unexpected leak flag in: {good}"

    dossier = {
        "looked": [
            {
                "question": "Q12",
                "text": (
                    "Direct reads returned 403 (D-078#1/#2, EV-301); github.com was refused with AUTHORIZATION_DENIED "
                    "(resolves to private address 192.168.0.6, D-087#6); N1 Reddit primary reads blocked: D-161#1 returned 403."
                ),
            }
        ]
    }
    rendered = report._unable(dossier, {"id": "Q12", "tries": 2})
    for leaked in ("D-078", "D-087", "D-161", "EV-301", "AUTHORIZATION_DENIED", "192.168.0.6", "N1"):
        assert leaked not in rendered, f"internal detail leaked into _unable(): {leaked} in {rendered}"
    assert "a private address" in rendered and "blocked" in rendered


def test_fix4_list_ordinals_blanked_and_multi_item_asked_requires_list():
    """Numbered lists pass _check_numbers without treating ordinals as facts; multi-item asked sections require list lines."""
    dossier = {"findings": [{"finding_id": "Q1-F1", "claim": "SES costs $0.10 per 1,000 emails.", "numbers": [{"value": "0.10", "unit": "USD"}], "evidence": []}]}
    numbered_text = "1. Executive summary: viable niche [Q1-F1].\n2. Pricing: floor is $0.10 [Q1-F1].\n3. **Risk:** deliverability [Q1-F1]."
    assert report._check_numbers("asked[0].text", numbered_text, ["Q1-F1"], dossier, {}, []) == []
    # Inline numbers and decimals are still checked.
    assert report._check_numbers("asked[0].text", "1. Pricing is 3.5% [Q1-F1].", ["Q1-F1"], dossier, {}, [])

    specs = [{
        "part": "18. Final Research Deliverables",
        "as": "content",
        "their_words": "1. Executive summary\n2. Market landscape\n3. Competitor directory\n4. Pricing comparison",
    }]
    wall = "Executive summary: viable; " * 25 + "[Q1-F1]."
    problems = report._check_asked_sections(specs, {"18. Final Research Deliverables": wall})
    assert problems and "bulleted or numbered items" in problems[0]

    bulleted = "\n".join(f"- **Item {i}:** answered [Q1-F1]." for i in range(1, 5))
    assert report._check_asked_sections(specs, {"18. Final Research Deliverables": bulleted}) == []


def test_fix5_phase_and_mermaid_labels_trim_on_word_boundaries(tmp_path, monkeypatch):
    """structure.phases trims cleanly up to 140 chars without mid-word breaks; _mermaid_label strips dangling separators."""
    info = _start_code_session(tmp_path, monkeypatch)
    long_name = "Public launch, competitor-alternative content and developer community launch — first 10 customers validated across US SaaS teams"
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as conn:
        structure.phases(
            conn,
            "RS-001",
            {"title": "Phased launch roadmap for solo bootstrapped SaaS startup", "proposal": True, "phases": [{"id": "P0", "name": long_name, "days": 30}]},
            "agent:dridh/investigator",
        )
        saved = structure.charts_of(conn, "RS-001")["phases"]["phases"][0]["name"]
    assert saved == long_name  # fits within 140 chars intact

    label = report._mermaid_label("Public launch and developer community launch — first customers", 48)
    assert label.endswith("…") and not label.endswith("—…") and not label.endswith("f…")


def test_fix6_ratio_margins_formatted_as_percentages():
    """Dimensionless [0, 1] margins/ratios format as percentages while ratios > 1 stay numeric."""
    assert report.measure("0.8558", "1", as_percent=True) == "85.58%"
    assert report.measure("-0.40", "ratio") == "-40%"
    assert report.measure("1.53", "ratio") == "1.53"
    assert report.measure("1.53", "1") == "1.53"
    assert report.measure(2011, "year") == "2011"

    dossier = {
        "session": {"id": "RS-001", "kinds": ["feasibility"], "question": "Is this viable?", "said": [], "wishes": ""},
        "questions": [{"id": "Q1", "text": "Margin?", "state": "proven", "tries": 1, "missing": []}],
        "findings": [],
        "calculations": [{"calculation_id": "CAL-001", "metric": "Growth tier gross margin on raw SES", "formula": "p / r", "output": {"value": "0.856", "unit": "ratio"}, "uses_assumption": True}],
        "evidence": [],
        "assumptions": [],
        "work": {"searches": 0, "troubles": [], "usage": []},
    }
    synthesis = {
        "title": "Margin test",
        "answer": {"text": "Margin is 85.6% [CAL-001].", "sure": "medium", "why_sure": "Modeled.", "would_change": "New prices."},
        "key_numbers": [{"label": "Growth tier gross margin", "value": "85.6", "unit": "%", "ref": "CAL-001"}],
        "questions": [{"question": "Q1", "text": "Gross margin is 85.6% [CAL-001]."}],
        "actions": [{"text": "Validate pricing."}],
        "parts": {},
    }
    md = report.compose(dossier, {"estimates": []}, synthesis, revision=1, generated_at="2026-12-30T00:00:00Z")
    assert "| Growth tier gross margin | 85.6% [^1] |" in md
    assert "0.856" not in md


def test_fix7_troubles_deduplicates_outages_and_suspended_engine_prefixes(tmp_path, monkeypatch):
    """Repeated ConnectionRefusedError rows collapse to 1 bullet; 'Suspended:' prefixes collapse per engine."""
    info = _start_code_session(tmp_path, monkeypatch)
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as conn:
        ready.record(conn, "RS-001", "search", False, "dridh-searxng could not be reached (ConnectionRefusedError).", did="the browser is used to search, when the plan has it")
        ready.record(conn, "RS-001", "search", False, "dridh-searxng could not be reached (ConnectionRefusedError).", did="its question waits and is taken up again")
        ready.record(conn, "RS-001", "search", True, "works, but these engines refuse now: brave: Suspended: too many requests, duckduckgo: Suspended: access denied", did="fewer engines answer")
        ready.record(conn, "RS-001", "search", True, "works, but these engines refuse now: brave: too many requests, duckduckgo: access denied", did="fewer engines answer")
        out = ready.troubles(conn, "RS-001")
    assert len(out) == 2, f"expected 1 outage bullet + 1 engine bullet, got {out}"
    assert "ConnectionRefusedError" in out[0] and "browser is used" in out[0] and "waits and is taken up again" in out[0]
    assert "brave: too many requests, duckduckgo: access denied" in out[1]
    assert "Suspended:" not in out[1]


def test_fix8_ir_pdf_not_marked_sponsored_and_cta_quotes_deprioritized(tmp_path, monkeypatch):
    """Official IR PDFs on q4cdn.com with 'in partnership with' are not flagged sponsored; CTA snippets lose to real sentences."""
    pdf_url = "https://s25.q4cdn.com/801988311/files/doc_news/Klaviyo-2025-Results.pdf"
    fake_fetch = lambda url, **kw: Fetched(  # noqa: E731
        url=url,
        final_url=url,
        redirects=[],
        status=200,
        content_type="application/pdf",
        body=b"%PDF-fake",
        via_proxy=False,
    )
    monkeypatch.setattr(web_evidence, "extract", lambda fetched: ("Klaviyo reported $1,234.0M revenue in partnership with merchants.", {"extractor": "pypdf"}))
    cfg = SimpleNamespace(web=SimpleNamespace(max_response_bytes=1_000_000, timeout_seconds=10, max_redirects=3, proxy=SimpleNamespace(url=None)))
    page = web_evidence.read_page(cfg, pdf_url, look_up=False, fetcher=fake_fetch)
    assert "sponsored" not in page.source

    info = _start_code_session(tmp_path, monkeypatch)
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as conn:
        trust.learn(conn, "q4cdn.com", [{"fact": "rank", "value": "2430", "basis": "majestic"}, {"fact": "age", "value": "2011-04-25", "basis": "rdap"}])
        verdict = trust.judge(conn, {"type": "WEB", "source": page.source}, "market")
    assert verdict["level"] != trust.LOW
    assert "investor-relations filing host" in verdict["why"]

    dossier = {
        "findings": [{
            "finding_id": "Q1-F1",
            "claim": "Klaviyo documents its API catalog.",
            "classification": "VERIFIED",
            "evidence": [
                {"evidence_id": "EV-001", "revision": 1, "ref": "EV-001.1@1"},
                {"evidence_id": "EV-001", "revision": 1, "ref": "EV-001.2@1"},
            ],
        }],
        "evidence": [{
            "evidence_id": "EV-001",
            "revision": 1,
            "type": "WEB",
            "source": {"title": "API Docs", "url": "https://developers.klaviyo.com"},
            "excerpts": [
                {"id": "EV-001.1", "text": "Browse our full catalog of API docs."},
                {"id": "EV-001.2", "text": "REST endpoints cover profiles, events, lists, and campaigns with rate limits of 75 requests per second."},
            ],
        }],
        "calculations": [],
    }
    rendered = report._numbered("Klaviyo offers REST APIs [^Q1-F1].", dossier, {"estimates": []})
    assert "REST endpoints cover profiles" in rendered
    assert "Browse our full catalog of API docs." not in rendered


def test_fix9_prompts_contain_financial_and_workload_sanity_guardrails(tmp_path, monkeypatch):
    """Reviewer, Investigator, and challenge prompts enforce labor double-counting, tax gross-up, scope, and canonical assumption checks."""
    agents_dir = Path(__file__).resolve().parents[2] / "opencode" / "agents" / "dridh"
    reviewer_text = (agents_dir / "reviewer.md").read_text(encoding="utf-8")
    investigator_text = (agents_dir / "investigator.md").read_text(encoding="utf-8")
    reporter_text = (agents_dir / "reporter.md").read_text(encoding="utf-8")

    for text in (reviewer_text, investigator_text):
        assert "double-count" in text
        assert "net / (1 - rate)" in text
        assert "self-hosted SMTP" in text
        assert "canonical assumption set" in text
    assert "never a single semicolon-separated paragraph" in reporter_text

    # Challenge prompt explicitly forbids meta-instruction findings.
    info = _start_code_session(tmp_path, monkeypatch)
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as conn:
        from dridh.research import plan as research_plan

        assert research_plan.rounds(conn, "RS-001")
        tid = flow.add(conn, "RS-001", "challenge", question="Q1+Q2", attempt=1, told="Check ARPU consistency")
        item = next(t for t in flow.tasks(conn, "RS-001") if t["id"] == tid)
        prompt_text = flow.prompt(conn, info, "RS-001", item)
        assert "never put edit instructions" in prompt_text
