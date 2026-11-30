"""Deterministic risk classification of one story attempt: ``AUTO_ELIGIBLE``, ``HUMAN_REVIEW`` or ``BLOCKED``.

The inputs are trusted ones only: the actual staged Git change of the attempt (status, path, mode), and the risk
flags of the approved Technical Design. What the agent says about its change is never an input, so it cannot lower
the result. Rules are evaluated in a fixed precedence and every rule that matched is recorded with the decision:

1. hard blocks (secret material, a destructive migration declared by the design): ``BLOCKED``;
2. review rules on the change (security-sensitive paths, schemas and migrations, public contracts, infrastructure
   and CI, dependency manifests and lockfiles, Dridh's own control files, deletions, renames, symlinks, mode
   changes): ``HUMAN_REVIEW``;
3. design flags: a design with no risk declarations (Standards 2.2.0), or any flag declared ``YES``: ``HUMAN_REVIEW``;
4. otherwise ``AUTO_ELIGIBLE``.

File ownership and protected paths are checked before this runs (a story that changed a file it does not own never
passes), so every remaining file is one the plan gave the story. Workspace configuration cannot loosen these rules;
changing them is a reviewed Dridh release with a new ``RISK_POLICY_VERSION``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

RISK_POLICY_VERSION = "1.0"


@dataclass(frozen=True)
class Change:
    status: str  # Git name-status letter: A, M, D, R, C, T
    path: str
    old_path: str | None = None
    mode: str | None = None  # the new file mode when Git reports one (100755, 120000 for a symlink)


@dataclass(frozen=True)
class Rule:
    rule_id: str
    outcome: str
    pattern: re.Pattern[str]
    reason: str


@dataclass
class RiskResult:
    outcome: str
    matched: list[dict[str, str]] = field(default_factory=list)
    policy_version: str = RISK_POLICY_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {"outcome": self.outcome, "matched": self.matched, "policy_version": self.policy_version}


def _p(expression: str) -> re.Pattern[str]:
    return re.compile(expression, re.IGNORECASE)


PATH_RULES: tuple[Rule, ...] = (
    Rule("SECRET_MATERIAL", "BLOCKED", _p(r"(^|/)(\.env(\..*)?|.*\.(pem|key|p12|pfx|jks|keystore)|id_(rsa|dsa|ecdsa|ed25519)(\.pub)?|"
                                          r"credentials(\.json)?|secrets?\.(ya?ml|json|toml))$"),
         "secret or key material must never be committed"),
    Rule("SECURITY_PATH", "HUMAN_REVIEW", _p(r"(^|/)(auth|authn|authz|authentication|authorization|security|permissions?|acl|rbac|"
                                             r"session|sessions|oauth|sso|crypto|encryption)(/|\.|_|$)"),
         "authentication, authorization, session or cryptography code changed"),
    Rule("SCHEMA_OR_MIGRATION", "HUMAN_REVIEW", _p(r"(^|/)(migrations?|alembic|flyway|liquibase|db/migrate)(/|$)|\.sql$|"
                                                    r"(^|/)schema\.prisma$|(^|/)schema\.(rb|sql)$"),
         "database schema or migration changed"),
    Rule("PUBLIC_CONTRACT", "HUMAN_REVIEW", _p(r"(^|/)(openapi|swagger|asyncapi)[^/]*\.(ya?ml|json)$|\.(proto|graphql|gql|avsc|thrift)$"),
         "a public API or event contract definition changed"),
    Rule("INFRASTRUCTURE", "HUMAN_REVIEW", _p(r"(^|/)(Dockerfile[^/]*|docker-compose[^/]*\.ya?ml|compose\.ya?ml|Jenkinsfile|"
                                              r"serverless[^/]*\.ya?ml|Chart\.yaml)$|\.(tf|tfvars|hcl)$|"
                                              r"(^|/)(\.github/workflows|\.gitlab-ci|k8s|kubernetes|helm|terraform|infra|deploy|iam)(/|\.|$)"),
         "infrastructure, deployment, IAM or CI configuration changed"),
    Rule("DEPENDENCY_CHANGE", "HUMAN_REVIEW", _p(r"(^|/)(package\.json|package-lock\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.yaml|"
                                                 r"requirements[^/]*\.(txt|in)|pyproject\.toml|poetry\.lock|uv\.lock|Pipfile(\.lock)?|"
                                                 r"setup\.(py|cfg)|go\.(mod|sum)|Cargo\.(toml|lock)|pom\.xml|build\.gradle(\.kts)?|"
                                                 r"settings\.gradle(\.kts)?|gradle\.lockfile|Gemfile(\.lock)?|composer\.(json|lock)|"
                                                 r"packages\.lock\.json|[^/]+\.csproj)$"),
         "a dependency manifest or lockfile changed: a person approves new dependencies before installation"),
    Rule("DRIDH_CONTROL", "HUMAN_REVIEW", _p(r"(^|/)(\.opencode|\.dridh)(/|$)|(^|/)dridh\.ya?ml$|(^|/)LEDGER\.md$"),
         "Dridh's own control or ledger files changed"),
)

DESIGN_FLAG_REASONS = {
    "destructive_migration": ("DESTRUCTIVE_MIGRATION", "BLOCKED", "the approved design declares a destructive migration"),
}


def is_dependency_change(path: str) -> bool:
    return any(rule.rule_id == "DEPENDENCY_CHANGE" and rule.pattern.search(path) for rule in PATH_RULES)


def classify(changes: list[Change], risk_flags: dict[str, bool] | None) -> RiskResult:
    """The risk outcome for one attempt's actual change and the approved design's flags."""
    matched: list[dict[str, str]] = []
    for change in changes:
        for path in filter(None, (change.path, change.old_path)):
            for rule in PATH_RULES:
                if rule.pattern.search(path):
                    matched.append({"rule": rule.rule_id, "outcome": rule.outcome, "path": path, "reason": rule.reason})
        if change.status.startswith("D"):
            matched.append({"rule": "DELETION", "outcome": "HUMAN_REVIEW", "path": change.path, "reason": "a file was deleted"})
        if change.status.startswith(("R", "C")):
            matched.append({"rule": "RENAME", "outcome": "HUMAN_REVIEW", "path": change.path, "reason": f"renamed from {change.old_path}"})
        if change.mode == "120000":
            matched.append({"rule": "SYMLINK", "outcome": "HUMAN_REVIEW", "path": change.path, "reason": "a symbolic link was added or changed"})
        elif change.status.startswith("T") or (change.mode and change.mode not in ("100644", "100755", "120000")):
            matched.append({"rule": "MODE_CHANGE", "outcome": "HUMAN_REVIEW", "path": change.path, "reason": f"file type or mode changed ({change.mode})"})
    if risk_flags is None:
        matched.append({"rule": "NO_DESIGN_RISK_FLAGS", "outcome": "HUMAN_REVIEW", "path": "",
                        "reason": "the approved design has no risk declarations (Standards 2.2.0): risk is unknown"})
    else:
        for flag, value in sorted(risk_flags.items()):
            if not value:
                continue
            rule_id, outcome, reason = DESIGN_FLAG_REASONS.get(flag, (f"DESIGN_FLAG_{flag.upper()}", "HUMAN_REVIEW",
                                                                     f"the approved design declares {flag}"))
            matched.append({"rule": rule_id, "outcome": outcome, "path": "", "reason": reason})
    outcomes = {item["outcome"] for item in matched}
    outcome = "BLOCKED" if "BLOCKED" in outcomes else "HUMAN_REVIEW" if "HUMAN_REVIEW" in outcomes else "AUTO_ELIGIBLE"
    return RiskResult(outcome, matched)


def parse_name_status(name_status: str, raw_summary: str = "") -> list[Change]:
    """Changes from ``git diff --cached --name-status -M`` plus the file modes from ``git diff --cached --raw``."""
    modes: dict[str, str] = {}
    for line in raw_summary.splitlines():
        if line.startswith(":") and "\t" in line:
            meta, _, paths = line.partition("\t")
            parts = meta.split()
            if len(parts) >= 2:
                modes[paths.split("\t")[-1]] = parts[1]
    changes: list[Change] = []
    for line in name_status.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        status = parts[0]
        if status.startswith(("R", "C")) and len(parts) >= 3:
            changes.append(Change(status, parts[2], parts[1], modes.get(parts[2])))
        elif len(parts) >= 2:
            changes.append(Change(status, parts[1], None, modes.get(parts[1])))
    return changes
