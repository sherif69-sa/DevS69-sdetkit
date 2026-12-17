"""The install lane's Rust half (PRODUCT_PLAN.md 2.2, 3.8).

`cargo package` makes the `.crate` file `cargo publish` uploads and builds it on its own. A
module or an `include_str!` input that the checkout has and the package leaves out (by
`include`, `exclude` or .gitignore) is a blocker. A file neither has, a dependency with no
version, an unreachable registry and a crate not published at all are not the package's
contents: `not_run`, or the half does not apply. The crates here have no dependencies, so
cargo needs no registry: the cases run offline wherever cargo is installed (GitHub's Ubuntu
runners), except the one marked network.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from sdetkit import lanes as lane
from sdetkit.front_door import install, install_cargo

needs_cargo = pytest.mark.skipif(
    shutil.which("cargo") is None, reason="needs cargo (GitHub's Ubuntu runners have it)"
)

_PUBLISHED = (
    '[package]\nname = "tidy-sum"\nversion = "0.1.0"\nedition = "2021"\n'
    'description = "Adds numbers"\nlicense = "MIT"\n'
)
_LIB = "pub fn add(a: i64, b: i64) -> i64 {\n    a + b\n}\n"
_WITH_MODULE = "mod sum;\n\npub fn add(a: i64, b: i64) -> i64 {\n    sum::sum(a, b)\n}\n"
_SUM = "pub fn sum(a: i64, b: i64) -> i64 {\n    a + b\n}\n"


@pytest.fixture(autouse=True)
def install_lane_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SDETKIT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(lane, "LANES", {install.LANE_ID: install.LANE})


def _crate(root: Path, manifest: str, files: dict[str, str]) -> Path:
    for name, text in {"Cargo.toml": manifest, **files}.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _git(root: Path) -> None:
    for command in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "planted"]):
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *command],
            cwd=root, check=True, capture_output=True,
        )  # fmt: skip


def _record(root: Path) -> dict[str, Any]:
    result = lane.run_lanes(root)
    assert result.records, result.not_applicable
    record = dict(result.records[0])
    assert lane.validate_lane(record, project_root=root) == []
    return record


def _rules(record: dict[str, Any]) -> list[str]:
    return [finding["rule_id"] for finding in record["findings"]]


def _files(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if ".git" not in p.parts)


# --- a crate that works --------------------------------------------------------------------------


@needs_cargo
def test_a_crate_that_packages_and_builds_passes_and_leaves_the_checkout_alone(
    tmp_path: Path,
) -> None:
    root = _crate(tmp_path / "crate", _PUBLISHED, {"src/lib.rs": _WITH_MODULE, "src/sum.rs": _SUM})
    before = _files(root)

    record = _record(root)

    assert (record["status"], record["findings"]) == ("passed", [])
    assert [Path(run["stdout"]).name for run in record["tool_runs"]] == ["cargo-package.stdout.txt"]
    # Its build went to a temporary folder: no target/, no Cargo.lock in the checkout.
    assert _files(root) == before


# --- a crate that breaks once published ---------------------------------------------------------


@needs_cargo
def test_a_module_the_package_leaves_out_fails(tmp_path: Path) -> None:
    root = _crate(
        tmp_path / "crate",
        _PUBLISHED + 'include = ["src/lib.rs", "Cargo.toml"]\n',
        {"src/lib.rs": _WITH_MODULE, "src/sum.rs": _SUM},
    )

    record = _record(root)

    assert record["status"] == "failed"
    assert _rules(record) == ["install.build_fails"]
    [finding] = record["findings"]
    assert finding["severity"] == "blocker"
    assert finding["message"] == (
        "The published crate does not build: it needs src/sum.rs, and the package leaves it out"
    )
    assert "`include`" in finding["fix"]


@needs_cargo
def test_an_include_str_input_the_package_excludes_fails(tmp_path: Path) -> None:
    root = _crate(
        tmp_path / "crate",
        _PUBLISHED + 'exclude = ["data/*"]\n',
        {
            "src/lib.rs": 'pub const WORDS: &str = include_str!("../data/words.txt");\n',
            "data/words.txt": "tidy\n",
        },
    )

    record = _record(root)

    assert _rules(record) == ["install.build_fails"]
    assert "it needs data/words.txt" in record["findings"][0]["message"]


@needs_cargo
@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_a_module_git_ignores_fails_and_says_so(tmp_path: Path) -> None:
    root = _crate(
        tmp_path / "crate",
        _PUBLISHED,
        {"src/lib.rs": _WITH_MODULE, "src/sum.rs": _SUM, ".gitignore": "target/\nsrc/sum.rs\n"},
    )
    _git(root)

    record = _record(root)

    assert _rules(record) == ["install.build_fails"]
    [finding] = record["findings"]
    assert "git ignores it" in finding["message"]
    assert ".gitignore" in finding["fix"]


# --- what the half cannot judge -----------------------------------------------------------------


@needs_cargo
def test_a_module_missing_everywhere_is_not_run(tmp_path: Path) -> None:
    # Neither the checkout nor the package has src/sum.rs: not a file the package leaves out.
    root = _crate(tmp_path / "crate", _PUBLISHED, {"src/lib.rs": _WITH_MODULE})

    record = _record(root)

    assert record["status"] == "not_run"
    assert "src/sum.rs" in record["not_run_reason"]
    assert record["setup_command"] == "cargo build, then run the lane again."


@needs_cargo
def test_a_path_dependency_with_no_version_is_not_run(tmp_path: Path) -> None:
    root = _crate(
        tmp_path / "crate",
        _PUBLISHED + '\n[dependencies]\ntidy-util = { path = "util" }\n',
        {
            "src/lib.rs": "pub fn one() -> i64 {\n    tidy_util::one()\n}\n",
            "util/Cargo.toml": '[package]\nname = "tidy-util"\nversion = "0.1.0"\n'
            'edition = "2021"\n',
            "util/src/lib.rs": "pub fn one() -> i64 {\n    1\n}\n",
        },
    )

    record = _record(root)

    assert record["status"] == "not_run"
    assert "`tidy-util` has no version" in record["not_run_reason"]
    assert "publish = false" in record["setup_command"]


@needs_cargo
def test_an_unreachable_registry_is_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A dependency to fetch, a cargo home with nothing cached, and a proxy that is not there.
    monkeypatch.setenv("CARGO_HOME", str(tmp_path / "cargo-home"))
    monkeypatch.setenv("CARGO_HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("CARGO_NET_RETRY", "0")
    root = _crate(
        tmp_path / "crate", _PUBLISHED + '\n[dependencies]\nitoa = "1"\n', {"src/lib.rs": _LIB}
    )

    record = _record(root)

    cargo_said = Path(record["tool_runs"][0]["stderr"]).read_text(encoding="utf-8")[-3000:]
    assert record["status"] == "not_run", cargo_said
    assert record["not_run_reason"] == (
        "cargo could not reach the registry to build the packaged crate."
    ), cargo_said


@needs_cargo
@pytest.mark.network
def test_a_dependency_the_registry_does_not_have_yet_is_not_run(tmp_path: Path) -> None:
    # A crate of the same repository at a version never published: publish it first.
    root = _crate(
        tmp_path / "crate",
        _PUBLISHED + '\n[dependencies]\nsdetkit-unpublished-zz9 = { path = "util", '
        'version = "0.1.0" }\n',
        {
            "src/lib.rs": "pub fn one() -> i64 {\n    sdetkit_unpublished_zz9::one()\n}\n",
            "util/Cargo.toml": '[package]\nname = "sdetkit-unpublished-zz9"\nversion = "0.1.0"\n'
            'edition = "2021"\n',
            "util/src/lib.rs": "pub fn one() -> i64 {\n    1\n}\n",
        },
    )

    record = _record(root)

    assert record["status"] == "not_run"
    assert "`sdetkit-unpublished-zz9`" in record["not_run_reason"]


def test_no_cargo_is_not_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lane, "find_tool", lambda name: None)
    root = _crate(tmp_path / "crate", _PUBLISHED, {"src/lib.rs": _LIB})

    record = _record(root)

    assert record["status"] == "not_run"
    assert record["not_run_reason"].startswith("cargo is not installed")
    assert record["setup_command"] == install_cargo.RUST_SETUP


# --- which crates the half reads -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("manifest", "published"),
    [
        (_PUBLISHED, True),
        (_PUBLISHED.replace('license = "MIT"', 'license-file = "LICENSE"'), True),
        (_PUBLISHED + 'publish = ["internal"]\n', True),
        (_PUBLISHED + "publish = false\n", False),
        (_PUBLISHED + "publish = []\n", False),
        (_PUBLISHED.replace('description = "Adds numbers"\n', ""), False),
        (_PUBLISHED.replace('license = "MIT"\n', ""), False),
        ('[workspace]\nmembers = ["a"]\n', False),
        (
            '[workspace.package]\nversion = "2.0.0"\nlicense = "MIT"\ndescription = "x"\n'
            '\n[package]\nname = "tidy-sum"\nversion.workspace = true\n'
            "license.workspace = true\ndescription.workspace = true\n",
            True,
        ),
        (
            '[workspace.package]\npublish = false\n\n[package]\nname = "tidy-sum"\n'
            'version = "0.1.0"\ndescription = "x"\nlicense = "MIT"\npublish.workspace = true\n',
            False,
        ),
    ],
    ids=[
        "published",
        "license-file",
        "another-registry",
        "publish-false",
        "publish-nowhere",
        "no-description",
        "no-license",
        "virtual-workspace",
        "inherits-from-the-workspace",
        "inherits-publish-false",
    ],
)
def test_the_crates_the_half_reads(tmp_path: Path, manifest: str, published: bool) -> None:
    (tmp_path / "Cargo.toml").write_text(manifest, encoding="utf-8")

    package = install_cargo.crate(tmp_path)

    assert (package is not None) == published
    if "workspace.package" in manifest and package is not None:
        assert package["version"] == "2.0.0"


@pytest.mark.parametrize(
    "build_system",
    [
        '[build-system]\nrequires = ["maturin>=1,<2"]\nbuild-backend = "maturin"\n',
        '[build-system]\nrequires = ["setuptools", "setuptools-rust"]\n',
    ],
    ids=["maturin", "setuptools-rust"],
)
def test_a_crate_built_into_a_python_package_ships_through_the_python_half(
    tmp_path: Path, build_system: str
) -> None:
    (tmp_path / "Cargo.toml").write_text(_PUBLISHED, encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(build_system, encoding="utf-8")

    assert install_cargo.crate(tmp_path) is None


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        (
            "error[E0583]: file not found for module `sum`\n  = help: to create the module `sum`, "
            'create file "src/sum.rs" or "src/sum/mod.rs"\n',
            [("src/sum.rs", "src/sum/mod.rs")],
        ),
        (
            "error: couldn't read src/../data/words.txt: No such file or directory (os error 2)\n",
            [("data/words.txt",)],
        ),
        (
            "error: couldn't read `src/../data/words.txt`: No such file or directory\n",
            [("data/words.txt",)],
        ),
        (
            "error: couldn't read `/tmp/t/package/tidy-sum-0.1.0/data/w.bin`: No such file or "
            "directory (os error 2)\n",
            [("data/w.bin",)],
        ),
        # Outside the packaged crate (another crate's source): not this crate's file.
        ("error: couldn't read `/home/u/.cargo/registry/x/y.txt`: No such file or directory", []),
        ("error: couldn't read `src/../../README.md`: No such file or directory", []),
        ("error[E0425]: cannot find function `sum` in module `helper`\n", []),
    ],
    ids=["module", "include-str", "include-str-quoted", "absolute", "elsewhere", "above", "other"],
)
def test_the_files_a_packaged_build_could_not_find(
    output: str, expected: list[tuple[str, ...]]
) -> None:
    assert install_cargo.missing_files(output, "tidy-sum", "0.1.0") == expected


@pytest.mark.parametrize(
    "caused_by",
    [
        "  [7] Couldn't connect to server (Failed to connect to 127.0.0.1 port 9)",
        "  [7] Could not connect to server (Failed to connect to 127.0.0.1 port 9)",
        "  [6] Could not resolve hostname (Could not resolve host: index.crates.io)",
        "  [5] Could not resolve proxy name (Could not resolve proxy: nowhere)",
        "  [28] Timeout was reached (Connection timed out after 30001 milliseconds)",
    ],
)
def test_a_network_error_in_any_libcurl_wording_is_not_run(caused_by: str) -> None:
    output = (
        "error: failed to prepare local package for uploading\n\nCaused by:\n"
        f"  failed to get `itoa` as a dependency\n\nCaused by:\n{caused_by}\n"
    )

    assert install_cargo._why_not(output)[0] == (
        "cargo could not reach the registry to build the packaged crate."
    )


def test_a_rustc_error_code_is_not_a_network_error() -> None:
    output = "error[E0425]: cannot find value `N` in module `gen`\nerror: failed to verify package"

    assert install_cargo._why_not(output)[0].startswith("`cargo package` fails")


def test_cargo_lock_is_put_back_as_it_was(tmp_path: Path) -> None:
    lock = tmp_path / "Cargo.lock"
    lock.write_bytes(b"made by cargo\n")
    install_cargo._put_back(lock, None)
    assert not lock.exists()

    lock.write_bytes(b"changed by cargo\n")
    install_cargo._put_back(lock, b"as committed\n")
    assert lock.read_bytes() == b"as committed\n"
