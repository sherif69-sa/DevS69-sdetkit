"""The fixture catalog shared by the proof page and CI. Execution evidence is separate."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

from tests import planted_matrix, planted_matrix_js, planted_matrix_langs
from tests.planted_matrix import Defect


class Project(NamedTuple):
    name: str
    description: str
    base: Callable[[Path], None]
    defects: tuple[Defect, ...]
    downloads: frozenset[str] = frozenset()

    def source(self, defect: Defect) -> str:
        if not defect.covered:
            return "gap"
        if defect.network:
            return {"code_security": "OSV", "dependencies": "deps.dev"}[defect.lane]
        if defect.lane in self.downloads:
            return "Maven"
        return "default"


_DESCRIPTIONS = {
    "go": ("Go", "A Go module tested with `go test`"),
    "rust": ("Rust", "A Cargo crate tested with `cargo test`"),
    "java": ("Java", "A Maven project tested with JUnit 5"),
}
PROJECTS = (
    Project(
        "Python",
        "A Python package tested with pytest",
        planted_matrix._base,
        planted_matrix.DEFECTS,
    ),
    Project(
        "JavaScript",
        "An npm package tested with `node --test`",
        planted_matrix_js.base,
        planted_matrix_js.DEFECTS,
    ),
    *(
        Project(*_DESCRIPTIONS[m.language], m.base, m.defects, m.network)
        for m in planted_matrix_langs.MATRICES
    ),
)


# Independent expectations for the online controls. A different vulnerable
# package in the same manifest must not be credited as the planted detection.
LOOKUP_PINS = {
    ("javascript", "vulnerable_pin"): ("lodash", "4.17.20"),
    ("go", "vulnerable_pin"): ("golang.org/x/text", "v0.3.7"),
    ("go", "disallowed_license"): ("github.com/ethereum/go-ethereum", "v1.13.0"),
    ("rust", "vulnerable_pin"): ("smallvec", "1.6.0"),
    ("rust", "disallowed_license"): ("rug", "1.22.0"),
    ("java", "vulnerable_pin"): ("org.apache.logging.log4j:log4j-core", "2.14.1"),
    ("java", "disallowed_license"): ("org.mariadb.jdbc:mariadb-java-client", "3.3.2"),
}


def assert_online_detection(language: str, defect: Defect, record: dict[str, Any]) -> None:
    package, version = LOOKUP_PINS[language, defect.id]
    advisory = defect.id == "vulnerable_pin"
    scanner = ["security", "scan"] if advisory else ["experimental", "provenance"]
    [run] = record["tool_runs"]
    assert run["command"][1:5] == ["-m", "sdetkit", *scanner]
    assert "--online" in run["command"]
    # The security scan uses --fail-on none. Provenance returns 1 for a
    # license violation and 2 when the lookup itself fails.
    assert run["rc"] == (0 if advisory else 1), run
    prefix = (
        f"{package}=={version} has a known vulnerability ("
        if advisory
        else f"Package '{package}' {version} is under "
    )
    assert any(
        finding["rule_id"] == defect.rule_prefix
        and finding["severity"] == "blocker"
        and finding["message"].startswith(prefix)
        and (advisory or "(deps.dev)" in finding["message"])
        and "--online" in finding.get("verify", "").split()
        for finding in record["findings"]
    ), ("No matching blocker for the planted package", package, version, record["findings"])
