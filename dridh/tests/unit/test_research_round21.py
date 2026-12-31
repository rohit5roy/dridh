"""Round 21 regressions: PDFs without extras, search engine cooldown, copied-label must-haves, expanded M# reasons, Accept header, and door level check."""

from __future__ import annotations

import json
import urllib.parse
from pathlib import Path

import pytest

from dridh.common.errors import DridhError
from dridh.config.dridh_yaml import ResearchSearchProviderConfig
from dridh.research import comparison, findings, flow, plan, search, sessions, web_capture, web_evidence
from dridh.state.store import StateStore
from dridh.workspace.layout import open_workspace


def _minimal_pdf(text: str) -> bytes:
    """Build a tiny valid single-page PDF containing ``text`` without external generators."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
    objects = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
        f"4 0 obj << /Length {len(stream)} >> stream\n".encode("ascii") + stream + b"\nendstream endobj\n",
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for offset in offsets[1:]:
        out.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    out.extend(f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii"))
    return bytes(out)


def _comparison_workspace(tmp_path: Path, question: str) -> tuple[object, str]:
    from planner_test_helpers import seed_approved_baseline

    seed_approved_baseline(tmp_path, feature="queues")
    info = open_workspace(tmp_path)
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        started = sessions.start(connection, info, messages=[question], question=question, given_kinds=["comparison"], actor="agent:dridh/coordinator")
        session_id = started["session_id"]
        connection.execute("UPDATE research_session SET state='PLANNING' WHERE id=?", (session_id,))
    return info, session_id


def _base_plan(question: str, must_haves: list[str]) -> dict:
    return {
        "title": "Compare queue options",
        "options_are": "A self-hosted job queue library for Python; no hosted SaaS",
        "sources": [{"kind": "web", "why": "official docs"}],
        "must_haves": must_haves,
        "criteria": [{"id": "ops", "name": "Cost a year", "weight": 100, "why": "Small team", "based_on": "judgement",
                      "kind": "numeric", "direction": "lower", "unit": "USD", "definition": "Yearly cost", "evidence": "pricing page"}],
        "assumptions": [f"Assumption {n}" for n in range(1, 9)],
        "questions": [
            {"text": "Which queue options fit?", "kind": "comparison", "aspect": "wide", "done_when": "Candidates listed", "serves": question},
            {"text": "Which meet must-haves?", "kind": "comparison", "aspect": "must", "done_when": "Each checked", "serves": question, "after": ["Q1"]},
            {"text": "How do finalists compare?", "kind": "comparison", "aspect": "deep", "done_when": "Scores filled", "serves": question, "after": ["Q2"]},
        ],
    }


def _save_page(connection, info, session_id: str, url: str, text: str, content_type: str = "text/html") -> str:
    page = web_evidence.Page(key=url, text=text, source={"url": url, "final_url": url, "content_type": content_type, "title": "Study"})
    return web_evidence.save(connection, info, session_id=session_id, page=page, actor="agent:dridh/investigator")["evidence_id"]


def test_pdf_is_a_core_dependency_and_quote_is_accepted(tmp_path: Path) -> None:
    import tomllib

    pyproject = tomllib.loads((Path(__file__).resolve().parents[2] / "pyproject.toml").read_text())
    assert any(dep.startswith("pypdf==") for dep in pyproject["project"]["dependencies"])
    assert not any(dep.startswith("pypdf==") for dep in pyproject["project"]["optional-dependencies"]["research-web"])

    pdf_bytes = _minimal_pdf("Annual price is 1200 USD for 50 users.")
    fetched = web_capture.Fetched(url="https://example.org/study.pdf", final_url="https://example.org/study.pdf",
                                  status=200, content_type="application/pdf", body=pdf_bytes, redirects=[], via_proxy=False)
    text, meta = web_capture.extract(fetched)
    assert meta["extractor"] == "pypdf"
    assert "Annual price is 1200 USD for 50 users." in text

    info, session_id = _comparison_workspace(tmp_path, "Compare job queues for our Python service with 50 users")
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        saved_plan = _base_plan("Compare job queues for our Python service with 50 users", ["Runs on Linux"])
        saved_plan["must_haves"] = [{"id": f"M{i}", "text": t} for i, t in enumerate(saved_plan["must_haves"], start=1)]
        saved_plan["questions"] = [{"id": f"Q{i}", **q} for i, q in enumerate(saved_plan["questions"], start=1)]
        plan._save(connection, session_id, saved_plan, actor="agent:dridh/researcher")
        connection.execute("UPDATE research_session SET state='RUNNING' WHERE id=?", (session_id,))
        ev_id = _save_page(connection, info, session_id, "https://example.org/study.pdf", text, "application/pdf")
        saved = findings.record_finding(connection, info, session_id=session_id, question="Q1",
                                        claim="The study states the price is 1200 USD per year.",
                                        proves="Yearly price", about="market", classification="VERIFIED",
                                        quotes=[{"source": ev_id, "words": "Annual price is 1200 USD for 50 users."}],
                                        actor="agent:dridh/investigator")
    assert saved["finding_id"].startswith("Q1-F")


def test_web_capture_accept_header_includes_wildcard() -> None:
    seen: dict[str, str] = {}

    class _Resp:
        status = 200

        def getheader(self, name: str) -> str | None:
            return {"Content-Type": "text/plain; charset=utf-8"}.get(name)

        def read(self, _n: int) -> bytes:
            return b"hello world"

        def close(self) -> None:
            pass

    def _opener(_scheme, _host, _port, _addr, _path, headers, _timeout, _proxy):
        seen.update(headers)
        return _Resp()

    web_capture.fetch("https://example.org/page", resolver=lambda _h, _p: ["93.184.216.34"], opener=_opener)
    assert "*/*" in seen["Accept"]
    assert seen["User-Agent"] == web_capture.USER_AGENT  # Dridh does not pretend to be a person


def test_search_engine_cooldown_skips_refusing_engine_for_ten_minutes(tmp_path: Path) -> None:
    provider = ResearchSearchProviderConfig(name="local", kind="searxng", base_url="http://127.0.0.1:8080")
    calls: list[dict[str, list[str]]] = []

    def _transport(request, _timeout: float) -> bytes:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(request.full_url).query)
        calls.append(qs)
        if len(calls) == 1:
            return json.dumps({"results": [{"url": "https://example.org/a", "title": "A", "content": "x"}],
                               "unresponsive_engines": [["google", "CAPTCHA"], ["Brave", "timeout"]]}).encode()
        return json.dumps({"results": [{"url": "https://example.org/b", "title": "B", "content": "y"}],
                           "unresponsive_engines": []}).encode()

    path = tmp_path / "search-engines.json"
    state = search.load_cooldown(path)
    first = search.run([provider], fallback=False, query="job queue python", transport=_transport)
    search.cool(state, provider.base_url, first["diagnostics"]["engines_unresponsive"], now=1000.0)
    search.save_cooldown(path, state, now=1000.0)

    loaded = search.load_cooldown(path)
    skip = search.cooling(loaded, provider.base_url, now=1100.0)
    assert skip == {"google", "brave"}
    search.run([provider], fallback=False, query="python queue", disabled_engines=skip, transport=_transport)
    assert calls[1]["disabled_engines"] == ["brave,google"]

    # After 10 minutes (600 s), both engines are tried again.
    assert search.cooling(loaded, provider.base_url, now=1600.0) == set()


def test_copied_request_label_must_have_is_rejected(tmp_path: Path) -> None:
    question = "Compare payment options.\n**Founder/team:** Solo founder, bootstrapped\nMust support webhooks."
    info, session_id = _comparison_workspace(tmp_path, question)
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        with pytest.raises(DridhError) as caught:
            plan.record(connection, session_id, _base_plan(question, ["**Founder/team:** Solo founder, bootstrapped", "Supports webhooks"]), actor="agent:dridh/researcher")
    assert "label copied from the request" in " ".join(caught.value.details)


def test_comparison_decide_expands_must_have_id(tmp_path: Path) -> None:
    question = "Compare job queues for our Python service."
    info, session_id = _comparison_workspace(tmp_path, question)
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        saved_plan = _base_plan(question, ["Runs in our own data centre", "Retries failed jobs", "Still maintained"])
        saved_plan["must_haves"] = [{"id": f"M{i}", "text": t} for i, t in enumerate(saved_plan["must_haves"], start=1)]
        saved_plan["questions"] = [{"id": f"Q{i}", **q} for i, q in enumerate(saved_plan["questions"], start=1)]
        plan._save(connection, session_id, saved_plan, actor="agent:dridh/researcher")
        connection.execute("UPDATE research_session SET state='RUNNING' WHERE id=?", (session_id,))
        ev_id = _save_page(connection, info, session_id, "https://example.org/acme", "Acme Queue has had no commits since 2019.")
        finding = findings.record_finding(connection, info, session_id=session_id, question="Q2", claim="Acme Queue has had no commits since 2019.",
                                          proves="Not maintained", about="product", classification="VERIFIED",
                                          quotes=[{"source": ev_id, "words": "Acme Queue has had no commits since 2019."}],
                                          actor="agent:dridh/investigator")
        comparison.add_candidate(connection, session_id, name="Acme Queue", url="https://example.org/acme", line="A queue", found_in="Q1", actor="agent:dridh/investigator")
        comparison.decide(connection, session_id, name="Acme Queue", stage="out", why="Fails M3", finding=finding["finding_id"], misses="M3")
        stored = next(c for c in comparison.candidates(connection, session_id) if c["name"] == "Acme Queue")
    assert "M3" not in stored["why"]
    assert "Still maintained" in stored["why"]


def test_door_prompt_and_reviewer_enforce_option_level(tmp_path: Path) -> None:
    question = "Compare ways to send transactional emails."
    info, session_id = _comparison_workspace(tmp_path, question)
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        prompt = flow.prompt(connection, info, session_id, {"id": 1, "role": "second", "question": "Q1", "attempt": 1, "told": flow.DOOR})
    assert "same" in prompt.lower() or "level" in prompt.lower()
    assert "single product or provider" in prompt
    reviewer = (Path(__file__).resolve().parents[2] / "opencode" / "agents" / "dridh" / "reviewer.md").read_text()
    assert "same level" in reviewer
