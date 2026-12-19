"""Dridh's own SearXNG in a real container (the pinned image): it starts with Dridh's settings in effect, answers JSON,
publishes only on 127.0.0.1, and is removed by stop. Needs a Docker daemon.

Where these tests run inside a container that talks to the host's Docker (the local runner), the published port is on
the host's loopback and not reachable from here: SearXNG is then asked from inside its own container instead. On a
machine (CI, a developer's), it is asked on 127.0.0.1 as Dridh asks it."""

from __future__ import annotations

import json
import shutil
import subprocess
import urllib.request

import pytest

from dridh.research import searxng_local as sx


def _docker_ready() -> bool:
    if shutil.which("docker") is None:
        return False
    return subprocess.run(["docker", "info"], capture_output=True, check=False, timeout=30).returncode == 0  # noqa: S607


pytestmark = [pytest.mark.containers, pytest.mark.skipif(not _docker_ready(), reason="Docker is not available")]


def _get(url: str, path: str) -> bytes:
    """GET on 127.0.0.1 as Dridh does; from inside the container when this test cannot reach the host's loopback."""
    try:
        with urllib.request.urlopen(f"{url}{path}", timeout=5) as response:  # noqa: S310 - 127.0.0.1
            return response.read()
    except OSError:
        inside = subprocess.run(  # noqa: S603
            ["docker", "exec", sx.CONTAINER, "python3", "-c",
             f"import urllib.request,sys; sys.stdout.buffer.write(urllib.request.urlopen('http://127.0.0.1:8080{path}', timeout=20).read())"],
            capture_output=True, check=False, timeout=60)  # noqa: S607
        if inside.returncode != 0:
            raise AssertionError(inside.stderr.decode()[-500:]) from None
        return inside.stdout


@pytest.fixture()
def searxng(tmp_path, monkeypatch):  # type: ignore[no-untyped-def]
    monkeypatch.setenv("DRIDH_SEARXNG_HOME", str(tmp_path / "searxng"))
    monkeypatch.delenv("DRIDH_SEARXNG", raising=False)
    subprocess.run(["docker", "rm", "-f", sx.CONTAINER], capture_output=True, check=False, timeout=60)  # noqa: S607
    real = sx._healthy  # noqa: SLF001

    def healthy(url: str, timeout: float = 3.0) -> bool:
        if real(url, timeout):
            return True
        try:
            return _get(url, "/healthz").strip() == b"OK"
        except AssertionError:
            return False

    monkeypatch.setattr(sx, "_healthy", healthy)
    url = sx.ensure_running(watcher=False, timeout=180)
    yield url
    sx.stop()


def test_dridhs_searxng_starts_with_its_engines_and_answers_json(searxng: str) -> None:
    config = json.loads(_get(searxng, "/config"))
    assert {engine["name"] for engine in config["engines"] if engine["enabled"]} == set(sx.ENGINES)
    answer = json.loads(_get(searxng, "/search?q=open+source+software&format=json"))
    assert isinstance(answer["results"], list) and "unresponsive_engines" in answer  # results depend on the network


def test_it_listens_on_127_0_0_1_only_and_stop_removes_it(searxng: str) -> None:
    ports = json.loads(subprocess.run(["docker", "inspect", "--format", "{{json .HostConfig.PortBindings}}", sx.CONTAINER],  # noqa: S603, S607
                                      capture_output=True, text=True, check=True, timeout=30).stdout)
    assert [binding["HostIp"] for binding in ports["8080/tcp"]] == ["127.0.0.1"]
    assert searxng == f"http://127.0.0.1:{ports['8080/tcp'][0]['HostPort']}"
    sx.stop()
    assert subprocess.run(["docker", "inspect", sx.CONTAINER], capture_output=True, check=False, timeout=30).returncode != 0  # noqa: S603, S607


def test_the_status_row_says_search_is_running_when_it_is(searxng: str, tmp_path) -> None:
    """The one payload both panels read: with Dridh's SearXNG really running, Search is ok and says so - the same
    environment that just answered a real search."""
    from dridh.ui.state import status_view
    from dridh.workspace.layout import init_workspace

    root = tmp_path / "orders"
    root.mkdir()
    info, _ = init_workspace(root, mode="new")
    items = {item["id"]: item for item in status_view(info)["items"]}
    assert items["search"]["state"] == "ok"
    assert "running" in items["search"]["reason"]
    assert items["search"]["action"] == {"label": "Prepare search", "command": ["searxng", "first-run"]}
