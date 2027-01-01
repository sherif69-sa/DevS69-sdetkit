from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml


def test_release_docs_align_public_and_candidate_versions() -> None:
    repo_root = Path(__file__).resolve().parents[1]

    pyproject = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    project_version = str(pyproject["project"]["version"])
    delta = json.loads(
        (repo_root / "docs/contracts/current-product-delta.v1.json").read_text(encoding="utf-8")
    )
    released_version = str(delta["released_version"])
    candidate_version = str(delta["release_candidate_version"])

    assert project_version == candidate_version

    releasing = (repo_root / "docs/releasing.md").read_text(encoding="utf-8")
    assert f"Current baseline release: **v{released_version}**." in releasing

    hero_svg = (repo_root / "docs/assets/devs69-hero.svg").read_text(encoding="utf-8")
    assert f"v{released_version}" in hero_svg
    if candidate_version != released_version:
        assert f"v{candidate_version}" not in hero_svg


def test_copyable_guides_use_the_published_package_and_actions() -> None:
    docs = Path(__file__).resolve().parents[1] / "docs"
    released = json.loads(
        (docs / "contracts/current-product-delta.v1.json").read_text(encoding="utf-8")
    )["released_version"]
    for guide in (
        "adoption",
        "attack",
        "blank-repo-to-value-60-seconds",
        "example-adoption-flow",
        "faq",
        "flake-hunter",
        "integrations/gitlab-reference-pack",
        "integrations/jenkins-reference-pack",
        "quickstart-copy-paste",
        "recommended-ci-flow",
        "release-confidence",
        "why-sdetkit-for-teams",
    ):
        page = (docs / f"{guide}.md").read_text(encoding="utf-8")
        pins = re.findall(r"sdetkit==(\d+\.\d+\.\d+)", page)
        assert set(pins) == {released}, guide
    for guide in ("gate-action", "github-action", "recommended-ci-flow", "verify-change"):
        page = (docs / f"{guide}.md").read_text(encoding="utf-8")
        refs = re.findall(r"^ +- uses: sherif69-sa/DevS69-sdetkit[^@\s]*@(\S+)", page, re.M)
        assert set(refs) == {f"v{released}"}, guide
    assert f"rev: v{released}" in (docs / "ide-and-precommit.md").read_text(encoding="utf-8")


def test_released_commands_no_longer_require_a_development_install() -> None:
    docs = Path(__file__).resolve().parents[1] / "docs"
    for guide in (
        "attack",
        "cli",
        "exit-codes",
        "faq",
        "first-failure-triage",
        "flake-hunter",
        "ide-and-precommit",
        "lanes",
        "recommended-ci-flow",
        "roadmap/product-roadmap",
        "verdict-contract",
    ):
        page = (docs / f"{guide}.md").read_text(encoding="utf-8")
        assert "git+https://github.com/sherif69-sa/DevS69-sdetkit" not in page, guide
        assert "install.md" in page or "pip install sdetkit==" in page, guide


@pytest.mark.skipif(sys.platform == "win32", reason="the documented GitHub job runs on Ubuntu")
@pytest.mark.parametrize(
    ("code", "report", "accepted"),
    [
        (0, "# SDETKit attack: SHIP", True),
        (1, "# SDETKit attack: REVIEW", True),
        (1, "", False),
        (1, "# SDETKit attack: SHIP", False),
        (0, "error\n# SDETKit attack: SHIP", False),
        (2, "# SDETKit attack: NOT_RUN", False),
    ],
)
def test_documented_attack_step_requires_fresh_matching_evidence(
    tmp_path: Path, code: int, report: str, accepted: bool
) -> None:
    page = Path(__file__).resolve().parents[1] / "docs/recommended-ci-flow.md"
    workflows = re.findall(r"```yaml\n(.*?)```", page.read_text(encoding="utf-8"), re.S)
    jobs = [yaml.safe_load(block)["jobs"] for block in workflows]
    [job] = [group["attack"] for group in jobs if "attack" in group]
    step = job["steps"][-1]["run"]
    (tmp_path / "build").mkdir()
    (tmp_path / "build/attack.md").write_text("# SDETKit attack: SHIP\n", encoding="utf-8")
    result = subprocess.run(
        ["bash", "-e", "-c", 'python() { echo "$REPORT"; return "$CODE"; }\n' + step],
        cwd=tmp_path,
        env={**os.environ, "CODE": str(code), "REPORT": report, "GITHUB_STEP_SUMMARY": "summary"},
        capture_output=True,
        check=False,
        timeout=10,
    )
    assert (result.returncode == 0) == accepted, result.stderr
    assert (tmp_path / "summary").read_text(encoding="utf-8").strip() == report


def test_ci_template_guides_distinguish_exit_zero_from_ship() -> None:
    guides = Path(__file__).resolve().parents[1] / "docs" / "integrations"
    for name in ("gitlab", "jenkins"):
        text = (guides / f"{name}-reference-pack.md").read_text(encoding="utf-8")
        assert "exit 0 with `NOT_RUN`" in text
        assert "`verdict.decision`" in text
        assert "unless the gate passes" not in text
