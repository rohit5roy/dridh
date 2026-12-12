"""R8: search with discovery records, web and GitHub evidence, publisher independence, and the build-versus-buy
comparison (RESEARCH.md §5.4, §5.7, §16.3; tests in §14)."""
from __future__ import annotations

import json
import urllib.error
from pathlib import Path

import pytest

from dridh.common.errors import DridhError
from dridh.config.dridh_yaml import ResearchSearchProviderConfig
from dridh.research import comparison, dossier, findings, search, sessions, web_evidence
from dridh.research.web_capture import Fetched
from dridh.state.store import StateStore
from dridh.workspace.layout import init_workspace

ACTOR = "agent:dridh/researcher"
PAGES = {
    "https://vendor-a.example/pricing": "Vendor A sells a hosted search service for web and mobile. Pricing starts at USD 500 per month.",
    "https://vendor-a-blog.example/news": "Vendor A sells a hosted search service for web and mobile. Pricing starts at USD 500 per month.",
    "https://review.example/search": "Our review: Vendor A supports mobile search, and web.",
    "https://vendor-b.example/docs": "Vendor B offers search as part of its data platform, for web, mobile and voice.",
}


@pytest.fixture
def project(tmp_path: Path):
    root = tmp_path / "notify"
    root.mkdir()
    info, _ = init_workspace(root, mode="new")
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        sessions.start(connection, info, question="Build or buy search?", mode="codebase", actor=ACTOR)
        sessions.record_plan(connection, "RS-001", {"questions": ["Who sells hosted search?"], "method": "web"}, ACTOR)
    return info


def run(info, fn, *args, **kwargs):
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        return fn(connection, *args, **kwargs)


def fake_fetch(url, proxy=None, **_limits):  # noqa: ANN001
    body = f"<html><head><title>{url}</title></head><body><p>{PAGES[url]}</p></body></html>".encode()
    return Fetched(url=url, final_url=url, status=200, content_type="text/html", body=body, via_proxy=proxy is not None)


def capture(info, url: str, quotes: list[str], **kwargs) -> str:
    record = run(info, web_evidence.capture_page, info, session_id="RS-001", url=url, quotes=quotes, actor=ACTOR,
                 fetcher=fake_fetch, **kwargs)
    return f"{record['evidence_id']}.1"


# ------------------------------------------------------------------------------------------------- search


def provider(name: str, kind: str = "searxng") -> ResearchSearchProviderConfig:
    return ResearchSearchProviderConfig(name=name, kind=kind, base_url=f"https://{name}.example")


def answer(results: list[dict]) -> bytes:
    return json.dumps({"results": results}).encode()


def test_only_the_first_provider_is_asked_unless_fallback_is_on(project) -> None:
    asked: list[str] = []

    def down(request, _timeout):
        asked.append(request.full_url.split("/")[2])
        raise urllib.error.URLError("down")

    with pytest.raises(DridhError, match="could not be reached"):
        run(project, search.search, session_id="RS-001", query="hosted search API", actor=ACTOR,
            providers=[provider("first"), provider("second")], fallback=False, transport=down)
    assert asked == ["first.example"]

    def second_works(request, _timeout):
        asked.append(request.full_url.split("/")[2])
        if "first" in request.full_url:
            raise urllib.error.URLError("down")
        return answer([{"url": "https://vendor-a.example/pricing", "title": "Pricing", "content": "Search from USD 500"}])

    asked.clear()
    record = run(project, search.search, session_id="RS-001", query="hosted search API", actor=ACTOR,
                 providers=[provider("first"), provider("second")], fallback=True, transport=second_works)
    assert asked == ["first.example", "second.example"] and record["fallback_used"] and record["provider"] == "second"
    assert record["results"][0] == {"rank": 1, "url": "https://vendor-a.example/pricing", "title": "Pricing",
                                    "snippet": "Search from USD 500"}


def _search_with(project, transport, **kwargs):
    return run(project, search.search, session_id="RS-001", query="hosted search API", actor=ACTOR,
               providers=[provider("local")], fallback=False, transport=transport, **kwargs)


def _http_error(code: int):
    def transport(request, _timeout):
        raise urllib.error.HTTPError(request.full_url, code, "refused", {}, None)
    return transport


def test_a_searxng_403_says_that_json_is_probably_disabled_and_how_to_enable_it(project) -> None:
    with pytest.raises(DridhError) as caught:
        _search_with(project, _http_error(403))
    assert "HTTP 403" in str(caught.value) and "JSON format is probably disabled" in str(caught.value)
    assert "search.formats" in (caught.value.recovery or "")


@pytest.mark.parametrize(("code", "needle"), [(429, "rate-limiting"), (404, "without /search"), (500, "HTTP 500")])
def test_other_http_statuses_keep_their_status_and_their_own_advice(project, code: int, needle: str) -> None:
    with pytest.raises(DridhError) as caught:
        _search_with(project, _http_error(code))
    assert needle in f"{caught.value} {caught.value.recovery}"


def test_an_html_answer_is_not_mistaken_for_an_empty_search(project) -> None:
    with pytest.raises(DridhError) as caught:
        _search_with(project, lambda _r, _t: b"<html><body>Sign in</body></html>")
    assert "not with JSON" in str(caught.value)


@pytest.mark.parametrize("body", [b"{}", b'{"results": null}', b'{"error": "x"}', b"[]", b'"ok"'])
def test_json_without_a_results_list_is_a_malformed_answer_not_an_empty_search(project, body: bytes) -> None:
    with pytest.raises(DridhError, match="does not recognise"):
        _search_with(project, lambda _r, _t: body)
    assert run(project, search.discoveries, "RS-001") == []  # nothing was recorded as a successful search


def test_an_empty_result_list_is_recorded_with_a_warning_and_the_failed_engines(project) -> None:
    body = json.dumps({"results": [], "unresponsive_engines": [["google", "CAPTCHA"], ["duckduckgo", "timeout"]]}).encode()
    record = _search_with(project, lambda _r, _t: body)
    diagnostics = record["diagnostics"]
    assert record["results"] == [] and diagnostics["engines_unresponsive"] == ["duckduckgo: timeout", "google: CAPTCHA"]
    assert "No results came back" in diagnostics["warning"] and "google: CAPTCHA" in diagnostics["warning"]
    assert run(project, search.discoveries, "RS-001")[0]["diagnostics"] == diagnostics  # kept with the record


def test_a_healthy_search_has_no_warning(project) -> None:
    record = _search_with(project, lambda _r, _t: answer([{"url": "https://vendor-a.example/pricing", "title": "P", "content": "c"}]))
    assert record["diagnostics"]["warning"] == "" and record["diagnostics"]["engines_unresponsive"] == []


def test_supported_filters_reach_searxng_and_unsupported_ones_do_not(project) -> None:
    seen: list[str] = []

    def transport(request, _timeout):
        seen.append(request.full_url)
        return answer([])

    record = _search_with(project, transport, filters={"language": "en", "time_range": "year", "safesearch": 1,
                                                       "categories": ["it", "science"], "time_range_x": "day", "bogus": "1"})
    url = seen[0]
    assert "language=en" in url and "time_range=year" in url and "safesearch=1" in url and "categories=it%2Cscience" in url
    assert "bogus" not in url and "time_range_x" not in url and "format=json" in url
    assert record["diagnostics"]["filters_applied"] == {"language": "en", "time_range": "year", "safesearch": "1",
                                                        "categories": "it,science"}
    seen.clear()
    _search_with(project, transport, filters={"time_range": "decade"})  # a value SearXNG does not define is not sent
    assert "time_range" not in seen[0]


def test_keys_come_only_from_the_named_variable(project, monkeypatch: pytest.MonkeyPatch) -> None:
    brave = ResearchSearchProviderConfig(name="brave", kind="brave", key_env="BRAVE_SEARCH_API_KEY")
    with pytest.raises(DridhError, match="BRAVE_SEARCH_API_KEY"):
        run(project, search.search, session_id="RS-001", query="q", actor=ACTOR, providers=[brave], fallback=False,
            transport=lambda r, t: b"{}")
    monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "test-value")
    seen = {}

    def capture_headers(request, _timeout):
        seen.update(dict(request.header_items()))
        return json.dumps({"web": {"results": []}}).encode()

    run(project, search.search, session_id="RS-001", query="q", actor=ACTOR, providers=[brave], fallback=False,
        transport=capture_headers)
    assert seen.get("X-subscription-token") == "test-value"
    with StateStore(project.state_db, project.workspace_id) as store:
        assert "test-value" not in json.dumps([tuple(r) for r in store.read().execute("SELECT * FROM research_discovery")])


def test_a_discovery_record_can_never_be_cited(project) -> None:
    run(project, search.search, session_id="RS-001", query="q", actor=ACTOR, providers=[provider("first")],
        fallback=False, transport=lambda r, t: answer([{"url": "https://vendor-a.example/pricing", "title": "t"}]))
    for ref in ("D-001", "D-001.1"):
        with pytest.raises(DridhError):
            run(project, findings.record_finding, project, session_id="RS-001", claim="x", classification="VERIFIED",
                evidence=[ref], actor=ACTOR)


# ----------------------------------------------------------------------------------------- web evidence


def test_a_page_title_is_stored_and_shown_as_the_reader_sees_it(project) -> None:
    """Seen in the live research: "Key Differences &amp; Comparison", a raw <title> with its entity not decoded."""
    from dridh.research.web_capture import page_title

    def titled(url, proxy=None, **_limits):  # noqa: ANN001
        body = (b"<html><head><title>Comet vs. Chrome: Key Differences &amp; Comparison</title></head>"
                b"<body><p>Comet runs an agent in the browser.</p></body></html>")
        return Fetched(url=url, final_url=url, status=200, content_type="text/html", body=body, via_proxy=False)

    record = run(project, web_evidence.capture_page, project, session_id="RS-001", url="https://comet.example/vs",
                 quotes=["Comet runs an agent in the browser."], actor=ACTOR, fetcher=titled)
    source = run(project, web_evidence.evidence.get, project, record["evidence_id"])["source"]
    assert source["title"] == "Comet vs. Chrome: Key Differences & Comparison"
    assert page_title("A &amp;amp; B") == "A & B" and page_title("") is None  # encoded twice; nothing
    assert page_title("Key Differences &amp; Comparison") == "Key Differences & Comparison"  # older captures, when shown


def test_a_web_capture_records_its_provenance_and_needs_verbatim_quotes(project) -> None:
    ref = capture(project, "https://vendor-a.example/pricing", ["Vendor A sells a hosted search service for web and mobile."])
    record = run(project, web_evidence.evidence.get, project, ref.split(".")[0], with_text=True)
    source = record["source"]
    assert source["registered_domain"] == "vendor-a.example" and source["owner"] == "unknown"
    assert source["final_url"] == "https://vendor-a.example/pricing" and source["content_type"] == "text/html"
    assert record["type"] == "WEB" and "Pricing starts at USD 500 per month." in record["text"]
    with pytest.raises(DridhError, match="word for word"):
        capture(project, "https://vendor-a.example/pricing", ["Vendor A is the best"])


def test_unknown_owners_never_corroborate_and_copied_text_is_one_source(project) -> None:
    a = capture(project, "https://vendor-a.example/pricing", ["Vendor A sells a hosted search service for web and mobile."])
    copy = capture(project, "https://vendor-a-blog.example/news", ["Vendor A sells a hosted search service for web and mobile."])
    review = capture(project, "https://review.example/search", ["Vendor A supports mobile search, and web."])
    with pytest.raises(DridhError) as unknown:
        run(project, findings.record_finding, project, session_id="RS-001", claim="Vendor A offers mobile search.",
            classification="CORROBORATED", evidence=[a, review], actor=ACTOR)
    assert "independence is unknown" in " ".join(unknown.value.details)
    run(project, web_evidence.record_owner, "vendor-a.example", "Vendor A Inc.", "person", "cli:person")
    run(project, web_evidence.record_owner, "review.example", "Independent Reviews Ltd", "legal_notice", "cli:person")
    run(project, web_evidence.record_owner, "vendor-a-blog.example", "Someone Else", "person", "cli:person")
    with pytest.raises(DridhError) as copied:  # different owners, but the same text: one source
        run(project, findings.record_finding, project, session_id="RS-001", claim="Vendor A offers mobile search.",
            classification="CORROBORATED", evidence=[a, copy], actor=ACTOR)
    assert "copied_from" in " ".join(copied.value.details)
    finding = run(project, findings.record_finding, project, session_id="RS-001", claim="Vendor A offers mobile search.",
                  classification="CORROBORATED", evidence=[a, review], actor=ACTOR)  # owners confirmed after capture
    assert "different owners" in finding["independence"]["qualified_by"]["reason"]


def test_different_owners_corroborate_and_the_same_owner_does_not(project) -> None:
    run(project, web_evidence.record_owner, "vendor-a.example", "Vendor A Inc.", "person", "cli:person")
    run(project, web_evidence.record_owner, "review.example", "Independent Reviews Ltd", "person", "cli:person")
    a = capture(project, "https://vendor-a.example/pricing", ["Vendor A sells a hosted search service for web and mobile."])
    review = capture(project, "https://review.example/search", ["Vendor A supports mobile search, and web."])
    finding = run(project, findings.record_finding, project, session_id="RS-001", claim="Vendor A offers mobile search.",
                  classification="CORROBORATED", evidence=[a, review], actor=ACTOR)
    assert "different owners" in finding["independence"]["qualified_by"]["reason"]
    run(project, web_evidence.record_owner, "vendor-b.example", "Vendor A Inc.", "person", "cli:person")
    b = capture(project, "https://vendor-b.example/docs", ["Vendor B offers search as part of its data platform, for web, mobile and voice."])
    with pytest.raises(DridhError) as same:
        run(project, findings.record_finding, project, session_id="RS-001", claim="x", classification="CORROBORATED",
            evidence=[a, b], actor=ACTOR)
    assert "both publishers are owned by Vendor A Inc." in " ".join(same.value.details)


def test_github_metadata_is_public_by_default(project, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "never-used")
    seen = {}

    def transport(request):
        seen.update(dict(request.header_items()))
        return json.dumps({"full_name": "acme/search", "license": {"spdx_id": "Apache-2.0"}, "stargazers_count": 10,
                           "archived": False, "pushed_at": "2026-11-01T00:00:00Z"}).encode()

    record = run(project, web_evidence.github_metadata, project, session_id="RS-001", repo="acme/search", actor=ACTOR,
                 transport=transport)
    assert "Authorization" not in seen and record["source"]["authenticated"] is False
    assert [e["text"].strip() for e in record["excerpts"]][:1] == ["licence: Apache-2.0"]


# ---------------------------------------------------------------------------------------------- comparison


DEFINITION = {
    "options": [{"id": "vendor-a", "kind": "buy"}, {"id": "vendor-b", "kind": "buy"}, {"id": "build", "kind": "build"}],
    "criteria": [
        {"id": "price", "kind": "numeric", "direction": "lower", "unit": "INR/month", "bounds": ["0", "500000"],
         "definition": "Monthly price at our volume", "evidence": "a pricing page or a confirmed estimate"},
        {"id": "channels", "kind": "categorical", "direction": "higher", "mapping": {"all": "1", "some": "0.5", "none": "0"},
         "definition": "Email, SMS and push covered", "evidence": "product documentation"},
        {"id": "latency", "kind": "numeric", "direction": "lower", "unit": "s",
         "definition": "Scheduling latency", "evidence": "documentation"},
    ],
    "weights": {"price": "50", "channels": "30", "latency": "20"},
    "assumptions": [{"id": "build-cost", "value": ["200000", "400000"], "unit": "INR/month", "rationale": "two engineers"}],
}


def define(info) -> dict:
    return run(info, comparison.define, "RS-001", json.loads(json.dumps(DEFINITION)), ACTOR)


def confirm(info, digest: str, revision: int) -> dict:
    return run(info, comparison.confirm, "RS-001", expected_revision=revision, expected_sha256=digest[:12], reviewer="Ada")


def test_a_definition_must_include_building_and_weights_summing_to_100(project) -> None:
    import sqlite3

    with sqlite3.connect(project.state_db) as connection:
        connection.execute("UPDATE research_session SET mode='build_vs_buy' WHERE id='RS-001'")
    for broken in ({**DEFINITION, "options": [{"id": "a", "kind": "buy"}, {"id": "b", "kind": "buy"}]},
                   {**DEFINITION, "weights": {"price": "60", "channels": "30", "latency": "20"}},
                   {**DEFINITION, "weights": {"price": "80", "channels": "20"}}):
        with pytest.raises(DridhError):
            run(project, comparison.define, "RS-001", json.loads(json.dumps(broken)), ACTOR)


def test_scoring_needs_the_persons_confirmation_of_the_exact_comparison(project) -> None:
    proposed = define(project)
    with pytest.raises(DridhError, match="not confirmed"):
        run(project, comparison.score, "RS-001", ACTOR)
    with pytest.raises(DridhError, match="another plan revision"):
        run(project, comparison.confirm, "RS-001", expected_revision=proposed["revision"], expected_sha256="0" * 12, reviewer="Ada")
    confirm(project, proposed["comparison_sha256"], proposed["revision"])
    changed = run(project, comparison.define, "RS-001", {**json.loads(json.dumps(DEFINITION)),
                                                          "weights": {"price": "40", "channels": "40", "latency": "20"}}, ACTOR)
    assert changed["comparison_sha256"] != proposed["comparison_sha256"]
    assert run(project, comparison.confirmation, "RS-001") is None  # the old confirmation does not carry over


def test_the_confirmation_is_refused_to_agents(project, monkeypatch: pytest.MonkeyPatch) -> None:
    proposed = define(project)
    monkeypatch.setenv("DRIDH_AGENT_SESSION", "1")
    with pytest.raises(DridhError, match="agent session"):
        confirm(project, proposed["comparison_sha256"], proposed["revision"])


def scored(project, cells: list[dict]) -> dict:
    proposed = define(project)
    confirm(project, proposed["comparison_sha256"], proposed["revision"])
    run(project, comparison.record_map, "RS-001", cells, ACTOR)
    return run(project, comparison.score, "RS-001", ACTOR)


def finding(project) -> str:
    ref = capture(project, "https://vendor-a.example/pricing", ["Pricing starts at USD 500 per month."])
    return run(project, findings.record_finding, project, session_id="RS-001", claim="Vendor A prices in USD.",
               classification="VERIFIED", evidence=[ref], actor=ACTOR)["finding_id"]


def test_the_scorecard_follows_the_rules(project) -> None:
    f = finding(project)
    card = scored(project, [
        {"option": "vendor-a", "criterion": "price", "state": "SUPPORTED", "value": "800000", "unit": "INR/month", "findings": [f]},
        {"option": "vendor-b", "criterion": "price", "state": "SUPPORTED", "value": "800000", "unit": "INR/month", "findings": [f]},
        {"option": "build", "criterion": "price", "state": "ASSUMPTION", "assumption": "build-cost"},
        {"option": "vendor-a", "criterion": "channels", "state": "SUPPORTED", "value": "some", "findings": [f]},
        {"option": "vendor-b", "criterion": "channels", "state": "SUPPORTED", "value": "all", "findings": [f]},
        {"option": "build", "criterion": "channels", "state": "MISSING", "reason": "not designed yet"},
        {"option": "vendor-a", "criterion": "latency", "state": "MISSING", "reason": "not published"},
        {"option": "vendor-b", "criterion": "latency", "state": "MISSING", "reason": "not published"},
        {"option": "build", "criterion": "latency", "state": "MISSING", "reason": "not measured"},
    ])
    price = next(c for c in card["criteria"] if c["criterion"] == "price")
    assert price["scores"]["vendor-a"]["score"] == ["0", "0"]  # fixed bounds win: both over budget score 0, not 1
    assert price["note"] == "fixed bounds"
    assert next(c for c in card["criteria"] if c["criterion"] == "latency")["unscored"] is True
    assert card["scored_weight"] == "80"  # out of the scored weight, never re-weighted
    results = {r["option"]: r for r in card["results"]}
    assert results["build"]["missing"] == ["channels", "latency"] and results["build"]["uses_assumptions"]
    assert results["build"]["total"][0] != results["build"]["total"][1]  # a range: missing counts 0..1, assumption range
    assert card["confirmed"]["confirmed_by"] == "human:Ada" and card["engine_version"].startswith("dridh-scorecard")
    assert run(project, comparison.score, "RS-001", ACTOR)["results"] == card["results"]  # reproducible
    # build leads only through its assumption and missing cells (10 to 60); both vendors overlap it, so neither is
    # separable from the leader, and the lead is reported as depending on assumptions (§5.7).
    assert card["leader"] == "build" and results["build"]["total"] == ["10.00", "60.00"]
    assert results["vendor-a"]["not_separable_from_leader"] and results["vendor-b"]["not_separable_from_leader"]
    assert card["lead_depends_on_assumptions"] is True
    assert "not separable from the leader" in "\n".join(comparison.scorecard_markdown(card))


def test_a_price_in_another_currency_is_refused_unless_calculated_with_a_confirmed_rate(project) -> None:
    f = finding(project)
    proposed = define(project)
    confirm(project, proposed["comparison_sha256"], proposed["revision"])
    with pytest.raises(DridhError, match="currency"):
        run(project, comparison.record_map, "RS-001", [
            {"option": "vendor-a", "criterion": "price", "state": "SUPPORTED", "value": "500", "unit": "USD/month", "findings": [f]}], ACTOR)


def test_every_cell_must_have_a_state_and_supported_values_must_resolve(project) -> None:
    proposed = define(project)
    confirm(project, proposed["comparison_sha256"], proposed["revision"])
    with pytest.raises(DridhError, match="Every option and criterion needs a cell"):
        run(project, comparison.record_map, "RS-001", [
            {"option": "vendor-a", "criterion": "price", "state": "MISSING", "reason": "on request"}], ACTOR)
    with pytest.raises(DridhError):
        run(project, comparison.record_map, "RS-001", [
            {"option": "vendor-a", "criterion": "price", "state": "SUPPORTED", "value": "1", "unit": "INR/month",
             "findings": ["F-999"]}], ACTOR)


def test_the_build_versus_buy_dossier_shows_the_scorecard_and_how_sources_were_found(project) -> None:
    run(project, search.search, session_id="RS-001", query="search vendors", actor=ACTOR, providers=[provider("first")],
        fallback=False, transport=lambda r, t: answer([{"url": "https://vendor-a.example/pricing", "title": "t"}]))
    f = finding(project)
    scored(project, [{"option": o, "criterion": c, "state": "SUPPORTED", "findings": [f],
                      **({"value": "100000", "unit": "INR/month"} if c == "price" else {"value": "all"} if c == "channels"
                         else {"value": "5", "unit": "s"})}
                     for o in ("vendor-a", "vendor-b", "build") for c in ("price", "channels", "latency")])
    result = run(project, dossier.generate, project, session_id="RS-001", actor=ACTOR,
                 sections={"brief": "b", "method": "m", "analysis": "a", "conclusions": ["c"], "code_locations": ["none"]})
    text = (project.project_root / result["path"]).read_text()
    assert "## Scorecard" in text and "| vendor-a |" in text and "## How sources were found" in text
    assert "D-001" in text and "owner unknown" in text


COMPARISON_SECTIONS = {"brief": "b", "method": "m", "analysis": "a", "conclusions": ["c"],
                       "scorecard": "Comet leads with 87 of 100.",  # the model's own numbers: never a result
                       "sensitivity": "If privacy weight rises above 40%, Brave becomes the top option."}
ALL_SUPPORTED = [{"option": o, "criterion": c, "state": "SUPPORTED",
                  **({"value": "100000", "unit": "INR/month"} if c == "price" else {"value": "all"} if c == "channels"
                     else {"value": "5", "unit": "s"})}
                 for o in ("vendor-a", "vendor-b", "build") for c in ("price", "channels", "latency")]


def _comparison_mode(project) -> None:
    import sqlite3

    with sqlite3.connect(project.state_db) as connection:
        connection.execute("UPDATE research_session SET mode='comparison' WHERE id='RS-001'")


def test_a_comparison_dossier_is_refused_until_the_person_confirmed_it_and_dridh_scored_it(project) -> None:
    """Found by the live research run: before the person confirmed the comparison, the Researcher's own scorecard and
    sensitivity text went into the dossier as if they were results."""
    _comparison_mode(project)
    finding(project)
    proposed = define(project)
    with pytest.raises(DridhError) as refused:
        run(project, dossier.generate, project, session_id="RS-001", actor=ACTOR, sections=COMPARISON_SECTIONS)
    assert any("dridh research confirm RS-001" in d for d in refused.value.details), refused.value.details
    confirm(project, proposed["comparison_sha256"], proposed["revision"])  # confirmed but not scored: still refused
    with pytest.raises(DridhError, match="mechanical validation"):
        run(project, dossier.generate, project, session_id="RS-001", actor=ACTOR, sections=COMPARISON_SECTIONS)


def test_the_scorecard_and_sensitivity_are_dridhs_even_when_the_model_writes_its_own(project) -> None:
    _comparison_mode(project)
    f = finding(project)
    card = scored(project, [{**cell, "findings": [f]} for cell in ALL_SUPPORTED])
    result = run(project, dossier.generate, project, session_id="RS-001", actor=ACTOR, sections=COMPARISON_SECTIONS)
    text = (project.project_root / result["path"]).read_text()
    assert "87 of 100" not in text and "Brave" not in text  # the model's text is dropped, not shown beside Dridh's
    assert "| vendor-a |" in text and "never by the model" in text
    data = json.loads((project.project_root / result["path"]).with_suffix(".json").read_text())
    assert data["sections"]["scorecard"]["comparison_sha256"] == card["comparison_sha256"]
    assert data["sections"]["sensitivity"] == [
        f"{s['criterion']} {s['weight_change']} points: leader {s['leader']}{' (changes)' if s['leader_changes'] else ''}"
        for s in card["sensitivity"]]


def test_a_scorecard_from_an_older_evidence_map_or_comparison_does_not_count(project) -> None:
    _comparison_mode(project)
    f = finding(project)
    scored(project, [{**cell, "findings": [f]} for cell in ALL_SUPPORTED])
    assert run(project, comparison.current_scorecard, "RS-001") is not None
    run(project, comparison.record_map, "RS-001", [{**cell, "findings": [f]} for cell in ALL_SUPPORTED], ACTOR)
    assert run(project, comparison.current_scorecard, "RS-001") is None  # the map changed after scoring
    run(project, comparison.score, "RS-001", ACTOR)
    assert run(project, comparison.current_scorecard, "RS-001") is not None
    run(project, comparison.define, "RS-001", {**json.loads(json.dumps(DEFINITION)),
                                               "weights": {"price": "40", "channels": "40", "latency": "20"}}, ACTOR)
    assert run(project, comparison.current_scorecard, "RS-001") is None  # a new, unconfirmed comparison
    with pytest.raises(DridhError, match="mechanical validation"):
        run(project, dossier.generate, project, session_id="RS-001", actor=ACTOR, sections=COMPARISON_SECTIONS)


# ------------------------------------------------------------------------------------------- R9 general modes


def test_a_general_comparison_uses_templates_needs_no_build_option_and_reports_sensitivity(project) -> None:
    import sqlite3

    with sqlite3.connect(project.state_db) as connection:
        connection.execute("UPDATE research_session SET mode='comparison' WHERE id='RS-001'")
    f = finding(project)
    definition = {"options": [{"id": "lib-a", "kind": "open_source"}, {"id": "lib-b", "kind": "open_source"}],
                  "criteria": [{"id": "licence", "template": "licence"}, {"id": "upkeep", "template": "maintenance"}],
                  "weights": {"licence": "60", "upkeep": "40"}}
    proposed = run(project, comparison.define, "RS-001", definition, ACTOR)
    plan = run(project, sessions.current_plan, "RS-001")
    assert plan["comparison"]["criteria"][0]["mapping"]["permissive"] == "1"  # filled from the template
    with pytest.raises(DridhError, match="Unknown criterion template"):
        run(project, comparison.define, "RS-001", {**definition, "criteria": [{"id": "x", "template": "vibes"}],
                                                   "weights": {"x": "100"}}, ACTOR)
    confirm(project, proposed["comparison_sha256"], proposed["revision"])
    run(project, comparison.record_map, "RS-001", [
        {"option": "lib-a", "criterion": "licence", "state": "SUPPORTED", "value": "permissive", "findings": [f]},
        {"option": "lib-b", "criterion": "licence", "state": "SUPPORTED", "value": "copyleft", "findings": [f]},
        {"option": "lib-a", "criterion": "upkeep", "state": "SUPPORTED", "value": "stale", "findings": [f]},
        {"option": "lib-b", "criterion": "upkeep", "state": "SUPPORTED", "value": "active", "findings": [f]}], ACTOR)
    card = run(project, comparison.score, "RS-001", ACTOR)
    assert card["leader"] == "lib-b" and any(s["leader_changes"] for s in card["sensitivity"])
    assert {s["criterion"] for s in card["sensitivity"]} == {"licence", "upkeep"}
    text = "\n".join(comparison.scorecard_markdown(card))
    assert "Sensitivity: the leader changes" in text


@pytest.mark.parametrize(("mode", "needs"), [("technology", "the compatibility section is missing"),
                                             ("feasibility", "the effort section is missing"),
                                             ("comparison", "the comparison is not scored: ask the person to confirm it")])
def test_each_general_mode_requires_its_sections(project, mode: str, needs: str) -> None:
    import sqlite3

    with sqlite3.connect(project.state_db) as connection:
        connection.execute("UPDATE research_session SET mode=? WHERE id='RS-001'", (mode,))
    finding(project)
    with pytest.raises(DridhError) as missing:
        run(project, dossier.generate, project, session_id="RS-001", actor=ACTOR,
            sections={"brief": "b", "method": "m", "analysis": "a", "conclusions": ["c"]})
    assert any(detail.startswith(needs) for detail in missing.value.details), missing.value.details


def test_market_and_competitive_modes_need_web_research(project) -> None:
    modes = {m["mode"]: m for m in sessions.capabilities(project)["modes"]}
    assert not modes["market"]["available"] and not modes["competitive"]["available"]
    assert modes["comparison"]["available"] and modes["technology"]["available"] and modes["feasibility"]["available"]


def test_the_researcher_sees_the_comparisons_ids_and_answers_and_refusals_name_them(project) -> None:
    proposed = define(project)
    shown = run(project, sessions.status, "RS-001")["comparison"]
    assert [o["id"] for o in shown["options"]] == ["vendor-a", "vendor-b", "build"] and shown["confirmed"] is False
    assert {c["id"]: c.get("answers") or c.get("unit") for c in shown["criteria"]} == {
        "price": "INR/month", "channels": ["all", "none", "some"], "latency": "s"}
    assert "do not record it again" in shown["next"]
    confirm(project, proposed["comparison_sha256"], proposed["revision"])
    assert run(project, sessions.status, "RS-001")["comparison"]["confirmed"] is True
    with pytest.raises(DridhError) as unknown:
        run(project, comparison.record_map, "RS-001", [{"option": "vendor-c", "criterion": "price", "state": "MISSING", "reason": "x"}], ACTOR)
    assert "options: build, vendor-a, vendor-b" in unknown.value.details and "criteria: price, channels, latency" in unknown.value.details
    f = finding(project)
    with pytest.raises(DridhError) as wrong:
        run(project, comparison.record_map, "RS-001", [{"option": "vendor-a", "criterion": "channels", "state": "SUPPORTED",
                                                        "value": "most", "findings": [f]}], ACTOR)
    assert "channels: all, none, some" in wrong.value.details
