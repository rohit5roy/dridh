"""Dridh's own SearXNG with nothing configured.

A project that lists no search provider uses the SearXNG Dridh runs (RESEARCH.md §16.3). These tests turn it ON (the suite
turns it off by default: nothing may start Docker or search the web by accident) and check the whole path with no extra setup:

* offline: a fresh project has no search settings, and web research is offered through Dridh's SearXNG exactly when Docker or
  a native install is there, with what to do when neither is;
* with Docker (CI has it): the first health check starts the pinned container, JSON answers are on, a real search is recorded
  as evidence, and the status row says search is ok. Every engine refusing this network is a skip that is reported and does not
  fail the run (summarize_results.py, category O): the engines belong to other people.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import urllib.request
from pathlib import Path

import pytest

from dridh.config.dridh_yaml import load_config
from dridh.research import search, sessions
from dridh.research import searxng_local as sx
from dridh.state.store import StateStore
from dridh.ui.state import status_view
from dridh.workspace.layout import init_workspace

ACTOR = "agent:dridh/researcher"
REFUSED = r"too many requests|access denied|captcha|suspended|timeout"  # what a public engine answers a shared address


@pytest.fixture()
def fresh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DRIDH_SEARXNG_HOME", str(tmp_path / "searxng"))
    monkeypatch.delenv("DRIDH_SEARXNG", raising=False)  # ON, as a person's machine has it
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", str(tmp_path / "opencode"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    root = tmp_path / "service"
    root.mkdir()
    info, _ = init_workspace(root, mode="new")
    return info


def test_a_new_project_has_no_search_settings_and_dridhs_searxng_is_on(fresh) -> None:
    research = load_config(fresh.root / "dridh.yaml").research
    assert research.search.providers == [] and research.search.dridh_searxng is True


def test_web_research_is_offered_through_dridhs_searxng_when_it_can_run_and_says_what_to_do_when_it_cannot(fresh) -> None:
    runnable, _why = sx.available()
    providers, why = sessions.search_providers(fresh)
    web = sessions.capabilities(fresh)["web"]
    if runnable:  # Docker is running, or SearXNG is installed natively: nothing else is needed
        assert len(providers) == 1 and sx.is_managed(providers[0]) and why == ""
        assert web["available"] and web["providers"] == [{"name": sx.PROVIDER_NAME, "kind": "searxng", "dridh_runs_it": True}]
    else:  # nothing is configured and nothing can run it: codebase research only, and the way to fix it is named
        assert providers == [] and not web["available"]
        assert "Docker" in why and "Prepare it without Docker" in why


def _docker_ready() -> bool:
    if shutil.which("docker") is None:
        return False
    return subprocess.run(["docker", "info"], capture_output=True, check=False, timeout=30).returncode == 0  # noqa: S607


@pytest.mark.containers
@pytest.mark.skipif(not _docker_ready(), reason="Docker is not available")
def test_with_docker_and_no_configuration_the_first_check_starts_searxng_and_a_real_search_is_recorded(fresh) -> None:
    subprocess.run(["docker", "rm", "-f", sx.CONTAINER], capture_output=True, check=False, timeout=60)  # noqa: S607
    try:
        first = sx.first_run(fresh)  # what the panels run at the first health check: starts it, asks one real query
        assert first["managed"] is True, first
        url = sx.ensure_running(watcher=False, timeout=180)
        assert url.startswith("http://127.0.0.1:")  # only this machine can reach it
        with urllib.request.urlopen(f"{url}/search?q=OpenCode&format=json", timeout=60) as answer:
            document = json.loads(answer.read())
        assert "results" in document  # JSON answers are on, with Dridh's settings and no change of its own
        if first["status"] != "ready" and not document["results"]:
            # Only the engines' own refusals are theirs: any other reason (an engine that no longer parses, a broken setting) is ours.
            reasons = re.findall(r"[\w. -]+: ([^;)]+)", str(first.get("detail")).partition("every engine failed (")[2])
            assert reasons and all(re.search(REFUSED, reason, re.I) for reason in reasons), first
            pytest.skip(f"Outside service: no search engine answered from this network: {first.get('detail')}")
        assert first["status"] == "ready", first
        (provider,), _why = sessions.search_providers(fresh)
        with StateStore(fresh.state_db, fresh.workspace_id) as store, store.transaction() as connection:
            sessions.start(connection, fresh, question="Which job queue libraries suit a small Python service?", mode="technology", actor=ACTOR)
            record = search.search(connection, session_id="RS-001", query="Python job queue library", actor=ACTOR,
                                   providers=[sx.resolve(provider)], fallback=False)
        assert record["results"] and all(r["url"].startswith(("http://", "https://")) for r in record["results"])
        row = next(i for i in status_view(fresh)["items"] if i["id"] == "search")
        assert row["state"] == "ok" and "SearXNG" in row["reason"]
    finally:
        sx.stop()
