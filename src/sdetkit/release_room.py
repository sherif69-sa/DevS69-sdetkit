from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from typing import Any

from .adaptive_memory import _history_payload, explain_path, init_db
from .boost import build_scan
from .index import inspect_index
from .intelligence.review import run_review
from .repo import _report_payload, run_checks
from .risk_hygiene import classify_risks
from .security import safe_path
from .verdict import NOT_RUN, build_verdict, combine_verdicts, normalize_decision

SCHEMA_VERSION = "sdetkit.release_room.plan.v1"


def _call(name: str, fn):
    try:
        return {"ok": True, "payload": fn(), "error": ""}
    except Exception as exc:  # pragma: no cover - defensive degradation
        return {"ok": False, "payload": {}, "error": f"{type(exc).__name__}: {exc}"}


def _repo_check_payload(root: Path) -> dict:
    """The `sdetkit repo check` report (default profile, whole tree, no baseline)."""
    findings = run_checks(
        root, profile="default", changed_only=False, diff_base="origin/main", baseline=[]
    )
    return _report_payload(root, findings, profile="default", policy_text=None)


def _head(root: Path) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            check=False,
            text=True,
            capture_output=True,
        )
    except OSError:
        return ""
    return proc.stdout.strip() if proc.returncode == 0 else ""


def build_plan(
    root: Path, *, deep: bool, learn: bool, db: str, max_lines: int, evidence_dir: str
) -> dict[str, object]:
    resolved = root.resolve()
    idx = _call("index", lambda: inspect_index(resolved))
    boost = _call(
        "boost",
        lambda: build_scan(
            resolved,
            minutes=5,
            max_lines=max_lines,
            deep=deep,
            learn=learn,
            db=db,
            index_out="build/sdetkit-index",
            evidence_dir="",
        ),
    )

    def _review_payload():
        rc, payload, _, _ = run_review(
            target=resolved,
            out_dir=Path(".sdetkit/review/release-room"),
            workspace_root=Path(".sdetkit/workspace"),
            profile="release",
            no_workspace=True,
            work_id="",
            work_context={},
            adaptive_mode=True,
            adaptive_deep=deep,
            adaptive_learn=learn,
            adaptive_db=Path(db),
            adaptive_evidence_dir=None,
        )
        return {"rc": rc, "operator": payload.get("operator_summary", {})}

    review = _call("review", _review_payload)
    mem_hist = _call("memory_history", lambda: _history_payload(Path(db)))
    mem_exp = _call("memory_explain", lambda: explain_path(Path(db), "."))
    repo = _call("repo_check", lambda: _repo_check_payload(resolved))

    patch_candidates = []
    if boost["ok"]:
        for item in boost["payload"].get("patch_candidates", [])[:5]:
            patch_candidates.append(
                {
                    "title": item.get("title", "boost candidate"),
                    "priority": item.get("priority", 5),
                    "reason": item.get("reason", "boost signal"),
                    "files": item.get("files", []),
                    "expected_validation": item.get("expected_validation", "python -m pytest -q"),
                    "source_signals": ["boost"],
                }
            )
    if review["ok"]:
        for item in review["payload"].get("operator", {}).get("patch_candidates", [])[:5]:
            patch_candidates.append(
                {
                    "title": item.get("title", "review candidate"),
                    "priority": item.get("priority", 5),
                    "reason": item.get("reason", "adaptive review signal"),
                    "files": item.get("files", []),
                    "expected_validation": item.get("expected_validation", "python -m pytest -q"),
                    "source_signals": ["adaptive-review"],
                }
            )

    patch_candidates = sorted(
        patch_candidates, key=lambda x: (-int(x.get("priority", 0)), str(x.get("title", "")))
    )[:6]
    severe = any(
        r.get("severity") in {"major", "severe", "critical"}
        for r in boost.get("payload", {}).get("top_risks", [])
    )
    repo_findings = len(repo.get("payload", {}).get("findings", [])) if repo["ok"] else 1
    boost_score = int(boost.get("payload", {}).get("score", 0)) if boost["ok"] else 0

    if not idx["ok"] or not boost["ok"] or not review["ok"]:
        decision = "NO-SHIP"
    elif repo_findings == 0 and not severe and boost_score >= 85:
        decision = "SHIP"
    elif patch_candidates:
        decision = "REVIEW"
    else:
        decision = "NO-SHIP"

    present = sum(1 for x in (idx, boost, review, mem_hist, mem_exp, repo) if x["ok"])
    confidence = "high" if present == 6 else ("normal" if present >= 5 else "degraded")

    validation = [
        "python -m pytest -q tests/test_release_room_plan.py",
        "python -m ruff check src tests",
        "python -m ruff format --check src tests",
        "python -m sdetkit repo check --format json --force",
        "NO_MKDOCS_2_WARNING=1 python -m mkdocs build --strict",
    ]
    if patch_candidates:
        validation.append(
            str(patch_candidates[0].get("expected_validation", "python -m pytest -q"))
        )

    raw_top_risks = boost.get("payload", {}).get("top_risks", [])
    hygiene = classify_risks(resolved, raw_top_risks if isinstance(raw_top_risks, list) else [])
    payload = {
        "schema_version": SCHEMA_VERSION,
        "tool": "sdetkit release-room plan",
        "root": resolved.as_posix(),
        "decision": decision,
        "verdict": build_verdict(
            source="release-room",
            decision=decision,
            reasons=[f"confidence: {confidence}", f"repo findings: {repo_findings}"],
        ),
        "confidence": confidence,
        "summary": "Deterministic local release-room execution planner.",
        "budget": {"max_lines": max_lines, "deep": bool(deep), "learn": bool(learn)},
        "signals": {
            "index": idx,
            "boost": boost,
            "adaptive_review": review,
            "memory_history": mem_hist,
            "memory_explain": mem_exp,
            "repo_check": repo,
        },
        "release_decision": {
            "head": _head(resolved),
            "repo_findings": repo_findings,
            "boost_score": boost_score,
        },
        "top_risks": hygiene["source_risks"][:3],
        "recurring_risks": mem_exp.get("payload", {}).get("recurring_hotspots", [])[:5]
        if mem_exp["ok"]
        else [],
        "patch_candidates": patch_candidates,
        "recommended_fixes": boost.get("payload", {}).get("recommended_fixes", [])[:5]
        if boost["ok"]
        else [],
        "validation_plan": validation,
        "evidence_files": [],
        "next_pr": {"title": "release-room-next-patch", "focus": patch_candidates[:3]},
        "operator_brief": "",
        "risk_hygiene_summary": hygiene["risk_hygiene_summary"],
        "source_risks": hygiene["source_risks"],
        "generated_artifact_risks": hygiene["generated_artifact_risks"],
        "suppressed_risks": hygiene["suppressed_risks"],
        "suppression_reasons": hygiene["suppression_reasons"],
        "workspace_noise_detected": hygiene["workspace_noise_detected"],
        "diagnostics": [
            x
            for x in [
                idx["error"],
                boost["error"],
                review["error"],
                mem_hist["error"],
                mem_exp["error"],
                repo["error"],
            ]
            if x
        ],
    }
    payload["repo_path"] = str(root)
    payload["source_status"] = {
        name: {
            "available": isinstance(signal.get("payload"), dict) and bool(signal.get("payload")),
            "rc": signal.get("rc"),
        }
        for name, signal in payload.get("signals", {}).items()
        if isinstance(signal, dict)
    }
    payload["validation_commands"] = list(payload.get("validation_plan", []))
    payload["evidence_paths"] = list(payload.get("evidence_files", []))
    payload["next_pr_recommendation"] = payload.get("next_pr", {})
    payload["operator_brief"] = render_text(payload, max_lines=max_lines)
    return payload


def render_text(payload: dict[str, object], *, max_lines: int) -> str:
    rd = payload.get("release_decision", {})
    lines = [
        f"Decision: {payload.get('decision')}",
        f"Confidence: {payload.get('confidence')}",
        f"HEAD: {rd.get('head', '') or 'unavailable'}",
        "Top risks:",
    ]
    for risk in payload.get("top_risks", [])[:3]:
        lines.append(
            f"- {risk.get('severity', '?')}: {risk.get('title', 'risk')} ({risk.get('file', 'repo')})"
        )
    lines.append("Top patch candidates:")
    for cand in payload.get("patch_candidates", [])[:3]:
        lines.append(
            f"- P{cand.get('priority', 5)} {cand.get('title')} files={','.join(cand.get('files', [])[:3])}"
        )
    lines.append("Next PR: release-room-next-patch")
    lines.append("Validation commands:")
    for cmd in payload.get("validation_plan", []):
        lines.append(f"- {cmd}")
    lines.append(
        "Evidence files: release-room-plan.json, release-room-plan.txt, index.json, boost-v2.json, adaptive-review.json, memory-history.json, memory-explain.json, repo-check.json"
    )
    return "\n".join(lines[: max(1, max_lines)])


DOSSIER_SCHEMA_VERSION = "sdetkit.release_dossier.v1"

# A dimension SDETKit did not measure says so. The dossier never fills a gap with a
# plausible-looking number, a certification or a sign-off nobody gave.
NOT_MEASURED = "not_measured"
COMPLIANCE_NOTE = (
    "Not assessed: SDETKit does not audit or certify compliance with any standard. "
    "This dossier records only the checks it ran."
)
SIGN_OFF_NOTE = (
    "SDETKit records evidence; it does not approve releases. "
    "A person must review this dossier and sign off."
)


def _quarantine_summary(root: Path) -> dict[str, Any]:
    """Counts from the repository's quarantine manifest (all zero when it has none)."""
    from .flake_hunter import list_quarantine

    listing = list_quarantine(root)
    return {
        "active_flakes": int(listing.get("active_count", 0)),
        "expired_flakes": int(listing.get("expired_count", 0)),
        "graduated_flakes": int(listing.get("graduated_count", 0)),
    }


def _project_checks(radar: Mapping[str, Any]) -> dict[str, Any]:
    """The project's own checks (`gate fast`) as the radar ran them; NOT_RUN when it did not."""

    gate = radar.get("gate_fast")
    if not isinstance(gate, Mapping):
        return {
            "decision": NOT_RUN,
            "reasons": ["the radar did not run the project's own checks"],
            "next_action": "sdetkit gate fast",
        }
    return {
        "decision": str(gate.get("decision") or NOT_RUN),
        "reasons": [str(reason) for reason in gate.get("reasons") or []],
        "next_action": str(gate.get("next_action") or ""),
    }


def _dossier_verdict(radar: Mapping[str, Any], checks: Mapping[str, Any]) -> dict[str, Any]:
    """The radar's verdict record, never milder than the project's own checks."""

    record = radar.get("verdict_record")
    if not isinstance(record, Mapping):
        record = build_verdict(source="cockpit", decision=radar.get("verdict", NOT_RUN))
    gate = build_verdict(source="gate fast", decision=checks["decision"])
    worst = combine_verdicts("release-room", [record, gate])["decision"]
    if worst == normalize_decision(record.get("decision")):
        return {**record, "source": "release-room"}
    return build_verdict(
        source="release-room",
        decision=worst,
        reasons=[
            *record.get("reasons", []),
            f"gate fast: {checks['decision']}",
            *checks["reasons"],
        ],
        next_action=checks["next_action"] or str(record.get("next_action") or ""),
        evidence={"gate_fast": str(checks["decision"])},
    )


def _checks_line(checks: Mapping[str, Any]) -> str:
    reasons = "; ".join(str(reason) for reason in checks.get("reasons") or [])
    return reasons or "lint, types and tests (`sdetkit gate fast`)"


def build_release_dossier(
    root: Path, *, title: str = "SDETKit Executive Release Dossier"
) -> dict[str, Any]:
    from .cockpit import run_radar_checks
    from .lockfiles import audit_provenance

    resolved_root = root.resolve()
    radar = run_radar_checks(resolved_root, scan=False)
    prov = audit_provenance(resolved_root, policy="permissive")

    ws = radar.get("workspace", {})
    doc = radar.get("doctor", {})
    sec = radar.get("security", {})
    mut = radar.get("mutation", {})
    trend = radar.get("trend", {})
    remed = radar.get("remediation", {})

    tree_digest = str(prov.get("dependency_tree_digest") or "")
    mutation_score = mut.get("score")
    checks = _project_checks(radar)
    verdict_record = _dossier_verdict(radar, checks)

    return {
        "schema_version": DOSSIER_SCHEMA_VERSION,
        "title": title,
        "generated_at": datetime.now(UTC).isoformat(),
        "repository": ws.get("repo_name", resolved_root.name),
        "branch": ws.get("branch", ""),
        "commit": ws.get("commit", "")[:8],
        "verdict": verdict_record["decision"],
        "verdict_record": verdict_record,
        "readiness_score": radar.get("score", "N/A"),
        "score_value": radar.get("score_value"),
        "recommendation": (
            radar.get("recommendation", "")
            if verdict_record["decision"] == normalize_decision(radar.get("verdict"))
            else verdict_record["next_action"]
        ),
        "compliance": {
            "standard": None,
            "status": "NOT_ASSESSED",
            "digest": tree_digest[:16] or None,
            "note": COMPLIANCE_NOTE,
        },
        "dimensions": {
            "project_checks": checks,
            "doctor": {
                "score": doc.get("score"),
                "status": doc.get("status", "not_run"),
            },
            "security": {
                "scanned": bool(sec.get("scanned", False)),
                "clean": sec.get("clean"),
                "findings_count": sec.get("findings_count"),
            },
            "remediation": {
                "clean_tree": remed.get("clean_tree"),
                "safe_to_auto_fix": remed.get("safe_to_auto_fix", False),
                "classification": remed.get("classification", "unknown"),
            },
            "mutation": {
                "status": NOT_MEASURED if mutation_score is None else "measured",
                "score": mutation_score,
                "mutants_tested": mut.get("mutants_tested"),
            },
            "reliability_trend": {
                "rvi": trend.get("rvi_score"),
                "trajectory": trend.get("direction"),
                "snapshots_evaluated": trend.get("snapshots_count"),
            },
            "provenance": {
                "verdict": prov.get("verdict", "NOT_RUN"),
                "total_packages": prov.get("total_packages", 0),
                "unpinned_count": prov.get("unpinned_count", 0),
                "license_summary": prov.get("license_summary", {}),
                "tree_digest": tree_digest,
            },
            "quarantine": _quarantine_summary(resolved_root),
            "blast_radius": {
                "status": NOT_MEASURED,
                "risk_tier": None,
                "fan_out_score": None,
                "impacted_tests": None,
            },
            "sharding": {
                "status": NOT_MEASURED,
                "workers": None,
                "sharding_efficiency": None,
                "subtree_cache_hit_rate": None,
            },
            "polyglot": {
                "supported_languages": ["python", "go", "javascript", "java"],
                "active_matrix": ws.get("surfaces", []),
            },
        },
        # Kept for schema compatibility; SDETKit never signs off on its own behalf.
        "audit_sign_offs": [],
        "sign_off": {"status": "PENDING_HUMAN_REVIEW", "note": SIGN_OFF_NOTE},
    }


def _shown(value: object, suffix: str = "") -> str:
    """Render a dossier value, or `not measured` when SDETKit has no value for it."""
    if value is None or value == "":
        return "not measured"
    return f"{value}{suffix}"


def _security_cells(sec: Mapping[str, Any]) -> tuple[str, str]:
    """The security dimension as (metric, status) for the Markdown and HTML tables."""
    if not sec.get("scanned"):
        return "not scanned", "not_scanned"
    if sec.get("clean") is None:
        return "scan did not run", "not_run"
    return f"{sec.get('findings_count', 0)} findings", "clean" if sec.get("clean") else "flagged"


def _quarantine_metric(quarantine: Mapping[str, Any]) -> str:
    return (
        f"{quarantine.get('active_flakes', 0)} active, "
        f"{quarantine.get('expired_flakes', 0)} expired, "
        f"{quarantine.get('graduated_flakes', 0)} graduated"
    )


def render_release_dossier_markdown(dossier: Mapping[str, Any]) -> str:
    title = dossier.get("title", "SDETKit Executive Release Dossier")
    verdict = dossier.get("verdict", "UNKNOWN")
    score = dossier.get("readiness_score", "N/A")
    commit = dossier.get("commit", "HEAD")
    branch = dossier.get("branch", "")
    rec = dossier.get("recommendation", "")
    comp = dossier.get("compliance", {})
    sign_off = dossier.get("sign_off", {})
    dims = dossier.get("dimensions", {})
    doc = dims.get("doctor", {})
    sec = dims.get("security", {})
    remed = dims.get("remediation", {})
    mut = dims.get("mutation", {})
    trend = dims.get("reliability_trend", {})
    prov = dims.get("provenance", {})
    quarantine = dims.get("quarantine", {})
    blast = dims.get("blast_radius", {})
    sharding = dims.get("sharding", {})
    checks = dims.get("project_checks", {})
    sec_metric, sec_status = _security_cells(sec)

    lines = [
        f"# {title}",
        "",
        (
            f"**Verdict:** `{verdict}` | **Readiness Score:** `{score}` | "
            f"**Commit:** `{commit}` | **Branch:** `{branch}`"
        ),
        "",
        f"> {rec}",
        "",
        "### Quality Radar Dimension Summary",
        "",
        "| Subsystem | Metric | Status | Evaluation |",
        "|:---|:---:|:---:|:---|",
        f"| **Project Checks** | gate fast | `{checks.get('decision', NOT_RUN)}` | {_checks_line(checks).replace('|', '/')} |",
        f"| **Doctor Health** | {_shown(doc.get('score'))} | `{doc.get('status', 'not_run')}` | Repository and environment health (`sdetkit doctor`) |",
        f"| **Security Gate** | {sec_metric} | `{sec_status}` | Secret scan & execution boundaries |",
        f"| **Working Tree & Fix** | {remed.get('classification', 'unknown')} | `{'clean' if remed.get('clean_tree') else 'drift'}` | Remediation & mechanical drift |",
        f"| **AST Mutation** | {_shown(mut.get('score'))} | `{mut.get('status', NOT_MEASURED)}` | Assertion thoroughness |",
        f"| **Reliability Velocity (RVI)** | {_shown(trend.get('rvi'))} | `{trend.get('trajectory') or NOT_MEASURED}` | Telemetry snapshots: {_shown(trend.get('snapshots_evaluated'))} |",
        f"| **Supply-Chain Provenance** | {prov.get('total_packages', 0)} pins | `{prov.get('verdict', 'NOT_RUN')}` | Dependency tree SHA256: `{_shown(prov.get('tree_digest', '')[:12])}` |",
        f"| **Flake Quarantine** | {_quarantine_metric(quarantine)} | `{'clean' if not quarantine.get('active_flakes') else 'quarantined'}` | Quarantine manifest |",
        f"| **Architectural Blast Radius** | {_shown(blast.get('risk_tier'))} | `{blast.get('status', NOT_MEASURED)}` | Impact isolation & test selection |",
        f"| **Test Sharding & Cache** | {_shown(sharding.get('sharding_efficiency'))} | `{sharding.get('status', NOT_MEASURED)}` | Duration-weighted load balancing |",
        "",
        "### Compliance and Sign-Off",
        f"- **Compliance:** `{comp.get('status', 'NOT_ASSESSED')}`. {comp.get('note', COMPLIANCE_NOTE)}",
        f"- **Dependency tree digest:** `{_shown(comp.get('digest'))}`",
        f"- **Sign-off:** `{sign_off.get('status', 'PENDING_HUMAN_REVIEW')}`. {sign_off.get('note', SIGN_OFF_NOTE)}",
    ]
    return "\n".join(lines).strip() + "\n"


def render_release_dossier_html(dossier: Mapping[str, Any]) -> str:
    title = str(dossier.get("title", "SDETKit Executive Release Dossier"))
    verdict = str(dossier.get("verdict", "UNKNOWN"))
    score = str(dossier.get("readiness_score", "N/A"))
    commit = str(dossier.get("commit", "HEAD"))
    branch = str(dossier.get("branch", ""))
    rec = str(dossier.get("recommendation", ""))
    comp = dossier.get("compliance", {})
    sign_off = dossier.get("sign_off", {})
    dims = dossier.get("dimensions", {})
    doc = dims.get("doctor", {})
    sec = dims.get("security", {})
    remed = dims.get("remediation", {})
    mut = dims.get("mutation", {})
    trend = dims.get("reliability_trend", {})
    prov = dims.get("provenance", {})
    quarantine = dims.get("quarantine", {})
    blast = dims.get("blast_radius", {})
    sharding = dims.get("sharding", {})
    checks = dims.get("project_checks", {})
    sec_metric, sec_status = _security_cells(sec)
    mutants = mut.get("mutants_tested")
    mutation_sub = (
        f"{mutants} mutants tested" if mutants is not None else "No mutation report recorded"
    )

    badge_class = (
        "badge-ship"
        if verdict == "SHIP"
        else "badge-review"
        if verdict == "REVIEW"
        else "badge-noship"
    )

    signoff_html = (
        f'<div class="signoff-item"><h4>Compliance</h4>'
        f"<p>{comp.get('status', 'NOT_ASSESSED')}</p>"
        f"<small>{comp.get('note', COMPLIANCE_NOTE)}</small></div>"
        f'<div class="signoff-item"><h4>Release sign-off</h4>'
        f"<p>{sign_off.get('status', 'PENDING_HUMAN_REVIEW')}</p>"
        f"<small>{sign_off.get('note', SIGN_OFF_NOTE)}</small></div>"
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
  :root {{
    --bg: #0f141c;
    --card-bg: #161e2e;
    --card-border: #233044;
    --text-primary: #e6edf3;
    --text-secondary: #8b949e;
    --accent-green: #2ea043;
    --accent-blue: #58a6ff;
    --accent-amber: #d29922;
    --accent-red: #f85149;
    --font-mono: ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, monospace;
    --font-sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
  }}
  @media (prefers-color-scheme: light) {{
    :root {{
      --bg: #f6f8fa;
      --card-bg: #ffffff;
      --card-border: #d0d7de;
      --text-primary: #1f2328;
      --text-secondary: #656d76;
    }}
  }}
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    background: var(--bg);
    color: var(--text-primary);
    font-family: var(--font-sans);
    line-height: 1.6;
    padding: 24px;
  }}
  .container {{ max-width: 1200px; margin: 0 auto; }}
  header {{
    border-bottom: 1px solid var(--card-border);
    padding-bottom: 20px;
    margin-bottom: 24px;
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 16px;
  }}
  .title-group h1 {{ font-size: 26px; font-weight: 700; letter-spacing: -0.5px; }}
  .title-group p {{ color: var(--text-secondary); font-size: 14px; margin-top: 4px; }}
  .badge {{
    padding: 6px 14px;
    border-radius: 9999px;
    font-size: 13px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.5px;
    display: inline-block;
  }}
  .badge-ship {{ background: rgba(46,160,67,0.15); color: var(--accent-green); border: 1px solid var(--accent-green); }}
  .badge-review {{ background: rgba(210,153,34,0.15); color: var(--accent-amber); border: 1px solid var(--accent-amber); }}
  .badge-noship {{ background: rgba(248,81,73,0.15); color: var(--accent-red); border: 1px solid var(--accent-red); }}
  .grid {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
    gap: 16px;
    margin-bottom: 24px;
  }}
  .card {{
    background: var(--card-bg);
    border: 1px solid var(--card-border);
    border-radius: 8px;
    padding: 20px;
    box-shadow: 0 1px 3px rgba(0,0,0,0.1);
  }}
  .card-label {{ font-size: 12px; font-weight: 600; color: var(--text-secondary); text-transform: uppercase; }}
  .card-val {{ font-size: 26px; font-weight: 700; margin: 8px 0; color: var(--text-primary); }}
  .card-sub {{ font-size: 13px; color: var(--text-secondary); }}
  section {{
    background: var(--card-bg);
    border: 1px solid var(--card-border);
    border-radius: 8px;
    padding: 24px;
    margin-bottom: 24px;
  }}
  section h2 {{ font-size: 18px; margin-bottom: 16px; border-bottom: 1px solid var(--card-border); padding-bottom: 8px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 14px; text-align: left; }}
  th, td {{ padding: 10px 14px; border-bottom: 1px solid var(--card-border); }}
  th {{ color: var(--text-secondary); font-size: 12px; text-transform: uppercase; }}
  .code {{ font-family: var(--font-mono); font-size: 12px; }}
  .signoff {{
    display: flex;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 16px;
    margin-top: 16px;
  }}
  .signoff-item {{
    flex: 1;
    min-width: 220px;
    border: 1px dashed var(--card-border);
    padding: 16px;
    border-radius: 6px;
  }}
  .signoff-item h4 {{ font-size: 13px; color: var(--text-secondary); text-transform: uppercase; }}
  .signoff-item p {{ font-size: 14px; font-weight: 600; margin-top: 4px; }}
  .signoff-item small {{ font-size: 11px; color: var(--text-secondary); }}
  @media print {{
    body {{ background: #ffffff; color: #000000; padding: 0; }}
    .card, section {{ border: 1px solid #ccc; box-shadow: none; break-inside: avoid; }}
    .badge {{ border: 1px solid #333; color: #000; }}
  }}
</style>
</head>
<body>
<div class="container">
  <header>
    <div class="title-group">
      <h1>{title}</h1>
      <p>Repository: <span class="code">{dossier.get("repository")}</span> &bull; Branch: <span class="code">{branch}</span> &bull; Commit: <span class="code">{commit}</span></p>
    </div>
    <span class="badge {badge_class}">{verdict} &bull; SCORE {score}</span>
  </header>

  <div class="grid">
    <div class="card">
      <div class="card-label">Gate Status</div>
      <div class="card-val">{verdict}</div>
      <div class="card-sub">{rec}</div>
    </div>
    <div class="card">
      <div class="card-label">Reliability Velocity (RVI)</div>
      <div class="card-val">{_shown(trend.get("rvi"))}</div>
      <div class="card-sub">Trajectory: {trend.get("trajectory") or NOT_MEASURED} &bull; snapshots: {_shown(trend.get("snapshots_evaluated"))}</div>
    </div>
    <div class="card">
      <div class="card-label">Assertion Mutation</div>
      <div class="card-val">{_shown(mut.get("score"))}</div>
      <div class="card-sub">{mutation_sub}</div>
    </div>
    <div class="card">
      <div class="card-label">Supply-Chain Provenance</div>
      <div class="card-val">{prov.get("total_packages", 0)} Pins</div>
      <div class="card-sub">In-toto digest: <span class="code">{prov.get("tree_digest", "")[:10]}...</span></div>
    </div>
  </div>

  <section>
    <h2>Quality Radar Subsystems</h2>
    <table>
      <thead>
        <tr>
          <th>Subsystem</th>
          <th>Metric</th>
          <th>Status</th>
          <th>Verification Details</th>
        </tr>
      </thead>
      <tbody>
        <tr>
          <td><strong>Project Checks</strong></td>
          <td>gate fast</td>
          <td><span class="code">{escape(str(checks.get("decision", NOT_RUN)))}</span></td>
          <td>{escape(_checks_line(checks))}</td>
        </tr>
        <tr>
          <td><strong>Doctor Health</strong></td>
          <td>{_shown(doc.get("score"))}</td>
          <td><span class="code">{doc.get("status", "not_run")}</span></td>
          <td>Repository and environment health (sdetkit doctor)</td>
        </tr>
        <tr>
          <td><strong>Security Gate</strong></td>
          <td>{sec_metric}</td>
          <td><span class="code">{sec_status}</span></td>
          <td>Secret scanning & execution boundaries</td>
        </tr>
        <tr>
          <td><strong>Working Tree Drift</strong></td>
          <td>{remed.get("classification", "unknown")}</td>
          <td><span class="code">{"clean" if remed.get("clean_tree") else "drift"}</span></td>
          <td>Remediation and mechanical drift detection</td>
        </tr>
        <tr>
          <td><strong>AST Mutation</strong></td>
          <td>{_shown(mut.get("score"))}</td>
          <td><span class="code">{mut.get("status", NOT_MEASURED)}</span></td>
          <td>AST assertion mutation thoroughness</td>
        </tr>
        <tr>
          <td><strong>Flake Quarantine</strong></td>
          <td>{_quarantine_metric(quarantine)}</td>
          <td><span class="code">{"clean" if not quarantine.get("active_flakes") else "quarantined"}</span></td>
          <td>Quarantine manifest</td>
        </tr>
        <tr>
          <td><strong>Architectural Blast Radius</strong></td>
          <td>{_shown(blast.get("risk_tier"))}</td>
          <td><span class="code">{blast.get("status", NOT_MEASURED)}</span></td>
          <td>Dependency graph fan-out & scoped test impact</td>
        </tr>
        <tr>
          <td><strong>Duration-Weighted Sharding</strong></td>
          <td>{_shown(sharding.get("sharding_efficiency"))}</td>
          <td><span class="code">{sharding.get("status", NOT_MEASURED)}</span></td>
          <td>Subtree AST caching & parallel test balancing</td>
        </tr>
      </tbody>
    </table>
  </section>

  <section>
    <h2>Compliance and Sign-Off</h2>
    <p style="font-size: 13px; color: var(--text-secondary); margin-bottom: 12px;">
      Dependency tree digest: <span class="code">{_shown(comp.get("digest"))}</span>
    </p>
    <div class="signoff">
      {signoff_html}
    </div>
  </section>
</div>
</body>
</html>
"""


def dossier_main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sdetkit release-room",
        description="Compile a release evidence dossier from the checks SDETKit runs (no compliance certification).",
    )
    parser.add_argument(
        "path",
        nargs="?",
        default=".",
        help="Repository root directory (default: .).",
    )
    parser.add_argument("--repo-root", default=None, help="Alias for repository path.")
    parser.add_argument(
        "--format",
        choices=["html", "json", "md", "text"],
        default="html",
        help="Output format.",
    )
    parser.add_argument(
        "--title",
        default="SDETKit Executive Release Dossier",
        help="Custom dossier title.",
    )
    parser.add_argument("--out", help="Path to write output file.")
    parser.add_argument("--html-out", help="Path to write standalone HTML report.")
    parser.add_argument("--json-out", help="Path to write JSON dossier.")
    parser.add_argument("--md-out", help="Path to write Markdown dossier.")
    parser.add_argument(
        "--step-summary",
        action="store_true",
        help="Append markdown report to GITHUB_STEP_SUMMARY.",
    )

    raw = list(argv) if argv is not None else sys.argv[1:]
    if raw and raw[0] in ("dossier", "report"):
        raw = raw[1:]
    args = parser.parse_args(raw)

    target_root = Path(args.repo_root or args.path).resolve()
    dossier = build_release_dossier(target_root, title=args.title)

    if args.format == "json":
        body = json.dumps(dossier, indent=2) + "\n"
    elif args.format in ("md", "text"):
        body = render_release_dossier_markdown(dossier)
    else:
        body = render_release_dossier_html(dossier)

    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(body, encoding="utf-8")

    if args.html_out:
        html_p = Path(args.html_out)
        html_p.parent.mkdir(parents=True, exist_ok=True)
        html_p.write_text(render_release_dossier_html(dossier), encoding="utf-8")

    if args.json_out:
        json_p = Path(args.json_out)
        json_p.parent.mkdir(parents=True, exist_ok=True)
        json_p.write_text(json.dumps(dossier, indent=2) + "\n", encoding="utf-8")

    if args.md_out:
        md_p = Path(args.md_out)
        md_p.parent.mkdir(parents=True, exist_ok=True)
        md_p.write_text(render_release_dossier_markdown(dossier), encoding="utf-8")

    if args.step_summary:
        summary_env = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary_env:
            try:
                with open(summary_env, "a", encoding="utf-8") as f:
                    f.write(render_release_dossier_markdown(dossier) + "\n")
            except OSError:
                # Silently ignore if GITHUB_STEP_SUMMARY is unwritable or invalid
                pass

    sys.stdout.write(body)
    return 0 if dossier.get("verdict") == "SHIP" else 1


def _plan_main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="sdetkit release-room plan")
    p.add_argument("path")
    p.add_argument("--deep", action="store_true")
    p.add_argument("--learn", action="store_true")
    p.add_argument("--db", default=".sdetkit/adaptive.db")
    p.add_argument("--max-lines", type=int, default=100)
    p.add_argument("--format", choices=["text", "operator-json"], default="text")
    p.add_argument("--evidence-dir", default="")
    ns = p.parse_args(list(argv) if argv is not None else None)
    init_db(Path(ns.db))
    payload = build_plan(
        Path(ns.path),
        deep=bool(ns.deep),
        learn=bool(ns.learn),
        db=str(ns.db),
        max_lines=int(ns.max_lines),
        evidence_dir=str(ns.evidence_dir),
    )
    if ns.evidence_dir:
        ed = safe_path(Path.cwd(), ns.evidence_dir, allow_absolute=True)
        ed.mkdir(parents=True, exist_ok=True)
        files = {
            "release-room-plan.json": json.dumps(payload, indent=2, sort_keys=True) + "\n",
            "release-room-plan.txt": render_text(payload, max_lines=int(ns.max_lines)) + "\n",
            "index.json": json.dumps(
                payload["signals"]["index"]["payload"], indent=2, sort_keys=True
            )
            + "\n",
            "boost-v2.json": json.dumps(
                payload["signals"]["boost"]["payload"], indent=2, sort_keys=True
            )
            + "\n",
            "adaptive-review.json": json.dumps(
                payload["signals"]["adaptive_review"]["payload"],
                indent=2,
                sort_keys=True,
            )
            + "\n",
            "memory-history.json": json.dumps(
                payload["signals"]["memory_history"]["payload"],
                indent=2,
                sort_keys=True,
            )
            + "\n",
            "memory-explain.json": json.dumps(
                payload["signals"]["memory_explain"]["payload"],
                indent=2,
                sort_keys=True,
            )
            + "\n",
        }
        if payload["signals"]["repo_check"]["ok"]:
            files["repo-check.json"] = (
                json.dumps(
                    payload["signals"]["repo_check"]["payload"],
                    indent=2,
                    sort_keys=True,
                )
                + "\n"
            )
        payload["evidence_files"] = []
        for name, body in files.items():
            out = safe_path(ed, name, allow_absolute=False)
            out.write_text(body, encoding="utf-8")
            payload["evidence_files"].append(out.as_posix())
    payload["evidence_paths"] = list(payload.get("evidence_files", []))
    if ns.format == "operator-json":
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(render_text(payload, max_lines=int(ns.max_lines)))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    raw = list(argv) if argv is not None else sys.argv[1:]
    if raw and raw[0] == "plan":
        return _plan_main(raw[1:])
    if raw and raw[0] == "dossier":
        return dossier_main(raw[1:])
    if raw and raw[0] in ("-h", "--help"):
        p = argparse.ArgumentParser(
            prog="sdetkit release-room",
            description="Release evidence dossier and operator planning.",
        )
        sub = p.add_subparsers(dest="cmd")
        sub.add_parser("plan", help="Build deterministic release-room operator plan")
        sub.add_parser(
            "dossier",
            help="Compile the release evidence dossier (HTML/Markdown/JSON)",
        )
        p.parse_args(raw)
        return 0
    return dossier_main(raw)


if __name__ == "__main__":
    raise SystemExit(main())
