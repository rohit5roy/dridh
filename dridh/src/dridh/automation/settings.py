"""The workspace's automation settings, read fail-closed: an unreadable or invalid dridh.yaml means ``manual``."""

from __future__ import annotations

from dridh.workspace.layout import WorkspaceInfo


def automation_config(workspace: WorkspaceInfo):  # type: ignore[no-untyped-def]
    from dridh.config.dridh_yaml import CONFIG_FILENAME, AutomationConfig, load_config

    try:
        return load_config(workspace.root / CONFIG_FILENAME).workflow.automation
    except (OSError, ValueError):
        return AutomationConfig()


def post_approval(workspace: WorkspaceInfo) -> bool:
    return automation_config(workspace).mode == "post_approval"
