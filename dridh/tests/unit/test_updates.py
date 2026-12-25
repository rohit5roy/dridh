"""Dridh updates itself: safe releases install without asking, breaking ones wait for the person (dridh.updates)."""
from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path

import pytest

import dridh
from dridh import updates
from dridh.state.store import STATE_SCHEMA_VERSION

LATEST = updates.release_url("latest", updates.MANIFEST)


def manifest(version: str, schema: int = STATE_SCHEMA_VERSION, bridge: int = dridh.BRIDGE_PROTOCOL_VERSION) -> bytes:
    return json.dumps({"version": version, "schema_version": schema, "bridge_protocol": bridge}).encode()


class Fake:
    """GitHub, the shell and the process list, recorded."""

    def __init__(self, files: dict[str, bytes | None] | None = None, *, installs: str | None = None, embeddings: bool = True,
                 running: list[list[str]] | None = None, install_exit: int = 0, configures: bool = True) -> None:
        self.files = files or {}
        self.installs = installs  # the version `dridh --version` reports after install.sh ran
        self.embeddings = embeddings
        self.running = running or []
        self.install_exit = install_exit
        self.configures = configures  # whether install.sh got as far as `dridh install` (OpenCode's configuration)
        self.calls: list[list[str]] = []
        self.fetched: list[str] = []
        self.slept = 0
        self.installed_version: str | None = None
        self.latest: str | None = None  # where GitHub's latest-release link leads (None: offline)
        self.prepared: list[str] = []  # the dridh prefixes asked to prepare SearXNG after an update
        self.searxng_set_up = False

    def fetch(self, url: str) -> bytes | None:
        self.fetched.append(url)
        return self.files.get(url)

    def run(self, args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(args))
        if args[0] == "bash":
            if self.install_exit == 0 or not self.configures:
                self.installed_version = self.installs
            if self.install_exit == 0 and self.configures and self.installs:
                from dridh.install.installer import MANIFEST_SCHEMA, MANIFEST_VERSION, resolve_layout

                manifest = resolve_layout(Path(args[args.index("--config-dir") + 1])).manifest
                kept = json.loads(manifest.read_text()) if manifest.is_file() else {}
                manifest.parent.mkdir(parents=True, exist_ok=True)
                manifest.write_text(json.dumps({"files": {}, **kept, "schema": MANIFEST_SCHEMA, "schema_version": MANIFEST_VERSION,
                                                "dridh_version": self.installs}))
            return subprocess.CompletedProcess(args, self.install_exit, "installed\n", "")
        if args[-1] == "--version":
            reported = self.installed_version or dridh.__version__
            return subprocess.CompletedProcess(args, 0, f"dridh {reported}\nPython: 3.13\n", "")
        return subprocess.CompletedProcess(args, 0 if self.embeddings else 1, "", "")  # the fastembed probe

    def processes(self) -> list[str]:
        return self.running.pop(0) if self.running else []

    def runtime(self, *, release: str | None = None, clock: float = 2_000_000_000.0) -> updates.Runtime:
        def sleep(_seconds: float) -> None:
            self.slept += 1

        def prepare(prefix: str) -> bool:
            self.prepared.append(prefix)
            return self.searxng_set_up

        return updates.Runtime(fetch=self.fetch, run=self.run, processes=self.processes, sleep=sleep, clock=lambda: clock,
                               installed=lambda: release, latest=lambda: self.latest, prefix="/opt/dridh-tool", prepare=prepare)

    @property
    def install_runs(self) -> list[list[str]]:
        return [call for call in self.calls if call[0] == "bash"]


@pytest.fixture
def base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(dridh, "__version__", "0.13.0")
    (tmp_path / "dridh").mkdir()
    (tmp_path / "dridh" / "install-manifest.json").write_text("{}")
    return tmp_path


def release_files(version: str, **kwargs: int) -> dict[str, bytes | None]:
    return {LATEST: manifest(version, **kwargs), updates.release_url(f"v{version}", "install.sh"): b"#!/bin/bash\n"}


NO_ENV: dict[str, str] = {}


# ------------------------------------------------------------------------------------------------ versions


def test_versions_order_release_candidates_before_their_final_release() -> None:
    assert updates.newer("0.13.0", "0.13.0rc2") and updates.newer("0.13.0rc2", "0.13.0rc1")
    assert updates.newer("0.14.0", "0.13.9") and not updates.newer("0.13.0", "0.13.0")
    assert not updates.newer("nonsense", "0.13.0")
    assert updates.is_stable("0.13.0") and not updates.is_stable("0.14.0rc1")


def test_a_release_is_safe_only_when_it_opens_the_same_projects_and_speaks_the_same_protocol() -> None:
    assert updates.compatibility(json.loads(manifest("0.14.0")))[0] == updates.SAFE
    verdict, why = updates.compatibility(json.loads(manifest("0.14.0", schema=STATE_SCHEMA_VERSION + 1)))
    assert verdict == updates.BREAKING and "cannot open projects" in why
    assert updates.compatibility(json.loads(manifest("0.14.0", bridge=dridh.BRIDGE_PROTOCOL_VERSION + 1)))[0] == updates.BREAKING
    assert updates.compatibility(None)[0] == updates.UNKNOWN


def test_this_release_describes_what_the_release_workflow_publishes() -> None:
    from dridh.state.migrations import MIN_MIGRATABLE_SCHEMA

    assert updates.this_release() == {"version": dridh.__version__, "schema_version": STATE_SCHEMA_VERSION,
                                      "bridge_protocol": dridh.BRIDGE_PROTOCOL_VERSION,
                                      "min_migratable_schema": MIN_MIGRATABLE_SCHEMA, "migrations": "automatic"}


HERE = STATE_SCHEMA_VERSION
BRIDGE = dridh.BRIDGE_PROTOCOL_VERSION


@pytest.mark.parametrize(("release", "verdict"), [
    # no release.json at all, or one a release published before release.json existed
    (None, updates.UNKNOWN),
    ({"version": "0.14.0"}, updates.UNKNOWN),
    # a required field missing or invalid
    ({"version": "0.14.0", "bridge_protocol": BRIDGE}, updates.UNKNOWN),
    ({"version": "0.14.0", "schema_version": HERE}, updates.UNKNOWN),
    ({"version": "0.14.0", "schema_version": "21", "bridge_protocol": BRIDGE}, updates.UNKNOWN),
    ({"version": "0.14.0", "schema_version": True, "bridge_protocol": BRIDGE}, updates.UNKNOWN),
    ({"version": 14, "schema_version": HERE, "bridge_protocol": BRIDGE}, updates.UNKNOWN),
    # never a downgrade, whatever else it says
    ({"version": "0.14.0", "schema_version": HERE - 1, "bridge_protocol": BRIDGE}, updates.BREAKING),
    ({"version": "0.14.0", "schema_version": HERE - 1, "bridge_protocol": BRIDGE, "min_migratable_schema": HERE - 1,
      "migrations": "automatic"}, updates.BREAKING),
    # legacy releases (neither optional field): today's exact-match rule
    ({"version": "0.14.0", "schema_version": HERE, "bridge_protocol": BRIDGE}, updates.SAFE),
    ({"version": "0.14.0", "schema_version": HERE + 1, "bridge_protocol": BRIDGE}, updates.BREAKING),
    ({"version": "0.14.0", "schema_version": HERE, "bridge_protocol": BRIDGE + 1}, updates.BREAKING),
    # migration-aware releases
    ({"version": "0.14.0", "schema_version": HERE + 1, "bridge_protocol": BRIDGE, "min_migratable_schema": HERE,
      "migrations": "automatic"}, updates.SAFE),
    ({"version": "0.14.0", "schema_version": HERE, "bridge_protocol": BRIDGE, "min_migratable_schema": HERE,
      "migrations": "automatic"}, updates.SAFE),
    ({"version": "0.14.0", "schema_version": HERE + 2, "bridge_protocol": BRIDGE, "min_migratable_schema": HERE + 1,
      "migrations": "automatic"}, updates.BREAKING),  # cannot upgrade this install's projects
    ({"version": "0.14.0", "schema_version": HERE + 1, "bridge_protocol": BRIDGE, "min_migratable_schema": HERE,
      "migrations": "manual"}, updates.BREAKING),
    ({"version": "0.14.0", "schema_version": HERE + 1, "bridge_protocol": BRIDGE + 1, "min_migratable_schema": HERE,
      "migrations": "automatic"}, updates.BREAKING),
    # incomplete or invalid migration metadata
    ({"version": "0.14.0", "schema_version": HERE + 1, "bridge_protocol": BRIDGE, "min_migratable_schema": HERE}, updates.UNKNOWN),
    ({"version": "0.14.0", "schema_version": HERE + 1, "bridge_protocol": BRIDGE, "migrations": "automatic"}, updates.UNKNOWN),
    ({"version": "0.14.0", "schema_version": HERE + 1, "bridge_protocol": BRIDGE, "min_migratable_schema": "20",
      "migrations": "automatic"}, updates.UNKNOWN),
    ({"version": "0.14.0", "schema_version": HERE + 1, "bridge_protocol": BRIDGE, "min_migratable_schema": HERE + 2,
      "migrations": "automatic"}, updates.UNKNOWN),  # a range the wrong way round
    ({"version": "0.14.0", "schema_version": HERE + 1, "bridge_protocol": BRIDGE, "min_migratable_schema": HERE,
      "migrations": "sometimes"}, updates.UNKNOWN),
])
def test_the_update_decision_matrix(release: dict | None, verdict: str) -> None:
    assert updates.compatibility(release)[0] == verdict


def test_a_migrating_release_installs_itself_automatically(base: Path) -> None:
    files = {LATEST: json.dumps({"version": "0.14.0", "schema_version": HERE + 1, "bridge_protocol": BRIDGE,
                                 "min_migratable_schema": HERE, "migrations": "automatic"}).encode(),
             updates.release_url("v0.14.0", "install.sh"): b"#!/bin/bash\n"}
    fake = Fake(files, installs="0.14.0")
    assert updates.auto(base, fake.runtime(), environ=NO_ENV)["action"] == "updated"


# ------------------------------------------------------------------------------------------------ automatic


def test_a_safe_newer_release_installs_itself_with_its_own_install_script(base: Path) -> None:
    fake = Fake(release_files("0.13.1"), installs="0.13.1")
    result = updates.auto(base, fake.runtime(), environ=NO_ENV)
    assert result == {"action": "updated", "from": "0.13.0", "version": "0.13.1", "searxng_preparing": False}
    assert fake.prepared == ["/opt/dridh-tool"]  # the new release's dridh, after it is installed
    (args,) = fake.install_runs
    assert args[2:] == ["--release", "v0.13.1", "--config-dir", str(base)]  # glow too, before Dridh is replaced
    state = updates.load_state(base)
    assert state["previous"] == "0.13.0" and state["updated_at"] and state["pending"] is None
    assert (base / "dridh" / "update.log").read_text().startswith("$ bash ")


def test_an_update_that_replaced_the_command_but_not_opencodes_configuration_is_not_a_success(base: Path) -> None:
    """install.sh can stop after replacing the dridh command and before `dridh install` updates the plugin and agents
    (for example when glow cannot be installed). The command alone reporting the new version is half an update."""
    fake = Fake(release_files("0.13.1"), installs="0.13.1", install_exit=3, configures=False)
    result = updates.auto(base, fake.runtime(), environ=NO_ENV)
    assert result["action"] != "updated"
    assert "dridh upgrade" in json.dumps(result) and "configuration is still at" in json.dumps(result)


def test_without_fastembed_the_update_keeps_it_that_way(base: Path) -> None:
    fake = Fake(release_files("0.13.1"), installs="0.13.1", embeddings=False)
    updates.auto(base, fake.runtime(), environ=NO_ENV)
    assert fake.install_runs[0][-1] == "--no-embeddings"


def test_a_breaking_release_waits_for_the_person_and_is_shown_in_health(base: Path) -> None:
    fake = Fake(release_files("0.14.0", schema=STATE_SCHEMA_VERSION + 1), installs="0.14.0")
    result = updates.auto(base, fake.runtime(), environ=NO_ENV)
    assert result["action"] == "waiting_for_you" and not fake.install_runs
    state, detail, fix = updates.health_check(base, NO_ENV)
    assert state == "warn" and "0.14.0 is out" in detail and "cannot open projects made with Dridh 0.13.0" in detail
    assert "/dridh-actions" in fix


def test_a_release_that_does_not_say_what_it_opens_is_treated_as_breaking(base: Path) -> None:
    fake = Fake({LATEST: json.dumps({"version": "0.13.1"}).encode()})
    assert updates.auto(base, fake.runtime(), environ=NO_ENV)["action"] == "waiting_for_you"
    assert not fake.install_runs


def test_it_never_updates_while_dridh_work_is_running_and_tries_again_next_start(base: Path) -> None:
    fake = Fake(release_files("0.13.1"), installs="0.13.1", running=[["dridh execute run"]] * 4)
    result = updates.auto(base, fake.runtime(), environ=NO_ENV, retries=3)
    assert result["action"] == "busy" and not fake.install_runs and fake.slept == 3
    assert "last_check" not in updates.load_state(base)  # not counted as checked: the next start tries again


def test_it_waits_for_running_work_to_finish_then_updates(base: Path) -> None:
    fake = Fake(release_files("0.13.1"), installs="0.13.1", running=[["dridh bridge"], []])
    assert updates.auto(base, fake.runtime(), environ=NO_ENV)["action"] == "updated" and fake.slept == 1


def test_it_checks_at_most_once_a_day(base: Path) -> None:
    from datetime import datetime

    fake = Fake(release_files("0.13.0"))
    assert updates.auto(base, fake.runtime(clock=2_000_000_000.0), environ=NO_ENV)["action"] == "up_to_date"
    checked = datetime.fromisoformat(updates.load_state(base)["last_check"]).timestamp()
    fake.fetched.clear()
    assert updates.auto(base, fake.runtime(clock=checked + 3600), environ=NO_ENV)["reason"] == "checked within the last day"
    assert not fake.fetched
    assert updates.auto(base, fake.runtime(clock=checked + 25 * 3600), environ=NO_ENV)["action"] == "up_to_date"


@pytest.mark.parametrize(("state", "environ", "why"), [
    ({"auto": False}, {}, "automatic updates are off"),
    ({}, {"DRIDH_NO_AUTO_UPDATE": "1"}, "DRIDH_NO_AUTO_UPDATE"),
    ({}, {"CI": "true"}, "CI"),
])
def test_the_off_switch_stops_automatic_updates(base: Path, state: dict, environ: dict, why: str) -> None:
    updates.save_state(state, base)
    fake = Fake(release_files("0.13.1"), installs="0.13.1")
    result = updates.auto(base, fake.runtime(), environ=environ)
    assert result["action"] == "off" and why in result["reason"] and not fake.fetched


def test_dridh_update_off_and_on(base: Path) -> None:
    assert updates.set_auto(False, base, NO_ENV)["automatic"] is False
    assert updates.health_check(base, NO_ENV)[0] == "info"
    assert updates.set_auto(True, base, NO_ENV)["automatic"] is True


def test_development_installs_and_missing_installs_are_left_alone(base: Path, tmp_path: Path) -> None:
    fake = Fake(release_files("0.13.1"), installs="0.13.1")
    assert updates.auto(base, fake.runtime(release="this is a development install of Dridh"), environ=NO_ENV)["action"] == "skipped"
    empty = tmp_path / "elsewhere"
    empty.mkdir()
    assert "not installed" in updates.auto(empty, fake.runtime(), environ=NO_ENV)["reason"]
    assert not fake.fetched


def test_a_release_published_before_release_json_existed_waits_for_the_person(base: Path) -> None:
    fake = Fake({})
    fake.latest = "0.13.1"
    result = updates.auto(base, fake.runtime(), environ=NO_ENV)
    assert result["action"] == "waiting_for_you" and "does not say which projects" in result["reason"] and not fake.install_runs
    older = Fake({})
    older.latest = "0.12.0"
    updates.save_state({}, base)
    assert updates.auto(base, older.runtime(), environ=NO_ENV)["action"] == "up_to_date"


def test_offline_nothing_happens(base: Path) -> None:
    fake = Fake({})
    assert updates.auto(base, fake.runtime(), environ=NO_ENV)["action"] == "offline"
    assert "last_check" not in updates.load_state(base)


def test_release_candidates_and_older_releases_are_not_installed(base: Path) -> None:
    for latest in ("0.14.0rc1", "0.12.0", "0.13.0"):
        updates.save_state({}, base)
        fake = Fake(release_files(latest), installs=latest)
        assert updates.auto(base, fake.runtime(), environ=NO_ENV)["action"] == "up_to_date" and not fake.install_runs


def test_a_failed_install_is_recorded_and_shown(base: Path) -> None:
    fake = Fake(release_files("0.13.1"), installs="0.13.1", install_exit=1)
    result = updates.auto(base, fake.runtime(), environ=NO_ENV)
    assert result["action"] == "failed"
    state, detail, _fix = updates.health_check(base, NO_ENV)
    assert state == "warn" and "Updating to Dridh 0.13.1 failed" in detail


# ------------------------------------------------------------------------------------------- by hand and undo


def test_dridh_update_asks_before_a_breaking_release(base: Path) -> None:
    files = release_files("0.14.0", schema=STATE_SCHEMA_VERSION + 1)
    declined = Fake(files, installs="0.14.0")
    assert updates.update_now(base, declined.runtime(), confirm=lambda _q: False)["action"] == "waiting_for_you"
    assert not declined.install_runs
    asked: list[str] = []
    accepted = Fake(files, installs="0.14.0")
    result = updates.update_now(base, accepted.runtime(), confirm=lambda q: asked.append(q) or True)
    assert result["action"] == "updated" and accepted.install_runs and "cannot open projects" in asked[0]


def test_dridh_update_refuses_while_work_is_running_and_names_it(base: Path) -> None:
    run = "/opt/dridh-tool/bin/python /home/u/.local/bin/dridh execute run order-intake"
    fake = Fake(release_files("0.13.1"), installs="0.13.1", running=[[run]] * 100)
    result = updates.update_now(base, fake.runtime())
    assert result["action"] == "busy" and not fake.install_runs
    assert "(dridh execute run order-intake)" in result["reason"]
    assert fake.slept == updates.QUICK_RETRIES  # it waited, so a panel's quick check is not mistaken for work


def test_a_panels_quick_check_does_not_stop_an_update(base: Path) -> None:
    fake = Fake(release_files("0.13.1"), installs="0.13.1", running=[["dridh ui state"], ["dridh ui state"]])
    assert updates.update_now(base, fake.runtime())["action"] == "updated" and fake.slept == 1


class Seen:
    def __init__(self) -> None:
        self.steps: list[str] = []
        self.ticks: list[str] = []

    def step(self, text: str) -> None:
        self.steps.append(text)

    def tick(self, detail: str = "") -> None:
        self.ticks.append(detail)


def test_the_installers_steps_are_passed_on_as_they_happen(tmp_path: Path) -> None:
    script = tmp_path / "install.sh"
    script.write_text('echo "==> prerequisites"; echo "==> installing Dridh v1"; echo "Downloading a-package (16.6MiB)" >&2; sleep 1.3\n'
                      'echo "==> note: x"; echo "==> checking the installation"; exit 3\n')
    seen = Seen()
    result = updates._follow(["bash", str(script)], seen, timeout=30, cwd=str(tmp_path))
    assert seen.steps == ["Installing Dridh v1", "Checking the installation"]
    assert seen.ticks[0] == "Downloading a-package (16.6MiB)" and "" in seen.ticks  # and alive while nothing is said
    assert result.returncode == 3 and "note: x" in result.stdout  # the log keeps everything


def test_an_installer_that_never_ends_is_stopped(tmp_path: Path) -> None:
    script = tmp_path / "install.sh"
    script.write_text("exec sleep 60\n")
    with pytest.raises(subprocess.TimeoutExpired):
        updates._follow(["bash", str(script)], Seen(), timeout=0.1, cwd=str(tmp_path))


def test_the_steps_are_one_line_each_with_a_mark_when_done() -> None:
    from dridh.cli.progress import StepLines

    out = io.StringIO()
    steps = StepLines(out)
    steps.step("Checking for a newer release")
    steps.step("Installing Dridh v1")
    steps.tick("Downloading a-package (16.6MiB)")
    steps.close(ok=False)
    text = out.getvalue()
    assert "✓ Checking for a newer release\n" in text and "… Installing Dridh v1  Downloading a-package (16.6MiB)" in text
    assert text.endswith("✗ Installing Dridh v1\n")
    steps.close()
    assert out.getvalue() == text  # nothing is open any more


def test_rollback_puts_the_previous_version_back_and_holds_the_newer_one(base: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = Fake(release_files("0.13.1"), installs="0.13.1")
    updates.auto(base, fake.runtime(), environ=NO_ENV)
    monkeypatch.setattr(dridh, "__version__", "0.13.1")  # now running the new version
    back = Fake({updates.release_url("v0.13.0", "install.sh"): b"#!/bin/bash\n"}, installs="0.13.0")
    result = updates.rollback(base, back.runtime())
    assert result["action"] == "rolled_back" and back.install_runs[0][2:4] == ["--release", "v0.13.0"]
    assert updates.load_state(base)["held_back"] == "0.13.1"
    monkeypatch.setattr(dridh, "__version__", "0.13.0")
    updates.save_state({**updates.load_state(base), "last_check": None}, base)
    again = Fake(release_files("0.13.1"), installs="0.13.1")
    assert updates.auto(base, again.runtime(), environ=NO_ENV)["action"] == "held_back" and not again.install_runs
    assert updates.rollback(base, again.runtime())["action"] == "nothing_to_undo"


# --------------------------------------------------------------------------------------------------- guards


def test_busy_counts_other_processes_of_this_install_only() -> None:
    ps = "\n".join([
        "  1     0 /sbin/init",
        " 10     1 bash",
        " 20    10 /opt/dridh-tool/bin/python /home/u/.local/bin/dridh update --auto",  # this process
        " 30    10 /opt/dridh-tool/bin/python /home/u/.local/bin/dridh update --auto",  # another updater
        " 40     1 /opt/dridh-tool/bin/python /home/u/.local/bin/dridh bridge",
        " 45     1 /opt/dridh-tool/bin/python /home/u/.local/bin/dridh bridge --serve",  # hands its questions back after the update
        " 50     1 /usr/bin/python3 something else",
    ])
    assert updates.busy(ps, prefix="/opt/dridh-tool", pid=20) == ["/opt/dridh-tool/bin/python /home/u/.local/bin/dridh bridge"]
    assert updates.busy(ps.replace(" 40     1 /opt/dridh-tool/bin/python /home/u/.local/bin/dridh bridge", ""), prefix="/opt/dridh-tool", pid=20) == []


def test_only_an_install_made_by_the_install_command_updates_itself(tmp_path: Path) -> None:
    tool = tmp_path / "tools" / "dridh"
    package = tool / "lib" / "python3.13" / "site-packages" / "dridh" / "__init__.py"
    package.parent.mkdir(parents=True)
    package.write_text("")
    assert "not installed by the install command" in updates.release_install(str(tool), package)
    (tool / "uv-receipt.toml").write_text("")
    assert updates.release_install(str(tool), package) is None
    assert "development install" in updates.release_install(str(tool), tmp_path / "checkout" / "dridh" / "__init__.py")


def test_one_updater_at_a_time(tmp_path: Path) -> None:
    with updates.exclusive(tmp_path) as first, updates.exclusive(tmp_path) as second:
        assert first is True and second is False


def test_health_reports_the_version_and_that_updates_are_automatic(base: Path) -> None:
    state, detail, _fix = updates.health_check(base, NO_ENV)
    assert state == "ok" and "Dridh 0.13.0" in detail and "automatically" in detail


def test_a_successful_update_prepares_the_new_releases_searxng_in_the_background(base: Path) -> None:
    fake = Fake(release_files("0.13.1"), installs="0.13.1")
    fake.searxng_set_up = True
    assert updates.auto(base, fake.runtime(), environ=NO_ENV)["searxng_preparing"] is True
    fake.prepared.clear()
    failed = Fake(release_files("0.13.1"), installs="0.13.1")
    failed.install_exit = 1
    assert updates.auto(base, failed.runtime(), environ=NO_ENV)["action"] == "failed" and failed.prepared == []


def test_preparing_searxng_runs_the_new_dridh_only_where_searxng_was_set_up(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import time

    monkeypatch.setenv("DRIDH_SEARXNG_HOME", str(tmp_path / "searxng"))
    prefix = tmp_path / "tool"
    (prefix / "bin").mkdir(parents=True)
    seen = tmp_path / "seen.txt"
    (prefix / "bin" / "dridh").write_text(f'#!/bin/sh\necho "$@" > {seen}\n')
    (prefix / "bin" / "dridh").chmod(0o755)
    assert updates.prepare_searxng(str(prefix)) is False and not seen.exists()  # never set up (install.sh --no-searxng)
    from dridh.research import searxng_local

    searxng_local.ensure_settings()
    assert updates.prepare_searxng(str(prefix)) is True
    for _ in range(50):
        if seen.exists():
            break
        time.sleep(0.1)
    assert seen.read_text().strip() == "searxng install"


def test_a_script_that_knows_no_searxng_is_told_to_leave_it_to_the_background_and_an_older_one_is_not(base: Path) -> None:
    """The release's install.sh would prepare SearXNG itself; the update does that after, in the background. A rollback
    runs an older install.sh, which would refuse a flag it does not know."""
    files = release_files("0.13.1")
    files[updates.release_url("v0.13.1", "install.sh")] = b"#!/bin/bash\n# --no-searxng   do not prepare Dridh's SearXNG\n"
    fake = Fake(files, installs="0.13.1")
    assert updates.auto(base, fake.runtime(), environ=NO_ENV)["action"] == "updated"
    assert fake.install_runs[0][-1] == "--no-searxng"
    older = Fake(release_files("0.13.2"), installs="0.13.2")
    assert updates.update_now(base, older.runtime())["action"] == "updated"
    (run,) = older.install_runs
    assert "--no-searxng" not in run
