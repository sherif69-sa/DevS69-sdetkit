from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

_MODULE_PATH = Path(__file__).resolve().parents[1] / "tools" / "enforce_branch_protection.py"
_SPEC = importlib.util.spec_from_file_location("enforce_branch_protection", _MODULE_PATH)
assert _SPEC and _SPEC.loader
_MOD = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MOD)


def test_defaults_use_real_check_contexts_and_relaxed_review_policy(monkeypatch) -> None:
    captured: dict[str, Any] = {}

    def _fake_request(
        *, token: str, method: str, url: str, payload: dict[str, Any] | None = None
    ) -> Any:
        captured["token"] = token
        captured["method"] = method
        captured["url"] = url
        captured["payload"] = payload
        return {}

    monkeypatch.setattr(_MOD, "_request", _fake_request)

    rc = _MOD.main(
        [
            "--owner",
            "octo",
            "--repo",
            "hello",
            "--token",
            "x",
        ]
    )

    assert rc == 0
    payload = captured["payload"]
    assert payload["required_status_checks"]["checks"] == [
        {"context": x} for x in _MOD.DEFAULT_REQUIRED_CHECKS
    ]
    assert payload["required_pull_request_reviews"]["required_approving_review_count"] == 1
    assert payload["required_pull_request_reviews"]["require_code_owner_reviews"] is False
    assert payload["enforce_admins"] is False


def test_cli_flags_override_review_policy_and_checks(monkeypatch) -> None:
    captured: dict[str, Any] = {}

    def _fake_request(
        *, token: str, method: str, url: str, payload: dict[str, Any] | None = None
    ) -> Any:
        captured["payload"] = payload
        return {}

    monkeypatch.setattr(_MOD, "_request", _fake_request)

    rc = _MOD.main(
        [
            "--owner",
            "octo",
            "--repo",
            "hello",
            "--token",
            "x",
            "--required-check",
            "A / one",
            "--required-check",
            "B / two",
            "--required-approving-review-count",
            "0",
            "--require-code-owner-reviews",
            "--enforce-admins",
        ]
    )

    assert rc == 0
    payload = captured["payload"]
    assert payload["required_status_checks"]["checks"] == [
        {"context": "A / one"},
        {"context": "B / two"},
    ]
    assert payload["required_pull_request_reviews"]["required_approving_review_count"] == 0
    assert payload["required_pull_request_reviews"]["require_code_owner_reviews"] is True
    assert payload["enforce_admins"] is True


def test_dry_run_prints_payload_and_skips_request(monkeypatch, capsys) -> None:
    def _fake_request(**_: Any) -> Any:
        raise AssertionError("_request should not be called in dry-run mode")

    monkeypatch.setattr(_MOD, "_request", _fake_request)

    rc = _MOD.main(
        [
            "--owner",
            "octo",
            "--repo",
            "hello",
            "--token",
            "x",
            "--dry-run",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "required_status_checks" in out
    assert "maintenance-autopilot" in out


def test_disable_pr_reviews_sets_required_pull_request_reviews_to_null(monkeypatch, capsys) -> None:
    def _fake_request(**_: Any) -> Any:
        raise AssertionError("_request should not be called in dry-run mode")

    monkeypatch.setattr(_MOD, "_request", _fake_request)

    rc = _MOD.main(
        [
            "--owner",
            "octo",
            "--repo",
            "hello",
            "--token",
            "x",
            "--disable-pr-reviews",
            "--dry-run",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert '"required_pull_request_reviews": null' in out


def _live_from(payload: dict[str, Any]) -> dict[str, Any]:
    """The rule as GitHub's GET returns it after a PUT of ``payload``."""

    checks = payload["required_status_checks"]
    return {
        "required_status_checks": {
            "strict": checks["strict"],
            "contexts": [c["context"] for c in checks["checks"]],
            "checks": [{"context": c["context"], "app_id": 15368} for c in checks["checks"]],
        },
        "required_signatures": {"enabled": False},
        "enforce_admins": {"enabled": payload["enforce_admins"]},
        "required_linear_history": {"enabled": True},
        "allow_force_pushes": {"enabled": False},
        "allow_deletions": {"enabled": False},
        "block_creations": {"enabled": False},
        "required_conversation_resolution": {"enabled": True},
        "lock_branch": {"enabled": False},
        "allow_fork_syncing": {"enabled": False},
    }


_ARGS = [
    "--owner", "octo", "--repo", "hello", "--token", "x",
    "--required-check", "ci", "--required-check", "Record qualification verdict",
    "--enforce-admins", "--disable-pr-reviews",
]  # fmt: skip


def _payload(capsys) -> dict[str, Any]:
    assert _MOD.main([*_ARGS, "--dry-run"]) == 0
    return json.loads(capsys.readouterr().out)


def _recording(monkeypatch, live: Any) -> list[str]:
    methods: list[str] = []

    def _fake_request(
        *, token: str, method: str, url: str, payload: dict[str, Any] | None = None
    ) -> Any:
        methods.append(method)
        if method == "GET":
            if isinstance(live, Exception):
                raise live
            return live
        return {}

    monkeypatch.setattr(_MOD, "_request", _fake_request)
    return methods


def test_a_rule_that_already_matches_is_not_written(monkeypatch, capsys) -> None:
    # Each write fires branch_protection_rule, which ran Scorecard twice per push to main.
    live = _live_from(_payload(capsys))
    methods = _recording(monkeypatch, live)

    assert _MOD.main(_ARGS) == 0

    assert methods == ["GET"]
    assert "already matches" in capsys.readouterr().out


def test_a_missing_required_check_is_written(monkeypatch, capsys) -> None:
    live = _live_from(_payload(capsys))
    live["required_status_checks"]["checks"] = live["required_status_checks"]["checks"][:1]
    live["required_status_checks"]["contexts"] = live["required_status_checks"]["contexts"][:1]
    methods = _recording(monkeypatch, live)

    assert _MOD.main(_ARGS) == 0

    assert methods == ["GET", "PUT"]


def test_admins_no_longer_enforced_is_written(monkeypatch, capsys) -> None:
    live = _live_from(_payload(capsys))
    live["enforce_admins"] = {"enabled": False}
    methods = _recording(monkeypatch, live)

    assert _MOD.main(_ARGS) == 0

    assert methods == ["GET", "PUT"]


def test_an_unprotected_branch_is_written(monkeypatch) -> None:
    missing = RuntimeError(
        "GitHub API error 404 GET https://api.github.com/x: Branch not protected"
    )
    methods = _recording(monkeypatch, missing)

    assert _MOD.main(_ARGS) == 0

    assert methods == ["GET", "PUT"]


def test_another_read_error_stops_without_writing(monkeypatch) -> None:
    methods = _recording(monkeypatch, RuntimeError("GitHub API error 403 GET x: forbidden"))

    try:
        _MOD.main(_ARGS)
    except RuntimeError as exc:
        assert "403" in str(exc)
    else:
        raise AssertionError("a 403 on the read must stop the job")
    assert methods == ["GET"]
