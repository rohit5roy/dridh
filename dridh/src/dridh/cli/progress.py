"""The steps of a long command, shown to the person waiting for it: one line per step, with the seconds it has taken."""

from __future__ import annotations

import shutil
import sys
import time
from typing import TextIO


class StepLines:
    """``✓`` for each finished step and ``…`` for the running one, whose line is redrawn as time passes. It writes to stderr,
    so what the command prints for a script (stdout) is unchanged, and only where a person sees it (a terminal)."""

    def __init__(self, stream: TextIO | None = None) -> None:
        self.stream = stream or sys.stderr
        self.current, self.started, self.detail = "", 0.0, ""

    def _draw(self, mark: str, end: str = "") -> None:
        seconds = int(time.monotonic() - self.started)
        text = f"{mark} {self.current}" + (f" ({seconds} s)" if seconds else "") + (f"  {self.detail}" if self.detail and not end else "")
        width = max(20, shutil.get_terminal_size().columns - 1)  # a wrapped line could not be redrawn
        self.stream.write("\r\x1b[2K" + (text if len(text) <= width else text[: width - 1] + "…") + end)
        self.stream.flush()

    def step(self, text: str) -> None:
        self.close()
        self.current, self.started, self.detail = text, time.monotonic(), ""
        self._draw("…")

    def tick(self, detail: str = "") -> None:
        if self.current:
            self.detail = detail or self.detail
            self._draw("…")

    def close(self, ok: bool = True) -> None:
        if self.current:
            self._draw("✓" if ok else "✗", "\n")
        self.current = ""


def for_person() -> StepLines | None:
    """The steps when a person is at the terminal; None in a pipe, a script or a chat form."""
    from dridh.cli.render import wants_json

    return StepLines() if sys.stderr.isatty() and not wants_json() else None
