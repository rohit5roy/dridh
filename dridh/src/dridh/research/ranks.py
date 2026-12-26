"""How well known a site is: its place among the million sites that the most separate networks link to.

The list is the Majestic Million (majestic.com, CC BY 3.0). It is downloaded about once a month, kept once for all projects in Dridh's data
folder, and looked up on this machine: no site name leaves it. A site that is not in it is not bad, only not known.
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

URL = "https://downloads.majestic.com/majestic_million.csv"
CREDIT = "Site ranks: Majestic Million, majestic.com, CC BY 3.0"
FRESH_DAYS = 30


def _file() -> Path:
    base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "dridh" / "sites" / "ranks.sqlite"


def rank(domain: str) -> int | None:
    path = _file()
    if not path.is_file():
        return None
    try:
        with contextlib.closing(sqlite3.connect(f"{path.as_uri()}?mode=ro&immutable=1", uri=True)) as connection:
            row = connection.execute("SELECT rank FROM site WHERE domain=?", (domain.lower(),)).fetchone()
    except sqlite3.Error:
        return None
    return int(row[0]) if row else None


def known() -> bool:
    return _file().is_file()


def refresh(url: str = URL) -> int:
    """Download the list and replace the one that is there. Returns how many sites it has."""
    path = _file()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"ranks.{os.getpid()}.tmp")
    count = 0
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "dridh-research", "Accept-Encoding": "gzip"})  # noqa: S310 - fixed https address
        with urllib.request.urlopen(request, timeout=60) as response, contextlib.closing(sqlite3.connect(temporary)) as connection:  # noqa: S310
            import gzip

            stream = gzip.GzipFile(fileobj=response) if response.headers.get("Content-Encoding") == "gzip" else response
            connection.execute("PRAGMA journal_mode=OFF")
            connection.execute("CREATE TABLE site (domain TEXT PRIMARY KEY, rank INTEGER NOT NULL) WITHOUT ROWID")
            header = next(iter(stream)).decode().strip().split(",")
            place, name = header.index("GlobalRank"), header.index("Domain")

            def rows():  # noqa: ANN202 - a generator for executemany
                for line in stream:
                    fields = line.decode("utf-8", "replace").strip().split(",")
                    if len(fields) > max(place, name) and fields[place].isdigit():
                        yield fields[name].lower(), int(fields[place])

            count = connection.executemany("INSERT OR IGNORE INTO site VALUES (?, ?)", rows()).rowcount
            connection.commit()
        if count < 1000:
            raise ValueError("the list is not complete")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return count


def refresh_in_background() -> bool:
    """Fetch the list when there is none or it is old, without anyone waiting for it. At most one try an hour."""
    if os.environ.get("DRIDH_SITE_RANKS", "").lower() in ("off", "0", "false", "no"):
        return False
    path, tried = _file(), _file().with_name("tried")
    now = time.time()
    with contextlib.suppress(OSError):
        if now - path.stat().st_mtime < FRESH_DAYS * 86_400:
            return False
    with contextlib.suppress(OSError):
        if now - tried.stat().st_mtime < 3600:
            return False
    try:
        tried.parent.mkdir(parents=True, exist_ok=True)
        tried.touch()
        subprocess.Popen([sys.executable, "-m", "dridh.research.ranks"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,  # noqa: S603
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        return False
    return True


if __name__ == "__main__":
    with contextlib.suppress(Exception):  # no network: the next research tries again
        refresh()
