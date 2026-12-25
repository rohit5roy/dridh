"""Versioned dridh.yaml workspace configuration."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from dridh.common.errors import DridhError, ErrorCode

CONFIG_FILENAME = "dridh.yaml"
CONFIG_SCHEMA_VERSION = 1


class WorkspaceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    root: str
    mode: str = "new"  # new | existing
    name: str = ""


class ModelsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default: str = "deepseek-v4.1-flash-free"
    provider: str | None = None
    fallback_policy: str = "prompt-user"


class IndexingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    languages: list[str] = Field(default_factory=lambda: ["java", "typescript", "javascript", "python"])
    incremental: bool = True


class ContainersConfig(BaseModel):
    """Where story tests run. ``auto``: in a container when Docker is available, else on the host;
    ``docker``: always in a container (refuse without Docker); ``off``: on the host."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["auto", "docker", "off"] = "auto"
    image: str | None = None  # default by project type (dridh.executor.containers.DEFAULT_IMAGES)
    setup: list[str] | None = None  # shell lines before the tests; default installs the project's test dependencies
    compose_file: str | None = None  # default: the first of compose.test.yml, docker-compose.test.yml, ...
    memory: str = Field(default="2g", pattern=r"^[0-9]+[kmg]$")
    cpus: float = Field(default=2.0, gt=0, le=64)
    docker_socket: bool = False  # mount the Docker socket so Testcontainers in the tests can start containers

    @field_validator("mode", mode="before")
    @classmethod
    def _unquoted_off(cls, value: object) -> object:
        """YAML reads an unquoted ``off`` (and ``no``) as false: that is what the person meant."""
        if value is False:
            return "off"
        if value is True:
            raise ValueError("mode is true; write one of auto, docker or off (quote it: \"off\")")
        return value


class ExecutionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_parallel_stories: int = Field(default=2, ge=1, le=5)
    max_repair_attempts: int = Field(default=3, ge=0, le=3)
    pathfinder_checkpoint: bool = True
    checkpoint_percentages: list[int] = Field(default_factory=lambda: [25, 50, 100])
    require_testcontainers_when_supported: bool = True  # accepted for older dridh.yaml files; containers.mode decides
    test_command: list[str] | None = None
    test_timeout_seconds: float = Field(default=900.0, gt=0, le=7200)
    agent_timeout_seconds: float = Field(default=900.0, gt=0, le=7200)
    containers: ContainersConfig = Field(default_factory=ContainersConfig)

    @field_validator("test_command")
    @classmethod
    def _test_command(cls, value: list[str] | None) -> list[str] | None:
        if value is not None:
            from dridh.executor.policy import validate_command

            validate_command(value)
        return value

    @field_validator("checkpoint_percentages")
    @classmethod
    def _percentages(cls, value: list[int]) -> list[int]:
        if not value or value != sorted(set(value)) or value[-1] != 100 or value[0] < 1:
            raise ValueError("checkpoint_percentages must be strictly increasing, start at 1 or more and end at 100")
        return value


class DeliveryConfig(BaseModel):
    """GitHub delivery. Off by default: pushing and opening PRs are outward-facing actions."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    remote: str = "origin"
    target_branch: str = "main"
    required_checks: list[str] = Field(default_factory=list)
    optional_checks: list[str] = Field(default_factory=list)
    poll_seconds: float = Field(default=30.0, gt=0, le=600)
    checks_timeout_seconds: float = Field(default=1800.0, gt=0, le=86400)
    max_ci_repairs: int = Field(default=2, ge=0, le=3)
    # Merging the PRs is a further step a person chooses in /dridh-actions (or `deliver merge` on the command line). Off by
    # default. "merge" keeps stacked PRs clean; "squash" or "rebase" rewrite commits a later story's PR still contains.
    merge: bool = False
    merge_method: Literal["merge", "squash", "rebase"] = "merge"


class ReviewConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Deprecated and ignored: Jev thresholds are per checkpoint under ``jev.thresholds``. Kept so existing
    # dridh.yaml files still load.
    readiness_threshold: int = 90
    require_checklist_complete: bool = True
    require_explicit_human_approval: bool = True


# Per-checkpoint Jev readiness thresholds. Below a threshold the checkpoint is flagged for the human
# reviewer; Jev stays advisory and never blocks. Defaults sit just under the lowest readiness Jev gave documents that
# were later approved in real runs (2026-11-09), so only outliers are flagged.
DEFAULT_JEV_THRESHOLDS = {
    "use_case_completeness": 0.60,
    "technical_design_completeness": 0.80,
    "planning_completeness": 0.80,
    "story_readiness": 0.75,
}


JEV_PROVIDER_KINDS = ("systemone", "openai_compatible")
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "host.docker.internal"}


SECRET_REFERENCE = re.compile(r"^\{(env|file):([^{}]+)\}$")


def secret_kind(value: str | None) -> str | None:
    """How a configured key is given: ``env`` ({env:NAME}), ``file`` ({file:path}), ``literal`` (the key itself) or None."""
    if not value:
        return None
    match = SECRET_REFERENCE.match(value.strip())
    return match.group(1) if match else "literal"


DECISION_PATH = re.compile(r"(/[A-Za-z0-9._~-]+)+")


def decision_path(value: str | None) -> str | None:
    """A decision model's path under its address: ``/segment/segment``, letters, digits and ``. _ ~ -`` only, no query,
    no ``..``; a missing leading ``/`` is added and a trailing one removed. Empty means the default."""
    if value is None or not value.strip():
        return None
    text = "/" + value.strip().strip("/")
    if len(text) > 200 or not DECISION_PATH.fullmatch(text) or any(part in {".", ".."} for part in text.split("/")):
        raise ValueError("path is where the decision model answers under the address, such as /inference/systemone/v1/systemone: "
                         "segments of letters, digits, '.', '_', '~' or '-', no query, at most 200 characters")
    return text


class JevProviderConfig(BaseModel):
    """One place Jev's evaluation can come from.

    ``systemone`` is a decision model: it answers typed questions with real probabilities. ``openai_compatible`` is a
    chat model (OpenRouter, a LiteLLM proxy, Ollama, ...): its answers are its own statement, so they are advice only.

    ``path`` is where a decision model answers under ``base_url`` (default ``/inference/systemone/v1/systemone``), so a
    decision model served at another path can be used. A chat model is always called at ``/chat/completions``.

    The key is given as OpenCode's config allows: ``api_key`` holds the key itself, ``{env:NAME}`` or ``{file:path}``;
    ``key_env`` (the name of an environment variable) still works. A key itself is never accepted in a file Git tracks."""

    model_config = ConfigDict(extra="forbid")

    name: str
    kind: Literal["systemone", "openai_compatible"]
    base_url: str
    path: str | None = None
    model: str
    key_env: str | None = None
    api_key: str | None = Field(default=None, repr=False)
    timeout_seconds: float | None = Field(default=None, gt=0, le=30)

    @field_validator("path")
    @classmethod
    def _path(cls, value: str | None) -> str | None:
        return decision_path(value)

    @model_validator(mode="after")
    def _path_is_for_decision_models(self) -> JevProviderConfig:
        if self.path and self.kind != "systemone":
            raise ValueError("path is for decision models; a chat model is always called at /chat/completions under base_url")
        return self

    @field_validator("api_key")
    @classmethod
    def _api_key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        kind = secret_kind(value)
        if kind == "env" and not re.fullmatch(r"\{env:[A-Z_][A-Z0-9_]{0,63}\}", value):
            raise ValueError("api_key {env:NAME} needs an environment variable name such as {env:OPENROUTER_API_KEY}")
        if kind == "literal" and (len(value) < 8 or len(value) > 512 or any(ch.isspace() for ch in value)):
            raise ValueError("api_key is the key itself (8-512 characters, no spaces), {env:NAME} or {file:path}")
        return value

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", value):
            raise ValueError("a provider name is 1-32 lowercase letters, digits, '-' or '_', starting with a letter")
        return value

    @field_validator("model")
    @classmethod
    def _model(cls, value: str) -> str:
        if not value.strip() or len(value) > 120 or any(ch.isspace() for ch in value):
            raise ValueError("model must be 1-120 characters without spaces")
        return value

    @field_validator("key_env")
    @classmethod
    def _key_env(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(r"[A-Z_][A-Z0-9_]{0,63}", value):
            raise ValueError("key_env is the NAME of an environment variable (for example OPENROUTER_API_KEY), never the key itself")
        return value

    @field_validator("base_url")
    @classmethod
    def _base_url(cls, value: str) -> str:
        from urllib.parse import urlsplit

        parts = urlsplit(value.strip())
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise ValueError("base_url must be an http(s) address")
        if parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError("base_url must not contain credentials, a query or a fragment")
        if parts.scheme == "http" and parts.hostname not in _LOOPBACK_HOSTS:
            raise ValueError("base_url must use https (plain http is allowed only for localhost)")
        return value.strip().rstrip("/")


class JevConfig(BaseModel):
    """Jev settings. ``providers`` is a priority list: the first reachable one answers. Empty means the built-in
    default (OpenCode SystemOne, configured by the DRIDH_JEV_* environment variables as before)."""

    model_config = ConfigDict(extra="forbid")

    thresholds: dict[str, float] = Field(default_factory=lambda: dict(DEFAULT_JEV_THRESHOLDS))
    providers: list[JevProviderConfig] = Field(default_factory=list)

    @field_validator("providers")
    @classmethod
    def _unique_providers(cls, value: list[JevProviderConfig]) -> list[JevProviderConfig]:
        names = [item.name for item in value]
        if len(names) != len(set(names)):
            raise ValueError("Jev provider names must be unique")
        if len(value) > 6:
            raise ValueError("at most 6 Jev providers")
        return value

    @field_validator("thresholds")
    @classmethod
    def _probabilities(cls, value: dict[str, float]) -> dict[str, float]:
        unknown = set(value) - set(DEFAULT_JEV_THRESHOLDS)
        if unknown:
            raise ValueError(f"unknown Jev checkpoint(s): {', '.join(sorted(unknown))}")
        if any(not 0.0 <= v <= 1.0 for v in value.values()):
            raise ValueError("Jev thresholds must be between 0 and 1")
        return {**DEFAULT_JEV_THRESHOLDS, **value}


class RepositoryConfig(BaseModel):
    """Another repository a feature of this project (the anchor) may change. Identified by ``name`` and ``url``; the
    folder can live anywhere and move (update ``path``). The anchor keeps the documents and Dridh's records."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")
    url: str | None = None  # the remote it is cloned from, e.g. git@github.com:org/payments.git
    path: str  # relative to the anchor's folder, or absolute
    base_branch: str = "main"
    remote: str = "origin"
    test_command: list[str] | None = None  # default: detected in the repository

    @field_validator("test_command")
    @classmethod
    def _test_command(cls, value: list[str] | None) -> list[str] | None:
        if value is not None:
            from dridh.executor.policy import validate_command

            validate_command(value)
        return value


class AutomationBudgetConfig(BaseModel):
    """Limits for one unattended run, enforced by the supervisor between passes: wall time, and tokens and cost as
    recorded in Dridh's usage log (automation/budget.py). These are observed limits, not provider-side caps: a request
    already sent is not stopped, and a subscription provider may report a cost of 0."""

    model_config = ConfigDict(extra="forbid")

    max_run_duration_minutes: int = Field(default=240, ge=1, le=24 * 60)
    max_stage_duration_minutes: int = Field(default=90, ge=1, le=24 * 60)
    max_model_cost_usd: float = Field(default=10.0, gt=0, le=1000)
    max_total_tokens: int = Field(default=2_000_000, ge=1000)


class QualificationBudgetConfig(BaseModel):
    """Caps for a local model-variant qualification run (about 20-45 minutes and 60k-150k tokens expected)."""

    model_config = ConfigDict(extra="forbid")

    max_duration_minutes: int = Field(default=45, ge=1, le=600)
    max_model_cost_usd: float = Field(default=5.0, gt=0, le=1000)
    max_total_tokens: int = Field(default=225_000, ge=1000)  # 1.5x the upper estimate, so a normal run is not cut off


class AutomationConfig(BaseModel):
    """``manual`` (default) keeps every human step. ``post_approval`` keeps the two document approvals human and lets
    Dridh's automation mark plans ready, start runs and release eligible lots as DRIDH-AUTO decisions."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["manual", "post_approval"] = "manual"
    budgets: AutomationBudgetConfig = Field(default_factory=AutomationBudgetConfig)
    qualification: QualificationBudgetConfig = Field(default_factory=QualificationBudgetConfig)


class WorkflowConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    automation: AutomationConfig = Field(default_factory=AutomationConfig)


class ResearchBudgetConfig(BaseModel):
    """Per research session (RESEARCH.md §11). At a limit the session pauses with reason ``budget`` and says which
    questions remain unanswered; it never continues silently. Tokens and cost are as recorded in Dridh's usage log.
    ``max_duration_minutes`` counts research time: the Researcher's turns while the session is open, never waiting."""

    model_config = ConfigDict(extra="forbid")

    max_total_tokens: int = Field(default=4_000_000, ge=1000)
    max_model_cost_usd: float = Field(default=5.0, gt=0, le=1000)
    max_duration_minutes: int = Field(default=120, ge=1, le=24 * 60)
    max_turn_minutes: int = Field(default=30, ge=1, le=24 * 60)
    max_captures: int = Field(default=200, ge=1, le=10_000)
    max_captured_bytes: int = Field(default=20_000_000, ge=10_000, le=2_000_000_000)
    max_operations: int = Field(default=1000, ge=10, le=100_000)


class ResearchSearchProviderConfig(BaseModel):
    """One web search service (RESEARCH.md §16.3). Keys are never stored, only the variable that holds one."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")
    kind: Literal["searxng", "brave", "tavily", "exa"]
    base_url: str | None = None
    key_env: str | None = Field(default=None, pattern=r"^[A-Z_][A-Z0-9_]{0,63}$")


class ResearchSearchConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    providers: list[ResearchSearchProviderConfig] = Field(default_factory=list)
    fallback: bool = False  # by default only the first provider ever receives a query
    # With no provider listed, web research uses the SearXNG Dridh runs on this machine (research/searxng_local.py);
    # false keeps the project to codebase research.
    dridh_searxng: bool = True


class ResearchWebProxyConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str | None = None  # without credentials
    credentials_env: str | None = Field(default=None, pattern=r"^[A-Z_][A-Z0-9_]{0,63}$")


class ResearchWebConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proxy: ResearchWebProxyConfig = Field(default_factory=ResearchWebProxyConfig)
    max_response_bytes: int = Field(default=5_000_000, ge=10_000, le=50_000_000)
    timeout_seconds: float = Field(default=20.0, gt=0, le=120)
    max_redirects: int = Field(default=5, ge=0, le=10)
    github_token_env: str | None = Field(default=None, pattern=r"^[A-Z_][A-Z0-9_]{0,63}$")


class ResearchReviewConfig(BaseModel):
    """Jev's advisory review of a dossier (RESEARCH.md §5.6, R12). It runs only when a Jev provider is configured, and
    only for a session whose disclosure named Jev. It is advice: it never approves, rejects or blocks anything."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    max_rounds: int = Field(default=2, ge=0, le=5)  # dossier revisions reviewed automatically per session
    max_findings: int = Field(default=16, ge=1, le=60)  # findings sent to Jev per review, most consequential first


class ResearchModelDeclaration(BaseModel):
    """What the person declares about a model's locality; shown as declared, never as verified (§3.1)."""

    model_config = ConfigDict(extra="forbid")

    upstream: Literal["local", "remote", "unknown"] = "unknown"
    proxy: bool | None = None


class ResearchMcpConfig(BaseModel):
    """MCP servers and the browser for research (research/mcp.py). ``read_only`` lists tools, as ``server.tool``, the
    person knows only read; ``deny`` refuses tools even when they read. ``accept_cookies``: where a brief allows page
    actions, a cookie notice may also be accepted, not only refused or closed."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    read_only: list[str] = Field(default_factory=list)
    deny: list[str] = Field(default_factory=list)
    accept_cookies: bool = False


class ResearchConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    budget: ResearchBudgetConfig = Field(default_factory=ResearchBudgetConfig)
    search: ResearchSearchConfig = Field(default_factory=ResearchSearchConfig)
    web: ResearchWebConfig = Field(default_factory=ResearchWebConfig)
    review: ResearchReviewConfig = Field(default_factory=ResearchReviewConfig)
    models: dict[str, ResearchModelDeclaration] = Field(default_factory=dict)
    # wait: a new session starts with a brief the person agrees before any evidence is gathered (the default).
    # auto: the brief is still recorded and shown, but agreed at once.
    brief: Literal["wait", "auto"] = "wait"
    mcp: ResearchMcpConfig = Field(default_factory=ResearchMcpConfig)


class StandardsConfig(BaseModel):
    """The project's engineering standards (ENGINEERING-STANDARDS.md): thresholds for what Dridh measures, and the
    style the project writes in. The Technical Design may override them per feature; a panel shows which is in force."""
    model_config = ConfigDict(extra="forbid")

    style: Literal["object_oriented", "functional", "mixed"] = "mixed"
    duplicate_blocking: float = Field(default=0.95, ge=0.9, le=1.0)   # token similarity that fails a story
    duplicate_warning: float = Field(default=0.9, ge=0.5, le=0.99)     # below it, nothing is reported
    max_function_lines: int = Field(default=80, ge=10, le=2000)
    max_class_lines: int = Field(default=400, ge=20, le=10_000)
    max_methods_per_class: int = Field(default=15, ge=1, le=200)
    max_methods_per_interface: int = Field(default=10, ge=1, le=100)
    max_outgoing_calls: int = Field(default=25, ge=1, le=500)

    @model_validator(mode="after")
    def _warning_below_blocking(self) -> StandardsConfig:
        if self.duplicate_warning >= self.duplicate_blocking:
            raise ValueError("standards.duplicate_warning must be below standards.duplicate_blocking")
        return self

    def thresholds(self) -> dict[str, float]:
        return {"max_function_lines": self.max_function_lines, "max_class_lines": self.max_class_lines,
                "max_methods_per_class": self.max_methods_per_class,
                "max_methods_per_interface": self.max_methods_per_interface,
                "max_outgoing_calls": self.max_outgoing_calls}


class DridhConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: int = CONFIG_SCHEMA_VERSION
    workspace: WorkspaceConfig
    models: ModelsConfig = Field(default_factory=ModelsConfig)
    jev: JevConfig = Field(default_factory=JevConfig)
    indexing: IndexingConfig = Field(default_factory=IndexingConfig)
    execution: ExecutionConfig = Field(default_factory=ExecutionConfig)
    review: ReviewConfig = Field(default_factory=ReviewConfig)
    delivery: DeliveryConfig = Field(default_factory=DeliveryConfig)
    workflow: WorkflowConfig = Field(default_factory=WorkflowConfig)
    repositories: list[RepositoryConfig] = Field(default_factory=list)
    research: ResearchConfig = Field(default_factory=ResearchConfig)
    standards: StandardsConfig = Field(default_factory=StandardsConfig)

    @model_validator(mode="after")
    def _automation_requirements(self) -> DridhConfig:
        """post_approval runs project code unattended, so it must never fall back to running it on the host."""
        if self.workflow.automation.mode == "post_approval" and self.execution.containers.mode != "docker":
            raise ValueError("workflow.automation.mode post_approval requires execution.containers.mode: docker "
                             "(auto and off can run project code on the host)")
        return self

    @field_validator("repositories")
    @classmethod
    def _unique(cls, value: list[RepositoryConfig]) -> list[RepositoryConfig]:
        names = [item.name for item in value]
        if len(names) != len(set(names)):
            raise ValueError("repository names must be unique")
        return value


class ConfigurationInvalid(DridhError, ValueError):
    """dridh.yaml is not valid: a Dridh error (readable, with the fix), and still a ValueError for older callers."""


class UserJevConfig(BaseModel):
    """Jev settings in the person's own file (``~/.config/dridh/dridh.yaml``), shared by every project on this computer:
    keys by provider name, and providers used when a project lists none."""

    model_config = ConfigDict(extra="forbid")

    keys: dict[str, str] = Field(default_factory=dict)
    providers: list[JevProviderConfig] = Field(default_factory=list)
    # Provider names whose saved key was handed over from OpenCode's own key screen (the "Dridh: Jev evaluator" integration).
    # Disconnecting it there deletes that copy; a key the person saved themselves (dridh jev key) is never removed for them.
    from_opencode: list[str] = Field(default_factory=list)

    @field_validator("keys")
    @classmethod
    def _keys(cls, value: dict[str, str]) -> dict[str, str]:
        for name, key in value.items():
            JevProviderConfig.model_validate({"name": name, "kind": "systemone", "base_url": "https://example.invalid",
                                              "model": "m", "api_key": key})
        return value


class PersonConfig(BaseModel):
    """Who the person is, remembered once so no decision asks for the name again."""
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=120)


class UserConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    jev: UserJevConfig = Field(default_factory=UserJevConfig)
    person: PersonConfig = Field(default_factory=PersonConfig)


def user_config_path() -> Path:
    import os

    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "dridh" / CONFIG_FILENAME


def load_user_config() -> UserConfig:
    """The person's own settings; an absent or unreadable file means none. Never raises."""
    path = user_config_path()
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else {}
        return UserConfig.model_validate(raw or {})
    except (OSError, yaml.YAMLError, ValidationError):
        return UserConfig()


def save_user_config(config: UserConfig) -> Path:
    """Write the person's own settings, readable only by them (it may hold keys)."""
    import os

    path = user_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Every section is written together: saving a key must never drop the remembered name (or the reverse).
    data = {"jev": config.jev.model_dump(exclude_defaults=True), "person": config.person.model_dump(exclude_defaults=True)}
    data = {name: value for name, value in data.items() if value}
    descriptor = os.open(path.with_suffix(".tmp"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(yaml.safe_dump(data, sort_keys=False, default_flow_style=False))
    os.replace(path.with_suffix(".tmp"), path)
    os.chmod(path, 0o600)
    return path


# The settings each file held when it was last read, by its identity: one reading of Dridh's state asks for them dozens of times,
# and parsing them was most of what it cost.
_LOADED: dict[Path, tuple[tuple[int, int, int], DridhConfig]] = {}


def load_config(path: Path) -> DridhConfig:
    """Load and validate dridh.yaml from path. An unchanged file is not parsed again; each caller gets a copy of its own."""
    if not path.exists():
        raise FileNotFoundError(f"Config not found: {path}")
    found = path.stat()
    identity = (found.st_ino, found.st_mtime_ns, found.st_size)
    known = _LOADED.get(path)
    if known is None or known[0] != identity:
        known = _LOADED[path] = (identity, _read_config(path))
    return known[1].model_copy(deep=True)


def _read_config(path: Path) -> DridhConfig:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigurationInvalid(ErrorCode.CONFIGURATION_ERROR, f"{path.name} is not valid YAML.", details=(str(exc)[:300],),
                                   recovery=f"Fix {path}.") from None
    if not isinstance(raw, dict):
        raise ConfigurationInvalid(ErrorCode.CONFIGURATION_ERROR, f"{path.name} must be a mapping.", recovery=f"Fix {path}.")
    try:
        return DridhConfig.model_validate(raw)
    except ValidationError as exc:
        problems = tuple(f"{'.'.join(str(p) for p in error['loc'])}: {error['msg']}"
                         + ("" if "api_key" in error["loc"] else f" (found {error.get('input')!r})")[:300]
                         for error in exc.errors()[:10])  # a key is never echoed back
        raise ConfigurationInvalid(ErrorCode.CONFIGURATION_ERROR, f"{path.name} has invalid settings.", details=problems,
                                   recovery=f"Fix them in {path}.") from None


def save_config(path: Path, config: DridhConfig) -> None:
    """Save dridh.yaml atomically."""
    import os
    import tempfile
    payload = config.model_dump(mode="json")
    content = yaml.safe_dump(payload, sort_keys=False, default_flow_style=False)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def create_default_config(project_root: Path, mode: str = "new", workspace_id: str = "") -> DridhConfig:
    """Create a default dridh.yaml for a project."""
    return DridhConfig(
        workspace=WorkspaceConfig(
            id=workspace_id,
            root=str(project_root),
            mode=mode,
            name=project_root.name,
        ),
    )
