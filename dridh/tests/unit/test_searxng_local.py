"""Dridh's own SearXNG: web search without setup. Docker and the network are stood in for; the real container is tested
in test_searxng_container.py."""

from __future__ import annotations

import json
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from dridh.common.errors import DridhError
from dridh.config.dridh_yaml import CONFIG_FILENAME, ResearchSearchProviderConfig, load_config, save_config
from dridh.research import searxng_local as sx
from dridh.research import sessions
from dridh.workspace.layout import init_workspace


class Docker:
    """Records docker commands and answers as a running daemon would (or as told)."""

    def __init__(self, *, usable: bool = True, image: bool = True) -> None:
        self.usable, self.image, self.calls = usable, image, []

    def __call__(self, argv: list[str], timeout: float = 0) -> subprocess.CompletedProcess[str]:  # noqa: ARG002
        self.calls.append(argv)
        ok = {"info": self.usable, "image": self.image}.get(argv[1], True)
        if argv[1:3] == ["inspect", "--format"]:
            ok = False  # no container yet
        return subprocess.CompletedProcess(argv, 0 if ok else 1, "27.0" if ok else "", "" if ok else "no")


@pytest.fixture()
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    monkeypatch.setenv("DRIDH_SEARXNG_HOME", str(tmp_path / "searxng"))
    monkeypatch.delenv("DRIDH_SEARXNG", raising=False)  # on for these tests; Docker and the network are stood in for
    monkeypatch.setattr(sx.shutil, "which", lambda name: f"/usr/bin/{name}")
    (tmp_path / "project").mkdir()
    info, _ = init_workspace(tmp_path / "project", mode="new")
    return info


def test_the_settings_keep_the_engines_that_answer_with_json_on_and_a_private_secret(project) -> None:  # type: ignore[no-untyped-def]
    path = sx.ensure_settings()
    text = path.read_text()
    assert "keep_only: [brave, yahoo, duckduckgo]" in text and "formats: [html, json]" in text and "limiter: false" in text
    for name in ("brave", "yahoo"):  # SearXNG ships these switched off
        assert f"  - name: {name}\n    disabled: false\n" in text
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    secret = next(line for line in text.splitlines() if "secret_key" in line)
    assert len(secret.split('"')[1]) == 64
    assert sx.ensure_settings().read_text() == text  # the secret is made once and kept


def test_with_no_provider_listed_web_research_uses_dridhs_searxng(project, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(sx, "available", lambda run=None: (True, ""))
    (provider,), why = sessions.search_providers(project)
    assert sx.is_managed(provider) and provider.kind == "searxng" and why == ""
    web = sessions.capabilities(project)["web"]
    assert web["available"] and web["providers"] == [{"name": sx.PROVIDER_NAME, "kind": "searxng", "dridh_runs_it": True}]


def test_a_listed_provider_always_wins(project, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(sx, "available", lambda run=None: (True, ""))
    path = project.root / CONFIG_FILENAME
    config = load_config(path)
    config.research.search.providers = [ResearchSearchProviderConfig(name="brave", kind="brave", key_env="BRAVE_KEY")]
    save_config(path, config)
    assert [p.name for p in sessions.search_providers(project)[0]] == ["brave"]


def test_turning_dridhs_searxng_off_keeps_the_project_to_codebase_research(project, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(sx, "available", lambda run=None: (True, ""))
    path = project.root / CONFIG_FILENAME
    config = load_config(path)
    config.research.search.dridh_searxng = False
    save_config(path, config)
    providers, why = sessions.search_providers(project)
    assert providers == [] and "dridh_searxng is false" in why


def test_without_docker_or_a_native_install_it_says_what_to_do(project) -> None:  # type: ignore[no-untyped-def]
    ok, why = sx.available(run=Docker(usable=False))
    assert not ok and "start Docker" in why and "/dridh-actions" in why


def test_it_can_be_turned_off_for_a_process(project, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("DRIDH_SEARXNG", "off")
    assert sx.available(run=Docker()) == (False, "Dridh's own SearXNG is turned off here (DRIDH_SEARXNG=off)")


def test_it_starts_in_docker_on_127_0_0_1_with_its_settings_copied_in(project, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    docker = Docker()
    monkeypatch.setattr(sx, "_healthy", lambda url, timeout=0: docker.calls and docker.calls[-1][1] == "start")
    url = sx.ensure_running(run=docker, watcher=False)
    verbs = [argv[1] for argv in docker.calls]
    assert verbs[-3:] == ["create", "cp", "start"]
    create = next(argv for argv in docker.calls if argv[1] == "create")
    port = int(url.rsplit(":", 1)[1])
    assert f"127.0.0.1:{port}:8080" in create and sx.IMAGE in create and "--memory" in create
    copy = next(argv for argv in docker.calls if argv[1] == "cp")
    assert copy[2].endswith("settings.yml") and copy[3] == f"{sx.CONTAINER}:/etc/searxng/settings.yml"
    state = json.loads((Path(sx.home()) / "state.json").read_text())
    assert state["how"] == "docker" and state["url"] == url and state["image"] == sx.IMAGE


def test_a_search_gets_the_running_address_and_any_other_provider_is_untouched(project, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(sx, "ensure_running", lambda run=None: "http://127.0.0.1:50123")
    assert sx.resolve(sx.provider()).base_url == "http://127.0.0.1:50123"
    brave = ResearchSearchProviderConfig(name="brave", kind="brave", key_env="BRAVE_KEY")
    assert sx.resolve(brave) is brave


def test_a_native_install_refuses_a_source_that_does_not_match_its_checksum(project, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(sx, "_uv", lambda: "/usr/bin/uv")
    with pytest.raises(DridhError) as raised:
        sx.install_native(run=Docker(), fetch=lambda url: b"not the pinned source")
    assert "checksum" in raised.value.message and not sx.native_installed()


def test_a_native_install_needs_uv_and_says_so(project, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(sx, "_uv", lambda: None)
    with pytest.raises(DridhError) as raised:
        sx.install_native(run=Docker(), fetch=lambda url: b"")
    assert "needs uv" in raised.value.message and "/dridh-actions" in (raised.value.recovery or "")


def test_the_first_health_check_runs_a_real_search_and_remembers_that_it_worked(project, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from dridh.research import search

    monkeypatch.setattr(sx, "available", lambda run=None: (True, ""))
    monkeypatch.setattr(sx, "ensure_running", lambda run=None: "http://127.0.0.1:50123")
    sx._write_state({"how": "docker", "url": "http://127.0.0.1:50123"})  # noqa: SLF001
    asked: list[str] = []

    def probe(provider, timeout=0, query=search.PROBE_QUERY):  # type: ignore[no-untyped-def]
        asked.append(query)
        return {"ok": True, "detail": f"{provider.name} found 24 results from brave, yahoo in 1.2 s.", "engines": {"brave": 17, "yahoo": 7}}

    monkeypatch.setattr(search, "probe", probe)
    result = sx.first_run(project)
    assert result["status"] == "ready" and result["managed"] and asked == [search.PROBE_QUERY]
    assert result["detail"] == "Web search works: Dridh's own SearXNG (docker) found 24 results from brave, yahoo in 1.2 s."
    assert sx.first_run(project)["status"] == "checked"  # once per project; `--again` looks again


def test_a_first_search_that_fails_says_what_to_do_and_is_tried_again_next_time(project, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from dridh.research import search

    monkeypatch.setattr(sx, "available", lambda run=None: (True, ""))
    monkeypatch.setattr(sx, "ensure_running", lambda run=None: "http://127.0.0.1:50123")
    monkeypatch.setattr(search, "probe", lambda provider, timeout=0, query="": {
        "ok": False, "detail": "dridh-searxng answered but found nothing: every engine failed (brave: CAPTCHA)",
        "fix": "add a Brave, Tavily or Exa key under research.search.providers"})
    result = sx.first_run(project)
    assert result["status"] == "failed" and "Brave, Tavily or Exa" in result["fix"]
    assert sx.first_run(project)["status"] == "failed"  # not remembered: the next first look checks again


def test_health_shows_web_research_through_dridhs_searxng_and_otherwise_how_to_get_it(project, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from dridh import health

    monkeypatch.setattr(sx, "available", lambda run=None: (False, "start Docker, or run `dridh searxng install --native`"))
    check = health._research(project, live=False)  # noqa: SLF001
    assert check["state"] == "info" and "Codebase research only" in check["detail"] and "/dridh-actions" in check["fix"]
    monkeypatch.setattr(sx, "available", lambda run=None: (True, ""))
    monkeypatch.setattr(sx, "status", lambda run=None: {"how": "docker", "prepared": True, "running": False})
    check = health._research(project, live=False)  # noqa: SLF001
    assert check["state"] == "ok" and "Dridh's own SearXNG (docker; starts when a search needs it)" in check["detail"]


def _asleep(*words: str) -> subprocess.Popen[bytes]:
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", *words], start_new_session=True)


def test_a_native_service_that_stopped_answering_is_ended_before_another_starts(project, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    old = _asleep("searx.webapp:app")
    try:
        sx._write_state({"how": "native", "url": "http://127.0.0.1:9", "pid": old.pid})
        started: list[int] = []
        watched: list[bool] = []
        monkeypatch.setattr(sx, "docker_usable", lambda run=None: False)
        monkeypatch.setattr(sx, "native_installed", lambda: True)
        monkeypatch.setattr(sx, "_healthy", lambda url, timeout=0: False)
        monkeypatch.setattr(sx, "_start_native", lambda port, settings: started.append(port) or 4_000_000)
        monkeypatch.setattr(sx, "_start_watcher", lambda: watched.append(True))
        with pytest.raises(DridhError):
            sx.ensure_running(timeout=0.1)
        assert old.wait(timeout=10) != 0 and len(started) == 1
        assert watched, "one that never answered is still stopped later"
    finally:
        old.kill()


def test_a_process_number_that_belongs_to_another_program_is_left_alone(project) -> None:  # type: ignore[no-untyped-def]
    other = _asleep("somebody-elses")
    try:
        sx._write_state({"how": "native", "url": "http://127.0.0.1:9", "pid": other.pid})
        assert sx._stop_native(other.pid) is False and other.poll() is None
        assert not sx._runs(other.pid, "searxng watch")
    finally:
        other.kill()
