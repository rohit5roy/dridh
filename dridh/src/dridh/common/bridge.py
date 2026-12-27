"""JSON bridge runner: one request per process, or one per line while a burst of short ones lasts (``serve_bridge``).

Exactly one response envelope is written to stdout for each request. All diagnostics go to
stderr so adapters can treat stdout as a machine-readable protocol stream.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import signal
import sys
from types import FrameType
from typing import Any, BinaryIO, TextIO

from dridh.common.errors import DridhError, ErrorCode
from dridh.common.logging import StructuredLogger, configure_logging
from dridh.common.protocol import BridgeFailure, failure_envelope, handle_request, serialise_response


def _request_operation(raw: str | bytes) -> str | None:
    """Best-effort operation name for diagnostics; never affects the response."""

    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError, TypeError):
        return None
    if not isinstance(parsed, dict):
        return None
    operation = parsed.get("operation")
    return operation if isinstance(operation, str) else None


def _request_id(raw: str | bytes) -> str:
    """Best-effort request ID for the cancellation envelope; never affects other responses."""

    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError, TypeError):
        return "unavailable"
    value = parsed.get("request_id") if isinstance(parsed, dict) else None
    return value if isinstance(value, str) and value else "unavailable"


def _raise_cancelled(signum: int, frame: FrameType | None) -> None:
    """Turn SIGTERM into an interruption so in-flight worker process groups are terminated."""

    raise KeyboardInterrupt(f"signal {signum}")


def run_bridge(
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    logger: StructuredLogger | None = None,
) -> int:
    input_stream = stdin if stdin is not None else sys.stdin
    output_stream = stdout if stdout is not None else sys.stdout
    error_stream = stderr if stderr is not None else sys.stderr
    log = logger or configure_logging(stream=error_stream)

    raw = input_stream.read()
    operation = _request_operation(raw)
    # Start a parent watchdog: if the OpenCode process that spawned this bridge dies,
    # terminate all worker process groups. This handles the SIGKILL residual (SF-01).
    from dridh.common.watchdog import start_parent_watchdog

    parent_pid = os.getppid()
    start_parent_watchdog(parent_pid=parent_pid, interval=1.0, grace=2.0)

    previous = _install_cancellation_handler()
    try:
        response = handle_request(raw)
    except KeyboardInterrupt:
        response = failure_envelope(
            DridhError(
                ErrorCode.CANCELLED,
                "The bridge request was cancelled before it completed.",
                details=("in-flight worker processes were terminated",),
            ),
            _request_id(raw),
        )
    finally:
        _restore_handler(previous)

    try:
        output_stream.write(serialise_response(response) + "\n")
        output_stream.flush()
    except BrokenPipeError:
        return 0

    if isinstance(response, BridgeFailure):
        log.error(
            "bridge.request.failed",
            "Bridge request rejected.",
            correlation_id=response.request_id,
            operation=operation,
            error_code=response.error.code,
            detail_count=len(response.error.details),
        )
    else:
        log.info(
            "bridge.request.succeeded",
            "Bridge request completed.",
            correlation_id=response.request_id,
            operation=operation,
        )
    # Exit status 0 means one envelope was written. Callers decide success from `ok`.
    return 0


def _installed() -> tuple[int, int] | None:
    """This Dridh's own files as they are now: other ones after an update."""
    import dridh

    try:
        found = os.stat(dridh.__file__)
    except (OSError, TypeError):
        return None
    return found.st_ino, found.st_mtime_ns


def _state_line(asked: dict[str, Any]) -> str:
    """The project's state as the command line prints it, for the terminal panel; "again" when it must run the command itself to say why not."""
    from dridh.cli.main import ui_state

    said = io.StringIO()
    try:
        with contextlib.redirect_stdout(said):
            ui_state(feature=None, mcp_live=asked.get("mcp_live"), project=str(asked["project"]))
        return json.dumps({"state": json.loads(said.getvalue())}, separators=(",", ":"))
    except Exception:  # noqa: BLE001 - the command itself gives the error in its usual words
        return json.dumps({"again": True})


class Apart(BaseException):
    """This request would wait for a website while others wait for this process: it goes to one of its own. Raised before anything was done; nothing on the way catches it."""


_serving = False


def leave_to_own_process() -> None:
    """Called where a request is about to use the network: in a process that serves many, it is handed back."""
    if _serving:
        raise Apart


def serve_bridge(*, stdin: BinaryIO | None = None, stdout: TextIO | None = None) -> int:
    """Answer one request per line until the input ends, so a burst of short questions starts one
    process. The plugin decides which questions come here, closes the input when nothing was asked for a while, and the input
    closes by itself when OpenCode ends. After an update the next request is handed back: the new Dridh answers it."""
    global _serving
    requests = stdin if stdin is not None else sys.stdin.buffer
    answers = stdout if stdout is not None else sys.stdout
    started_with = _installed()
    with contextlib.redirect_stdout(sys.stderr):  # nothing but answers on the protocol's stream
        for raw in requests:
            stale = _installed() != started_with
            if stale:
                line = '{"stale":true}'
            else:
                asked = None
                with contextlib.suppress(ValueError):
                    asked = json.loads(raw)
                view = asked.get("ui_state") if isinstance(asked, dict) else None
                _serving = True
                try:
                    line = _state_line(view) if isinstance(view, dict) else serialise_response(handle_request(raw))
                except Apart:
                    line = '{"apart":true}'
                finally:
                    _serving = False
            try:
                answers.write(line + "\n")
                answers.flush()
            except BrokenPipeError:
                return 0
            if stale:
                return 0
    return 0


def _install_cancellation_handler() -> object:
    try:
        return signal.signal(signal.SIGTERM, _raise_cancelled)
    except ValueError:
        return None


def _restore_handler(previous: object) -> None:
    if previous is None:
        return
    try:
        signal.signal(signal.SIGTERM, previous)  # type: ignore[arg-type]
    except ValueError:
        return


def main() -> int:
    return run_bridge()
