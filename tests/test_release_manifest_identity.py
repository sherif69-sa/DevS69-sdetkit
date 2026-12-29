"""The release manifest covers exactly the files the workflow will upload."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

from scripts.build_release_distribution_manifest import build_manifest, main

WHEEL = "sdetkit-2.1.0-py3-none-any.whl"
SDIST = "sdetkit-2.1.0.tar.gz"


@pytest.fixture
def dist(tmp_path: Path) -> Path:
    directory = tmp_path / "dist"
    directory.mkdir()
    (directory / SDIST).write_bytes(b"source")
    (directory / WHEEL).write_bytes(b"wheel")
    return directory


def _build(dist: Path) -> dict[str, object]:
    return build_manifest(dist_dir=dist, tag="v2.1.0", version="2.1.0", source_sha="a" * 40)


@pytest.mark.parametrize("wheel", [WHEEL, "sdetkit-2.1.0-1-py311.py312-none-any.whl"])
def test_each_file_has_its_own_size_and_digest(dist: Path, wheel: str) -> None:
    if wheel != WHEEL:
        (dist / WHEEL).rename(dist / wheel)
    assert _build(dist)["files"] == [
        {"name": wheel, "size_bytes": 5, "sha256": hashlib.sha256(b"wheel").hexdigest()},
        {"name": SDIST, "size_bytes": 6, "sha256": hashlib.sha256(b"source").hexdigest()},
    ]


@pytest.mark.parametrize(
    ("original", "replacement"),
    [
        (WHEEL, "other-2.1.0-py3-none-any.whl"),
        (WHEEL, "sdetkit-2.1.01-py3-none-any.whl"),
        (WHEEL, "sdetkit-2.1.0-stale.whl"),
        (SDIST, "other-2.1.0.tar.gz"),
        (SDIST, "sdetkit-2.0.0.tar.gz"),
    ],
)
def test_rejects_unrelated_or_malformed_distributions(
    dist: Path, original: str, replacement: str
) -> None:
    (dist / original).rename(dist / replacement)
    with pytest.raises(ValueError, match="wheel|sdist"):
        _build(dist)


@pytest.mark.parametrize(
    "extra",
    [
        "sdetkit-2.1.0-py311-none-any.whl",
        "sdetkit-2.0.0-py3-none-any.whl",
        "sdetkit-2.0.0.tar.gz",
        "build.log",
    ],
)
def test_rejects_extra_files_even_with_a_valid_pair(dist: Path, extra: str) -> None:
    (dist / extra).write_bytes(b"stale")
    with pytest.raises(ValueError, match="exactly"):
        _build(dist)


@pytest.mark.parametrize("name", [WHEEL, SDIST])
def test_rejects_empty_files(dist: Path, name: str) -> None:
    (dist / name).write_bytes(b"")
    with pytest.raises(ValueError, match="empty"):
        _build(dist)


@pytest.mark.parametrize("name", [WHEEL, SDIST])
def test_rejects_linked_files(dist: Path, name: str) -> None:
    target = (dist / name).rename(dist.parent / name)
    (dist / name).symlink_to(target)
    with pytest.raises(ValueError, match="regular file"):
        _build(dist)


def test_rejects_unexpected_subdirectories(dist: Path) -> None:
    (dist / "leftovers").mkdir()
    with pytest.raises(ValueError, match="regular file"):
        _build(dist)


def test_rejects_a_linked_distribution_directory(dist: Path) -> None:
    link = dist.parent / "linked"
    link.symlink_to(dist, target_is_directory=True)
    with pytest.raises(ValueError, match="directory"):
        _build(link)


def test_missing_wheel_reports_the_missing_distribution_type(dist: Path) -> None:
    (dist / WHEEL).unlink()
    with pytest.raises(ValueError, match="did not produce a wheel"):
        _build(dist)


@pytest.mark.parametrize("change", ["intact", WHEEL, SDIST, "source_sha", "version"])
def test_download_must_match_the_original_manifest(
    dist: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    record = _build(dist)
    if change in (WHEEL, SDIST):
        (dist / change).write_bytes(b"changed")
    elif change != "intact":
        record[change] = "b" * 40 if change == "source_sha" else "2.0.0"
    manifest = dist.parent / "distribution-manifest.json"
    original = json.dumps(record)
    manifest.write_text(original, encoding="utf-8")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "manifest",
            "--dist-dir",
            str(dist),
            "--tag",
            "v2.1.0",
            "--version",
            "2.1.0",
            "--source-sha",
            "a" * 40,
            "--verify",
            str(manifest),
        ],
    )
    if change == "intact":
        assert main() == 0
    else:
        with pytest.raises(ValueError, match="manifest"):
            main()
    assert manifest.read_text(encoding="utf-8") == original


@pytest.mark.parametrize("name", ["release", "release-candidate"])
def test_verify_download_before_installing_the_exact_wheel(name: str) -> None:
    workflow = Path(__file__).resolve().parents[1] / ".github" / "workflows" / f"{name}.yml"
    job = workflow.read_text(encoding="utf-8").split("  qualify-wheel:", 1)[1]
    before_install = job.split('wheel="$(find ', 1)[0]
    check = before_install.split("actions/download-artifact@", 1)[1]
    assert "python scripts/build_release_distribution_manifest.py" in check
    assert '--dist-dir "$RUNNER_TEMP/release-candidate/dist"' in check
    assert (
        f'--verify "$RUNNER_TEMP/release-candidate/build/{name}/distribution-manifest.json"'
        in check
    )
    assert '--source-sha "$SOURCE_SHA"' in check
    assert 'test "$(git rev-parse HEAD)" = "$SOURCE_SHA"' in before_install
