"""`experimental provenance` reads Go, Rust and Java dependencies, not only Python, npm and go.sum.

- go.mod: each required module, against the known look-alike names.
- Cargo.lock: each registry crate, against the known look-alike names; Cargo.toml: a git
  dependency with no `rev` or `tag` follows a branch, so it is not pinned.
- pom.xml: each dependency; a version range, LATEST, RELEASE or a -SNAPSHOT is not pinned.

The look-alike names added are documented typosquats: rustdecimal, faster_log and async_println
on crates.io, and github.com/boltdb-go/bolt for Go.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sdetkit import lanes as lane
from sdetkit import lockfiles
from sdetkit.front_door import dependencies
from sdetkit.lockfiles import audit_provenance

# Built at run time, as in the planted-defect matrix.
GO_LOOK_ALIKE = "/".join(("github.com", "boltdb-go", "bolt"))
CRATE_LOOK_ALIKE = "".join(("rust", "decimal"))


def _write(root: Path, name: str, text: str) -> None:
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text, encoding="utf-8")


def _violations(root: Path) -> list[tuple[str, str, str]]:
    report = audit_provenance(root)
    return sorted((v["category"], v["package"], v["file"]) for v in report["violations"])


def test_go_mod_requires_are_read_and_a_look_alike_is_found(tmp_path: Path) -> None:
    _write(tmp_path, "go.mod", "module example.com/app\n\ngo 1.21\n\nrequire (\n"
           "\tgolang.org/x/text v0.14.0\n"
           f"\t{GO_LOOK_ALIKE} v1.3.1 // indirect\n)\n\nrequire github.com/google/uuid v1.6.0\n")  # fmt: skip

    assert _violations(tmp_path) == [("SUSPICIOUS_NAME", GO_LOOK_ALIKE, "go.mod")]
    names = {p["name"] for p in lockfiles._from_go_mod(tmp_path / "go.mod")}
    assert {"golang.org/x/text", "github.com/google/uuid", GO_LOOK_ALIKE} <= names
    assert "go.mod" in audit_provenance(tmp_path)["lockfiles_analyzed"]


def test_cargo_lock_crates_are_read_and_a_look_alike_is_found(tmp_path: Path) -> None:
    _write(tmp_path, "Cargo.lock", 'version = 3\n\n[[package]]\nname = "app"\nversion = "0.1.0"\n\n'
           f'[[package]]\nname = "{CRATE_LOOK_ALIKE}"\nversion = "1.23.1"\n'
           'source = "registry+https://github.com/rust-lang/crates.io-index"\nchecksum = "ab"\n')  # fmt: skip

    assert _violations(tmp_path) == [("SUSPICIOUS_NAME", CRATE_LOOK_ALIKE, "Cargo.lock")]
    packages = {p["name"]: p for p in lockfiles._from_cargo_lock(tmp_path / "Cargo.lock")}
    # The crate itself (no source) is the project, not a dependency.
    assert "app" not in packages and packages[CRATE_LOOK_ALIKE]["has_hash"] is True


def test_a_cargo_git_dependency_without_a_rev_or_tag_is_unpinned(tmp_path: Path) -> None:
    _write(tmp_path, "Cargo.toml", '[package]\nname = "app"\nversion = "0.1.0"\n\n[dependencies]\n'
           'serde = "1"\npinned = { git = "https://github.com/x/pinned", rev = "abc123" }\n'
           'tagged = { git = "https://github.com/x/tagged", tag = "v1" }\n'
           'moving = { git = "https://github.com/x/moving", branch = "main" }\n\n'
           '[dev-dependencies]\nhead = { git = "https://github.com/x/head" }\n')  # fmt: skip

    assert _violations(tmp_path) == [
        ("UNPINNED", "head", "Cargo.toml"),
        ("UNPINNED", "moving", "Cargo.toml"),
    ]


_POM = """<project xmlns="http://maven.apache.org/POM/4.0.0">
  <properties><junit.version>5.10.2</junit.version></properties>
  <dependencies>
    <dependency><groupId>org.junit.jupiter</groupId><artifactId>junit-jupiter</artifactId>
      <version>${{junit.version}}</version></dependency>
    <dependency><groupId>com.example</groupId><artifactId>ranged</artifactId>
      <version>{ranged}</version></dependency>
    <dependency><groupId>com.example</groupId><artifactId>managed</artifactId></dependency>
  </dependencies>
</project>
"""


@pytest.mark.parametrize("version", ["[1.0,)", "(1.0,2.0]", "LATEST", "RELEASE", "1.0-SNAPSHOT"])
def test_a_maven_version_that_is_not_fixed_is_unpinned(tmp_path: Path, version: str) -> None:
    _write(tmp_path, "pom.xml", _POM.format(ranged=version))

    assert _violations(tmp_path) == [("UNPINNED", "com.example:ranged", "pom.xml")]
    packages = {p["name"]: p["version"] for p in lockfiles._from_pom(tmp_path / "pom.xml")}
    assert packages["org.junit.jupiter:junit-jupiter"] == "5.10.2"


def test_a_fixed_maven_version_and_a_managed_one_are_pinned(tmp_path: Path) -> None:
    _write(tmp_path, "pom.xml", _POM.format(ranged="2.4.1"))

    assert _violations(tmp_path) == []
    assert audit_provenance(tmp_path)["total_packages"] == 3


@pytest.mark.parametrize("name", ["go.mod", "Cargo.lock", "Cargo.toml", "pom.xml"])
def test_the_dependencies_lane_applies_to_go_rust_and_java(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setattr(lane, "LANES", {dependencies.LANE_ID: dependencies.LANE})
    _write(tmp_path, name, "")

    assert lane.run_lanes(tmp_path).not_applicable == []


def test_online_license_lookup_does_not_change_go_name_checks(tmp_path: Path, monkeypatch):
    from sdetkit import depsdev

    _write(tmp_path, "go.mod", f"module example.org/app\nrequire\t{GO_LOOK_ALIKE} v1.3.1\n")
    monkeypatch.setattr(depsdev, "licenses", lambda packages: {})
    for online in (False, True):
        [finding] = audit_provenance(tmp_path, online=online)["violations"]
        assert finding["category"] == "SUSPICIOUS_NAME"
        assert finding["package"] == GO_LOOK_ALIKE
