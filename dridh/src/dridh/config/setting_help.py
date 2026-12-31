"""What each setting a person can change is for, in plain words: the name shown instead of its key, and what changing
it does. The chat's "Change a setting", the settings list (config show) and the panels read it from here, so every place says the same.

A setting not listed here is not offered for change in the chat (it is a list of objects, the workspace's own identity,
or nothing reads it yet); `NOT_OFFERED` says why for each, and a test keeps the two lists complete.
"""

from __future__ import annotations

from typing import NamedTuple


class Help(NamedTuple):
    area: str      # the group it belongs to, as a person would say it
    name: str      # what it is, in a few words
    purpose: str   # what changing it does, with its unit


HELP: dict[str, Help] = {
    # ---- building stories
    "execution.max_parallel_stories": Help("Building", "Stories built at the same time",
        "How many stories the Executor works on at once (1 to 5). More is faster and uses more of your computer and model quota."),
    "execution.max_repair_attempts": Help("Building", "Repair tries for a failing story",
        "How many times a story whose tests fail is repaired before it waits for you (0 to 3)."),
    "execution.pathfinder_checkpoint": Help("Building", "Stop after the first story",
        "On: the first story built waits for your review before the others start, so a wrong direction is caught early."),
    "execution.checkpoint_percentages": Help("Building", "When finished stories wait for review",
        "The points, as a percentage of all stories, at which finished work waits for your review, for example [25, 50, 100]. Must end at 100."),
    "execution.test_command": Help("Building", "Command that runs the tests",
        "The command, as a list of words, that runs a story's tests, for example [pytest, -q]. Empty: Dridh finds it."),
    "execution.test_timeout_seconds": Help("Building", "Time limit for a story's tests",
        "Seconds a story's test run may take before it is stopped and counted as failing (up to 7200)."),
    "execution.agent_timeout_seconds": Help("Building", "Time limit for an agent's step",
        "Seconds one agent step may take before it is stopped (up to 7200)."),
    "execution.containers.mode": Help("Building", "Run tests in a container",
        "auto: in a container when Docker is available; docker: always, and refuse without Docker; off: on this computer."),
    "execution.containers.image": Help("Building", "Container image for tests",
        "The image a story's tests run in, for example python:3.12. Empty: Dridh chooses one for the project's language."),
    "execution.containers.setup": Help("Building", "Setup commands in the container",
        "Commands run in the container before the tests, one per item, for example [pip install -e .]."),
    "execution.containers.compose_file": Help("Building", "Services the tests need",
        "A Docker Compose file whose services (a database, a queue) start beside the tests. Empty: none."),
    "execution.containers.memory": Help("Building", "Memory for the test container",
        "How much memory a test container may use, for example 2g."),
    "execution.containers.cpus": Help("Building", "Processors for the test container",
        "How many processors a test container may use, for example 2."),
    "execution.containers.docker_socket": Help("Building", "Let tests start containers",
        "On: the tests may start containers of their own (Testcontainers). Off is safer: they cannot reach Docker."),
    # ---- delivery
    "delivery.enabled": Help("Delivery", "Open pull requests",
        "On: when a run completes, Dridh pushes each story's branch and opens its pull request. Off: everything stays on this computer."),
    "delivery.remote": Help("Delivery", "Git remote to push to",
        "The name of the Git remote pull requests are opened on, usually origin."),
    "delivery.target_branch": Help("Delivery", "Branch pull requests target",
        "The branch the feature's pull requests are opened against, usually main."),
    "delivery.required_checks": Help("Delivery", "CI checks that must pass",
        "Names of the CI checks a pull request must pass before it can be merged, for example [test, lint]. Empty: every reported check except the optional ones."),
    "delivery.optional_checks": Help("Delivery", "CI checks that may fail",
        "Names of CI checks that are reported but never block a merge."),
    "delivery.poll_seconds": Help("Delivery", "How often CI is checked",
        "Seconds between two looks at a pull request's CI checks (up to 600)."),
    "delivery.checks_timeout_seconds": Help("Delivery", "How long to wait for CI",
        "Seconds Dridh waits for a pull request's CI checks before it stops waiting and tells you (up to 86400, one day)."),
    "delivery.max_ci_repairs": Help("Delivery", "Repair tries for failing CI",
        "How many times a pull request whose CI fails is repaired before it waits for you (0 to 3)."),
    "delivery.merge": Help("Delivery", "Allow merging from Dridh",
        "On: you can merge the feature's pull requests in order from Dridh once you approve. Off: you merge them on GitHub."),
    "delivery.merge_method": Help("Delivery", "How pull requests are merged",
        "merge: a merge commit; squash: one commit per pull request; rebase: the commits replayed on the target branch."),
    # ---- automation
    "workflow.automation.mode": Help("Automation", "Who moves approved work forward",
        "manual: every step waits for you. post_approval: once you approve the use cases and design, Dridh may start the run "
        "and release lots when its checks pass (it needs a signed-off qualification). Merging and completing stay yours."),
    # ---- research
    "research.search.dridh_searxng": Help("Research", "Use Dridh's own web search",
        "On: when no search provider is listed, Dridh runs its own SearXNG on this computer for web research."),
    "research.search.fallback": Help("Research", "Try the next search provider",
        "On: when a search provider fails, the next one listed is tried (and recorded). Off: the failure is reported."),
    "research.web.proxy.url": Help("Research", "Proxy for web research",
        "An HTTP proxy every web request of research goes through, for example http://proxy.example:8080. Empty: none."),
    "research.web.proxy.credentials_env": Help("Research", "Variable that holds the proxy's login",
        "The NAME of the environment variable that holds the proxy's user and password, never the password itself."),
    "research.web.max_response_bytes": Help("Research", "Largest page read",
        "Bytes of one web page or file read at most; anything larger is cut (5000000 is about 5 MB)."),
    "research.web.timeout_seconds": Help("Research", "Time limit for one web request",
        "Seconds one web request may take (up to 120)."),
    "research.web.max_redirects": Help("Research", "Redirects followed",
        "How many redirects one web request follows at most (0 to 10)."),
    "research.web.github_token_env": Help("Research", "Variable that holds a GitHub token",
        "The NAME of the environment variable that holds a GitHub token, for reading GitHub with higher limits. Never the token itself."),
    "research.parallel": Help("Research", "Investigators at the same time",
        "How many questions are looked into at once, 1 to 5. Fewer when a provider says that it gets too many requests."),
    "research.mcp.enabled": Help("Research", "Read MCP servers",
        "On: research may read the MCP servers you name in its plan, through tools that only read."),
    "research.mcp.read_only": Help("Research", "MCP tools known to only read",
        "Names of MCP tools you confirm only read, so research may use them, for example [docs_search]."),
    "research.mcp.deny": Help("Research", "MCP tools never used",
        "Names of MCP tools research must never use, even if they look read-only."),
    "research.mcp.accept_cookies": Help("Research", "Accept cookies in your browser",
        "Off: research may only refuse or close a cookie notice. On: it may also press Accept. Only where a research plan you agreed allows page actions."),
    # ---- engineering standards
    "standards.style": Help("Engineering checks", "Code style the checks expect",
        "object_oriented, functional or mixed: what the design and the engineering checks treat as normal for this project."),
    "standards.duplicate_blocking": Help("Engineering checks", "Duplicate code that blocks",
        "How similar two pieces of code must be (0.90 to 1.00) for the duplicate to block a story."),
    "standards.duplicate_warning": Help("Engineering checks", "Duplicate code that warns",
        "How similar two pieces of code must be (0.50 to 0.99) for the duplicate to be reported as a warning."),
    "standards.max_function_lines": Help("Engineering checks", "Longest function",
        "Lines a function may have before the checks flag it."),
    "standards.max_class_lines": Help("Engineering checks", "Longest class",
        "Lines a class may have before the checks flag it."),
    "standards.max_methods_per_class": Help("Engineering checks", "Most methods in a class",
        "Methods a class may have before the checks flag it."),
    "standards.max_methods_per_interface": Help("Engineering checks", "Most methods in an interface",
        "Methods an interface may have before the checks flag it."),
    "standards.max_outgoing_calls": Help("Engineering checks", "Most calls out of one unit",
        "Calls one function or class may make to others before the checks flag it as doing too much."),
}

NOT_OFFERED: dict[str, str] = {
    "schema_version": "the settings file's own format version",
    "workspace.id": "the workspace's own identity", "workspace.root": "the workspace's own identity",
    "workspace.mode": "the workspace's own identity", "workspace.name": "the workspace's own identity",
    "models.default": "applies only when Dridh itself starts OpenCode (dridh start); OpenCode's own model choice is used otherwise",
    "models.provider": "applies only when Dridh itself starts OpenCode (dridh start); OpenCode's own model choice is used otherwise",
    "models.fallback_policy": "nothing reads it yet",
    "jev.thresholds": "a group of values; the evaluator is set up from /dridh-actions",
    "jev.providers": "a list of providers; the evaluator is set up from /dridh-actions",
    "indexing.enabled": "nothing reads it yet", "indexing.incremental": "nothing reads it yet",
    "indexing.languages": "nothing reads it yet: every supported language found is indexed",
    "review.readiness_threshold": "nothing reads it yet: Jev's thresholds are its own (jev.thresholds)",
    "execution.require_testcontainers_when_supported": "nothing reads it yet",
    "review.require_checklist_complete": "a safety rule that stays on",
    "review.require_explicit_human_approval": "a safety rule that stays on",
    "repositories": "a list of repositories; they are listed from /dridh-actions",
    "research.search.providers": "a list of providers with their own settings",
    "models.small": "chosen from the list OpenCode offers: Change the models",
    "models.strong": "chosen from the list OpenCode offers: Change the models",
}


def help_for(key: str) -> Help | None:
    return HELP.get(key)
