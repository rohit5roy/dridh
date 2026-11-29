"""The durable notification inbox and its desktop/OS delivery.

Every stop, hold, failure or decision request of unattended work is written here first (in the inbox, which the
terminal panel and the desktop app show). Delivery to the operating system's notifier is then attempted: the
``notify-send`` command on Linux, ``osascript`` on macOS. When that is unavailable or fails, the notification stays in
the inbox with its delivery status, never dropped. The desktop app additionally raises its own notification for new
inbox items it shows.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import uuid
from typing import Any

from dridh.state.store import StateStore, utc_now
from dridh.workspace.layout import WorkspaceInfo


def notify(workspace: WorkspaceInfo, *, feature_id: str | None, severity: str, kind: str, title: str, message: str,
           details: dict[str, Any] | None = None, idempotency_key: str | None = None, deliver: bool = True) -> dict[str, Any]:
    """Write one notification (once per idempotency key) and attempt OS delivery."""
    with StateStore(workspace.state_db, workspace.workspace_id) as store, store.transaction() as connection:
        if idempotency_key:
            row = connection.execute("SELECT * FROM notification WHERE workspace_id=? AND idempotency_key=?",
                                     (workspace.workspace_id, idempotency_key)).fetchone()
            if row is not None:
                return dict(row)
        record = {"id": str(uuid.uuid4()), "workspace_id": workspace.workspace_id, "feature_id": feature_id, "severity": severity,
                  "kind": kind, "title": title[:200], "message": message[:2000], "details": json.dumps(details or {}, default=str),
                  "idempotency_key": idempotency_key, "created_at": utc_now()}
        connection.execute(f"INSERT INTO notification({','.join(record)}) VALUES({','.join('?' * len(record))})", tuple(record.values()))
    if deliver:
        deliver_to_os(workspace, record["id"])
    return record


def os_command(title: str, message: str) -> list[str] | None:
    if sys.platform == "darwin" and shutil.which("osascript"):
        return ["osascript", "-e", f"display notification {json.dumps(message[:200])} with title {json.dumps('Dridh: ' + title[:80])}"]
    if shutil.which("notify-send"):
        return ["notify-send", "--app-name=Dridh", f"Dridh: {title[:80]}", message[:300]]
    return None


def deliver_to_os(workspace: WorkspaceInfo, notification_id: str) -> str:
    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        row = store.read().execute("SELECT * FROM notification WHERE id=?", (notification_id,)).fetchone()
    if row is None:
        return "FAILED"
    command = os_command(row["title"], row["message"])
    if command is None:
        status = "UNAVAILABLE"
    else:
        try:
            status = "DELIVERED" if subprocess.run(command, capture_output=True, timeout=10, check=False).returncode == 0 else "FAILED"  # noqa: S603
        except (OSError, subprocess.TimeoutExpired):
            status = "FAILED"
    with StateStore(workspace.state_db, workspace.workspace_id) as store, store.transaction() as connection:
        connection.execute("UPDATE notification SET os_delivery=?, os_attempts=os_attempts+1 WHERE id=?", (status, notification_id))
    return status


def inbox(workspace: WorkspaceInfo, *, include_acknowledged: bool = False, limit: int = 50) -> list[dict[str, Any]]:
    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        rows = store.read().execute(
            "SELECT * FROM notification WHERE workspace_id=? " + ("" if include_acknowledged else "AND acknowledged_at IS NULL ")
            + "ORDER BY created_at DESC LIMIT ?", (workspace.workspace_id, limit)).fetchall()
    return [{**dict(row), "details": json.loads(row["details"] or "{}")} for row in rows]


def acknowledge(workspace: WorkspaceInfo, notification_id: str) -> None:
    with StateStore(workspace.state_db, workspace.workspace_id) as store, store.transaction() as connection:
        connection.execute("UPDATE notification SET acknowledged_at=? WHERE id=? AND workspace_id=? AND acknowledged_at IS NULL",
                           (utc_now(), notification_id, workspace.workspace_id))


def retry_pending(workspace: WorkspaceInfo, max_attempts: int = 3) -> int:
    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        ids = [r["id"] for r in store.read().execute(
            "SELECT id FROM notification WHERE workspace_id=? AND os_delivery IN ('PENDING','FAILED') AND os_attempts<?",
            (workspace.workspace_id, max_attempts))]
    for notification_id in ids:
        deliver_to_os(workspace, notification_id)
    return len(ids)
