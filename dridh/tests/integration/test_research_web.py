"""Searching the web, keeping a page with where it came from, and the scores of a comparison."""
from __future__ import annotations

import json
import urllib.error
from pathlib import Path

import pytest
from research_driver import make_project, running

from dridh.common.errors import DridhError
from dridh.config.dridh_yaml import ResearchConfig, ResearchSearchProviderConfig
from dridh.research import comparison, evidence, findings, search, web_evidence
from dridh.research.web_capture import Fetched
from dridh.state.store import StateStore

ACTOR = "agent:dridh/researcher"


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DRIDH_SITE_RANKS", "off")
    info = make_project(tmp_path)
    running(info)
    return info


def run(info, fn, *args, **kwargs):
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        return fn(connection, *args, **kwargs)


def page(info, url: str, body: str) -> dict:
    """A page Dridh fetched (the network stands in), read and kept."""
    def fetch(address, proxy=None, **_limits):  # noqa: ANN001
        return Fetched(url=address, final_url=address, status=200, content_type="text/html", body=body.encode(), via_proxy=proxy is not None)

    read = web_evidence.read_page(ResearchConfig(), url, look_up=False, fetcher=fetch)
    return run(info, web_evidence.save, info, session_id="RS-001", page=read, actor=ACTOR)


def look(info, *, query: str, providers: list, fallback: bool, transport, filters: dict | None = None) -> dict:
    found = search.run(providers, fallback=fallback, query=query, filters=filters, transport=transport)
    return run(info, search.save, "RS-001", found, ACTOR)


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
        look(project, query="hosted search API",
            providers=[provider("first"), provider("second")], fallback=False, transport=down)
    assert asked == ["first.example"]

    def second_works(request, _timeout):
        asked.append(request.full_url.split("/")[2])
        if "first" in request.full_url:
            raise urllib.error.URLError("down")
        return answer([{"url": "https://vendor-a.example/pricing", "title": "Pricing", "content": "Search from USD 500"}])

    asked.clear()
    record = look(project, query="hosted search API",
                 providers=[provider("first"), provider("second")], fallback=True, transport=second_works)
    assert asked == ["first.example", "second.example"] and record["fallback_used"] and record["provider"] == "second"
    assert record["results"][0] == {"rank": 1, "url": "https://vendor-a.example/pricing", "title": "Pricing",
                                    "snippet": "Search from USD 500"}


def _search_with(project, transport, **kwargs):
    return look(project, query="hosted search API",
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
        look(project, query="q", providers=[brave], fallback=False,
            transport=lambda r, t: b"{}")
    monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "test-value")
    seen = {}

    def capture_headers(request, _timeout):
        seen.update(dict(request.header_items()))
        return json.dumps({"web": {"results": []}}).encode()

    look(project, query="q", providers=[brave], fallback=False,
        transport=capture_headers)
    assert seen.get("X-subscription-token") == "test-value"
    with StateStore(project.state_db, project.workspace_id) as store:
        assert "test-value" not in json.dumps([tuple(r) for r in store.read().execute("SELECT * FROM research_discovery")])


def test_a_search_result_can_never_be_quoted(project) -> None:
    look(project, query="q", providers=[provider("first")], fallback=False, transport=lambda r, t: answer([{"url": "https://vendor-a.example/pricing", "title": "t"}]))
    for source in ("D-001", "D-001.1"):
        with pytest.raises(DridhError):
            run(project, findings.record_finding, project, session_id="RS-001", question="Q1", claim="x", proves="y", about="fact", classification="VERIFIED",
                quotes=[{"source": source, "words": "t"}], actor=ACTOR)


# ----------------------------------------------------------------------------------------- pages


def test_a_result_is_opened_by_its_number(project) -> None:
    from dridh.research.bridge_ops import _result

    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        saved = search.save(connection, "RS-001", {"query": "job queue", "provider": "local", "filters": {}, "fallback_used": False, "diagnostics": {},
                                                                    "results": [{"rank": 1, "url": "https://a.example/"}, {"rank": 2, "url": "https://b.example/x?y=1"}]}, ACTOR)
        assert _result(connection, "RS-001", f"{saved['discovery_id']}#2") == "https://b.example/x?y=1"
        with pytest.raises(DridhError, match="no result"):
            _result(connection, "RS-001", f"{saved['discovery_id']}#3")


def test_a_page_that_refuses_is_the_sites_doing_and_says_where_to_go_on(monkeypatch) -> None:
    from dridh.research import web_capture

    for status, words in ((403, "another source"), (404, "no such page")):
        page = type("Answer", (), {"status": status, "getheader": lambda self, name: None, "close": lambda self: None})()
        with pytest.raises(DridhError, match=f"answered {status}") as refused:
            web_capture.fetch("https://vendor-a.example/x", opener=lambda *a, page=page: page, resolver=lambda host, port: ["93.184.216.34"])
        assert words in refused.value.recovery and "Install" not in refused.value.recovery


def test_refusing_engines_are_said_to_the_agent_and_to_the_person(project, monkeypatch) -> None:
    from dridh.research import bridge_ops, ready

    monkeypatch.setattr(bridge_ops, "SEARCH_PAUSE", 0)
    monkeypatch.setattr(bridge_ops, "_allowed", lambda *a: None)
    monkeypatch.setattr(bridge_ops.sessions, "search_providers", lambda workspace: ([provider("first")], ""))
    monkeypatch.setattr(search, "run", lambda *a, query, **k: {"query": query, "provider": "first", "filters": {}, "fallback_used": False, "results": [{"rank": 1, "url": "https://a.example/"}],
                                                              "diagnostics": {"engines_unresponsive": ["brave: too many requests", "duckduckgo: CAPTCHA"]}})
    with StateStore(project.state_db, project.workspace_id) as store:
        said = bridge_ops._search(store, project, {"query": "job queue software"}, {"session_id": "RS-001", "question": "Q1", "role": "investigate", "told": "", "id": 1, "attempt": 1}, ACTOR)
        assert "Some engines refuse now" in said["note"] and said["results"]
        with store.transaction() as connection:
            assert any("fewer engines answer" in line for line in ready.lines(connection, "RS-001"))


def test_a_page_title_is_stored_and_shown_as_the_reader_sees_it(project) -> None:
    """Seen in a live research: "Key Differences &amp; Comparison", a raw <title> with its entity not decoded."""
    from dridh.research.web_capture import page_title

    saved = page(project, "https://queues.example/vs", "<html><head><title>Queue A vs. Queue B: Key Differences &amp; Comparison</title></head>"
                                                       "<body><p>Queue A delivers a job at least once.</p></body></html>")
    assert saved["source"]["title"] == "Queue A vs. Queue B: Key Differences & Comparison"
    assert page_title("A &amp;amp; B") == "A & B" and page_title("") is None  # encoded twice; nothing


def test_a_page_keeps_where_it_came_from_and_only_its_exact_words_count(project) -> None:
    saved = page(project, "https://vendor-a.example/pricing", "<html><body><p>Vendor A sells a hosted queue. Pricing starts at USD 500 per month.</p></body></html>")
    source = saved["source"]
    assert source["registered_domain"] == "vendor-a.example" and source["final_url"] == "https://vendor-a.example/pricing" and source["content_type"] == "text/html"
    text = run(project, evidence.get, project, saved["evidence_id"], with_text=True)["text"]
    assert saved["type"] == "WEB" and "Pricing starts at USD 500 per month." in text
    assert run(project, evidence.quote, project, saved["evidence_id"], "Pricing starts at USD 500 per month.")["ref"].startswith(saved["evidence_id"])
    with pytest.raises(DridhError, match="prove nothing"):
        run(project, evidence.quote, project, saved["evidence_id"], "Vendor A is the best")


def test_github_facts_are_public_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "never-used")
    seen = {}

    def transport(request):
        seen.update(dict(request.header_items()))
        return json.dumps({"full_name": "acme/queue", "license": {"spdx_id": "Apache-2.0"}, "stargazers_count": 10, "archived": False, "pushed_at": "2026-11-01T00:00:00Z"}).encode()

    read = web_evidence.read_repository("acme/queue", transport=transport)
    assert "Authorization" not in seen and read.source["authenticated"] is False and "licence: Apache-2.0" in read.text


# ---------------------------------------------------------------------------------------------- the scores of a comparison


RULES = [{"id": "price", "name": "Price", "weight": "50", "kind": "numeric", "direction": "lower", "unit": "USD/month", "bounds": ["0", "5000"]},
         {"id": "once", "name": "Delivers once", "weight": "30", "kind": "categorical", "direction": "higher", "mapping": {"yes": "1", "partly": "0.5", "no": "0"}},
         {"id": "delay", "name": "Delay", "weight": "20", "kind": "numeric", "direction": "lower", "unit": "s"}]


def compared(monkeypatch: pytest.MonkeyPatch, given: dict[tuple[str, str], str | None]) -> dict:
    options = sorted({option for option, _ in given})
    monkeypatch.setattr(comparison, "short_list", lambda *_: [{"key": o, "name": o.upper()} for o in options])
    monkeypatch.setattr(comparison, "criteria", lambda *_: RULES)
    monkeypatch.setattr(comparison, "cells", lambda *_: {key: {"state": "MISSING" if value is None else "SUPPORTED", "value": value or ""} for key, value in given.items()})
    return comparison.score(None, "RS-001")


def test_scores_use_fixed_bounds_and_a_missing_value_is_never_guessed(monkeypatch: pytest.MonkeyPatch) -> None:
    card = compared(monkeypatch, {("a", "price"): "8000", ("b", "price"): "1000", ("a", "once"): "yes", ("b", "once"): None, ("a", "delay"): None, ("b", "delay"): None})
    price = next(c for c in card["criteria"] if c["criterion"] == "price")
    assert price["scores"]["a"]["score"] == ["0", "0"] and price["note"] == "fixed bounds"  # over the limit is 0, however the others do
    assert next(c for c in card["criteria"] if c["criterion"] == "delay")["unscored"] is True and card["out_of"] == "80"  # nothing is known: left out, never re-weighted
    results = {r["option"]: r for r in card["results"]}
    assert results["a"]["total"] == ["30.00", "30.00"] and results["b"]["total"] == ["40.00", "70.00"]  # what is missing counts from worst to best
    assert results["b"]["missing"] == ["once", "delay"] and card["leader"] == "b" and results["a"]["close_to_leader"] is False


def test_options_that_overlap_are_called_close_and_a_shaky_leader_is_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    card = compared(monkeypatch, {("a", "price"): "1000", ("b", "price"): "2000", ("a", "once"): None, ("b", "once"): "yes", ("a", "delay"): "1", ("b", "delay"): "1"})
    results = {r["option"]: r for r in card["results"]}
    assert results[next(o for o in results if o != card["leader"])]["close_to_leader"] is True
    assert next(c for c in card["criteria"] if c["criterion"] == "delay")["note"] == "did not separate the options"
    assert any(move["leader_changes"] for move in card["sensitivity"]) or all(move["leader"] == card["leader"] for move in card["sensitivity"])


def test_a_price_in_another_currency_is_a_missing_value_never_a_converted_one() -> None:
    with pytest.raises(DridhError, match="unit"):
        comparison._check_value(None, "RS-001", RULES[0], {"value": "500", "unit": "EUR/month"})
    with pytest.raises(DridhError, match="answers"):
        comparison._check_value(None, "RS-001", RULES[1], {"value": "maybe"})
