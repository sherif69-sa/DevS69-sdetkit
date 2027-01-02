from __future__ import annotations

import importlib.util
import json
from copy import deepcopy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "build_release_candidate_qualification.py"
WORKFLOW = ROOT / ".github" / "workflows" / "release-candidate.yml"


def _module():
    spec = importlib.util.spec_from_file_location("build_release_candidate_qualification", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _manifest() -> dict[str, object]:
    return {
        "schema_version": "sdetkit.release_distribution_manifest.v1",
        "source_sha": "a" * 40,
        "tag": "v1.2.0",
        "version": "1.2.0",
        "files": [
            {
                "name": "sdetkit-1.2.0-py3-none-any.whl",
                "size_bytes": 1234,
                "sha256": "b" * 64,
            },
            {
                "name": "sdetkit-1.2.0.tar.gz",
                "size_bytes": 2345,
                "sha256": "c" * 64,
            },
        ],
    }


def _evidence(tmp_path: Path, python_version: str) -> dict[str, Path]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    paths = {}
    gate = {
        "ok": True,
        "gate_profile": "strict",
        "provenance": {"head_sha": "a" * 40, "tree_clean": True},
        "failed_steps": [],
        "verdict": {"decision": "SHIP"},
    }
    for profile, steps in (
        ("fast", "doctor ci_templates secrets ruff ruff_format mypy pytest"),
        ("release", "doctor_release code_scanning gate_fast"),
    ):
        path = tmp_path / f"gate-{profile}.json"
        payload = dict(gate, profile=profile)
        payload["steps"] = [{"id": step, "ok": True, "rc": 0} for step in steps.split()]
        if profile == "release":
            payload["dry_run"] = False
        path.write_text(json.dumps(payload), encoding="utf-8")
        paths[f"gate_{profile}"] = path
    doctor = {
        "schema_version": "sdetkit.doctor.v2",
        "ok": True,
        "package": {"name": "sdetkit", "version": "1.2.0"},
        "python": {"version": f"{python_version}.10"},
        "checks": {
            "stdlib_shadowing": {"ok": True, "status": "pass"},
            "deps": {"ok": None, "status": "not_run", "skipped": True},
        },
    }
    paths["doctor"] = tmp_path / "doctor.json"
    paths["doctor"].write_text(json.dumps(doctor), encoding="utf-8")
    return paths


def _record(module, tmp_path: Path, python_version: str) -> dict[str, object]:
    return module.build_python_record(
        manifest=_manifest(),
        python_version=python_version,
        runtime_python_version=python_version,
        evidence_paths=_evidence(tmp_path / python_version, python_version),
    )


def test_python_record_binds_exact_wheel_and_evidence(tmp_path: Path) -> None:
    module = _module()

    record = _record(module, tmp_path, "3.12")

    assert record["status"] == "exact_wheel_qualification_passed"
    assert record["source_sha"] == "a" * 40
    assert record["python_version"] == "3.12"
    assert record["sdist"] == _manifest()["files"][1]
    assert record["wheel"] == {
        "name": "sdetkit-1.2.0-py3-none-any.whl",
        "sha256": "b" * 64,
        "size_bytes": 1234,
    }
    assert {item["name"] for item in record["evidence_artifacts"]} == {
        "doctor",
        "gate_fast",
        "gate_release",
    }
    assert record["publish_authorized"] is False
    assert record["tag_created"] is False


def test_verdict_requires_exact_python_set_and_same_wheel(tmp_path: Path) -> None:
    module = _module()
    records = [_record(module, tmp_path, version) for version in ("3.11", "3.12")]

    verdict = module.build_verdict(
        records=records,
        candidate_tag="v1.2.0",
        version="1.2.0",
        source_sha="a" * 40,
    )

    assert verdict["status"] == "repository_qualification_passed"
    assert verdict["qualified_python_versions"] == ["3.11", "3.12"]
    assert verdict["qualification_record_count"] == 2
    assert verdict["exact_wheel"]["same_digest_across_matrix"] is True
    assert verdict["exact_wheel"]["sha256"] == "b" * 64
    assert verdict["verified_sdist"] == {
        **_manifest()["files"][1],
        "same_digest_across_matrix": True,
    }
    assert verdict["external_settings_verified"] is False
    assert verdict["publish_authorized"] is False
    assert verdict["next_action"] == "verify external publishing settings before creating v1.2.0"


def test_verdict_rejects_missing_python_record(tmp_path: Path) -> None:
    module = _module()
    records = [_record(module, tmp_path, version) for version in ("3.12",)]

    try:
        module.build_verdict(
            records=records,
            candidate_tag="v1.2.0",
            version="1.2.0",
            source_sha="a" * 40,
        )
    except ValueError as exc:
        assert "exactly 2 Python records" in str(exc)
    else:
        raise AssertionError("missing Python record was accepted")


@pytest.mark.parametrize("stage", ["record", "verdict"])
@pytest.mark.parametrize(
    "changes",
    [
        {"name": "sdetkit-1.1.0-py3-none-any.whl"},
        {"name": "other-1.2.0-py3-none-any.whl"},
        {"name": "sdetkit-1.2.0-invalid.whl"},
        {"size_bytes": True},
        {"sha256": int("1" * 64)},
    ],
)
def test_matching_invalid_wheels_cannot_qualify(tmp_path: Path, changes: dict, stage: str) -> None:
    module = _module()
    if stage == "record":
        manifest = _manifest()
        manifest["files"][0].update(changes)
        with pytest.raises(ValueError, match="wheel"):
            module.build_python_record(
                manifest=manifest,
                python_version="3.12",
                runtime_python_version="3.12",
                evidence_paths=_evidence(tmp_path, "3.12"),
            )
        return

    # Aggregation reads downloaded records, without the original manifest or checkout.
    records = [_record(module, tmp_path, version) for version in ("3.11", "3.12")]
    for record in records:
        record["wheel"].update(changes)
    with pytest.raises(ValueError, match="wheel"):
        module.build_verdict(
            records=records, candidate_tag="v1.2.0", version="1.2.0", source_sha="a" * 40
        )


@pytest.mark.parametrize("change", ["missing", "extra", "wrong-version", "empty", "invalid-digest"])
def test_record_requires_complete_source_distribution(tmp_path: Path, change: str) -> None:
    manifest = _manifest()
    files = manifest["files"]
    if change == "missing":
        files.pop()
    elif change == "extra":
        files.append(dict(files[1]))
    elif change == "wrong-version":
        files[1]["name"] = "sdetkit-1.1.0.tar.gz"
    elif change == "empty":
        files[1]["size_bytes"] = 0
    else:
        files[1]["sha256"] = "invalid"
    with pytest.raises(ValueError, match="sdist"):
        _module().build_python_record(
            manifest=manifest,
            python_version="3.12",
            runtime_python_version="3.12",
            evidence_paths=_evidence(tmp_path, "3.12"),
        )


def test_matching_build_number_and_compressed_wheel_tags_qualify(tmp_path: Path) -> None:
    module = _module()
    manifest = _manifest()
    name = "sdetkit-1.2.0-2build-py2.py3-none-any.whl"
    manifest["files"][0]["name"] = name
    manifest["files"].reverse()
    records = [
        module.build_python_record(
            manifest=manifest,
            python_version=version,
            runtime_python_version=version,
            evidence_paths=_evidence(tmp_path / version, version),
        )
        for version in ("3.11", "3.12")
    ]
    verdict = module.build_verdict(
        records=records, candidate_tag="v1.2.0", version="1.2.0", source_sha="a" * 40
    )
    assert verdict["exact_wheel"]["name"] == name


def test_verdict_rejects_wheel_digest_drift(tmp_path: Path) -> None:
    module = _module()
    records = [_record(module, tmp_path, version) for version in ("3.11", "3.12")]
    drifted = deepcopy(records[1])
    drifted["wheel"] = dict(drifted["wheel"])
    drifted["wheel"]["sha256"] = "d" * 64
    records[1] = drifted

    try:
        module.build_verdict(
            records=records,
            candidate_tag="v1.2.0",
            version="1.2.0",
            source_sha="a" * 40,
        )
    except ValueError as exc:
        assert "same exact wheel" in str(exc)
    else:
        raise AssertionError("wheel digest drift was accepted")


def test_verdict_rejects_publication_authority_claim(tmp_path: Path) -> None:
    module = _module()
    records = [_record(module, tmp_path, version) for version in ("3.11", "3.12")]
    records[0]["publish_authorized"] = True

    try:
        module.build_verdict(
            records=records,
            candidate_tag="v1.2.0",
            version="1.2.0",
            source_sha="a" * 40,
        )
    except ValueError as exc:
        assert "must not authorize publication" in str(exc)
    else:
        raise AssertionError("publication authority claim was accepted")


def test_workflow_aggregates_exact_matrix_records() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")

    assert "scripts/build_release_candidate_qualification.py record" in workflow
    assert '--python-version "${{ matrix.python-version }}"' in workflow
    assert "qualification-record.json" in workflow
    assert "pattern: release-candidate-qualification-py*" in workflow
    assert "mapfile -t records" in workflow
    assert 'test "${#records[@]}" -eq 2' in workflow
    assert 'python "$builder" verdict' in workflow
    assert len(workflow.splitlines()) < 250
    assert "qualification-verdict:" in workflow
    verdict = workflow.split("  qualification-verdict:", 1)[1]
    assert "actions/checkout@" not in verdict
    assert "pypa/gh-action-pypi-publish" not in workflow
    assert "softprops/action-gh-release" not in workflow


@pytest.mark.parametrize(
    ("name", "changes"),
    [
        ("gate_fast", {"ok": False}),
        ("gate_fast", {"profile": "release"}),
        ("gate_fast", {"gate_profile": "adoption"}),
        ("gate_release", {"dry_run": True}),
        ("gate_release", {"failed_steps": ["doctor_release"]}),
        ("gate_release", {"verdict": {"decision": "NOT_RUN"}}),
        ("gate_fast", {"provenance": {"head_sha": "c" * 40, "tree_clean": True}}),
        ("gate_release", {"provenance": {"head_sha": "a" * 40, "tree_clean": False}}),
        ("gate_fast", {"steps": []}),
        ("gate_release", {"steps": [{"id": "doctor_release", "ok": True, "rc": 0}]}),
        ("gate_fast", {"skipped_steps": [{"id": "pytest"}]}),
        ("doctor", {"ok": False}),
        ("doctor", {"schema_version": "other.v2"}),
        ("doctor", {"python": {"version": "3.11.10"}}),
        ("doctor", {"package": {"name": "sdetkit", "version": "1.1.0"}}),
        ("doctor", {"package": {"name": "other", "version": "1.2.0"}}),
        ("doctor", {"checks": {"deps": {"ok": None, "status": "not_run", "skipped": True}}}),
        ("doctor", {"checks": {"deps": {"ok": False, "status": "fail"}}}),
    ],
)
def test_record_rejects_incomplete_or_stale_reports(
    tmp_path: Path, name: str, changes: dict
) -> None:
    paths = _evidence(tmp_path, "3.12")
    report = json.loads(paths[name].read_text(encoding="utf-8"))
    paths[name].write_text(json.dumps({**report, **changes}), encoding="utf-8")
    with pytest.raises(ValueError, match=name):
        _module().build_python_record(
            manifest=_manifest(),
            python_version="3.12",
            runtime_python_version="3.12",
            evidence_paths=paths,
        )


@pytest.mark.parametrize(
    "changes",
    [
        {"rc": 1},
        {"rc": None},
        {"ok": False},
        {"dry_run": True},
        {"skipped": True},
        {"id": "doctor"},
    ],
)
def test_record_checks_the_steps_even_when_gate_says_ship(tmp_path: Path, changes: dict) -> None:
    paths = _evidence(tmp_path, "3.12")
    report = json.loads(paths["gate_fast"].read_text(encoding="utf-8"))
    report["steps"][-1].update(changes)
    paths["gate_fast"].write_text(json.dumps(report), encoding="utf-8")
    with pytest.raises(ValueError, match="gate_fast"):
        _module().build_python_record(
            manifest=_manifest(),
            python_version="3.12",
            runtime_python_version="3.12",
            evidence_paths=paths,
        )


@pytest.mark.parametrize(
    "change",
    [
        "none",
        "deleted",
        "changed",
        "duplicate",
        "wrong_size",
        "wrong_file",
        "wrong_digest",
        "failed_rehashed",
    ],
)
def test_verdict_reads_the_exact_downloaded_reports(tmp_path: Path, change: str) -> None:
    import hashlib

    module = _module()
    argv = ["verdict", "--candidate-tag", "v1.2.0", "--version", "1.2.0", "--source-sha", "a" * 40]
    out = tmp_path / "verdict.json"
    for version in ("3.11", "3.12"):
        record = _record(module, tmp_path, version)
        directory = tmp_path / version
        doctor = directory / "doctor.json"
        artifacts = record["evidence_artifacts"]
        item = next(item for item in artifacts if item["name"] == "doctor")
        if version == "3.11":
            if change == "deleted":
                doctor.unlink()
            elif change == "changed":
                doctor.write_bytes(doctor.read_bytes() + b" ")
            elif change == "duplicate":
                artifacts.append(dict(item))
            elif change == "wrong_size":
                item["size_bytes"] += 1
            elif change == "wrong_file":
                item["file"] = "other.json"
            elif change == "wrong_digest":
                item["sha256"] = "c" * 64
            elif change == "failed_rehashed":
                data = b'{"status": "failed"}'
                doctor.write_bytes(data)
                item.update(size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
        path = directory / "qualification-record.json"
        path.write_text(json.dumps(record), encoding="utf-8")
        argv.extend(["--record", str(path)])
    argv.extend(["--out", str(out)])
    if change == "none":
        assert module.main(argv) == 0
        assert (
            json.loads(out.read_text(encoding="utf-8"))["status"]
            == "repository_qualification_passed"
        )
    else:
        with pytest.raises(ValueError):
            module.main(argv)
        assert not out.exists()


def test_manifest_requires_a_string_source_revision(tmp_path: Path) -> None:
    manifest = _manifest()
    manifest["source_sha"] = int("1" * 40)
    paths = _evidence(tmp_path, "3.12")
    for name in ("gate_fast", "gate_release"):
        gate = json.loads(paths[name].read_text(encoding="utf-8"))
        gate["provenance"]["head_sha"] = "1" * 40
        paths[name].write_text(json.dumps(gate), encoding="utf-8")
    with pytest.raises(ValueError, match="source SHA"):
        _module().build_python_record(
            manifest=manifest,
            python_version="3.12",
            runtime_python_version="3.12",
            evidence_paths=paths,
        )


def test_verdict_rejects_matching_invalid_versions(tmp_path: Path) -> None:
    module = _module()
    records = [_record(module, tmp_path, version) for version in ("3.11", "3.12")]
    for record in records:
        record.update(version="latest", candidate_tag="vlatest")
        record["wheel"]["name"] = "sdetkit-latest-py3-none-any.whl"
    with pytest.raises(ValueError, match="version"):
        module.build_verdict(
            records=records, candidate_tag="vlatest", version="latest", source_sha="a" * 40
        )


def test_verdict_rejects_source_archive_drift_between_jobs(tmp_path: Path) -> None:
    module = _module()
    records = []
    for version, digest in (("3.11", "d"), ("3.12", "e")):
        manifest = _manifest()
        manifest["files"][1]["sha256"] = digest * 64
        records.append(
            module.build_python_record(
                manifest=manifest,
                python_version=version,
                runtime_python_version=version,
                evidence_paths=_evidence(tmp_path / version, version),
            )
        )
    with pytest.raises(ValueError, match="sdist"):
        module.build_verdict(
            records=records, candidate_tag="v1.2.0", version="1.2.0", source_sha="a" * 40
        )


def test_verdict_rechecks_the_recorded_source_archive(tmp_path: Path) -> None:
    module = _module()
    records = [_record(module, tmp_path, version) for version in ("3.11", "3.12")]
    for record in records:
        record.pop("sdist", None)
    with pytest.raises(ValueError, match="sdist"):
        module.build_verdict(
            records=records, candidate_tag="v1.2.0", version="1.2.0", source_sha="a" * 40
        )


def test_verdict_rejects_numeric_matrix_versions(tmp_path: Path) -> None:
    module = _module()
    records = [_record(module, tmp_path, version) for version in ("3.11", "3.12")]
    records[0]["python_version"] = 3.11
    with pytest.raises(ValueError, match="Python version"):
        module.build_verdict(
            records=records, candidate_tag="v1.2.0", version="1.2.0", source_sha="a" * 40
        )


def test_source_archive_evidence_has_a_distinct_record_version(tmp_path: Path) -> None:
    module = _module()
    records = [_record(module, tmp_path, version) for version in ("3.11", "3.12")]
    assert all(
        record["schema_version"] == "sdetkit.release_candidate.python_qualification.v2"
        for record in records
    )
    records[0]["schema_version"] = "sdetkit.release_candidate.python_qualification.v1"
    records[0].pop("sdist")
    with pytest.raises(ValueError, match="rerun both"):
        module.build_verdict(
            records=records, candidate_tag="v1.2.0", version="1.2.0", source_sha="a" * 40
        )
