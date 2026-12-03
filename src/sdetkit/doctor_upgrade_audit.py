"""The doctor check that reports dependency upgrade findings."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import upgrade_audit


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value]


def _check_upgrade_audit(
    root: Path,
    *,
    offline: bool,
    signals: list[str] | None = None,
    policies: list[str] | None = None,
    packages: list[str] | None = None,
    groups: list[str] | None = None,
    sources: list[str] | None = None,
    metadata_sources: list[str] | None = None,
    lanes: list[str] | None = None,
    queries: list[str] | None = None,
    impact_areas: list[str] | None = None,
    manifest_actions: list[str] | None = None,
    validation_commands: list[str] | None = None,
    repo_usage_tiers: list[str] | None = None,
    release_freshness: list[str] | None = None,
    used_in_repo_only: bool = False,
    outdated_only: bool = False,
    min_release_age_days: int | None = None,
    max_release_age_days: int | None = None,
    top: int | None = None,
) -> tuple[bool, str, list[dict[str, Any]], list[str], dict[str, Any]]:
    pyproject_path = root / "pyproject.toml"
    if not pyproject_path.exists():
        return (
            False,
            "pyproject.toml is missing for upgrade audit",
            [
                {
                    "type": "missing_file",
                    "message": "pyproject.toml is missing",
                    "path": "pyproject.toml",
                }
            ],
            ["Add pyproject.toml before running upgrade audit checks."],
            {},
        )

    requirement_paths = upgrade_audit._discover_requirement_files(root, include_lockfiles=False)
    dependencies = upgrade_audit._load_dependencies(pyproject_path, requirement_paths)
    if not dependencies:
        return (
            True,
            "no dependencies declared for upgrade audit",
            [],
            ["Add dependency manifests when you are ready to track package upgrades."],
            {
                "packages_audited": 0,
                "actionable_packages": 0,
                "priority_queue": [],
                "offline": offline,
            },
        )

    by_package: dict[str, list[upgrade_audit.Dependency]] = {}
    for dep in dependencies:
        by_package.setdefault(dep.name, []).append(dep)

    package_names = sorted(by_package)
    project_python_requires = upgrade_audit._load_project_python_requires(pyproject_path)
    repo_usage = upgrade_audit._collect_repo_usage(root, package_names)
    metadata_by_package = upgrade_audit._collect_package_metadata(
        package_names,
        timeout_s=5.0,
        cache_path=upgrade_audit.DEFAULT_CACHE_PATH,
        cache_ttl_hours=24.0,
        offline=offline,
        max_workers=4,
        project_python_requires=project_python_requires,
        include_prereleases=False,
    )

    reports: list[upgrade_audit.PackageReport] = []
    for package in package_names:
        metadata = metadata_by_package[package]
        reports.append(
            upgrade_audit._build_package_report(
                package,
                by_package[package],
                latest_version=metadata.latest_version,
                release_date=metadata.release_date,
                project_python_requires=project_python_requires,
                compatible_version=metadata.compatible_version,
                compatible_release_date=metadata.compatible_release_date,
                compatibility_status=metadata.compatibility_status,
                metadata_source=metadata.source,
                repo_usage_files=repo_usage.get(package, []),
            )
        )
    reports = upgrade_audit._sort_reports(reports)
    filtered_reports = upgrade_audit._filter_reports(
        reports,
        signals=signals,
        policies=policies,
        packages=packages,
        groups=groups,
        sources=sources,
        metadata_sources=metadata_sources,
        lanes=lanes,
        impact_areas=impact_areas,
        manifest_actions=manifest_actions,
        repo_usage_tiers=repo_usage_tiers,
        release_freshness=release_freshness,
        queries=queries,
        min_release_age_days=min_release_age_days,
        max_release_age_days=max_release_age_days,
        validation_commands=validation_commands,
        used_in_repo_only=used_in_repo_only,
        outdated_only=outdated_only,
        top=top,
    )
    actionable = [
        report for report in filtered_reports if upgrade_audit._is_actionable_upgrade(report)
    ]
    priority_source = actionable if actionable else filtered_reports
    priority_queue = upgrade_audit._priority_queue(priority_source, limit=3)

    has_high_risk = any(report.upgrade_signal in {"critical", "high"} for report in actionable)
    has_drift = any(report.alignment == "drift" for report in filtered_reports)
    ok = not has_high_risk and not has_drift

    summary_bits = [f"{len(actionable)} actionable package(s)"]
    if len(filtered_reports) != len(reports):
        summary_bits.append(f"focused view {len(filtered_reports)}/{len(reports)} package(s)")
    if priority_queue:
        top_item = priority_queue[0]
        top_name = str(top_item.get("name", "")).strip()
        top_signal = str(top_item.get("signal", "")).strip()
        top_action = str(top_item.get("manifest_action", "")).strip()
        if top_name:
            summary_label = "watchlist led by" if top_action == "none" else "top priority"
            summary_bits.append(
                f"{summary_label} {top_name} [{top_signal or 'watch'} / {top_action or 'review'}]"
            )
    summary = "upgrade audit found " + "; ".join(summary_bits)

    evidence: list[dict[str, Any]] = []
    for item in priority_queue:
        name = str(item.get("name", "")).strip()
        signal = str(item.get("signal", "")).strip()
        action = str(item.get("manifest_action", "")).strip()
        impact_area = str(item.get("impact_area", "")).strip()
        next_action = str(item.get("next_action", "")).strip()
        version = str(item.get("suggested_version", "")).strip()
        actionable_item = bool(action and action != "none")
        message = f"{name}: {signal or 'watch'} / {action or 'review'}"
        if version:
            message += f" -> {version}"
        if impact_area:
            message += f" [{impact_area}]"
        if next_action:
            message += f" - {next_action}"
        elif not actionable_item:
            message += " - no immediate manifest change required"
        evidence.append({"type": "upgrade_priority", "message": message, "path": "pyproject.toml"})

    fix = [
        "Run `python -m sdetkit intelligence upgrade-audit --format md --top 5` for the full ranked report."
    ]
    fix.extend(
        str(command)
        for item in priority_queue
        for command in _string_list(item.get("validation_commands", []))
    )
    deduped_fix: list[str] = []
    for fix_item in fix:
        if fix_item not in deduped_fix:
            deduped_fix.append(fix_item)

    meta = {
        "packages_audited": len(reports),
        "packages_in_scope": len(filtered_reports),
        "actionable_packages": len(actionable),
        "priority_queue": priority_queue,
        "lane_summary": upgrade_audit._lane_summary(filtered_reports),
        "risk_summary": upgrade_audit._risk_summary(filtered_reports),
        "impact_summary": upgrade_audit._impact_summary(filtered_reports),
        "repo_usage_summary": upgrade_audit._repo_usage_summary(filtered_reports),
        "hotspots": upgrade_audit._repo_hotspots(filtered_reports),
        "release_freshness_summary": upgrade_audit._release_freshness_summary(filtered_reports),
        "action_summary": upgrade_audit._action_summary(filtered_reports),
        "validation_summary": upgrade_audit._validation_summary(filtered_reports),
        "group_summary": upgrade_audit._group_summary(filtered_reports),
        "source_summary": upgrade_audit._source_summary(filtered_reports),
        "offline": offline,
        "requirements": [path.name for path in requirement_paths],
        "filters": {
            "signals": signals or [],
            "policies": policies or [],
            "packages": packages or [],
            "groups": groups or [],
            "sources": sources or [],
            "metadata_sources": metadata_sources or [],
            "lanes": lanes or [],
            "queries": queries or [],
            "impact_areas": impact_areas or [],
            "manifest_actions": manifest_actions or [],
            "validation_commands": validation_commands or [],
            "repo_usage_tiers": repo_usage_tiers or [],
            "release_freshness": release_freshness or [],
            "min_release_age": min_release_age_days,
            "max_release_age": max_release_age_days,
            "used_in_repo_only": used_in_repo_only,
            "outdated_only": outdated_only,
            "top": top,
        },
    }
    return ok, summary, evidence, deduped_fix[:5], meta
