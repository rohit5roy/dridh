"""The stable database fingerprint (RESEARCH.md §2.1).

A SHA-256 over a database's **logical content and behaviour**, never its file bytes (recent writes may sit in the WAL,
and SQLite may lay out identical content differently). It covers every schema object, every table's rows (including
``sqlite_sequence`` and the shadow tables behind virtual tables; ``sqlite_stat*`` excluded) and the persistent settings
``user_version``, ``application_id`` and ``encoding``. ``foreign_keys`` is a per-connection setting, so it is not part of
the fingerprint; it is a connection invariant checked by :func:`require_foreign_keys` instead.

Rows are hashed one by one, written into an on-disk SQLite table in a fresh directory **outside every workspace**, and
read back sorted, so memory stays bounded whatever the table size and duplicate rows still count (a multiset). The work
runs in a **subprocess** started with ``SQLITE_TMPDIR`` and its working directory set to that directory, because SQLite
chooses its temporary directory once per process and falls back to the current directory last.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from dridh.common.errors import DridhError, ErrorCode

VERSION_TAG = b"dridh-db-fingerprint-v1"
_SETTINGS = ("user_version", "application_id", "encoding")
_BYTES_PER_ROW = 96  # a 32-byte hash plus SQLite page and index overhead, with margin


def require_foreign_keys(connection: sqlite3.Connection) -> None:
    """Turn foreign keys on and confirm they read back as on; refuse otherwise (the connection invariant)."""
    connection.execute("PRAGMA foreign_keys = ON")
    if connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
        raise DridhError(ErrorCode.STATE_CORRUPT, "SQLite foreign-key enforcement could not be turned on.",
                         recovery="Nothing was changed. Dridh needs an SQLite build that supports foreign keys.")


def _frame(data: bytes) -> bytes:
    return struct.pack(">Q", len(data)) + data


def encode_value(value: Any) -> bytes:
    if value is None:
        return b"N"
    if isinstance(value, bool):  # never produced by sqlite3, guarded for completeness
        value = int(value)
    if isinstance(value, int):
        return b"I" + _frame(str(value).encode("ascii"))
    if isinstance(value, float):
        return b"R" + struct.pack(">d", value)
    if isinstance(value, str):
        return b"T" + _frame(value.encode("utf-8"))
    if isinstance(value, bytes | bytearray | memoryview):
        return b"B" + _frame(bytes(value))
    raise TypeError(f"unexpected SQLite value type {type(value).__name__}")


def _normalise_sql(sql: str | None) -> str:
    return re.sub(r"\s+", " ", sql or "").strip()


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _check_temp_store(connection: sqlite3.Connection) -> None:
    options = {row[0] for row in connection.execute("PRAGMA compile_options")}
    if "TEMP_STORE=3" in options:
        raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE,
                         "This SQLite build keeps temporary data in memory only (TEMP_STORE=3), so a large database "
                         "cannot be fingerprinted with bounded memory.",
                         details=(f"SQLite {sqlite3.sqlite_version}",),
                         recovery="Nothing was changed. Use a Python whose SQLite is built with TEMP_STORE below 3.")
    connection.execute("PRAGMA temp_store = FILE")
    if connection.execute("PRAGMA temp_store").fetchone()[0] != 1:
        raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, "SQLite refused file-backed temporary storage.",
                         details=(f"SQLite {sqlite3.sqlite_version}",), recovery="Nothing was changed.")


def compute(db_path: Path, work_dir: Path) -> str:
    """Compute the fingerprint in this process. Call through :func:`fingerprint`, which isolates SQLite's temp files."""
    source = sqlite3.connect(f"{Path(db_path).resolve().as_uri()}?mode=ro", uri=True, isolation_level=None)
    sorter = sqlite3.connect(work_dir / "rows.sqlite", isolation_level=None)
    try:
        _check_temp_store(sorter)
        sorter.execute("PRAGMA journal_mode = OFF")
        source.execute("BEGIN")  # one read transaction: a consistent snapshot that includes the WAL
        objects = source.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_stat%' "
            "AND name NOT LIKE 'sqlite_autoindex_%' ORDER BY type, name").fetchall()
        tables = [(name, sql) for kind, name, _, sql in objects if kind == "table"]
        largest = max((source.execute(f"SELECT count(*) FROM {_quote(n)}").fetchone()[0]
                       for n, sql in tables if not _normalise_sql(sql).upper().startswith("CREATE VIRTUAL TABLE")),
                      default=0)
        if shutil.disk_usage(work_dir).free < largest * _BYTES_PER_ROW + (8 << 20):
            raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, "Not enough free disk space to fingerprint the database.",
                             details=(str(work_dir), f"rows in the largest table: {largest}"),
                             recovery="Nothing was changed. Free some disk space and retry.")
        digest = hashlib.sha256(_frame(VERSION_TAG))
        schema = hashlib.sha256()
        for kind, name, table, sql in objects:
            for part in (kind, name, table, _normalise_sql(sql)):
                schema.update(_frame(part.encode("utf-8")))
        digest.update(_frame(schema.digest()))
        for setting in _SETTINGS:
            value = source.execute(f"PRAGMA {setting}").fetchone()[0]
            digest.update(_frame(setting.encode()) + encode_value(value))
        for name, sql in sorted(tables, key=lambda item: item[0]):
            if _normalise_sql(sql).upper().startswith("CREATE VIRTUAL TABLE"):
                continue  # its content lives in its shadow tables, which are hashed as ordinary tables
            digest.update(_frame(name.encode()) + _frame(_table_digest(source, sorter, name)))
        source.execute("COMMIT")
        return digest.hexdigest()
    finally:
        source.close()
        sorter.close()


def _table_digest(source: sqlite3.Connection, sorter: sqlite3.Connection, name: str) -> bytes:
    columns = [row[1] for row in source.execute(f"PRAGMA table_info({_quote(name)})")]
    sorter.execute("DROP TABLE IF EXISTS h")
    sorter.execute("CREATE TABLE h(b BLOB NOT NULL)")
    sorter.execute("BEGIN")
    select = ", ".join(_quote(column) for column in columns) or "1"
    for row in source.execute(f"SELECT {select} FROM {_quote(name)}"):
        sorter.execute("INSERT INTO h(b) VALUES (?)", (hashlib.sha256(b"".join(encode_value(v) for v in row)).digest(),))
    sorter.execute("COMMIT")
    table = hashlib.sha256(_frame(name.encode()) + _frame(json.dumps(columns).encode()))
    for (row_hash,) in sorter.execute("SELECT b FROM h ORDER BY b"):
        table.update(row_hash)
    sorter.execute("DROP TABLE h")
    return table.digest()


def _cache_root() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "dridh" / "tmp"


def fingerprint(db_path: Path, *, workspaces: Iterable[Path] = (), timeout: float = 600.0) -> str:
    """The stable fingerprint of ``db_path``, computed in a subprocess whose temporary files stay outside every
    workspace. ``workspaces`` are the project roots (or workspace folders) the directory must not be inside."""
    db_path = Path(db_path).resolve()
    work_dir = _cache_root() / uuid.uuid4().hex
    work_dir.mkdir(parents=True, exist_ok=False)
    try:
        resolved = work_dir.resolve()
        guarded = [Path(w).resolve() for w in workspaces]
        if db_path.parent.name == "state" and db_path.parent.parent.name == "dridh":  # <project>/.opencode/dridh/state
            guarded.append(db_path.parents[3])
        if not os.access(resolved, os.W_OK) or any(resolved == g or g in resolved.parents for g in guarded):
            raise DridhError(ErrorCode.CONFIGURATION_ERROR,
                             "The fingerprint's temporary directory would be inside a workspace.",
                             details=(str(resolved),),
                             recovery="Nothing was changed. Set XDG_CACHE_HOME to a folder outside your projects.")
        env = {**os.environ, "SQLITE_TMPDIR": str(resolved), "TMPDIR": str(resolved)}
        try:
            result = subprocess.run([sys.executable, "-I", "-m", "dridh.state.fingerprint", str(db_path)],
                                    cwd=resolved, env=env, capture_output=True, text=True, timeout=timeout,
                                    check=False)
        except subprocess.TimeoutExpired:
            raise DridhError(ErrorCode.WORKER_TIMEOUT, "Fingerprinting the database took too long.",
                             recovery="Nothing was changed. Retry.") from None
        try:
            payload = json.loads(result.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise DridhError(ErrorCode.INTERNAL_ERROR, "The database fingerprint could not be computed.",
                             details=(result.stderr.strip()[-500:],)) from None
        if "error" in payload:
            error = payload["error"]
            raise DridhError(ErrorCode(error.get("code", "INTERNAL_ERROR")), error.get("message", "fingerprint failed"),
                             details=tuple(error.get("details", ())), recovery=error.get("recovery"))
        return str(payload["fingerprint"])
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def _main(argv: list[str]) -> int:
    try:
        print(json.dumps({"fingerprint": compute(Path(argv[1]), Path.cwd())}))
    except DridhError as exc:
        print(json.dumps({"error": {"code": exc.code.value, "message": exc.message, "details": list(exc.details),
                                    "recovery": exc.recovery}}))
    except sqlite3.DatabaseError as exc:
        print(json.dumps({"error": {"code": "STATE_CORRUPT", "message": f"The database could not be read: {exc}"}}))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))
