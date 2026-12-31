"""Every ``from dridh... import name`` in the code names something that exists, also the ones inside a function: those fail only when it runs."""

from __future__ import annotations

import ast
import importlib
from pathlib import Path

import dridh

SOURCE = Path(dridh.__file__).resolve().parent


def test_every_name_imported_from_dridh_exists() -> None:
    missing = []
    for path in SOURCE.rglob("*.py"):
        if "assets" in path.relative_to(SOURCE).parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.ImportFrom) or node.level or not str(node.module).startswith("dridh"):
                continue
            module = importlib.import_module(str(node.module))
            for item in node.names:
                if not hasattr(module, item.name):
                    try:
                        importlib.import_module(f"{node.module}.{item.name}")
                    except ImportError:
                        missing.append(f"{path.relative_to(SOURCE)}:{node.lineno}: {node.module} has no {item.name}")
    assert missing == []
