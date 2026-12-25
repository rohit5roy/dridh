"""The program's entry point, also as a module.

OpenCode's plugin asks through the bridge many times while an agent works. That needs none of the command line's own
modules, and loading them is a third of what starting it costs."""

from __future__ import annotations

import sys


def main() -> None:
    if sys.argv[1:] == ["bridge"]:
        from dridh.common.bridge import run_bridge

        raise SystemExit(run_bridge())
    if sys.argv[1:] == ["bridge", "--serve"]:
        from dridh.common.bridge import serve_bridge

        raise SystemExit(serve_bridge())
    from dridh.cli.main import main as command_line

    command_line()


if __name__ == "__main__":
    main()
