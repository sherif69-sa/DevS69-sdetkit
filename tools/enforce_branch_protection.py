from __future__ import annotations

import argparse
import json
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import Any

DEFAULT_HTTP_TIMEOUT_SECONDS = 30
DEFAULT_HTTP_RETRY_ATTEMPTS = 4
DEFAULT_HTTP_RETRY_DELAY_SECONDS = 1.0
TRANSIENT_HTTP_STATUS_CODES = frozenset({500, 502, 503, 504})
DEFAULT_REQUIRED_CHECKS = (
    "ci",
    "maintenance-autopilot",
)


def _retry_delay_seconds(attempt: int) -> float:
    return DEFAULT_HTTP_RETRY_DELAY_SECONDS * (2 ** (attempt - 1))


def _request(
    *,
    token: str,
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
) -> Any:
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, method=method, data=data)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    if payload is not None:
        req.add_header("Content-Type", "application/json")

    for attempt in range(1, DEFAULT_HTTP_RETRY_ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(req, timeout=DEFAULT_HTTP_TIMEOUT_SECONDS) as resp:
                text = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            exhausted = attempt == DEFAULT_HTTP_RETRY_ATTEMPTS
            if exc.code not in TRANSIENT_HTTP_STATUS_CODES or exhausted:
                raise RuntimeError(f"GitHub API error {exc.code} {method} {url}: {body}") from exc
            time.sleep(_retry_delay_seconds(attempt))
            continue
        except urllib.error.URLError as exc:
            if attempt == DEFAULT_HTTP_RETRY_ATTEMPTS:
                raise RuntimeError(f"GitHub API transport error {method} {url}: {exc}") from exc
            time.sleep(_retry_delay_seconds(attempt))
            continue

        if not text:
            return None
        return json.loads(text)

    raise AssertionError("unreachable GitHub API retry state")


def _enabled(live: Mapping[str, Any], key: str) -> bool:
    value = live.get(key)
    return bool(value.get("enabled")) if isinstance(value, Mapping) else bool(value)


def _live_view(live: Mapping[str, Any]) -> dict[str, Any]:
    """The live rule (GitHub's GET shape) in the terms the enforcer sets."""

    checks = live.get("required_status_checks")
    checks = checks if isinstance(checks, Mapping) else {}
    contexts = [str(c.get("context")) for c in checks.get("checks") or [] if isinstance(c, Mapping)]
    reviews = live.get("required_pull_request_reviews")
    return {
        "strict": bool(checks.get("strict")),
        "contexts": sorted(contexts or [str(c) for c in checks.get("contexts") or []]),
        "enforce_admins": _enabled(live, "enforce_admins"),
        "reviews": None
        if not isinstance(reviews, Mapping)
        else {
            "dismiss_stale_reviews": bool(reviews.get("dismiss_stale_reviews")),
            "require_code_owner_reviews": bool(reviews.get("require_code_owner_reviews")),
            "required_approving_review_count": int(
                reviews.get("required_approving_review_count") or 0
            ),
        },
        "restricted": live.get("restrictions") is not None,
        "required_linear_history": _enabled(live, "required_linear_history"),
        "allow_force_pushes": _enabled(live, "allow_force_pushes"),
        "allow_deletions": _enabled(live, "allow_deletions"),
        "required_conversation_resolution": _enabled(live, "required_conversation_resolution"),
        "lock_branch": _enabled(live, "lock_branch"),
    }


def _wanted_view(payload: Mapping[str, Any]) -> dict[str, Any]:
    """The payload in the same terms. `allow_fork_syncing` is left out: it applies to forks,
    and GitHub reads it back as false on a repository that is not one."""

    checks = payload["required_status_checks"]
    reviews = payload["required_pull_request_reviews"]
    return {
        "strict": bool(checks["strict"]),
        "contexts": sorted(str(c["context"]) for c in checks["checks"]),
        "enforce_admins": bool(payload["enforce_admins"]),
        "reviews": None if reviews is None else dict(reviews),
        "restricted": payload["restrictions"] is not None,
        "required_linear_history": bool(payload["required_linear_history"]),
        "allow_force_pushes": bool(payload["allow_force_pushes"]),
        "allow_deletions": bool(payload["allow_deletions"]),
        "required_conversation_resolution": bool(payload["required_conversation_resolution"]),
        "lock_branch": bool(payload["lock_branch"]),
    }


def _live_rule(token: str, url: str) -> Mapping[str, Any] | None:
    """The branch's live protection, or None when the branch has none (404)."""

    try:
        live = _request(token=token, method="GET", url=url)
    except RuntimeError as exc:
        if "GitHub API error 404 " in str(exc):
            return None
        raise
    return live if isinstance(live, Mapping) else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Apply branch protection policy to a GitHub branch."
    )
    parser.add_argument("--owner", required=True)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--branch", default="main")
    parser.add_argument("--token", required=True)
    parser.add_argument(
        "--required-check",
        action="append",
        default=[],
        help="Required status check context (repeatable).",
    )
    parser.add_argument(
        "--required-approving-review-count",
        type=int,
        default=1,
        help="Number of approving reviews required before merge.",
    )
    parser.add_argument(
        "--require-code-owner-reviews",
        action="store_true",
        default=False,
        help="Require CODEOWNERS approval before merge.",
    )
    parser.add_argument(
        "--enforce-admins",
        action="store_true",
        default=False,
        help="Apply pull request restrictions to admins as well.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print resolved branch-protection payload and skip GitHub API write.",
    )
    parser.add_argument(
        "--disable-pr-reviews",
        action="store_true",
        help="Disable pull-request review requirements entirely.",
    )
    args = parser.parse_args(argv)

    checks = args.required_check or list(DEFAULT_REQUIRED_CHECKS)
    required_pull_request_reviews: dict[str, Any] | None
    if args.disable_pr_reviews:
        required_pull_request_reviews = None
    else:
        required_pull_request_reviews = {
            "dismiss_stale_reviews": True,
            "require_code_owner_reviews": args.require_code_owner_reviews,
            "required_approving_review_count": args.required_approving_review_count,
        }
    payload = {
        "required_status_checks": {
            "strict": True,
            "checks": [{"context": c} for c in checks],
        },
        "enforce_admins": args.enforce_admins,
        "required_pull_request_reviews": required_pull_request_reviews,
        "restrictions": None,
        "required_linear_history": True,
        "allow_force_pushes": False,
        "allow_deletions": False,
        "required_conversation_resolution": True,
        "lock_branch": False,
        "allow_fork_syncing": True,
    }
    if args.dry_run:
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 0
    url = f"https://api.github.com/repos/{args.owner}/{args.repo}/branches/{args.branch}/protection"
    # Write only a change: every write fires `branch_protection_rule`, which runs Scorecard a
    # second time against the same commit as the push that ran this job.
    live = _live_rule(args.token, url)
    if live is not None and _live_view(live) == _wanted_view(payload):
        print(f"Branch protection already matches for {args.owner}/{args.repo}:{args.branch}")
        print(f"Required checks: {checks}")
        return 0
    _request(token=args.token, method="PUT", url=url, payload=payload)
    print(f"Branch protection enforced for {args.owner}/{args.repo}:{args.branch}")
    print(f"Required checks: {checks}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
