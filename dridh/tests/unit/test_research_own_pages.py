"""A product's own pages are first-hand about that product, and about nothing else."""

import json
import sqlite3
import sys
import types

import pytest

from dridh.research import operations, trust, web_capture

OLD = "2015-01-01"


@pytest.fixture
def records():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.executescript("""
        CREATE TABLE research_candidate (session_id, name, url, recorded_at DEFAULT '');
        CREATE TABLE research_site_fact (id INTEGER PRIMARY KEY, domain, fact, value, basis, detail, recorded_at);
        CREATE TABLE research_evidence_fact (evidence_id, revision, facts_json);
        CREATE TABLE research_evidence_revision (evidence_id, revision, session_id, captured_at DEFAULT '', content_sha256 DEFAULT '');
        CREATE TABLE research_excerpt (evidence_id, revision, sha256);
        CREATE TABLE research_verdict (id INTEGER PRIMARY KEY, session_id, finding_id, recorded_at);
        CREATE TABLE research_site_record (id INTEGER PRIMARY KEY, domain, change, recorded_at);
        CREATE TABLE research_session_event (id INTEGER PRIMARY KEY, event, detail_json, created_at);""")
    for name, url in (("Alpha Queue (AQ)", "https://github.com/alpha/aq"), ("Beta", "https://beta.example/product"), ("Gamma", "https://gamma.example")):
        connection.execute("INSERT INTO research_candidate (session_id, name, url) VALUES ('RS-001', ?, ?)", (name, url))
    connection.execute("INSERT INTO research_site_fact (domain, fact, value, basis, detail, recorded_at) VALUES ('beta.example', 'age', ?, 'rdap', '', '2026-01-01T00:00:00Z')", (OLD,))
    return connection


def page(connection, url, *links):
    connection.execute("INSERT INTO research_evidence_revision (evidence_id, revision, session_id) VALUES (?, 1, 'RS-001')", (url,))
    connection.execute("INSERT INTO research_evidence_fact VALUES (?, 1, ?)", (url, json.dumps({"path": url, "links": list(links)})))


@pytest.mark.parametrize("url, claim, own", [
    ("https://github.com/alpha/aq", "AQ tries a failed job again", "code repository"),
    ("https://raw.githubusercontent.com/alpha/aq/main/README.md", "Alpha Queue keeps jobs in a file", "code repository"),
    ("https://github.com/someone/aq", "AQ tries a failed job again", ""),  # another one's copy
    ("https://github.com/alpha/aq", "Beta costs 20 USD", ""),  # what it says about others
    ("https://github.com/alpha/aq", "Beta is slower than AQ", ""),  # the claim is about the other one
    ("https://pypi.org/project/alpha-queue/", "Alpha Queue has the MIT licence", "package registry"),
    ("https://pypi.org/project/alpha-queue-tools/", "Alpha Queue has the MIT licence", ""),
    ("https://beta.example/prices", "Beta costs 20 USD a month", "own site"),
    ("https://gamma.example/prices", "Gamma costs 20 USD a month", ""),  # nothing is known about this site
    ("https://github.com/delta/delta", "Delta sends mail", "code repository"),  # a research without a list of options
])
def test_whose_page_it_is(records, url, claim, own):
    found = trust.own_place(records, "RS-001", url, claim)
    assert own in found and bool(found) == bool(own)


def test_documentation_counts_when_the_product_links_to_it(records):
    docs, claim = "https://aq-docs.example/guide", "AQ tries a failed job again"
    records.execute("UPDATE research_candidate SET name='AQ' WHERE url LIKE '%alpha%'")
    page(records, "https://blog.example/post", "aq-docs.example")
    assert trust.own_place(records, "RS-001", docs, claim) == "", "anyone can link to it"
    page(records, "https://github.com/alpha/aq", "aq-docs.example", "sponsor.example")
    assert "own documentation" in trust.own_place(records, "RS-001", docs, claim)
    assert trust.own_place(records, "RS-001", "https://sponsor.example/", claim) == "", "a link alone is not enough"


def test_it_is_right_about_what_it_does_and_not_about_how_good_it_is(records):
    source = {"type": "WEB", "source": {"final_url": "https://beta.example/prices", "sponsored": "affiliate program"}}
    about = {a: trust.judge(records, source, a, "Beta's own site") for a in ("product", "quality")}
    assert about["product"]["level"] == trust.HIGH and about["product"]["first_hand"]
    assert about["quality"]["level"] == trust.LOW and "advertising" in about["quality"]["why"]


def test_links_are_read_from_the_page():
    raw = '<a href="https://docs.alpha.example/x">Docs</a> [more](https://alpha.github.io/aq) <https://github.com/alpha/other>'
    assert trust.links_of(raw, "https://github.com/alpha/aq") == ["alpha.example", "alpha.github.io"]


def test_an_empty_item_in_an_optional_list_is_left_out():
    schema = operations.OPERATIONS["research.review"]["schema"]
    blank = {"text": "", "aspect": "", "done_when": "", "serves": " "}
    assert operations.without_blanks({"questions": [blank]}, schema)["questions"] == []
    assert operations.without_blanks({"questions": [{**blank, "text": "Why?"}]}, schema)["questions"], "one that says something is checked as always"


def test_the_list_of_internet_endings_is_read_once(monkeypatch):
    """Reading it for every address made each write last half a minute, and other agents were refused."""
    read = []

    class Extract:
        def __init__(self, **_):
            read.append(1)

        def __call__(self, host):
            return types.SimpleNamespace(domain=host.split(".")[-2], suffix=host.split(".")[-1])

    monkeypatch.setitem(sys.modules, "tldextract", types.SimpleNamespace(TLDExtract=Extract))
    for kept in (web_capture._suffixes, web_capture.registered_domain, trust.site_of):
        kept.cache_clear()
    try:
        assert {trust.site_of(f"https://docs.shop{n}.example/x") for n in range(50)} == {f"shop{n}.example" for n in range(50)}
        assert len(read) == 1
    finally:
        for kept in (web_capture._suffixes, web_capture.registered_domain, trust.site_of):
            kept.cache_clear()
