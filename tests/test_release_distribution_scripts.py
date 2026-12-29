from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_distribution_manifest_records_exact_wheel_and_sdist(tmp_path: Path) -> None:
    module = _module(
        "build_release_distribution_manifest",
        ROOT / "scripts/build_release_distribution_manifest.py",
    )
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "sdetkit-1.1.0-py3-none-any.whl").write_bytes(b"wheel")
    (dist / "sdetkit-1.1.0.tar.gz").write_bytes(b"sdist")

    payload = module.build_manifest(
        dist_dir=dist,
        tag="v1.1.0",
        version="1.1.0",
        source_sha="a" * 40,
    )

    assert payload["schema_version"] == "sdetkit.release_distribution_manifest.v1"
    assert payload["tag"] == "v1.1.0"
    assert payload["source_sha"] == "a" * 40
    assert {item["name"] for item in payload["files"]} == {
        "sdetkit-1.1.0-py3-none-any.whl",
        "sdetkit-1.1.0.tar.gz",
    }
    assert all(len(item["sha256"]) == 64 for item in payload["files"])


@pytest.mark.parametrize(
    ("tag", "version", "source_sha", "message"),
    [
        ("1.1.0", "1.1.0", "a" * 40, "vX.Y.Z"),
        ("v1.1.0", "1.1.1", "a" * 40, "do not match"),
        ("v1.1.0", "1.1.0", "not-a-sha", "40-character"),
    ],
)
def test_distribution_manifest_rejects_invalid_identity(
    tmp_path: Path,
    tag: str,
    version: str,
    source_sha: str,
    message: str,
) -> None:
    module = _module(
        "build_release_distribution_manifest",
        ROOT / "scripts/build_release_distribution_manifest.py",
    )
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "sdetkit.whl").write_bytes(b"wheel")
    (dist / "sdetkit.tar.gz").write_bytes(b"sdist")

    with pytest.raises(ValueError, match=message):
        module.build_manifest(
            dist_dir=dist,
            tag=tag,
            version=version,
            source_sha=source_sha,
        )


def test_distribution_manifest_requires_both_distribution_types(tmp_path: Path) -> None:
    module = _module(
        "build_release_distribution_manifest",
        ROOT / "scripts/build_release_distribution_manifest.py",
    )
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "sdetkit-1.1.0-py3-none-any.whl").write_bytes(b"wheel")

    with pytest.raises(ValueError, match="sdist"):
        module.build_manifest(
            dist_dir=dist,
            tag="v1.1.0",
            version="1.1.0",
            source_sha="a" * 40,
        )


def test_pypi_verifier_accepts_exact_distribution_hashes() -> None:
    module = _module("verify_pypi_release", ROOT / "scripts/verify_pypi_release.py")
    manifest = {
        "files": [
            {"name": "sdetkit.whl", "sha256": "a" * 64},
            {"name": "sdetkit.tar.gz", "sha256": "b" * 64},
        ]
    }
    payload = {
        "urls": [
            {"filename": "sdetkit.whl", "digests": {"sha256": "a" * 64}},
            {"filename": "sdetkit.tar.gz", "digests": {"sha256": "b" * 64}},
        ]
    }

    result = module.compare_distribution_hashes(manifest, payload)

    assert result["ok"] is True
    assert result["missing"] == []
    assert result["unexpected"] == []
    assert result["digest_mismatches"] == []


def test_pypi_verifier_rejects_missing_unexpected_and_mismatched_files() -> None:
    module = _module("verify_pypi_release", ROOT / "scripts/verify_pypi_release.py")
    manifest = {
        "files": [
            {"name": "sdetkit.whl", "sha256": "a" * 64},
            {"name": "sdetkit.tar.gz", "sha256": "b" * 64},
        ]
    }
    payload = {
        "urls": [
            {"filename": "sdetkit.whl", "digests": {"sha256": "c" * 64}},
            {"filename": "unexpected.zip", "digests": {"sha256": "d" * 64}},
        ]
    }

    result = module.compare_distribution_hashes(manifest, payload)

    assert result["ok"] is False
    assert result["missing"] == ["sdetkit.tar.gz"]
    assert result["unexpected"] == ["unexpected.zip"]
    assert result["digest_mismatches"] == ["sdetkit.whl"]


MANIFEST = {
    "files": [
        {"name": "sdetkit.whl", "sha256": "a" * 64},
        {"name": "sdetkit.tar.gz", "sha256": "b" * 64},
    ]
}
WHEEL = {"filename": "sdetkit.whl", "digests": {"sha256": "a" * 64}}
SDIST = {"filename": "sdetkit.tar.gz", "digests": {"sha256": "b" * 64}}


def test_pypi_verifier_waits_while_pypi_lists_only_some_files() -> None:
    module = _module("verify_pypi_release", ROOT / "scripts/verify_pypi_release.py")
    # Right after the upload: the wheel is listed, the sdist not yet.
    answers = iter([{"urls": [WHEEL]}, {"urls": [WHEEL]}, {"urls": [WHEEL, SDIST]}])
    sleeps: list[float] = []

    result = module.verify_release(MANIFEST, lambda: next(answers), sleep=sleeps.append)

    assert result["ok"] is True
    assert sleeps == [module.DELAY_SECONDS, module.DELAY_SECONDS]


def test_pypi_verifier_fails_at_once_on_a_wrong_file_and_gives_up_on_a_missing_one() -> None:
    module = _module("verify_pypi_release", ROOT / "scripts/verify_pypi_release.py")
    sleeps: list[float] = []
    wrong = {"urls": [{"filename": "sdetkit.whl", "digests": {"sha256": "c" * 64}}]}

    mismatch = module.verify_release(MANIFEST, lambda: wrong, sleep=sleeps.append)
    extra = module.verify_release(
        MANIFEST,
        lambda: {"urls": [WHEEL, SDIST, {"filename": "x.zip", "digests": {"sha256": "d"}}]},
        sleep=sleeps.append,
    )
    assert (mismatch["ok"], mismatch["digest_mismatches"]) == (False, ["sdetkit.whl"])
    assert (extra["ok"], extra["unexpected"]) == (False, ["x.zip"])
    # A wrong or extra file is no propagation delay: nothing waited for it.
    assert sleeps == []

    missing = module.verify_release(
        MANIFEST, lambda: {"urls": [WHEEL]}, attempts=3, sleep=sleeps.append
    )
    assert (missing["ok"], missing["missing"]) == (False, ["sdetkit.tar.gz"])
    assert len(sleeps) == 2


def test_pypi_lookup_retries_not_found_server_errors_and_the_network(monkeypatch) -> None:
    import io
    import urllib.error

    module = _module("verify_pypi_release", ROOT / "scripts/verify_pypi_release.py")
    url = "https://pypi.org/pypi/sdetkit/2.0.0/json"
    failures = [
        urllib.error.HTTPError(url, 404, "Not Found", {}, None),  # type: ignore[arg-type]
        urllib.error.HTTPError(url, 503, "Unavailable", {}, None),  # type: ignore[arg-type]
        urllib.error.URLError("timed out"),
    ]

    def urlopen(requested: str, timeout: float):
        assert requested == url
        if failures:
            raise failures.pop(0)
        return io.BytesIO(json.dumps({"urls": [WHEEL]}).encode())

    monkeypatch.setattr(module.urllib.request, "urlopen", urlopen)
    sleeps: list[float] = []

    assert module.fetch_sdetkit_release("2.0.0", sleep=sleeps.append) == {"urls": [WHEEL]}
    assert len(sleeps) == 3

    # A refusal is not a delay.
    def forbidden(requested: str, timeout: float):
        raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)  # type: ignore[arg-type]

    monkeypatch.setattr(module.urllib.request, "urlopen", forbidden)
    with pytest.raises(urllib.error.HTTPError):
        module.fetch_sdetkit_release("2.0.0", sleep=sleeps.append)
    assert len(sleeps) == 3


def test_the_install_from_pypi_waits_for_the_index() -> None:
    module = _module("verify_pypi_release", ROOT / "scripts/verify_pypi_release.py")
    calls: list[list[str]] = []
    codes = iter([1, 1, 0])

    def run(argv: list[str]) -> int:
        calls.append(argv)
        return next(codes)

    sleeps: list[float] = []
    assert module.install_from_index("2.0.0", run=run, sleep=sleeps.append) is True
    assert len(calls) == 3 and len(sleeps) == 2
    assert calls[0][-3:] == ["--index-url", "https://pypi.org/simple/", "sdetkit==2.0.0"]

    assert (
        module.install_from_index("2.0.0", attempts=2, run=lambda argv: 1, sleep=sleeps.append)
        is False
    )


@pytest.fixture
def pypi_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    module = _module("verify_pypi_release", ROOT / "scripts/verify_pypi_release.py")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(dict(MANIFEST, version="2.1.0", tag="v2.1.0")), encoding="utf-8")
    out = tmp_path / "result.json"
    out.write_text('{"ok":true}', encoding="utf-8")
    argv = ["verify_pypi_release.py", "--version", "2.1.0", "--manifest", str(manifest)]
    monkeypatch.setattr(sys, "argv", [*argv, "--out", str(out), "--install"])
    monkeypatch.setattr(
        module, "fetch_sdetkit_release", Mock(return_value={"urls": [WHEEL, SDIST]})
    )
    monkeypatch.setattr(module, "install_from_index", Mock(return_value=True))
    return module, manifest, out


@pytest.mark.parametrize(
    ("requested", "installed", "status", "ok"),
    [
        (True, False, "failed", False),
        (True, True, "passed", True),
        (False, False, "not_requested", True),
    ],
)
def test_pypi_report_includes_the_requested_install_outcome(
    pypi_cli, capsys, requested: bool, installed: bool, status: str, ok: bool
) -> None:
    module, _, out = pypi_cli
    if not requested:
        sys.argv.remove("--install")
    module.install_from_index.return_value = installed
    assert module.main() == (0 if ok else 1)
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["ok"] is ok
    assert json.loads(capsys.readouterr().out) == report
    assert report["files_ok"] is True
    assert report["install_status"] == status
    assert report["expected"] == report["actual"]
    module.fetch_sdetkit_release.assert_called_once_with("2.1.0")
    if requested:
        module.install_from_index.assert_called_once_with("2.1.0")
    else:
        module.install_from_index.assert_not_called()


def test_pypi_cli_never_installs_after_a_hash_mismatch(pypi_cli) -> None:
    module, _, out = pypi_cli
    other = dict(WHEEL, digests={"sha256": "c" * 64})
    module.fetch_sdetkit_release.return_value = {"urls": [other, SDIST]}
    assert module.main() == 1
    module.install_from_index.assert_not_called()
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["ok"] is False
    assert report["files_ok"] is False
    assert report["install_status"] == "not_run"
    assert report["digest_mismatches"] == ["sdetkit.whl"]


@pytest.mark.parametrize("failure", ["invalid_json", "wrong_version", "wrong_tag", "lookup", "pip"])
def test_pypi_cli_replaces_old_success_even_when_verification_errors(
    pypi_cli, failure: str
) -> None:
    module, manifest, out = pypi_cli
    if failure == "invalid_json":
        manifest.write_text("{", encoding="utf-8")
    elif failure in ("wrong_version", "wrong_tag"):
        data = json.loads(manifest.read_text(encoding="utf-8"))
        data.update({"version": "2.0.0"} if failure == "wrong_version" else {"tag": "v2.0.0"})
        manifest.write_text(json.dumps(data), encoding="utf-8")
    elif failure == "lookup":
        module.fetch_sdetkit_release.side_effect = TimeoutError("no response")
    else:
        module.install_from_index.side_effect = OSError("pip did not start")
    assert module.main() == 1
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["ok"] is False
    assert report["error"]
    assert report["install_status"] == ("failed" if failure == "pip" else "not_run")
    if failure != "pip":
        module.install_from_index.assert_not_called()
    if failure not in ("lookup", "pip"):
        module.fetch_sdetkit_release.assert_not_called()


def test_pypi_cli_has_no_success_report_during_an_interrupted_install(pypi_cli) -> None:
    module, _, out = pypi_cli
    module.install_from_index.side_effect = KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        module.main()
    assert json.loads(out.read_text(encoding="utf-8"))["ok"] is False


def test_pypi_cli_refuses_to_overwrite_its_input_manifest(pypi_cli) -> None:
    module, manifest, out = pypi_cli
    original = manifest.read_bytes()
    sys.argv[sys.argv.index(str(out))] = str(manifest)
    with pytest.raises(SystemExit) as exc:
        module.main()
    assert exc.value.code == 2
    assert manifest.read_bytes() == original
    module.fetch_sdetkit_release.assert_not_called()


@pytest.mark.parametrize(
    "urls",
    [
        [WHEEL, WHEEL, SDIST],
        [dict(WHEEL, digests={"sha256": "c" * 64}), WHEEL, SDIST],
        [WHEEL, SDIST, {"filename": "unknown.whl"}],
        [WHEEL, SDIST, None],
        [dict(WHEEL, yanked=True), SDIST],
    ],
)
def test_pypi_cli_rejects_ambiguous_or_yanked_files(pypi_cli, urls) -> None:
    module, _, out = pypi_cli
    module.fetch_sdetkit_release.return_value = {"urls": urls}
    assert module.main() == 1
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["ok"] is False and report["files_ok"] is False
    assert report["error"]
    module.fetch_sdetkit_release.assert_called_once()
    module.install_from_index.assert_not_called()


@pytest.mark.parametrize("defect", ["duplicate", "missing", "invalid_digest"])
def test_pypi_cli_requires_the_complete_build_manifest(pypi_cli, defect: str) -> None:
    module, manifest, out = pypi_cli
    data = json.loads(manifest.read_text(encoding="utf-8"))
    if defect == "duplicate":
        data["files"].append(data["files"][0])
    elif defect == "missing":
        data["files"].pop()
        module.fetch_sdetkit_release.return_value = {"urls": [WHEEL]}
    else:
        data["files"][0]["sha256"] = ""
        module.fetch_sdetkit_release.return_value = {
            "urls": [dict(WHEEL, digests={"sha256": ""}), SDIST]
        }
    manifest.write_text(json.dumps(data), encoding="utf-8")
    assert module.main() == 1
    assert json.loads(out.read_text(encoding="utf-8"))["ok"] is False
    module.install_from_index.assert_not_called()
