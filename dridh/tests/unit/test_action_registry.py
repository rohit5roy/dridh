"""Every command that needs a person has an entry in the action registry, so none is forgotten when a form or a panel button is added.

The registry (dridh.approvals.registry) lists each action, the commands that are the same action, and whether a person can do it
inside OpenCode (`chat`) or still only on the command line (`pending`). This test:

* finds every CLI command guarded by `_confirm`, `_human_only`, `_decide`, `refuse_agent_session`, `isatty`, `getpass` or `$EDITOR`
  and fails unless it has an entry or an exemption with a reason;
* checks every command the registry names is a real command;
* keeps a frozen list of the commands still `pending`: it may only shrink.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

from typer.testing import CliRunner

import dridh
from dridh.approvals import registry
from dridh.cli.main import app

CLI = Path(dridh.__file__).resolve().parent / "cli"
GUARDS = ("refuse_agent_session", "_confirm(", "_human_only", "_decide(", "isatty", "getpass", "EDITOR")


def _group_names() -> dict[str, str]:
    """`research_app` -> `research`, from the add_typer calls."""
    names = {}
    for path in CLI.glob("*.py"):
        for found in re.finditer(r'app\.add_typer\((\w+), name="([\w-]+)"', path.read_text(encoding="utf-8")):
            names[found.group(1)] = found.group(2)
    return names


def guarded_commands() -> set[str]:
    groups, found = _group_names(), set()
    for path in sorted(CLI.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.FunctionDef):
                continue
            for decorator in node.decorator_list:
                if not (isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute) and decorator.func.attr == "command"):
                    continue
                owner = ast.unparse(decorator.func.value)
                name = decorator.args[0].value if decorator.args and isinstance(decorator.args[0], ast.Constant) else node.name.replace("_", "-")
                body = ast.get_source_segment(source, node) or ""
                if any(guard in body for guard in GUARDS):
                    found.add(name if owner == "app" else f"{groups.get(owner, owner)} {name}")
    return found


# The commands a person still needs a terminal for. It may shrink; a new entry here is a step backwards.
STILL_PENDING = frozenset({
    'automation dependency',
    'automation pause',
    'automation resume',
    'automation signoff',
    'automation stop',
    'config edit',
    'jev add',
    'jev remove',
    'jev setup',
    'jev use',
    'ledger approve',
    'ledger reject',
    'planner review',
    'planning evidence-list',
    'quality accept',
    'recovery migration',
    'repo add',
    'repo clone',
    'research accept',
    'research cancel',
    'research close',
    'research owner',
    'research prune',
    'research resume',
    'research stop',
    'reviews comment',
    'searxng install',
    'searxng start',
    'searxng stop',
    'searxng watch',
    'update',
    'update off',
    'update on',
    'update rollback',
    'workspace recreate',
    'workspace relocate',
})


def test_the_recovery_group_has_its_migration_command() -> None:
    """Two groups were both called `recovery` and the second hid `migration`: the upgrade's recovery step was unreachable."""
    result = CliRunner().invoke(app, ["recovery", "--help"])
    assert all(word in result.output for word in ("migration", "list", "restore"))


def test_every_guarded_command_has_an_action_or_an_exemption_with_a_reason() -> None:
    known = registry.commands()
    missing = sorted(command for command in guarded_commands() if command not in known and command not in registry.EXEMPT)
    assert missing == [], f"add these to dridh.approvals.registry (an Action, or EXEMPT with a reason): {missing}"
    assert all(reason.strip() for reason in registry.EXEMPT.values())


def test_every_command_the_registry_names_is_a_real_command() -> None:
    for command in registry.commands():
        result = CliRunner().invoke(app, [*command.split(), "--help"])
        assert result.exit_code == 0, f"`dridh {command}` is not a command: {result.output[:120]}"


def test_the_commands_still_pending_only_shrink() -> None:
    assert set(registry.not_yet()) <= STILL_PENDING
    for action in registry.ACTIONS:
        assert action.where in (registry.CHAT, registry.PENDING)
        assert action.where == registry.CHAT or action.note, f"{action.kind}: say what is missing"


def test_the_terminal_panel_sends_every_chat_action_to_the_chat_and_nothing_else() -> None:
    """src/in-opencode.ts says "this is a form in your chat" instead of handing the screen to a shell; it must know exactly the
    commands the registry says are done in OpenCode (the key has its own screen), so neither can drift from the other."""
    import re
    from pathlib import Path

    source = (Path(__file__).resolve().parents[2] / "opencode/plugins/dridh-bridge/src/in-opencode.ts").read_text()
    forms = re.compile(re.search(r"const FORMS = /(.+)/\n", source).group(1))
    for action in registry.ACTIONS:
        for command in action.commands:
            if action.kind == "jev.key":
                continue
            assert bool(forms.match(command)) == (action.where == registry.CHAT), f"{command}: {action.where}"
