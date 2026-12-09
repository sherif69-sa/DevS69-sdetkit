"""A copyleft dependency is a license risk (PRODUCT_PLAN.md 3.10, planted defect "disallowed
license").

The license table held 45 packages, every one permissive, so no pinned package could ever read
as a license risk: the planted defect could not be caught. It now knows well-known strong
copyleft (GPL) packages. LGPL packages are left out on purpose: the policy counts LGPL as
restricted, and listing psycopg2 or paramiko would block ordinary projects.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sdetkit import lockfiles

GPL_PACKAGES = ("PyQt5", "PyQt6", "mysql-connector-python", "gnureadline")


@pytest.mark.parametrize("name", GPL_PACKAGES)
def test_a_well_known_gpl_package_is_copyleft(name: str) -> None:
    assert lockfiles.classify_license(name) == "COPYLEFT_RESTRICTED"


@pytest.mark.parametrize("name", ["requests", "idna", "pyyaml", "attrs", "psycopg2", "paramiko"])
def test_permissive_and_lgpl_packages_do_not_read_as_a_risk(name: str) -> None:
    assert lockfiles.classify_license(name) != "COPYLEFT_RESTRICTED"


def test_the_audit_reports_a_pinned_gpl_package(tmp_path: Path) -> None:
    (tmp_path / "requirements.txt").write_text("idna==3.10\nPyQt5==5.15.10\n", encoding="utf-8")

    report = lockfiles.audit_provenance(tmp_path)

    [risk] = [v for v in report["violations"] if v["category"] == "LICENSE_RISK"]
    assert risk["severity"] == "HIGH"
    assert risk["package"] == "pyqt5"
    assert report["license_summary"]["copyleft_restricted"] == 1


def test_allowing_copyleft_lifts_the_risk(tmp_path: Path) -> None:
    (tmp_path / "requirements.txt").write_text("PyQt5==5.15.10\n", encoding="utf-8")

    report = lockfiles.audit_provenance(tmp_path, policy="allow-copyleft")

    assert [v for v in report["violations"] if v["category"] == "LICENSE_RISK"] == []
