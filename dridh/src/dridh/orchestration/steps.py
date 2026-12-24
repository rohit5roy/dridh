"""Finished steps of a long piece of work, kept until all of it is done.

Writing a design takes several model calls and many minutes. When a later step fails, times out or the app is closed, the next
try starts with the steps that were already finished. A step is found again only for exactly the same agent and input, so a
changed answer is never served an old result.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path
from typing import Any


class StepStore:
    def __init__(self, directory: Path) -> None:
        self.directory = directory / "steps"

    def _path(self, agent: str, prompt: str) -> Path:
        return self.directory / (hashlib.sha256(f"{agent}\n{prompt}".encode()).hexdigest() + ".json")

    def get(self, agent: str, prompt: str) -> Any | None:
        try:
            return json.loads(self._path(agent, prompt).read_text(encoding="utf-8"))["value"]
        except (OSError, ValueError, KeyError, TypeError):
            return None  # not finished, or half written when the machine stopped: do the step again

    def put(self, agent: str, prompt: str, value: Any) -> None:
        path = self._path(agent, prompt)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(f".{os.getpid()}.tmp")
        temporary.write_text(json.dumps({"agent": agent, "value": value}, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, path)

    def clear(self) -> None:
        shutil.rmtree(self.directory, ignore_errors=True)
