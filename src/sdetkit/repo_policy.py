"""Audit policy for `sdetkit repo audit`: profiles, the allowlist, the baseline and policy lint."""

from __future__ import annotations

import datetime as dt
import difflib
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
from typing import Any, cast

from . import _toml as _tomllib
from .plugins import (
    apply_pack_defaults,
    load_repo_audit_packs,
    load_rule_catalog,
    merge_packs,
    normalize_org_packs,
    normalize_packs,
)
from .release_readiness_utilities import parse_iso_date as _parse_iso_date_impl
from .repo_base import AllowlistRule, RepoAuditConfigError, RepoAuditPolicy, _repo_rule_id
from .utils.atomicio import atomic_write_text


def _project_baseline(resolved: Any) -> str:
    """A project's baseline relative to the project root, where the audit resolves it.

    Project baselines are repo-relative (default `<root>/.sdetkit/audit-baseline.json`);
    passing that as-is made the audit look for `<root>/<root>/.sdetkit/...`. A baseline
    outside the project root is passed through unchanged.
    """
    root_rel = str(resolved.root_rel)
    baseline = str(resolved.baseline_rel)
    if root_rel in ("", "."):
        return baseline
    prefix = root_rel.rstrip("/") + "/"
    return baseline[len(prefix) :] if baseline.startswith(prefix) else baseline


def _repo_audit_profile_defaults(profile: str) -> RepoAuditPolicy:
    return RepoAuditPolicy(
        profile=profile,
        fail_on="warn",
        baseline_path=".sdetkit/audit-baseline.json",
        exclude_paths=(),
        disable_rules=frozenset(),
        severity_overrides={},
        org_packs=(),
        allowlist=(),
        org_pack_unknown=(),
        lint_expiry_max_days=365,
    )


def _parse_iso_date(raw: str, *, field: str) -> dt.date:
    try:
        return _parse_iso_date_impl(raw, field=field)
    except ValueError as exc:
        raise RepoAuditConfigError(str(exc)) from exc


def _today_date() -> dt.date:
    env_today = os.environ.get("SDETKIT_TODAY")
    if env_today:
        return _parse_iso_date(env_today, field="SDETKIT_TODAY")
    return dt.date.today()


def _allowlist_status(rule: AllowlistRule, today: dt.date) -> str:
    if rule.expires is None:
        return "active"
    return (
        "expired" if _parse_iso_date(rule.expires, field="allowlist expires") < today else "active"
    )


def _normalized_allowlist_entry(rule: AllowlistRule, today: dt.date) -> dict[str, Any]:
    return {
        "rule_id": rule.rule_id,
        "path": rule.path,
        "contains": rule.contains,
        "owner": rule.owner,
        "justification": rule.justification,
        "created": rule.created,
        "expires": rule.expires,
        "ticket": rule.ticket,
        "status": _allowlist_status(rule, today),
    }


def _load_repo_audit_config(root: Path, config_path: Path | None) -> dict[str, Any]:
    candidate = root / "pyproject.toml" if config_path is None else config_path
    if not candidate.exists():
        return {}
    try:
        data = cast(Any, _tomllib).loads(candidate.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RepoAuditConfigError(f"unable to parse repo audit config: {exc}") from exc
    if not isinstance(data, dict):
        return {}
    tool = data.get("tool")
    if not isinstance(tool, dict):
        return {}
    sdetkit = tool.get("sdetkit")
    if not isinstance(sdetkit, dict):
        return {}
    cfg = sdetkit.get("repo_audit")
    if cfg is None:
        return {}
    if not isinstance(cfg, dict):
        raise RepoAuditConfigError("[tool.sdetkit.repo_audit] must be a TOML table")
    return cfg


def _as_str_list(value: Any, *, field: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or any(not isinstance(x, str) for x in value):
        raise RepoAuditConfigError(f"config field '{field}' must be a list of strings")
    return tuple(value)


def _resolve_repo_audit_policy(
    root: Path,
    *,
    cli_profile: str | None,
    cli_fail_on: str | None,
    cli_baseline: str | None,
    cli_excludes: list[str] | None,
    cli_disable_rules: list[str] | None,
    cli_org_packs: list[str] | None,
    config_path: Path | None,
) -> RepoAuditPolicy:
    raw = _load_repo_audit_config(root, config_path)
    profile = cli_profile or str(raw.get("profile") or "default")
    if profile not in {"default", "enterprise"}:
        raise RepoAuditConfigError("profile must be 'default' or 'enterprise'")
    base = _repo_audit_profile_defaults(profile)

    fail_on = str(raw.get("fail_on") or base.fail_on)
    if fail_on not in {"none", "warn", "error"}:
        raise RepoAuditConfigError("fail_on must be one of: none, warn, error")

    baseline_path = str(raw.get("baseline_path") or base.baseline_path)
    exclude_paths = tuple(base.exclude_paths) + _as_str_list(
        raw.get("exclude_paths"), field="exclude_paths"
    )
    disable_rules = set(base.disable_rules)
    disable_rules.update(_as_str_list(raw.get("disable_rules"), field="disable_rules"))

    raw_overrides = raw.get("severity_overrides") or {}
    if not isinstance(raw_overrides, dict):
        raise RepoAuditConfigError("severity_overrides must be a map")
    severity_overrides = dict(base.severity_overrides)
    for rule_id, level in raw_overrides.items():
        if not isinstance(rule_id, str) or not isinstance(level, str):
            raise RepoAuditConfigError("severity_overrides keys and values must be strings")
        if level not in {"info", "warn", "error"}:
            raise RepoAuditConfigError("severity_overrides values must be info|warn|error")
        severity_overrides[rule_id] = level

    raw_org_packs = raw.get("org_packs")
    if raw_org_packs is not None and not isinstance(raw_org_packs, list):
        raise RepoAuditConfigError("org_packs must be a list of strings")
    org_packs = normalize_org_packs(raw_org_packs)

    raw_max_days = raw.get("lint_expiry_max_days", base.lint_expiry_max_days)
    if not isinstance(raw_max_days, int) or raw_max_days < 1:
        raise RepoAuditConfigError("lint_expiry_max_days must be a positive integer")

    raw_allowlist = raw.get("allowlist") or []
    if not isinstance(raw_allowlist, list):
        raise RepoAuditConfigError("allowlist must be a list")
    allowlist: list[AllowlistRule] = []
    for item in raw_allowlist:
        if not isinstance(item, dict):
            raise RepoAuditConfigError("allowlist entries must be tables")
        rule_id = item.get("rule_id")
        path = item.get("path")
        contains = item.get("contains")
        owner = item.get("owner")
        justification = item.get("justification")
        created = item.get("created")
        expires = item.get("expires")
        ticket = item.get("ticket")
        if not isinstance(rule_id, str) or not isinstance(path, str):
            raise RepoAuditConfigError("allowlist entries require string rule_id and path")
        if contains is not None and not isinstance(contains, str):
            raise RepoAuditConfigError("allowlist contains must be a string when provided")
        for field_name, value in (
            ("owner", owner),
            ("justification", justification),
            ("created", created),
            ("expires", expires),
            ("ticket", ticket),
        ):
            if value is not None and not isinstance(value, str):
                raise RepoAuditConfigError(f"allowlist {field_name} must be a string")
        if isinstance(created, str):
            _parse_iso_date(created, field="allowlist created")
        if isinstance(expires, str):
            _parse_iso_date(expires, field="allowlist expires")
        allowlist.append(
            AllowlistRule(
                rule_id=rule_id,
                path=path,
                contains=contains,
                owner=(owner or "").strip(),
                justification=(justification or "").strip(),
                created=created,
                expires=expires,
                ticket=ticket,
            )
        )

    if cli_fail_on is not None:
        fail_on = cli_fail_on
    if cli_baseline is not None:
        baseline_path = cli_baseline
    if cli_excludes:
        exclude_paths = exclude_paths + tuple(cli_excludes)
    if cli_disable_rules:
        disable_rules.update(cli_disable_rules)
    if cli_org_packs:
        org_packs = normalize_org_packs(cli_org_packs)

    known_rule_ids = {item.meta.id for item in load_rule_catalog().rules}
    fail_on, severity_overrides, unknown_org = apply_pack_defaults(
        selected_org_packs=org_packs,
        available=load_repo_audit_packs(),
        base_fail_on=fail_on,
        base_severity_overrides=severity_overrides,
        known_rule_ids=known_rule_ids,
    )

    return RepoAuditPolicy(
        profile=profile,
        fail_on=fail_on,
        baseline_path=baseline_path,
        exclude_paths=tuple(exclude_paths),
        disable_rules=frozenset(disable_rules),
        severity_overrides=severity_overrides,
        org_packs=org_packs,
        allowlist=tuple(allowlist),
        org_pack_unknown=unknown_org,
        lint_expiry_max_days=raw_max_days,
    )


def _effective_packs(policy: RepoAuditPolicy, pack_csv: str | None) -> tuple[str, ...]:
    return merge_packs(normalize_packs(policy.profile, pack_csv), policy.org_packs)


def _policy_lint(policy: RepoAuditPolicy, *, fail_on: str, fmt: str) -> tuple[int, str]:
    known_rule_ids = {item.meta.id for item in load_rule_catalog().rules}
    today = _today_date()
    warnings: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for idx, item in enumerate(policy.allowlist, start=1):
        if not item.owner.strip():
            errors.append({"code": "missing_owner", "message": f"allowlist[{idx}] missing owner"})
        if not item.justification.strip():
            errors.append(
                {
                    "code": "missing_justification",
                    "message": f"allowlist[{idx}] missing justification",
                }
            )
        key = (item.rule_id, item.path, item.contains or "")
        if key in seen:
            warnings.append(
                {
                    "code": "duplicate_allowlist",
                    "message": f"allowlist[{idx}] duplicates rule/path/contains",
                }
            )
        seen.add(key)
        if item.expires:
            expires = _parse_iso_date(item.expires, field="allowlist expires")
            if expires < today:
                warnings.append(
                    {
                        "code": "expired_allowlist",
                        "message": f"allowlist[{idx}] expired on {item.expires}",
                    }
                )
            if (expires - today).total_seconds() > policy.lint_expiry_max_days * 86400:
                warnings.append(
                    {
                        "code": "long_expiry",
                        "message": f"allowlist[{idx}] expires beyond threshold",
                    }
                )
    for rule_id in sorted(policy.disable_rules):
        if rule_id not in known_rule_ids:
            warnings.append(
                {
                    "code": "unknown_disable_rule",
                    "message": f"disable_rules contains unknown rule id: {rule_id}",
                }
            )
    for rule_id in sorted(policy.severity_overrides):
        if rule_id not in known_rule_ids:
            warnings.append(
                {
                    "code": "unknown_severity_override",
                    "message": f"severity_overrides contains unknown rule id: {rule_id}",
                }
            )
    for name in sorted(policy.org_pack_unknown):
        warnings.append({"code": "unknown_org_pack", "message": f"unknown org pack: {name}"})
    warnings.sort(key=lambda x: (x["code"], x["message"]))
    errors.sort(key=lambda x: (x["code"], x["message"]))
    payload = {
        "schema_version": "sdetkit.policy-lint.v1",
        "counts": {"errors": len(errors), "warnings": len(warnings)},
        "errors": errors,
        "warnings": warnings,
    }
    rendered = (
        json.dumps(payload, ensure_ascii=True, sort_keys=True, indent=2) + "\n"
        if fmt == "json"
        else "\n".join(["Policy lint", f"errors={len(errors)} warnings={len(warnings)}"]).rstrip()
        + "\n"
    )
    if fail_on == "warn" and (warnings or errors):
        return 1, rendered
    if fail_on == "error" and errors:
        return 1, rendered
    return 0, rendered


def _policy_export(policy: RepoAuditPolicy, *, include_expired: bool) -> dict[str, Any]:
    today = _today_date()
    entries = [_normalized_allowlist_entry(item, today) for item in policy.allowlist]
    if not include_expired:
        entries = [item for item in entries if item["status"] == "active"]
    entries.sort(key=lambda x: (x["rule_id"], x["path"], x.get("contains") or ""))
    return {
        "schema_version": "sdetkit.policy.v1",
        "current_date": today.isoformat(),
        "org_packs": list(policy.org_packs),
        "allowlist": entries,
    }


def _repo_finding_fingerprint(item: dict[str, Any]) -> str:
    normalized = str(item.get("path", ".")).replace("\\", "/").lstrip("/")
    payload = "|".join([_repo_rule_id(item), normalized, str(item.get("message", ""))])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _finding_matches_glob(path: str, pattern: str) -> bool:
    normalized = str(path).replace("\\", "/").lstrip("/") or "."
    return PurePosixPath(normalized).match(pattern)


def _apply_repo_audit_policy(
    findings: list[dict[str, Any]],
    policy: RepoAuditPolicy,
    baseline_entries: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    baseline_fingerprints = {
        str(item.get("fingerprint"))
        for item in baseline_entries
        if isinstance(item, dict) and isinstance(item.get("fingerprint"), str)
    }
    actionable: list[dict[str, Any]] = []
    suppressed: list[dict[str, str]] = []
    expired: list[dict[str, str]] = []
    today = _today_date()
    for finding in findings:
        item = dict(finding)
        rule_id = _repo_rule_id(item)
        item["rule_id"] = rule_id
        item["fingerprint"] = _repo_finding_fingerprint(item)
        aliases = {rule_id, str(item.get("code", "")), f"repo_audit/{item.get('code', '')}"}
        for key in sorted(aliases):
            if key in policy.severity_overrides:
                item["severity"] = policy.severity_overrides[key]
                break
        if any(_finding_matches_glob(str(item.get("path", "")), g) for g in policy.exclude_paths):
            suppressed.append(
                {"fingerprint": item["fingerprint"], "reason": "policy:exclude_paths"}
            )
            continue
        if any(alias in policy.disable_rules for alias in aliases):
            suppressed.append(
                {"fingerprint": item["fingerprint"], "reason": "policy:disable_rules"}
            )
            continue
        allowlisted = False
        for rule in policy.allowlist:
            if rule.rule_id not in aliases:
                continue
            if not _finding_matches_glob(str(item.get("path", "")), rule.path):
                continue
            if rule.contains and rule.contains not in str(item.get("message", "")):
                continue
            if _allowlist_status(rule, today) == "expired":
                expired.append(
                    {
                        "fingerprint": item["fingerprint"],
                        "reason": "policy:allowlist:expired",
                        "expires": str(rule.expires or ""),
                    }
                )
                item["suppression_status"] = "expired_allowlist"
                item["suppression_reason"] = f"allowlist expired on {rule.expires}"
                allowlisted = False
                break
            allowlisted = True
            break
        if allowlisted:
            suppressed.append({"fingerprint": item["fingerprint"], "reason": "policy:allowlist"})
            continue
        if item["fingerprint"] in baseline_fingerprints:
            suppressed.append({"fingerprint": item["fingerprint"], "reason": "baseline"})
            continue
        actionable.append(item)
    actionable.sort(
        key=lambda x: (str(x.get("path", "")), str(x.get("rule_id", "")), str(x.get("message", "")))
    )
    suppressed.sort(key=lambda x: (x["reason"], x["fingerprint"]))
    counts = {
        "baseline": sum(1 for x in suppressed if x["reason"] == "baseline"),
        "policy": sum(1 for x in suppressed if x["reason"].startswith("policy:")),
        "suppressed_active": sum(1 for x in suppressed if x["reason"] == "policy:allowlist"),
        "suppressed_expired": len(expired),
    }
    return actionable, {"counts": counts, "suppressed": suppressed, "expired": expired}


def _baseline_entries_from_findings(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    entries = []
    for item in findings:
        entries.append(
            {
                "rule_id": _repo_rule_id(item),
                "path": str(item.get("path", ".")),
                "fingerprint": _repo_finding_fingerprint(item),
                "severity": str(item.get("severity", "error")),
                "message_key": str(item.get("message", "")),
            }
        )
    entries.sort(key=lambda x: (x["path"], x["rule_id"], x["fingerprint"]))
    return entries


def _load_repo_baseline(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"schema_version": "1.0", "entries": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RepoAuditConfigError(f"unable to read baseline: {exc}") from exc
    if not isinstance(data, dict):
        raise RepoAuditConfigError("baseline must be a JSON object")
    entries = data.get("entries", [])
    if not isinstance(entries, list):
        raise RepoAuditConfigError("baseline entries must be a list")
    normalized = [x for x in entries if isinstance(x, dict)]
    return {
        "schema_version": str(data.get("schema_version", "1.0")),
        "created_at": data.get("created_at"),
        "tool_version": data.get("tool_version"),
        "entries": normalized,
    }


def _write_repo_baseline(path: Path, entries: list[dict[str, Any]]) -> None:
    payload = {
        "schema_version": "1.0",
        "tool_version": "1.0.0",
        "entries": entries,
    }
    atomic_write_text(path, json.dumps(payload, ensure_ascii=True, sort_keys=True, indent=2) + "\n")


def _baseline_diff(old_entries: list[dict[str, Any]], new_entries: list[dict[str, Any]]) -> str:
    old_lines = [f"{x['rule_id']}|{x['path']}|{x['fingerprint']}" for x in old_entries]
    new_lines = [f"{x['rule_id']}|{x['path']}|{x['fingerprint']}" for x in new_entries]
    diff = list(
        difflib.unified_diff(
            old_lines, new_lines, fromfile="baseline(old)", tofile="baseline(new)", lineterm=""
        )
    )
    if len(diff) <= 12:
        return "\n".join(diff)
    return "\n".join(diff[:12] + [f"... ({len(diff) - 12} more lines)"])
