"""Report payloads and renderers for the repo commands: text, JSON, Markdown, SARIF and SBOM."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any

from .repo_base import Finding, _repo_rule_id, _severity_rank
from .utils.bools import coerce_bool

_UTC = getattr(dt, "UTC", dt.timezone.utc)  # noqa: UP017


def _git_commit_sha(root: Path) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError:
        return None
    sha = proc.stdout.strip()
    return sha if proc.returncode == 0 and sha else None


def _score(findings: list[Finding]) -> int:
    if not findings:
        return 100
    weights = {"warn": 5, "error": 20}
    penalty = sum(weights.get(f.severity, 20) for f in findings)
    return max(0, 100 - min(100, penalty))


def _report_payload(
    root: Path, findings: list[Finding], *, profile: str, policy_text: str | None
) -> dict[str, Any]:
    counts = {"info": 0, "warn": 0, "error": 0}
    by_check: dict[str, int] = {}
    for f in findings:
        counts[f.severity] = counts.get(f.severity, 0) + 1
        by_check[f.check] = by_check.get(f.check, 0) + 1
    policy_hash = hashlib.sha256((policy_text or "").encode("utf-8")).hexdigest()
    return {
        "root": root.as_posix(),
        "metadata": {
            "tool": "sdetkit",
            "version": "1.0.0",
            "profile": profile,
            "git_commit": _git_commit_sha(root),
            "generated_at_utc": dt.datetime.now(_UTC).isoformat()
            if profile == "enterprise"
            else "",
            "policy_hash": policy_hash,
        },
        "summary": {
            "counts": {k: counts[k] for k in sorted(counts)},
            "by_check": {k: by_check[k] for k in sorted(by_check)},
            "findings": len(findings),
            "score": _score(findings),
            "ok": not findings,
        },
        "findings": [f.to_dict() for f in findings],
    }


def _audit_finding_sort_key(item: dict[str, Any]) -> tuple[object, ...]:
    rule = item.get("rule_id") or item.get("rule") or ""
    path = item.get("path") or ""
    line = item.get("line")
    col = item.get("col") or item.get("column")
    sev = item.get("severity") or ""
    msg = item.get("message") or item.get("title") or ""
    return (
        str(rule),
        str(path),
        int(line) if isinstance(line, int) else 0,
        int(col) if isinstance(col, int) else 0,
        str(sev),
        str(msg),
    )


def _audit_check_sort_key(item: dict[str, Any]) -> tuple[object, ...]:
    pack = item.get("pack") or ""
    key = item.get("key") or item.get("id") or ""
    title = item.get("title") or ""
    status = item.get("status") or ""
    return (str(pack), str(key), str(status), str(title))


def _sorted_dict_items(items: object, key_fn) -> list[dict[str, Any]]:
    if not isinstance(items, list):
        return []
    out: list[dict[str, Any]] = []
    for x in items:
        if isinstance(x, dict):
            out.append(x)
    out.sort(key=key_fn)
    return out


def _audit_sorted_payload(payload: dict[str, Any]) -> dict[str, Any]:
    out = dict(payload)

    if "findings" in out:
        out["findings"] = _sorted_dict_items(out.get("findings"), _audit_finding_sort_key)

    if "checks" in out:
        out["checks"] = _sorted_dict_items(out.get("checks"), _audit_check_sort_key)

    projects = out.get("projects")
    if isinstance(projects, list):
        proj_dicts: list[dict[str, Any]] = [x for x in projects if isinstance(x, dict)]
        proj_dicts.sort(key=lambda d: (str(d.get("name") or ""), str(d.get("root") or "")))
        out["projects"] = proj_dicts

    return out


def _to_sarif(payload: dict[str, Any]) -> dict[str, Any]:
    payload = _audit_sorted_payload(payload)

    def _sarif_uri(path: str) -> str:
        normalized = path.replace("\\", "/")
        while normalized.startswith("./"):
            normalized = normalized[2:]
        if re.match(r"^[A-Za-z]:/", normalized):
            normalized = normalized[3:]
        normalized = normalized.lstrip("/")
        return normalized or "."

    rules: dict[str, dict[str, Any]] = {}
    results: list[dict[str, Any]] = []
    for item in payload["findings"]:
        rid = str(
            item.get("rule_id")
            or f"{item.get('check', 'repo_audit')}/{item.get('code', 'unknown')}"
        )
        if rid not in rules:
            tags = item.get("rule_tags", [])
            if not isinstance(tags, list):
                tags = []
            rules[rid] = {
                "id": rid,
                "name": str(item.get("rule_title") or rid),
                "shortDescription": {
                    "text": str(item.get("rule_title") or item.get("message", rid))
                },
                "help": {"text": str(item.get("rule_description") or item.get("remediation", ""))},
                "properties": {"tags": tags, "pack": item.get("pack", "core")},
            }
        results.append(
            {
                "ruleId": rid,
                "level": (
                    "error"
                    if item["severity"] == "error"
                    else "warning"
                    if item["severity"] == "warn"
                    else "note"
                ),
                "message": {"text": item["message"]},
                "properties": {
                    "pack": item.get("pack", "core"),
                    "fixable": coerce_bool(item.get("fixable", False), default=False),
                    "suppression_status": item.get("suppression_status"),
                    "suppression_reason": item.get("suppression_reason"),
                },
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": _sarif_uri(str(item.get("path") or "."))},
                            "region": {
                                "startLine": item.get("line", 1),
                                "startColumn": item.get("column", 1),
                            },
                        }
                    }
                ],
            }
        )
    rules_list = [rules[key] for key in sorted(rules)]
    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {"driver": {"name": "sdetkit", "rules": rules_list}},
                "results": results,
            }
        ],
    }


def _generate_sbom(root: Path) -> dict[str, Any]:
    components: list[dict[str, str]] = []
    pyproject = root / "pyproject.toml"
    if pyproject.exists():
        text = pyproject.read_text(encoding="utf-8", errors="ignore")
        for dep in re.findall(r"[\"\']([A-Za-z0-9_.-]+)(?:[^\"\']*)[\"\']", text):
            if dep.lower() in {"project", "dependencies", "name", "x"}:
                continue
            components.append({"type": "library", "name": dep, "purl": f"pkg:pypi/{dep}"})
    package_json = root / "package.json"
    if package_json.exists():
        try:
            pj = json.loads(package_json.read_text(encoding="utf-8"))
        except ValueError:
            pj = {}
        deps = pj.get("dependencies", {})
        if isinstance(deps, dict):
            for name in sorted(deps):
                components.append({"type": "library", "name": name, "purl": f"pkg:npm/{name}"})

    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "metadata": {"component": {"type": "application", "name": root.name}},
        "components": components,
    }


def _render(payload: dict[str, Any], fmt: str) -> str:
    if fmt == "json":
        return json.dumps(payload, ensure_ascii=True, sort_keys=True, indent=2) + "\n"
    if fmt == "sarif":
        return json.dumps(_to_sarif(payload), ensure_ascii=True, sort_keys=True, indent=2) + "\n"
    if fmt == "md":
        lines = [
            "# sdetkit repo check report",
            "",
            f"- root: `{payload['root']}`",
            f"- score: {payload['summary']['score']}",
            f"- findings: {payload['summary']['findings']}",
            "",
            "## Findings",
        ]
        for item in payload["findings"]:
            lines.append(
                f"- `{item['severity']}` `{item['check']}` `{item['path']}:{item['line']}:{item['column']}` - {item['message']}"
            )
        return "\n".join(lines) + "\n"

    lines = [
        f"repo: {payload['root']}",
        f"score: {payload['summary']['score']}",
        f"findings: {payload['summary']['findings']}",
    ]
    for item in payload["findings"]:
        lines.append(
            f"[{item['severity']}] {item['path']}:{item['line']}:{item['column']} {item['check']}/{item['code']} {item['message']}"
        )
    return "\n".join(lines) + "\n"


def _needs_fail(findings: list[Finding], fail_on: str | None, min_score: int | None) -> bool:
    if min_score is not None and _score(findings) < min_score:
        return True
    if fail_on is None:
        return bool(findings)
    threshold = _severity_rank(fail_on)
    return any(_severity_rank(f.severity) >= threshold for f in findings)


def _render_repo_audit(payload: dict[str, Any], fmt: str) -> str:
    payload = _audit_sorted_payload(payload)
    if fmt == "json":
        return json.dumps(payload, ensure_ascii=True, sort_keys=True, indent=2) + "\n"
    if fmt == "sarif":
        sarif_payload = {
            "findings": payload.get("findings", []),
        }
        return (
            json.dumps(_to_sarif(sarif_payload), ensure_ascii=True, sort_keys=True, indent=2) + "\n"
        )

    lines = [
        f"Repo audit: {payload['root']}",
        (
            "Result: PASS"
            if payload["summary"]["ok"]
            else f"Result: FAIL ({payload['summary']['failed']} checks failed)"
        ),
        (f"Checks: {payload['summary']['passed']}/{payload['summary']['checks']} passed"),
        (
            "Findings: "
            f"{payload['summary']['findings']} (warn={payload['summary']['counts']['warn']}, "
            f"error={payload['summary']['counts']['error']})"
        ),
        "",
    ]
    policy_summary = payload.get("summary", {}).get("policy")
    if isinstance(policy_summary, dict):
        lines.extend(
            [
                "Suppression summary:",
                f"  - total findings: {policy_summary.get('total_findings', 0)}",
                f"  - suppressed by baseline: {policy_summary.get('suppressed_by_baseline', 0)}",
                f"  - suppressed by policy: {policy_summary.get('suppressed_by_policy', 0)}",
                f"  - suppressed active allowlist: {policy_summary.get('suppressed_active', 0)}",
                f"  - expired allowlist matches: {policy_summary.get('suppressed_expired', 0)}",
                f"  - actionable: {policy_summary.get('actionable', payload['summary']['findings'])}",
                "",
            ]
        )
    for item in payload["checks"]:
        icon = "PASS" if item["status"] == "pass" else "FAIL"
        lines.append(f"[{icon}] {item['title']} ({item['key']})")
        for detail in item["details"]:
            lines.append(f"  - {detail}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _render_repo_audit_aggregate(payload: dict[str, Any], fmt: str) -> str:
    if fmt == "json":
        return json.dumps(payload, ensure_ascii=True, sort_keys=True, indent=2) + "\n"
    if fmt == "sarif":
        runs: list[dict[str, Any]] = []
        for item in payload.get("projects", []):
            if not isinstance(item, dict):
                continue
            doc = _to_sarif({"findings": item.get("run_record", {}).get("findings", [])})
            run = dict(doc["runs"][0])
            run["automationDetails"] = {"id": str(item.get("name", "unknown"))}
            runs.append(run)
        return (
            json.dumps(
                {
                    "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
                    "runs": runs,
                    "version": "2.1.0",
                },
                ensure_ascii=True,
                sort_keys=True,
                indent=2,
            )
            + "\n"
        )

    lines = [f"Repo aggregate audit: {payload.get('root', '.')}", ""]
    for item in payload.get("projects", []):
        if not isinstance(item, dict):
            continue
        summary = item.get("summary", {})
        lines.extend(
            [
                f"Project: {item.get('name')} ({item.get('root')})",
                f"  Findings: {summary.get('findings', 0)}",
                f"  Counts: warn={summary.get('counts', {}).get('warn', 0)} error={summary.get('counts', {}).get('error', 0)}",
                "",
            ]
        )
    totals = payload.get("totals", {})
    lines.append(
        f"Totals: findings={totals.get('findings', 0)} warn={totals.get('counts', {}).get('warn', 0)} error={totals.get('counts', {}).get('error', 0)}"
    )
    return "\n".join(lines).rstrip() + "\n"


def _needs_fail_repo_audit(findings: list[dict[str, Any]], fail_on: str) -> bool:
    if fail_on == "none":
        return False
    if fail_on == "error":
        return any(str(item.get("severity")) == "error" for item in findings)
    return any(
        _severity_rank(str(item.get("severity", "error"))) >= _severity_rank("warn")
        for item in findings
    )


def _aggregate_totals(project_runs: list[dict[str, Any]]) -> dict[str, Any]:
    counts = {"info": 0, "warn": 0, "error": 0}
    total_findings = 0
    total_actionable = 0
    for item in project_runs:
        summary = item.get("summary", {}) if isinstance(item, dict) else {}
        total_findings += int(summary.get("findings", 0))
        policy = summary.get("policy", {}) if isinstance(summary, dict) else {}
        total_actionable += int(policy.get("actionable", summary.get("findings", 0)))
        sev = summary.get("counts", {}) if isinstance(summary, dict) else {}
        for key in counts:
            counts[key] += int(sev.get(key, 0))
    return {
        "counts": {k: counts[k] for k in sorted(counts)},
        "findings": total_findings,
        "actionable": total_actionable,
    }


def _to_posix_relpath(path: str) -> str:
    normalized = str(path).replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized.lstrip("/") or "."


def _to_ide_diagnostics(findings: list[dict[str, Any]]) -> dict[str, Any]:
    diagnostics: list[dict[str, Any]] = []
    for item in findings:
        row: dict[str, Any] = {
            "path": _to_posix_relpath(str(item.get("path", "."))),
            "line": int(item.get("line") or 1),
            "severity": str(item.get("severity", "error")),
            "code": _repo_rule_id(item),
            "message": str(item.get("message", "")),
            "fixable": coerce_bool(item.get("fixable", False), default=False),
        }
        col = item.get("column")
        if isinstance(col, int) and col > 0:
            row["col"] = col
        diagnostics.append(row)
    diagnostics.sort(
        key=lambda x: (
            str(x.get("path", "")),
            int(x.get("line", 1)),
            int(x.get("col", 0)),
            str(x.get("code", "")),
            str(x.get("message", "")),
        )
    )
    return {"schema_version": "sdetkit.ide.diagnostics.v1", "diagnostics": diagnostics}
