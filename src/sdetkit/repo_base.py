"""Data classes and small helpers shared by the repo modules."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .plugins import Fix

# Read only the files the preset promises. Installations may contain bytecode or
# other files that must never be copied into a customer repository.
REPO_PRESET_FILES = {
    "enterprise_python": (
        ".github/workflows/ci.yml",
        ".github/workflows/quality.yml",
        ".github/workflows/security.yml",
        "CODEOWNERS",
        "CODE_OF_CONDUCT.md",
        "CONTRIBUTING.md",
        "LICENSE",
        "SECURITY.md",
    ),
}
REPO_PRESETS: frozenset[str] = frozenset(REPO_PRESET_FILES)


@dataclass(frozen=True)
class Finding:
    check: str
    severity: str
    path: str
    line: int
    column: int
    code: str
    message: str
    confidence: str = "medium"
    remediation: str = ""
    snippet: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "check": self.check,
            "code": self.code,
            "severity": self.severity,
            "path": self.path,
            "line": self.line,
            "column": self.column,
            "message": self.message,
            "confidence": self.confidence,
            "remediation": self.remediation,
            "snippet": self.snippet,
        }


@dataclass(frozen=True)
class AllowlistRule:
    rule_id: str
    path: str
    contains: str | None = None
    owner: str = ""
    justification: str = ""
    created: str | None = None
    expires: str | None = None
    ticket: str | None = None


@dataclass(frozen=True)
class RepoAuditPolicy:
    profile: str
    fail_on: str
    baseline_path: str
    exclude_paths: tuple[str, ...]
    disable_rules: frozenset[str]
    severity_overrides: dict[str, str]
    org_packs: tuple[str, ...]
    allowlist: tuple[AllowlistRule, ...]
    org_pack_unknown: tuple[str, ...]
    lint_expiry_max_days: int


class RepoAuditConfigError(ValueError):
    pass


@dataclass(frozen=True)
class RepoFixProjectResult:
    name: str
    root: Path
    root_rel: str
    profile: str
    packs: tuple[str, ...]
    fixes: tuple[Fix, ...]
    edits: tuple[Any, ...]


def _severity_rank(level: str) -> int:
    return {"info": 0, "warn": 1, "error": 2}.get(level, 2)


def _repo_rule_id(item: dict[str, Any]) -> str:
    explicit = item.get("rule_id")
    if isinstance(explicit, str) and explicit:
        return explicit
    return f"{item.get('check', 'repo_audit')}/{item.get('code', 'unknown')}"
