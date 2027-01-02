from __future__ import annotations

import argparse
import difflib
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from ..failure_vector_adapters import extract_ecosystem_failure_vector
from ..repo_model import CheckScript, TestSuite, build_repo_model
from ..state_dir import project_state_dir, shown
from ..suite_readers import (
    STALE_CTEST,
    CTestResults,
    GoOrder,
    MavenTests,
    NodeTests,
    RustWorkspaceTests,
    rust_toolchain_refusal,
    suite_environment_problem,
    suite_evidence,
    suite_workspace,
    unresolved_ctest,
)
from ..utils.bools import coerce_bool
from ..verdict import (
    build_verdict,
    combine_verdicts,
    git_provenance,
    normalize_decision,
    verdict_from_artifact,
)
from .gate_config import (
    ProjectPytest,
    StepPlan,
    load_gate_config,
    local_rust_toolchain,
    plan_check,
    plan_mypy,
    plan_pytest,
    plan_ruff,
    plan_suite,
    project_pytest,
)
from .latest_run import SETUP_STEPS, failure_rank, record_latest_run
from .project_env import (
    ProjectPython,
    checkout_problem,
    merge_setup_commands,
    missing_tool_problem,
    missing_tool_setup,
    mypy_environment_problem,
    pytest_environment_problem,
    reinstall_project_command,
    resolve_project_python,
    setup_command,
    tagless_clone_problem,
    uninstalled_tool_problem,
)
from .project_env import mypy_command as _mypy_command

AVAILABLE_STEPS = [
    "ruff_fix",
    "ruff_format_apply",
    "doctor",
    "ci_templates",
    "secrets",
    "ruff",
    "ruff_format",
    "mypy",
    "pytest",
    "lint",
    "format",
    "types",
    "tests",
]
# Steps that run a workspace's own command there: its check scripts and its test suite.
_WORKSPACE_STEP_PREFIXES = ("lint:", "format:", "types:", "tests:")


def _normalize_gate_payload(payload: dict[str, object]) -> dict[str, object]:
    out: dict[str, object] = dict(payload)
    root = out.get("root")
    root_str = root if isinstance(root, str) else ""
    root_posix = root_str.replace("\\", "/")

    def normalize_command(sd: dict[str, object]) -> None:
        cmd = sd.get("cmd")
        if isinstance(cmd, list):
            new_cmd: list[object] = []
            for tok in cmd:
                if isinstance(tok, str):
                    tok_posix = tok.replace("\\", "/")
                    if root_str and (
                        tok in (root_str, root_posix) or tok_posix.startswith(root_posix + "/")
                    ):
                        tok = tok_posix.replace(root_posix, "<repo>", 1)
                    base = tok_posix.rsplit("/", 1)[-1].lower()
                    if ("/" in tok_posix) and (base.startswith("python")):
                        tok = "python"
                new_cmd.append(tok)
            sd["cmd"] = new_cmd

    out["root"] = "<repo>"
    out.pop("environment", None)
    steps = out.get("steps")
    if isinstance(steps, list):
        new_steps: list[object] = []
        for s in steps:
            if isinstance(s, dict):
                sd: dict[str, object] = dict(s)
                sd.pop("duration_ms", None)
                sd.pop("stdout", None)
                sd.pop("stderr", None)
                normalize_command(sd)
                chain = sd.get("chain")
                if isinstance(chain, list):
                    normalized_chain: list[object] = []
                    for item in chain:
                        if isinstance(item, dict):
                            item = dict(item)
                            normalize_command(item)
                        normalized_chain.append(item)
                    sd["chain"] = normalized_chain
                new_steps.append(sd)
            else:
                new_steps.append(s)
        out["steps"] = new_steps
    return out


def _stable_json(data: dict[str, object]) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n"


def _baseline_snapshot_path(root: Path, profile: str) -> Path:
    name = "gate.release.snapshot.json" if profile == "release" else "gate.fast.snapshot.json"
    return root / ".sdetkit" / name


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _launchable(cmd: list[str]) -> list[str]:
    """The command with its program found on PATH. On Windows `npm`, `pnpm`, `yarn` and other
    launchers are `.cmd` files, which only a PATH lookup that tries PATHEXT finds; started by
    their bare name, Windows cannot find them."""

    if not cmd or "/" in cmd[0] or "\\" in cmd[0]:
        return cmd
    found = shutil.which(cmd[0])
    return [found, *cmd[1:]] if found else cmd


SECRETS_COMMAND = ["python", "-m", "sdetkit", "security", "scan", "--secrets-only"]


def _secrets_step(root: Path) -> dict[str, Any]:
    """The secrets scan as a step: credentials committed to the repository fail it.

    It runs in this process (the scan reads files only); its command is the one that shows
    the same findings.
    """

    from .security_gate import SecurityScanError, fixture_keys_note, scan_repo

    started = time.time()
    try:
        hits = scan_repo(root, secrets_only=True)
    except (OSError, SecurityScanError) as exc:
        return {
            "cmd": SECRETS_COMMAND,
            "rc": 2,
            "ok": False,
            "duration_ms": int((time.time() - started) * 1000),
            "stdout": "",
            "stderr": f"the secrets scan could not read the repository: {exc}\n",
        }
    # A private key under a test directory is a test fixture (info level): named, not counted.
    # The counted credentials come first, one line each, and the fixtures in one line after
    # them, so the first line and the tail of the output are a credential that failed the step.
    counted = [hit for hit in hits if hit.severity != "info"]
    lines = [f"{hit.path}:{hit.line}: {hit.rule_id} {hit.message}" for hit in counted]
    fixtures = [hit.path for hit in hits if hit.severity == "info"]
    step: dict[str, Any] = {
        "cmd": SECRETS_COMMAND,
        "rc": 1 if counted else 0,
        "ok": not counted,
        "duration_ms": int((time.time() - started) * 1000),
        "stdout": "".join(f"{line}\n" for line in lines),
        "stderr": "",
    }
    if fixtures:
        step["note"] = fixture_keys_note(fixtures)
        step["stdout"] += f"{step['note']}\n"
    return step


def _run(cmd: list[str], cwd: Path, env: dict[str, str] | None = None) -> dict[str, Any]:
    started = time.time()
    try:
        # A suite or tool printing non-UTF-8 bytes must not crash the gate with UnicodeDecodeError.
        proc = subprocess.run(
            _launchable(cmd),
            cwd=cwd,
            env={**os.environ, **env} if env else None,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            check=False,
        )
    except OSError as exc:  # the program is gone or cannot be started: the step fails, not the gate
        return {
            "cmd": cmd,
            "rc": 127,
            "ok": False,
            "duration_ms": int((time.time() - started) * 1000),
            "stdout": "",
            "stderr": f"{cmd[0] if cmd else 'the command'} could not start: {exc}\n",
        }
    dur_ms = int((time.time() - started) * 1000)
    return {
        "cmd": cmd,
        "rc": proc.returncode,
        "ok": proc.returncode == 0,
        "duration_ms": dur_ms,
        "stdout": proc.stdout,
        "stderr": proc.stderr,
    }


def _run_with(cmd: list[str], cwd: Path, env: dict[str, str]) -> dict[str, Any]:
    """`_run`, with the variables the project's CI sets for the command (RUSTFLAGS)."""

    return _run(cmd, cwd=cwd, env=env) if env else _run(cmd, cwd=cwd)


def _run_chain(
    commands: list[list[str]],
    cwd: Path,
    env: dict[str, str] | None = None,
    *,
    order: GoOrder | None = None,
    evidence: MavenTests | CTestResults | RustWorkspaceTests | NodeTests | None = None,
) -> dict[str, Any]:
    """Run a workspace's configure/build/test commands in order, stopping at the first failure."""

    started = time.time()
    chain: list[dict[str, Any]] = []
    result: dict[str, Any] = {"cmd": [], "rc": 0, "ok": True, "stdout": "", "stderr": ""}
    for cmd in commands:
        result = _run_with(cmd, cwd, env or {})
        chain.append({"cmd": result.get("cmd", cmd), "rc": result.get("rc")})
        if order:
            result["stdout"] = order.read(
                result.get("stdout", ""), result.get("stderr", ""), result.get("rc")
            )
            if order.failed or order.problem:
                result["ok"] = False
        if not result.get("ok"):
            break
        if evidence and not evidence.read(cmd, result.get("stdout", ""), result.get("stderr", "")):
            result["ok"] = False
            break
    # stdout/stderr belong to the last command run, so a failure is diagnosed
    # from the command that failed rather than from earlier configure output.
    return {
        **result,
        "ok": bool(result.get("ok", True)),
        "duration_ms": int((time.time() - started) * 1000),
        "chain": chain,
    }


def _trim_go_output(steps: list[dict[str, Any]]) -> None:
    """Bound the verbose output after diagnosis, keeping the failure and final summary."""

    for step in steps:
        if (step.get("cmd") or [])[:3] != ["go", "test", "-json"]:
            continue
        for stream in ("stdout", "stderr"):
            text = step.get(stream, "")
            if len(text) > 8000:
                start = max(0, text.find("--- FAIL:"))
                start = min(start, len(text) - 8000)
                step[stream] = f"{text[start : start + 4000]}\n...\n{text[-4000:]}"


def _step_command(step: dict[str, Any]) -> str:
    """A step's command as a shell runs it, with the variables it ran with:
    `env RUSTFLAGS=-Dwarnings cargo test`."""

    command = shlex.join(str(token) for token in step.get("cmd") or [])
    env = step.get("env")
    if not command or not isinstance(env, dict) or not env:
        return command
    return f"{shlex.join(['env', *(f'{name}={value}' for name, value in env.items())])} {command}"


def _check_step(root: Path, check: CheckScript) -> dict[str, Any]:
    step: dict[str, Any] = {
        "id": check.step_id,
        "working_directory": check.working_directory,
        "script": check.script,
        **_run_with(check.argv(), root / check.working_directory, check.environment),
    }
    if check.env:
        step["env"], step["env_from"] = check.environment, check.env_from
    return step


def _mark_toolchain_refusal(step: dict[str, Any], check: CheckScript, root: Path) -> None:
    """A Rust check that failed on what this toolchain refuses (a flag or an argument the CI
    passes, code only a nightly toolchain builds where the CI builds it there) checked nothing:
    NOT_RUN, with the command that gets the CI's toolchain."""

    if step.get("ok") or check.ecosystem != "rust":
        return
    as_suite = TestSuite(check.ecosystem, check.working_directory, (check.command,),
                         env=check.env, env_from=check.env_from, toolchains=check.toolchains)  # fmt: skip
    output = f"{step.get('stdout', '')}\n{step.get('stderr', '')}"
    refused = rust_toolchain_refusal(output, as_suite, rerun="python -m sdetkit gate fast",
                                     root=root, cargo_arguments=True)  # fmt: skip
    if refused is not None:
        _mark_environment_problem(step, refused.reason, refused.next_command)


def _run_check(root: Path, check: CheckScript) -> dict[str, Any]:
    """A check script, run as the CI runs it (clippy with its lint flags and RUSTFLAGS).

    clippy fails the gate on what the CI fails on. Lints differ between clippy versions, so when
    it fails here and the CI denies some of its lints on another toolchain (semver's nightly
    clippy job, a stable one here), clippy runs again without them: what still fails blocks,
    and a pass is a `review` (a person looks; the CI's toolchain may not report those lints).
    What this toolchain refuses reads NOT_RUN, never a failure of the code.
    """

    step = _check_step(root, check)
    if step["ok"] or check.ecosystem != "rust":
        return step
    blocking = check.without_toolchain_lints()
    here = None
    if check.toolchains and blocking != check:
        from ..rust_ci import toolchain_matches

        here = local_rust_toolchain(root / check.working_directory)
        if here is None or not any(toolchain_matches(name, *here) for name in check.toolchains):
            retried = _check_step(root, blocking)
            if not retried["ok"]:
                _mark_toolchain_refusal(retried, blocking, root)
                return retried
            _mark_toolchain_refusal(step, check, root)
            if step.get("environment_problem"):
                return step
            shown_here = f"{here[0]} {here[1]}" if here else "a version rustc did not name"
            step["ok"] = True
            step["review"] = (
                f"clippy fails here only on lints the CI denies on {', '.join(check.toolchains)}, "
                f"and passes without them; this toolchain ({shown_here}) may report lints that "
                "one does not, so look before shipping"
            )
            return step
    _mark_toolchain_refusal(step, check, root)
    return step


def _write_output(text: str, out: str | None) -> None:
    if out:
        p = Path(out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)


def _load_json_payload(path: str) -> dict[str, Any]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"gate trend: expected JSON object in {path}")
    return payload


def _run_trend(ns: argparse.Namespace) -> int:
    baseline = _load_json_payload(str(ns.baseline))
    current = _load_json_payload(str(ns.current))

    baseline_ok = coerce_bool(baseline.get("ok"), default=False)
    current_ok = coerce_bool(current.get("ok"), default=False)
    baseline_failed = len(list(baseline.get("failed_steps", []) or []))
    current_failed = len(list(current.get("failed_steps", []) or []))

    payload = {
        "ok": True,
        "baseline": str(ns.baseline),
        "current": str(ns.current),
        "baseline_ok": baseline_ok,
        "current_ok": current_ok,
        "failed_steps_baseline": baseline_failed,
        "failed_steps_current": current_failed,
        "failed_steps_delta": current_failed - baseline_failed,
        "status_delta": "improved"
        if current_ok and not baseline_ok
        else "regressed"
        if baseline_ok and not current_ok
        else "unchanged",
    }
    if str(ns.format) == "json":
        _write_output(json.dumps(payload, ensure_ascii=True, sort_keys=True) + "\n", ns.out)
        return 0

    lines = [
        "gate trend",
        f"baseline_ok={baseline_ok} current_ok={current_ok} status_delta={payload['status_delta']}",
        (
            "failed_steps "
            f"baseline={baseline_failed} current={current_failed} delta={payload['failed_steps_delta']}"
        ),
    ]
    _write_output("\n".join(lines) + "\n", ns.out)
    return 0


def _parse_step_filter(raw: str | None) -> set[str]:
    if not raw:
        return set()
    items = [part.strip() for part in raw.split(",")]
    return {item for item in items if item}


def _parse_context_entries(entries: list[str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for entry in entries or []:
        raw = str(entry).strip()
        if not raw:
            continue
        key, sep, value = raw.partition("=")
        if not sep or not key.strip():
            raise ValueError(f"gate: invalid --work-context entry '{entry}' (expected KEY=VALUE)")
        out[key.strip()] = value.strip()
    return out


def _request_context(ns: argparse.Namespace) -> dict[str, Any]:
    return {
        "work_id": str(getattr(ns, "work_id", "") or "").strip(),
        "work_context": _parse_context_entries(list(getattr(ns, "work_context", []) or [])),
    }


def _nested_next_action(step: dict[str, Any] | None) -> dict[str, str] | None:
    """Return the ``next_action`` card a failing sdetkit sub-step already computed.

    Steps such as ``doctor`` emit JSON with their own diagnosis; re-parsing that
    JSON as a log would surface the whole document as the "first failure".
    """

    if not isinstance(step, dict):
        return None
    try:
        data = json.loads(str(step.get("stdout", "") or ""))
    except (TypeError, ValueError):
        return None
    card = data.get("next_action") if isinstance(data, dict) else None
    if not isinstance(card, dict):
        return None
    return {key: str(card.get(key, "") or "") for key in _NEXT_ACTION_KEYS}


_NEXT_ACTION_KEYS = ("classification", "first_failure", "affected_file", "next_command")


def _inside_root(path: str, root: object) -> str:
    """A tool's absolute path (eslint prints them) as the repository-relative path."""

    if not path or not isinstance(root, str) or not root or not Path(path).is_absolute():
        return path
    try:
        return Path(path).relative_to(root).as_posix()
    except ValueError:
        return path


def _next_action_card(payload: dict[str, Any]) -> dict[str, str]:
    profile = str(payload.get("profile", "fast") or "fast")
    ok = coerce_bool(payload.get("ok"), default=False)
    failed_steps = [str(step) for step in (payload.get("failed_steps") or [])]
    recommendations = [
        str(item) for item in (payload.get("recommendations") or []) if str(item).strip()
    ]
    if ok and not failed_steps:
        next_command = (
            "python -m sdetkit gate release --format json --out build/release-preflight.json"
            if profile == "fast"
            else "python -m sdetkit doctor --format json --out build/doctor.json"
        )
        return {
            "decision": "CONTINUE",
            "classification": "",
            "first_failure": "",
            "affected_file": "",
            "next_command": next_command,
            "authority": "review-first",
        }

    steps = payload.get("steps")
    by_id = {
        str(step.get("id", "")): step
        for step in (steps if isinstance(steps, list) else [])
        if isinstance(step, dict)
    }
    # A code failure outranks a setup check (doctor), which outranks a check that could not
    # run against this repository.
    ranked = sorted(failed_steps, key=lambda s: failure_rank(by_id.get(s, {"id": s})))
    first_step_id = (ranked or ["unknown"])[0]
    first_step = by_id.get(first_step_id)
    log_text = ""
    if isinstance(first_step, dict):
        log_text = f"{first_step.get('stdout', '')}\n{first_step.get('stderr', '')}"

    classification = "unknown"
    first_failure = first_step_id
    affected_file = ""
    next_command = (
        recommendations[0]
        if recommendations
        else (
            f"python -m sdetkit gate {profile} --format json"
            if profile in {"fast", "release"}
            else "python -m sdetkit doctor --format json --out build/doctor.json"
        )
    )
    if isinstance(first_step, dict) and first_step.get("environment_problem"):
        # A code failure would rank first, so no failed step ran: one command sets up each of
        # them (the tag fetch one names as well as the tool another one needs), then reruns.
        setups = [
            str(by_id[step_id].get("next_command") or "")
            for step_id in ranked
            if by_id.get(step_id, {}).get("environment_problem")
        ]
        rerun = f"python -m sdetkit gate {profile}" if profile in {"fast", "release"} else ""
        return {
            "decision": "NOT_RUN",
            "classification": "environment",
            "first_failure": str(first_step["environment_problem"]),
            "affected_file": "",
            "next_command": merge_setup_commands(setups, rerun=rerun) or next_command,
            "authority": "review-first",
        }
    nested = _nested_next_action(first_step)
    if nested is not None:
        return {
            "decision": "NO-SHIP",
            "classification": nested.get("classification") or first_step_id,
            "first_failure": nested.get("first_failure") or first_step_id,
            "affected_file": nested.get("affected_file", ""),
            "next_command": nested.get("next_command") or next_command,
            "authority": "review-first",
        }
    if first_step and first_step.get("failure_reason"):
        return {
            "decision": "NO-SHIP",
            "classification": "test",
            "first_failure": first_step["failure_reason"],
            "affected_file": "",
            "next_command": first_step["failure_verify"],
            "authority": "review-first",
        }
    if log_text.strip():
        vector = extract_ecosystem_failure_vector(log_text, check=first_step_id).vector
        classification = vector.failure_class or "unknown"
        first_failure = vector.actual_failure or vector.first_failing_line or first_step_id
        affected_file = _inside_root(
            vector.affected_files[0] if vector.affected_files else "", payload.get("root")
        )
        # A workspace's own command (`npm run lint`, run in its folder) already replays the
        # failure; the log's generic repro (`npx eslint .`) would not run there.
        if vector.local_repro_command and not first_step_id.startswith(_WORKSPACE_STEP_PREFIXES):
            next_command = vector.local_repro_command
            # The gate may have run in another repository or interpreter. The
            # follow-up must replay there too, not in the caller's directory.
            root = payload.get("root")
            try:
                argv = shlex.split(next_command)
            except ValueError:
                argv = []
            python_index = 1 if argv and argv[0] == "PYTHONPATH=src" else 0
            if (
                isinstance(root, str)
                and root
                and root != "<repo>"
                and len(argv) > python_index
                and argv[python_index] == "python"
            ):
                environment = payload.get("environment")
                python = environment.get("python") if isinstance(environment, dict) else None
                if isinstance(python, str) and python:
                    argv[python_index] = python
                next_command = f"cd {shlex.quote(root)} && {shlex.join(argv)}"
    return {
        "decision": "NO-SHIP",
        "classification": classification,
        "first_failure": first_failure,
        "affected_file": affected_file,
        "next_command": next_command,
        "authority": "review-first",
    }


def _attach_next_action(payload: dict[str, Any]) -> dict[str, Any]:
    payload["next_action"] = _next_action_card(payload)
    return payload


def _attach_verdict(payload: dict[str, Any], *, source: str, root: Path) -> dict[str, Any]:
    card = payload.get("next_action") or {}
    payload["provenance"] = git_provenance(root)
    failed = [str(step) for step in payload.get("failed_steps", [])]
    problems = {
        str(step.get("id")): str(step["environment_problem"])
        for step in payload.get("steps", [])
        if isinstance(step, dict) and step.get("environment_problem")
    }
    reasons = {
        str(step["id"]): str(step["failure_reason"])
        for step in payload.get("steps", [])
        if isinstance(step, dict) and step.get("failure_reason")
    }
    if failed and all(step in problems for step in failed):
        # Nothing failed in the code: the checks could not run against this repository.
        payload["verdict"] = build_verdict(
            source=source,
            decision="NOT_RUN",
            reasons=[
                f"{step} did not run against this repository: {problems[step]}" for step in failed
            ],
            next_action=str(card.get("next_command") or ""),
        )
        return payload
    payload["verdict"] = build_verdict(
        source=source,
        decision="NO-SHIP" if failed else (card.get("decision") or "CONTINUE"),
        reasons=[
            f"{step} did not run against this repository: {problems[step]}"
            if step in problems
            else reasons.get(step, f"step failed: {step}")
            for step in failed
        ],
        next_action=str(card.get("next_command") or ""),
    )
    return payload


def _format_next_action_text(payload: dict[str, Any]) -> list[str]:
    card = payload.get("next_action")
    if not isinstance(card, dict):
        return []
    lines = ["next_action:"]
    for key in (
        "decision",
        "classification",
        "first_failure",
        "affected_file",
        "next_command",
        "authority",
    ):
        lines.append(f"{key}: {card.get(key, '')}")
    return lines


def _format_text(payload: dict[str, Any]) -> str:
    """The terminal twin of `_format_md`: the verdict first, each step, then what to do."""

    ok = coerce_bool(payload.get("ok"), default=False)
    raw_verdict = payload.get("verdict")
    verdict: dict[str, Any] = raw_verdict if isinstance(raw_verdict, dict) else {}
    decision = str(verdict.get("decision") or ("SHIP" if ok else "NO_SHIP"))
    lines = [f"SDETKit gate fast: {decision}"]
    meaning = _MD_DECISIONS.get(decision, ("", ""))[1]
    if meaning:
        lines.append(meaning)
    environment = payload.get("environment")
    if isinstance(environment, dict):
        lines.append(f"python: {environment.get('python', '')} ({environment.get('source', '')})")
    for step in payload.get("steps", []):
        if step.get("ok"):
            marker = "REVIEW" if step.get("review") else "OK"
        elif step.get("environment_problem"):
            marker = "NOT RUN"
        else:
            marker = "FAIL"
        dur = step.get("duration_ms", 0)
        step_id = step.get("id", "unknown")
        lines.append(f"[{marker}] {step_id} ({dur}ms) rc={step.get('rc')}")
        if step.get("note"):
            lines.append(f"  note: {step['note']}")
        if step.get("ok") and step.get("review"):
            lines.append(f"  review: {step['review']}")
    recorded = {step.get("id") for step in payload.get("steps", [])}
    for step_id in payload.get("failed_steps", []):
        if step_id not in recorded:  # a failure with no step record, such as "configuration"
            lines.append(f"[FAIL] {step_id}")
    for skipped in payload.get("skipped_steps", []):
        lines.append(f"[SKIP] {skipped.get('id', 'unknown')}: {skipped.get('reason', '')}")

    raw_card = payload.get("next_action")
    card: dict[str, Any] = raw_card if isinstance(raw_card, dict) else {}
    first_failure = str(card.get("first_failure") or "")
    if first_failure:
        kind = f" ({card['classification']})" if card.get("classification") else ""
        affected = str(card.get("affected_file") or "")
        where = f" in {affected}" if affected and affected not in first_failure else ""
        lines.append(f"first failure{kind}: {first_failure}{where}")
    reasons = [str(reason) for reason in verdict.get("reasons") or [] if reason]
    if reasons and not first_failure:  # otherwise the reasons restate the first failure
        lines.append("why: " + "; ".join(reasons))
    next_command = verdict.get("next_action") or card.get("next_command")
    if next_command:
        lines.append(f"next: {next_command}")
    for item in payload.get("recommendations", []):
        if item and item != next_command:
            lines.append(f"also: {item}")
    return "\n".join(lines) + "\n"


_MD_DECISIONS = {
    "SHIP": (":white_check_mark:", "Every check ran against this repository and passed."),
    "REVIEW": (":eyes:", "Nothing blocks, but a person should look first."),
    "NOT_RUN": (
        ":white_circle:",
        "The checks could not run against this repository, so nothing was proven either way.",
    ),
    "NO_SHIP": (":x:", "A check failed."),
}


def _md_code(text: object) -> str:
    """Inline code that survives backticks and table pipes in the text."""

    value = " ".join(str(text).split()).replace("|", "\\|")
    fence = "``" if "`" in value else "`"
    return f"{fence}{value}{fence}" if value else ""


def _md_seconds(step: dict[str, Any]) -> str:
    try:
        return f"{float(step.get('duration_ms') or 0) / 1000:.1f}s"
    except (TypeError, ValueError):
        return ""


def _format_md(payload: dict[str, Any]) -> str:
    """The verdict first, then each step, the first failure and the command to run next.

    This is the GitHub job summary and pull request comment of the SDETKit gate action
    (`gate fast --summary-out`), so it names no machine-specific paths except the
    interpreter that ran the checks.
    """

    ok = coerce_bool(payload.get("ok"), default=False)
    raw_verdict = payload.get("verdict")
    verdict: dict[str, Any] = raw_verdict if isinstance(raw_verdict, dict) else {}
    decision = str(verdict.get("decision") or ("SHIP" if ok else "NO_SHIP"))
    icon, meaning = _MD_DECISIONS.get(decision, (":grey_question:", ""))
    lines = [f"### {icon} SDETKit gate fast: {decision}", ""]
    if meaning:
        lines += [meaning, ""]

    rows: list[str] = []
    for step in payload.get("steps", []):
        if step.get("ok"):
            result = ":eyes: review" if step.get("review") else ":white_check_mark: passed"
        elif step.get("environment_problem"):
            result = ":white_circle: not run (environment)"
        elif step.get("failure_reason"):
            result = f":x: {step['failure_reason']}"
        else:
            result = f":x: failed (exit {step.get('rc')})"
        rows.append(f"| {_md_code(step.get('id', 'unknown'))} | {result} | {_md_seconds(step)} |")
    recorded = {step.get("id") for step in payload.get("steps", [])}
    for step_id in payload.get("failed_steps", []):
        if step_id not in recorded:  # a failure with no step record, such as "configuration"
            rows.append(f"| {_md_code(step_id)} | :x: failed | |")
    for skipped in payload.get("skipped_steps", []):
        reason = str(skipped.get("reason", "")).replace("|", "\\|")
        rows.append(f"| {_md_code(skipped.get('id', 'unknown'))} | skipped: {reason} | |")
    if rows:
        lines += ["| Step | Result | Time |", "| --- | --- | --- |", *rows, ""]
    notes = [step for step in payload.get("steps", []) if step.get("note")]
    if notes:
        lines += [f"- {_md_code(step.get('id', 'unknown'))}: {step['note']}" for step in notes]
        lines.append("")
    reviewed = [step for step in payload.get("steps", []) if step.get("ok") and step.get("review")]
    if reviewed:
        lines += [f"- {_md_code(step.get('id', 'unknown'))}: {step['review']}" for step in reviewed]
        lines.append("")

    raw_card = payload.get("next_action")
    card: dict[str, Any] = raw_card if isinstance(raw_card, dict) else {}
    if card.get("first_failure"):
        where = f" in {_md_code(card['affected_file'])}" if card.get("affected_file") else ""
        kind = f" ({card['classification']})" if card.get("classification") else ""
        lines += [f"**First failure{kind}:** {_md_code(card['first_failure'])}{where}", ""]
    reasons = [str(reason) for reason in verdict.get("reasons") or [] if reason]
    if reasons:
        lines += ["**Why:**", *[f"- {reason}" for reason in reasons], ""]
    next_command = verdict.get("next_action") or card.get("next_command")
    if next_command:
        lines += [f"**Next:** {_md_code(next_command)}", ""]
    for item in payload.get("recommendations", []):
        if item and item != next_command:
            lines.append(f"- {item}")
    if payload.get("recommendations"):
        lines.append("")

    environment = payload.get("environment")
    if isinstance(environment, dict) and environment.get("python"):
        lines.append(
            f"Checks ran with {_md_code(environment['python'])} ({environment.get('source', '')})."
            " Nothing was applied, merged or dismissed."
        )
    else:
        lines.append("Nothing was applied, merged or dismissed.")
    return "\n".join(lines) + "\n"


# The secrets scan can fail a release; its pass says nothing about the code.
_NON_CODE_STEPS = SETUP_STEPS | {"secrets"}
_INSTALL_AND_RERUN = "Install the missing tools and re-run: python -m sdetkit gate fast"

_NOTHING_TO_CHECK = (
    "Add tests (tests/ or pytest configuration), or configure ruff or mypy in "
    "pyproject.toml, then run: python -m sdetkit gate fast"
)


def _append_summary(text: str, path: str | None) -> None:
    if not path:
        return
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(text)


def _fast_recommendations(steps: list[dict[str, Any]], failed_steps: list[str]) -> list[str]:
    recommendations: list[str] = []
    # The checks that could not run get one command that sets all of them up, where the first
    # one was: following one of several commands left the others NOT_RUN.
    setups: list[str] = []
    setup_at = -1
    for step in steps:
        step_id = str(step.get("id", ""))
        if step_id not in failed_steps:
            continue
        if step.get("environment_problem"):
            if setup_at < 0:
                setup_at = len(recommendations)
                recommendations.append("")
            setups.append(str(step.get("next_command") or ""))
            continue
        if step.get("isolated_ctest"):
            recommendations.append("python -m sdetkit gate fast --only tests")
            continue
        if step_id.startswith(_WORKSPACE_STEP_PREFIXES):
            command = _step_command(step)
            workdir = str(step.get("working_directory") or ".")
            recommendations.append(
                command if workdir == "." else f"cd {shlex.quote(workdir)} && {command}"
            )
            continue
        if step_id == "doctor":
            recommendations.append(
                "Inspect doctor evidence first: python -m sdetkit doctor --format json --out build/doctor.json."
            )
            continue
        if step_id == "secrets":
            recommendations.append(
                "Remove the credential from the repository and rotate it; to see where it is: "
                "python -m sdetkit security scan --secrets-only"
            )
            continue
        if step_id == "ci_templates":
            recommendations.append(
                "Validate your CI templates under templates/ci (or examples/ci) "
                "or skip this step with --skip ci_templates."
            )
            continue
    if setup_at >= 0:
        recommendations[setup_at] = merge_setup_commands(setups)
    return list(dict.fromkeys(recommendations))


def _environment_step(
    step_id: str, cmd: list[str], problem: str, next_command: str
) -> dict[str, Any]:
    """A step that could not run against this repository, kept as a failure that names why."""

    return {
        "id": step_id,
        "cmd": cmd,
        "rc": None,
        "ok": False,
        "duration_ms": 0,
        "stdout": "",
        "stderr": problem,
        "environment_problem": problem,
        "next_command": next_command,
    }


def _mark_environment_problem(step: dict[str, Any], problem: str | None, next_command: str) -> None:
    if problem and not step.get("ok"):
        step["environment_problem"] = problem
        step["next_command"] = next_command


_STEP_TOOLS = {
    "ruff_fix": "ruff",
    "ruff_format_apply": "ruff",
    "ruff": "ruff",
    "ruff_format": "ruff",
    "mypy": "mypy",
    "pytest": "pytest",
}


def _mark_missing_tools(steps: list[dict[str, Any]], root: Path, env: ProjectPython) -> None:
    """A tool that is not installed checked nothing: that is NOT_RUN, not a code failure.

    The command installs the tool where the project gets it from (`missing_tool_setup`): the
    project's own setup came back to the same NOT_RUN when it does not install the tool.
    """

    for step in steps:
        tool = _STEP_TOOLS.get(str(step.get("id")))
        if tool is None or step.get("environment_problem"):
            continue
        output = f"{step.get('stdout', '')}\n{step.get('stderr', '')}"
        executable = str((step.get("cmd") or [""])[0])
        if missing_tool_problem(output, tool, executable, env) is None:
            continue
        install = missing_tool_setup(root, tool, env)
        _mark_environment_problem(
            step,
            missing_tool_problem(output, tool, executable, env, install),
            f"{install} && python -m sdetkit gate fast",
        )


def _mark_checkout_problem(
    steps: list[dict[str, Any]], root: Path, env: ProjectPython, next_command: str
) -> None:
    """A failing mypy or pytest run says nothing about this checkout when it never saw it."""

    failing = [
        step
        for step in steps
        if step.get("id") in {"mypy", "pytest"}
        and not step.get("ok")
        and not step.get("environment_problem")
    ]
    if not failing:
        return
    problem = checkout_problem(root, env)
    if problem is None:
        return
    for step in failing:
        # mypy reads the checkout's files; only missing dependencies break it.
        if step["id"] == "pytest" or not problem.installed:
            _mark_environment_problem(step, problem.reason, next_command)


def _problems_found(steps: object) -> str:
    """The stderr line of a failed gate, naming the steps that failed, so a CI log that keeps
    only stderr (the report went to --out) still says where to look."""

    failed = [
        str(step.get("id"))
        for step in (steps if isinstance(steps, list) else [])
        if isinstance(step, dict) and step.get("ok") is False and step.get("id")
    ]
    return f"gate: problems found: {', '.join(failed)}\n" if failed else "gate: problems found\n"


def _workspace_pytest_step(
    root: Path,
    suite: TestSuite,
    *,
    project: ProjectPython,
    full: bool = False,
    plan: StepPlan | None = None,
) -> dict[str, Any]:
    from ..doctor_tools import NOT_RUN, PASSED, REVIEW, run_workspace_pytest

    run, findings = run_workspace_pytest(root, suite, project=project, full=full, plan=plan)
    step: dict[str, Any] = {
        "id": run.tool,
        "working_directory": suite.working_directory,
        "cmd": run.command,
        "rc": run.exit_code,
        "ok": run.status in (PASSED, REVIEW),
        "duration_ms": run.duration_ms,
        "stdout": run.summary,
        "stderr": run.reason,
    }
    if run.env:
        step["env"], step["env_from"] = run.env, run.env_from
    if run.status == NOT_RUN:
        _mark_environment_problem(step, run.reason, run.next_command)
    if run.status == REVIEW:
        [review] = findings
        step["review"] = review.message
        step["review_evidence"] = review.output[0]
        step["review_fix"] = review.fix
        step["review_verify"] = review.verify_text()
    elif findings:
        first = findings[0]
        step["failure_reason"] = f"{first.id}: {first.message}"
        step["failure_evidence"] = "\n".join(first.output) or first.message
        step["failure_fix"] = first.fix
        step["failure_verify"] = first.verify_text()
        step["stdout"] = "\n".join([run.summary, *(f"{f.id}: {f.message}" for f in findings)])
    return step


def _run_fast(ns: argparse.Namespace) -> int:
    root = Path(ns.root).resolve()
    only = _parse_step_filter(ns.only)
    skip = _parse_step_filter(ns.skip)
    gate_profile = str(getattr(ns, "profile", "strict") or "strict")

    # External adoption must prove SDETKit can install, run, and emit evidence
    # before enforcing repo-specific quality policy. Keep strict as the default.
    if gate_profile == "adoption" and not only:
        ns.no_ci_templates = True
        ns.no_ruff = True
        ns.no_mypy = True
        ns.no_pytest = True
        ns.no_tests = True
        ns.no_checks = True

    unknown = sorted((only | skip) - set(AVAILABLE_STEPS))
    if unknown:
        sys.stderr.write(f"gate: unknown step id(s): {', '.join(unknown)}\n")
        return 2

    if ns.list_steps:
        sys.stdout.write("\n".join(AVAILABLE_STEPS) + "\n")
        return 0

    def should_run(step_id: str) -> bool:
        if only and step_id not in only:
            return False
        return step_id not in skip

    config = load_gate_config(root)
    if config.errors:
        sys.stderr.write("gate: " + "; ".join(config.errors) + "\n")
        return 2
    model = build_repo_model(root)
    try:
        env = resolve_project_python(root, getattr(ns, "python", None))
    except ValueError as exc:
        sys.stderr.write(f"gate: {exc}\n")
        return 2
    setup_then_rerun = f"{setup_command(root)} && python -m sdetkit gate fast"
    skipped_steps: list[dict[str, str]] = []

    def record_skip(step_id: str, reason: str) -> None:
        skipped_steps.append({"id": step_id, "reason": reason})

    try:
        request_context = _request_context(ns)
    except ValueError as exc:
        sys.stderr.write(str(exc) + "\n")
        return 2
    selected_steps = [step_id for step_id in AVAILABLE_STEPS if should_run(step_id)]
    if not selected_steps:
        empty_payload: dict[str, Any] = {
            "profile": "fast",
            "root": str(root),
            "request_context": request_context,
            "ok": False,
            "steps": [],
            "failed_steps": ["configuration"],
            "recommendations": [
                "No gate steps are enabled. Re-run with at least one step (example: python -m sdetkit gate fast --only doctor).",
                "List available steps with: python -m sdetkit gate fast --list-steps.",
            ],
        }
        _attach_next_action(empty_payload)
        text = (
            _stable_json(empty_payload)
            if ns.format == "json" and ns.stable_json
            else json.dumps(empty_payload, sort_keys=True) + "\n"
            if ns.format == "json"
            else _format_md(empty_payload)
            if ns.format == "md"
            else _format_text(empty_payload)
        )
        _write_output(text, ns.out)
        _append_summary(_format_md(empty_payload), getattr(ns, "summary_out", None))
        return 2

    steps: list[dict[str, Any]] = []

    if (ns.fix or ns.fix_only) and should_run("ruff_fix"):
        steps.append(
            {
                "id": "ruff_fix",
                **_run([*env.runner("ruff"), "check", "--fix", "."], cwd=root),
            }
        )
    if (ns.fix or ns.fix_only) and should_run("ruff_format_apply"):
        steps.append(
            {
                "id": "ruff_format_apply",
                **_run([*env.runner("ruff"), "format", "."], cwd=root),
            }
        )
        if ns.fix_only:
            ns.no_doctor = True
            ns.no_secrets = True
            ns.no_ci_templates = True
            ns.no_ruff = True
            ns.no_mypy = True
            ns.no_pytest = True
            ns.no_tests = True
            ns.no_checks = True

    if not ns.no_doctor and should_run("doctor"):
        if gate_profile == "adoption":
            doctor_cmd = [
                sys.executable,
                "-m",
                "sdetkit",
                "doctor",
                "--checkup",
                "--format",
                "json",
            ]
        else:
            fail_on = "medium" if ns.strict else "high"
            doctor_cmd = [
                sys.executable,
                "-m",
                "sdetkit",
                "doctor",
                "--checkup",
                *config.doctor_args,
                "--fail-on",
                fail_on,
                "--format",
                "json",
            ]
        steps.append({"id": "doctor", **_run(doctor_cmd, cwd=root)})

    ci_templates_requested = config.ci_templates or "ci_templates" in only
    if not ns.no_ci_templates and should_run("ci_templates") and not ci_templates_requested:
        record_skip("ci_templates", "not enabled ([tool.sdetkit.gate] ci_templates = true)")
    elif not ns.no_ci_templates and should_run("ci_templates"):
        steps.append(
            {
                "id": "ci_templates",
                **_run(
                    [
                        sys.executable,
                        "-m",
                        "sdetkit",
                        "ci",
                        "validate-templates",
                        "--root",
                        str(root),
                        "--format",
                        "json",
                        "--strict",
                    ],
                    cwd=root,
                ),
            }
        )

    if not getattr(ns, "no_secrets", False) and should_run("secrets"):
        # A credential committed to the repository fails the gate whatever the tests say.
        steps.append({"id": "secrets", **_secrets_step(root)})

    for ruff_step, ruff_cmd in (("ruff", ["check"]), ("ruff_format", ["format", "--check"])):
        if ns.no_ruff or not should_run(ruff_step):
            continue
        ruff_plan = plan_ruff(
            root, config, force=bool({"ruff", "ruff_format"} & only), command=ruff_cmd[0]
        )
        if ruff_plan.skipped:
            record_skip(ruff_step, ruff_plan.skip_reason)
            continue
        ruff_result = {
            "id": ruff_step,
            **_run([*env.runner("ruff"), *ruff_cmd, *ruff_plan.args], cwd=root),
        }
        if ruff_plan.source:
            ruff_result["targets_from"] = ruff_plan.source
        steps.append(ruff_result)

    if not ns.no_mypy and should_run("mypy"):
        mypy_plan = plan_mypy(root, config, ns.mypy_args, force="mypy" in only)
        if mypy_plan.skipped:
            record_skip("mypy", mypy_plan.skip_reason)
        else:
            if mypy_plan.more:
                commands = [_mypy_command(env, args) for args in (mypy_plan.args, *mypy_plan.more)]
                mypy_step = {"id": "mypy", **_run_chain(commands, cwd=root)}
            else:
                mypy_step = {"id": "mypy", **_run(_mypy_command(env, mypy_plan.args), cwd=root)}
            if mypy_plan.source:
                mypy_step["targets_from"] = mypy_plan.source
            if env.is_sdetkit:
                mypy_output = f"{mypy_step.get('stdout', '')}\n{mypy_step.get('stderr', '')}"
                _mark_environment_problem(
                    mypy_step, mypy_environment_problem(mypy_output, root), setup_then_rerun
                )
            steps.append(mypy_step)

    if not ns.no_pytest and should_run("pytest"):
        pytest_plan = plan_pytest(
            root,
            config,
            ns.pytest_args,
            ns.full_pytest,
            force="pytest" in only and not model.nested_python_suites(),
            model=model,
        )
        # The project's own pytest run: flake-hunter's runs start from it too.
        project_run = project_pytest(root, env.executable, pytest_plan)
        pytest_cmd = project_run.command()
        if pytest_plan.skipped:
            record_skip("pytest", pytest_plan.skip_reason)
        elif model.needs_suite_isolation():
            # Check the root's own JUnit report as well. A passing sibling
            # cannot establish that any root Python tests actually ran.
            steps.append(
                _workspace_pytest_step(
                    root, TestSuite("python", ".", ()), project=env, plan=pytest_plan
                )
            )
        elif "pytest" not in env.tools and not env.is_sdetkit:
            install = missing_tool_setup(root, "pytest", env)
            steps.append(
                _environment_step(
                    "pytest",
                    pytest_cmd,
                    uninstalled_tool_problem("pytest", env, install),
                    f"{install} && python -m sdetkit gate fast",
                )
            )
        else:

            def run_pytest(run: ProjectPytest) -> dict[str, Any]:
                if not run.env:
                    return {"id": "pytest", **_run(run.command(), cwd=root)}
                step = {"id": "pytest", **_run(run.command(), cwd=root, env=run.env)}
                # The project's own test script sets these before pytest; its tests need them.
                step["env_from"], step["env"] = run.env_from, run.env
                return step

            pytest_step = run_pytest(project_run)
            pytest_output = f"{pytest_step.get('stdout', '')}\n{pytest_step.get('stderr', '')}"
            rerun = project_run.past_collection_errors(pytest_output)
            if rerun is not None:
                # A loading error stopped every test: run the rest, so a failure is not hidden.
                pytest_step = run_pytest(rerun)
                pytest_output = f"{pytest_step.get('stdout', '')}\n{pytest_step.get('stderr', '')}"
            _mark_environment_problem(
                pytest_step, pytest_environment_problem(pytest_output, root, env), setup_then_rerun
            )
            tagless = (
                None if pytest_step.get("ok") else tagless_clone_problem(pytest_output, root, env)
            )
            if tagless and not pytest_step.get("environment_problem"):
                # The tests failed on the version a clone without tags gave the project: fetch
                # the tags, then build the project again so its version is computed from them.
                # Never a pretend version: the tests would pass on a version git never had.
                _mark_environment_problem(
                    pytest_step,
                    tagless[0],
                    f"{tagless[1]} && {reinstall_project_command(root)} && python -m sdetkit gate fast",
                )
            steps.append(pytest_step)

        for suite in model.nested_python_suites():
            steps.append(
                _workspace_pytest_step(
                    root,
                    suite,
                    project=env,
                    full=ns.full_pytest,
                )
            )

    _mark_missing_tools(steps, root, env)
    _mark_checkout_problem(steps, root, env, setup_then_rerun)

    unrunnable: list[dict[str, str]] = []
    for check in () if getattr(ns, "no_checks", False) else model.check_scripts:
        if not should_run(check.kind):
            continue
        check_plan = plan_check(root, check)
        if check_plan.skipped:
            record_skip(check.step_id, check_plan.skip_reason)
            unrunnable.append({"id": check.step_id, "reason": check_plan.skip_reason})
            continue
        steps.append(_run_check(root, check))
    if not getattr(ns, "no_tests", False) and should_run("tests"):
        if gap := unresolved_ctest(model):
            record_skip("tests:cpp:selection", gap)
            unrunnable.append({"id": "tests:cpp:selection", "reason": gap})
        for suite in model.non_python_suites():
            suite_plan = plan_suite(root, suite)
            if suite_plan.skipped:
                record_skip(suite.step_id, suite_plan.skip_reason)
                unrunnable.append({"id": suite.step_id, "reason": suite_plan.skip_reason})
                continue
            order = GoOrder.for_suite(suite, root, "python -m sdetkit gate fast")
            evidence = suite_evidence(suite, "python -m sdetkit gate fast", root=root)
            with suite_workspace(root, suite, order) as workspace:
                if workspace is None:
                    record_skip(suite.step_id, STALE_CTEST)
                    unrunnable.append({"id": suite.step_id, "reason": STALE_CTEST})
                    continue
                folder, commands = workspace
                suite_step = {
                    "id": suite.step_id,
                    "working_directory": suite.working_directory,
                    **_run_chain(
                        commands,
                        folder,
                        suite.environment,
                        order=order,
                        evidence=evidence,
                    ),
                }
            if suite.env:  # the CI's RUSTFLAGS: a warning it denies fails here too
                suite_step["env"], suite_step["env_from"] = suite.environment, suite.env_from
            output = f"{suite_step.get('stdout', '')}\n{suite_step.get('stderr', '')}"
            problem = order.problem if order else None
            if evidence.problem:
                if suite_step["ok"]:
                    suite_step["ok"] = False
                    problem = evidence.problem
                else:
                    suite_step["note"] = evidence.problem.reason
            elif isinstance(evidence, CTestResults) and evidence.executed:
                suite_step["ctest_tests_executed"] = evidence.executed
            elif isinstance(evidence, MavenTests) and evidence.executed:
                suite_step["maven_tests_executed"] = evidence.executed
                suite_step["maven_options_from_env"] = _maven_options_from_env()
            suite_reviews = order.findings if order else []
            if evidence.finding and evidence.finding.severity == "medium" and suite_step["ok"]:
                suite_reviews = [evidence.finding]
            if problem:
                _mark_environment_problem(suite_step, problem.reason, problem.next_command)
            elif evidence.finding and evidence.finding.severity == "high":
                suite_step["failure_reason"] = evidence.finding.message
                suite_step["failure_evidence"] = evidence.finding.output[0]
                suite_step["failure_verify"] = evidence.finding.verify_text()
                suite_step["failure_fix"] = evidence.finding.fix
            elif suite_reviews:
                first = suite_reviews[0]
                suite_step["ok"] = True
                suite_step["review"] = " ".join(item.message for item in suite_reviews)[:4000]
                # The end of a long JSON stream can omit even the panic that failed the run.
                suite_step["review_evidence"] = "\n".join(
                    f"{item.id}: {item.output[0] if item.output else item.message}"
                    for item in suite_reviews
                )[:4000]
                suite_step["review_fix"] = first.fix
                suite_step["review_verify"] = first.verify_text()
            elif not suite_step["ok"]:
                # A toolchain too old for the project, or dependencies that could not be
                # downloaded, says nothing about the code: NOT_RUN, naming the cause.
                problem = suite_environment_problem(
                    output,
                    suite,
                    suite_step.get("rc"),
                    root,
                    rerun="python -m sdetkit gate fast",
                )
                if problem is not None:
                    _mark_environment_problem(suite_step, problem.reason, problem.next_command)
            if folder != root / suite.working_directory:
                # A direct CTest command would use the original stale tree.
                suite_step["isolated_ctest"] = True
                for key in ("failure_verify", "review_verify"):
                    if key in suite_step:
                        suite_step[key] = "python -m sdetkit gate fast --only tests"
            steps.append(suite_step)

    failed = [s["id"] for s in steps if not s.get("ok", False)]
    gate_payload: dict[str, Any] = {
        "profile": "fast",
        "gate_profile": gate_profile,
        "root": str(root),
        "request_context": request_context,
        "repo": {
            "languages": list(model.languages),
            "ci_systems": list(model.ci_systems),
            "test_suites": [suite.step_id for suite in model.test_suites],
        },
        # A detected suite whose tool is missing proved nothing: like a Python tool that is
        # not installed, it fails the gate.
        "ok": not failed and not unrunnable,
        "failed_steps": failed,
        "steps": steps,
        "environment": env.as_dict(),
    }
    if skipped_steps:
        gate_payload["skipped_steps"] = skipped_steps
    recommendations = _fast_recommendations(steps, failed)
    if recommendations:
        gate_payload["recommendations"] = recommendations
    _attach_next_action(gate_payload)
    _attach_verdict(gate_payload, source="gate fast", root=root)
    # Steps about the repository's own code: lint, format, types and tests.
    code_steps = [s for s in steps if s["id"] not in _NON_CODE_STEPS]
    # A detected suite the caller left out (--no-tests, --skip tests) still counts.
    tests_detected = bool(model.test_suites) or not any(
        item.get("id") == "pytest" for item in skipped_steps
    )
    if gate_payload["ok"] and not code_steps and not unrunnable and not tests_detected:
        # Detection found nothing to run: a passing doctor says nothing about the code.
        gate_payload["verdict"] = build_verdict(
            source="gate fast",
            decision="NOT_RUN",
            reasons=[
                "nothing in this repository was checked: no tests, and no ruff or mypy "
                "configuration"
            ],
            next_action=_NOTHING_TO_CHECK,
        )
    if unrunnable and not failed:
        # Green steps do not prove a release when the repository's own tests never ran.
        reasons = [f"{item['id']} did not run: {item['reason']}" for item in unrunnable]
        next_command = (
            "Resolve the CTest directory and test selection, then run python -m sdetkit gate fast"
            if unrunnable[0]["id"] == "tests:cpp:selection"
            else _INSTALL_AND_RERUN
        )
        gate_payload["next_action"] = {
            "decision": "NOT_RUN",
            "classification": "environment",
            "first_failure": reasons[0],
            "affected_file": "",
            "next_command": next_command,
            "authority": "review-first",
        }
        gate_payload["verdict"] = build_verdict(
            source="gate fast",
            decision="NOT_RUN",
            reasons=reasons,
            next_action=next_command,
        )
    reviews = [step for step in steps if step.get("ok") and step.get("review")]
    if reviews and gate_payload["verdict"].get("decision") == "SHIP":
        # The ordinary suite passed but a shuffled test failed, or a lint failed only
        # with flags the CI denies on another toolchain.
        reasons = [f"{step['id']}: {step['review']}" for step in reviews]
        command = reviews[0].get("review_verify")
        if not command:
            command = _step_command(reviews[0])
            workdir = str(reviews[0].get("working_directory") or ".")
            command = command if workdir == "." else f"cd {shlex.quote(workdir)} && {command}"
        gate_payload["next_action"] = {
            "decision": "REVIEW",
            "classification": "test" if reviews[0]["id"].startswith("tests:") else "toolchain",
            "first_failure": reasons[0],
            "affected_file": "",
            "next_command": command,
            "authority": "review-first",
        }
        gate_payload["verdict"] = build_verdict(
            source="gate fast", decision="REVIEW", reasons=reasons, next_action=command
        )

    _trim_go_output(steps)
    if ns.format == "json":
        if getattr(ns, "stable_json", False):
            rendered = _stable_json(_normalize_gate_payload(gate_payload))
        else:
            rendered = json.dumps(gate_payload, sort_keys=True) + "\n"
    elif ns.format == "md":
        rendered = _format_md(gate_payload)
    else:
        rendered = _format_text(gate_payload)

    record_latest_run(root, gate_payload)
    _write_output(rendered, ns.out)
    _append_summary(_format_md(gate_payload), getattr(ns, "summary_out", None))

    if gate_payload["ok"]:
        return 0
    sys.stderr.write(_problems_found(gate_payload.get("steps")))
    return 2


def _normalize_release_cmd(cmd: list[str], root: Path) -> list[str]:
    root_str = str(root)
    root_posix = root.as_posix()
    out: list[str] = []
    for tok in cmd:
        if tok == sys.executable:
            out.append("python")
            continue
        tok_posix = tok.replace("\\", "/")
        in_cache = shown(tok, root)
        if in_cache != tok_posix:
            # The project's state folder reads the same on every machine.
            out.append(in_cache)
            continue
        if tok in (root_str, root_posix) or tok_posix.startswith(root_posix + "/"):
            out.append(tok_posix.replace(root_posix, "<repo>", 1))
            continue
        out.append(tok_posix if "\\" in tok else tok)
    return out


def _format_release_text(payload: dict[str, Any]) -> str:
    decision = (payload.get("verdict") or {}).get("decision")
    status = "OK" if payload.get("ok") else "FAIL"
    if payload.get("ok") and decision and decision != "SHIP":
        status = decision
    lines = [f"gate release: {status}"]
    for step in payload.get("steps", []):
        status = (
            "DRY"
            if step.get("dry_run")
            else (step.get("decision", "OK") if step.get("ok") else "FAIL")
        )
        lines.append(f"[{status}] {step.get('id')} rc={step.get('rc')}")
    if payload.get("failed_steps"):
        lines.append("failed_steps:")
        for item in payload["failed_steps"]:
            lines.append(f"- {item}")
    if payload.get("recommendations"):
        lines.append("recommendations:")
        for item in payload["recommendations"]:
            lines.append(f"- {item}")
    lines.extend(_format_next_action_text(payload))
    return "\n".join(lines) + "\n"


def _release_recommendations(failed_steps: list[str]) -> list[str]:
    mapping = {
        "doctor_release": "Inspect release readiness output: python -m sdetkit doctor --release --format json --out build/doctor-release.json.",
        "gate_fast": "Inspect fast gate evidence: python -m sdetkit gate fast --format json --stable-json --out build/gate-fast.json.",
        "code_scanning": (
            "Inspect security scanning output: python -m sdetkit security scan --format sarif "
            "--output build/code-scanning.sarif --fail-on high."
        ),
    }
    return [mapping[s] for s in failed_steps if s in mapping]


def _normalize_release_steps(steps: list[dict[str, Any]], root: Path) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for step in steps:
        cleaned: dict[str, Any] = dict(step)
        cleaned.pop("duration_ms", None)
        cleaned.pop("stdout", None)
        cleaned.pop("stderr", None)
        step_cmd = cleaned.get("cmd")
        if isinstance(step_cmd, list):
            cleaned["cmd"] = _normalize_release_cmd([str(t) for t in step_cmd], root)
        normalized.append(cleaned)
    return normalized


def _code_scan_out(ns: argparse.Namespace, root: Path) -> Path:
    """Where gate release writes the code-scanning SARIF: `--code-scan-out`, else the
    project's state folder in the user's cache, never the project (finding #8)."""

    chosen = getattr(ns, "code_scan_out", None)
    return Path(chosen) if chosen else project_state_dir(root) / "code-scanning.sarif"


def _release_commands(ns: argparse.Namespace, root: Path) -> list[tuple[str, list[str]]]:
    code_scan_out = _code_scan_out(ns, root).as_posix()
    gate_profile = str(getattr(ns, "profile", "strict") or "strict")
    doctor_cmd = [
        sys.executable,
        "-m",
        "sdetkit",
        "doctor",
        "--checkup",
        "--release",
        "--format",
        "json",
    ]
    if ns.release_full:
        doctor_cmd = [
            sys.executable,
            "-m",
            "sdetkit",
            "doctor",
            "--checkup",
            "--release-full",
            "--format",
            "json",
        ]

    if gate_profile == "adoption":
        return [
            (
                "doctor_release",
                [sys.executable, "-m", "sdetkit", "doctor", "--checkup", "--format", "json"],
            ),
            (
                "gate_fast",
                [
                    sys.executable,
                    "-m",
                    "sdetkit",
                    "gate",
                    "fast",
                    "--root",
                    str(root),
                    "--profile",
                    "adoption",
                    "--format",
                    "json",
                ],
            ),
        ]

    return [
        ("doctor_release", doctor_cmd),
        (
            "code_scanning",
            [
                sys.executable,
                "-m",
                "sdetkit",
                "security",
                "scan",
                "--root",
                str(root),
                "--format",
                "sarif",
                "--output",
                code_scan_out,
                "--fail-on",
                "high",
                *(["--include-info"] if getattr(ns, "code_scan_include_info", False) else []),
            ],
        ),
        (
            "gate_fast",
            [
                sys.executable,
                "-m",
                "sdetkit",
                "gate",
                "fast",
                "--root",
                str(root),
                "--format",
                "json",
            ],
        ),
    ]


def _maven_options_from_env() -> bool:
    # Maven/JVM options may select tests or disable them without changing the tree.
    # Do not store their values in an artifact (they may contain credentials).
    return any(
        os.environ.get(key)
        for key in (
            "MAVEN_ARGS",
            "MAVEN_OPTS",
            "JAVA_TOOL_OPTIONS",
            "JDK_JAVA_OPTIONS",
            "_JAVA_OPTIONS",
        )
    )


def _suite_reuse_problem(payload: dict[str, Any], root: Path) -> str:
    """A cached pass must still establish execution for every required command."""
    model = build_repo_model(root)
    if gap := unresolved_ctest(model):
        return gap
    if model.needs_suite_isolation() and model.has_python:
        return "recheck pytest execution in every Python workspace"
    suites = model.non_python_suites()
    # A cached chain retains only the last output. Re-run CTest to verify
    # each selection, including passes recorded before execution was checked.
    if any(s.unresolved_rust_workspace or "cargo test --workspace" in s.commands for s in suites):
        return "recheck the Cargo workspace selection and execution"
    if any(NodeTests.applies(root, suite) for suite in suites):
        return "recheck Node test totals for every selection"
    if any(CTestResults.applies(cmd) for suite in suites for cmd in suite.argv()):
        return "recheck CTest execution for every selection"
    maven = {s.step_id for s in suites if any(MavenTests.applies(cmd) for cmd in s.argv())}
    if not maven:
        return ""

    steps = payload.get("steps")
    if not isinstance(steps, list) or not all(isinstance(step, dict) for step in steps):
        return "missing Maven gate steps"
    if (
        payload.get("ok") is not True
        or payload.get("failed_steps") != []
        or any(
            step.get("ok") is not True
            or step.get("environment_problem")
            or step.get("failure_reason")
            for step in steps
        )
    ):
        return "inconsistent Maven gate result"

    verdict = verdict_from_artifact(payload)
    expected = "REVIEW" if any(step.get("review") for step in steps) else "SHIP"
    card = payload.get("next_action")
    if (
        not verdict
        or verdict.get("source") != "gate fast"
        or verdict.get("decision") != expected
        or normalize_decision(verdict.get("source_decision")) != expected
        or not isinstance(card, dict)
        or normalize_decision(card.get("decision")) != expected
    ):
        return "missing or inconsistent Maven gate verdict"

    # Discover the suites from this tree. A truncated report may itself omit a sibling.
    by_id = {step["id"]: step for step in steps if isinstance(step.get("id"), str)}
    if len(by_id) != len(steps) or any(s.step_id not in by_id for s in suites):
        return "incomplete or repeated suites in Maven gate result"
    for suite in suites:
        step = by_id[suite.step_id]
        # A sibling can have a successful summary and a failed or missing command.
        # Use the same probe sequence as gate fast for Go's order check.
        order = GoOrder.for_suite(suite, root, "python -m sdetkit gate fast")
        commands = order.commands() if order else suite.argv()
        chain = step.get("chain")
        if (
            step.get("working_directory") != suite.working_directory
            or step.get("cmd") != commands[-1]
            or not isinstance(chain, list)
            or len(chain) != len(commands)
            or any(
                not isinstance(item, dict) or type(item.get("rc")) is not int
                for item in [step, *chain]
            )
            or step["rc"] != chain[-1]["rc"]
            or any(item["rc"] != 0 for item in chain[:-1])
            or (step["rc"] != 0 and not (order and step.get("review")))
            or [item.get("cmd") for item in chain] != commands
        ):
            return f"incomplete Maven command evidence for {suite.step_id}"
        if suite.step_id not in maven:
            continue
        count = step.get("maven_tests_executed")
        if type(count) is not int or count < 1:
            return f"no confirmed Maven execution for {suite.step_id}"
        if _maven_options_from_env() or step.get("maven_options_from_env") is not False:
            return f"Maven options outside Git may change test selection for {suite.step_id}"
        # Stable JSON omits the streams. When the last command was Maven and
        # its output is retained, the underlying counts must agree as well.
        if MavenTests.applies(commands[-1]) and ("stdout" in step or "stderr" in step):
            stdout, stderr = step.get("stdout"), step.get("stderr")
            if not isinstance(stdout, str) or not isinstance(stderr, str):
                return f"invalid Maven output for {suite.step_id}"
            evidence = MavenTests(suite, "python -m sdetkit gate fast")
            if (
                not evidence.read(commands[-1], stdout, stderr)
                or evidence.problem
                or evidence.executed != count
                or bool(evidence.finding) != bool(step.get("review"))
            ):
                return f"contradictory Maven output for {suite.step_id}"
    return ""


def _reused_fast_step(path: Path, root: Path) -> tuple[dict[str, Any] | None, str]:
    """Reuse an earlier `gate fast` result only when it describes this exact tree."""

    if not path.is_file():
        return None, f"{path.as_posix()} does not exist"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"{path.as_posix()} is not readable JSON: {exc}"
    if not isinstance(payload, dict) or payload.get("profile") != "fast":
        return None, f"{path.as_posix()} is not a gate fast result"
    raw_provenance = payload.get("provenance")
    recorded: dict[str, Any] = raw_provenance if isinstance(raw_provenance, dict) else {}
    current = git_provenance(root)
    if not current["head_sha"] or recorded.get("head_sha") != current["head_sha"]:
        return None, "the gate fast result was recorded on a different commit"
    if recorded.get("tree_clean") is not True or current["tree_clean"] is not True:
        return None, "the working tree had uncommitted changes"
    ok = bool(payload.get("ok"))
    if ok and (problem := _suite_reuse_problem(payload, root)):
        return None, problem
    return {
        "ok": ok,
        "rc": 0 if ok else 2,
        "reused_from": path.as_posix(),
        "stdout": json.dumps(payload, sort_keys=True),
        "stderr": "",
    }, ""


def _step_verdict(step: dict[str, Any]) -> dict[str, Any] | None:
    try:
        data = json.loads(str(step.get("stdout") or ""))
    except (TypeError, ValueError):
        return None
    return verdict_from_artifact(data) if isinstance(data, dict) else None


def _nested_reasons(verdict: dict[str, Any]) -> list[str]:
    reasons = verdict.get("reasons")
    if not isinstance(reasons, list):
        return []
    return [reason for reason in reasons if isinstance(reason, str) and reason.strip()]


def _mark_nested_not_run(step: dict[str, Any]) -> None:
    """A sub-step whose own verdict is NOT_RUN (gate fast whose suites could not run) failed
    for its environment, not its code: the release reads NOT_RUN for it, with its reason and
    next command, unless another step failed in the code."""

    if step.get("ok") or step.get("environment_problem"):
        return
    verdict = _step_verdict(step)
    if not verdict or verdict.get("decision") != "NOT_RUN":
        return
    card = _nested_next_action(step) or {}
    reasons = _nested_reasons(verdict)
    problem = card.get("first_failure") or (reasons[0] if reasons else "it could not run")
    next_command = card.get("next_command") or str(verdict.get("next_action") or "")
    _mark_environment_problem(step, problem, next_command)


def _run_release(ns: argparse.Namespace) -> int:
    root = Path(ns.root).resolve()
    try:
        request_context = _request_context(ns)
    except ValueError as exc:
        sys.stderr.write(str(exc) + "\n")
        return 2
    commands = _release_commands(ns, root)
    if not commands:
        payload: dict[str, Any] = {
            "profile": "release",
            "root": "<repo>",
            "request_context": request_context,
            "dry_run": bool(ns.dry_run),
            "ok": False,
            "failed_steps": ["configuration"],
            "steps": [],
            "recommendations": [
                "No release checks are enabled. Re-run with default options: python -m sdetkit gate release.",
                "Inspect available release checks by running: python -m sdetkit gate release --dry-run --format json.",
            ],
        }
        _attach_next_action(payload)
        rendered = (
            json.dumps(payload, sort_keys=True) + "\n"
            if ns.format == "json"
            else _format_release_text(payload)
        )
        _write_output(rendered, ns.out)
        return 2

    reuse_path = getattr(ns, "reuse_fast", None)
    steps: list[dict[str, Any]] = []
    for step_id, cmd in commands:
        if ns.dry_run:
            steps.append({"id": step_id, "cmd": cmd, "dry_run": True, "rc": None, "ok": True})
            continue
        if step_id == "gate_fast" and reuse_path:
            reused, rejection = _reused_fast_step(Path(reuse_path), root)
            if reused is not None:
                steps.append({"id": step_id, "cmd": cmd, **reused})
                continue
            steps.append({"id": step_id, **_run(cmd, cwd=root), "reuse_rejected": rejection})
            continue
        steps.append({"id": step_id, **_run(cmd, cwd=root)})

    failed = [s["id"] for s in steps if not s.get("ok", False)]
    nested = [(step, verdict) for step in steps if (verdict := _step_verdict(step))]
    for step, verdict in nested:
        _mark_nested_not_run(step)
        decision = normalize_decision(verdict.get("decision"))
        if step.get("ok") and decision != "SHIP":
            step["decision"] = decision
    # Diagnose from the raw step output before it is stripped for stable output.
    next_action = _next_action_card(
        {
            "profile": "release",
            "ok": not bool(failed),
            "failed_steps": failed,
            "steps": steps,
            "recommendations": _release_recommendations(failed),
        }
    )
    raw_steps = steps
    steps = _normalize_release_steps(steps, root)

    payload = {
        "profile": "release",
        "gate_profile": str(getattr(ns, "profile", "strict") or "strict"),
        "root": "<repo>",
        "request_context": request_context,
        "dry_run": bool(ns.dry_run),
        "ok": not bool(failed),
        "failed_steps": failed,
        "steps": steps,
        "ai_assistance": {
            "recommended_review_command": (
                "python -m sdetkit experimental review . --format operator-json "
                f"--work-id {request_context['work_id'] or '<work-id>'} "
                f"--code-scan-json {shown(_code_scan_out(ns, root), root)}"
            ),
            "adoption_focus": "doctor + gate + review adaptive alignment for every PR",
        },
    }
    recommendations = _release_recommendations(failed)
    if recommendations:
        payload["recommendations"] = recommendations
    payload["next_action"] = next_action
    _attach_verdict(payload, source="gate release", root=root)
    nested_verdicts = [verdict for _, verdict in nested]
    if any(verdict.get("decision") != "SHIP" for verdict in nested_verdicts):
        # A step that passed without proving anything (gate fast whose suites
        # could not run) must not let the release read SHIP. When the release's own
        # verdict already says as much, it keeps its reasons, which name the cause.
        # A provisional SHIP from process exit codes is not independent evidence.
        inputs = (
            nested_verdicts
            if payload["verdict"]["decision"] == "SHIP"
            else [payload["verdict"], *nested_verdicts]
        )
        combined = combine_verdicts("gate release", inputs)
        if combined["decision"] != payload["verdict"]["decision"]:
            payload["verdict"] = combined
            # A successful process may still require review. Keep its diagnosis when
            # rendering the release, even after the raw stdout has been removed.
            winner = combined["decision"]
            step, verdict = next(
                (step, verdict)
                for step, verdict in nested
                if normalize_decision(verdict.get("decision")) == winner
            )
            card = _nested_next_action(step) or {}
            explanations = _nested_reasons(verdict)
            combined["reasons"].extend(explanations)
            payload["next_action"] = {
                "decision": "NO-SHIP" if winner == "NO_SHIP" else winner,
                "classification": card.get("classification") or "unknown",
                "first_failure": card.get("first_failure")
                or (explanations[0] if explanations else step["id"]),
                "affected_file": card.get("affected_file", ""),
                "next_command": card.get("next_command") or combined["next_action"],
                "authority": "review-first",
            }

    rendered = (
        json.dumps(payload, sort_keys=True) + "\n"
        if ns.format == "json"
        else _format_release_text(payload)
    )
    # The saved run keeps each step's output so `diagnose run` can read the failures.
    record_latest_run(root, {**payload, "steps": raw_steps})
    _write_output(rendered, ns.out)

    if payload["ok"]:
        return 0
    sys.stderr.write(_problems_found(payload.get("steps")))
    return 2


def main(argv: list[str] | None = None) -> int:
    raw = list(argv) if argv is not None else None
    args0 = raw if raw is not None else list(sys.argv[1:])
    if args0 and args0[0] == "baseline":
        bp = argparse.ArgumentParser(prog="gate baseline")
        bp.add_argument("action", choices=["write", "check"])
        bp.add_argument("--path", default=None)
        bp.add_argument("--diff", action="store_true")
        bp.add_argument("--diff-context", type=int, default=3)
        bp.add_argument("--profile", choices=["fast", "release"], default="fast")
        ns, extra = bp.parse_known_args(args0[1:])
        if extra and extra[0] == "--":
            extra = extra[1:]

        root = Path.cwd()
        snap = (
            Path(ns.path)
            if isinstance(ns.path, str) and ns.path
            else _baseline_snapshot_path(root, ns.profile)
        )
        if not snap.is_absolute():
            snap = root / snap
        snap.parent.mkdir(parents=True, exist_ok=True)

        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc_fast = main([ns.profile, "--format", "json"] + list(extra))
        cur_text = buf.getvalue()
        if rc_fast != 0:
            return rc_fast

        try:
            cur_obj = json.loads(cur_text)
        except Exception:
            cur_obj = None

        if isinstance(cur_obj, dict):
            norm = _normalize_gate_payload(cur_obj) if ns.profile == "fast" else cur_obj
            norm.pop("provenance", None)
            norm.pop("verdict", None)
            norm.pop("repo", None)
            cur_text = _stable_json(norm)

        if ns.action == "write":
            snap.write_text(cur_text, encoding="utf-8")
            return 0

        snap_text = _read_text(snap) if snap.exists() else ""
        diff_ok = snap_text == cur_text

        diff_payload = ""
        if getattr(ns, "diff", False) and not diff_ok:
            n = int(getattr(ns, "diff_context", 3) or 0)
            n = n if n >= 0 else 0
            a = snap_text
            b = cur_text
            try:
                ao = json.loads(a)
                a = json.dumps(ao, sort_keys=True, indent=2, ensure_ascii=True) + "\n"
            except json.JSONDecodeError:
                a = snap_text
            try:
                bo = json.loads(b)
                b = json.dumps(bo, sort_keys=True, indent=2, ensure_ascii=True) + "\n"
            except json.JSONDecodeError:
                b = cur_text
            diff_lines = difflib.unified_diff(
                a.splitlines(keepends=True),
                b.splitlines(keepends=True),
                fromfile="snapshot",
                tofile="current",
                n=n,
            )
            diff_payload = "".join(diff_lines)
            if diff_payload and not diff_payload.endswith("\n"):
                diff_payload += "\n"
        out_obj: dict[str, object] | None = None
        try:
            parsed = json.loads(cur_text)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            out_obj = parsed
        if out_obj is not None:
            out_obj["snapshot_diff_ok"] = diff_ok
            if diff_ok:
                out_obj["snapshot_diff_summary"] = []
            else:
                summary = ["snapshot drift detected"]
                if not snap.exists():
                    summary.append("snapshot file missing")
                out_obj["snapshot_diff_summary"] = summary
            if diff_payload:
                out_obj["snapshot_diff"] = diff_payload
            cur_text = _stable_json(out_obj)
        sys.stdout.write(cur_text)
        return 0 if diff_ok else 2

    parser = argparse.ArgumentParser(prog="gate")
    sub = parser.add_subparsers(dest="cmd", required=True)

    fast = sub.add_parser("fast")
    fast.add_argument("--root", default=".")
    fast.add_argument("--format", choices=["text", "json", "md"], default="text")
    fast.add_argument("--out", "--output", default=None)
    fast.add_argument("--stable-json", action="store_true")
    fast.add_argument(
        "--summary-out",
        metavar="PATH",
        default=None,
        help="Also append the Markdown summary to PATH (for example $GITHUB_STEP_SUMMARY).",
    )
    fast.add_argument("--profile", choices=["strict", "adoption"], default="strict")
    fast.add_argument("--strict", action="store_true")
    fast.add_argument("--list-steps", action="store_true")
    fast.add_argument("--only", default=None)
    fast.add_argument("--skip", default=None)

    fast.add_argument("--fix", action="store_true")
    fast.add_argument("--fix-only", dest="fix_only", action="store_true")

    fast.add_argument("--no-doctor", action="store_true")
    fast.add_argument(
        "--no-secrets", action="store_true", help="Do not look for committed credentials."
    )
    fast.add_argument("--no-ci-templates", action="store_true")
    fast.add_argument("--no-ruff", action="store_true")
    fast.add_argument("--no-mypy", action="store_true")
    fast.add_argument("--no-pytest", action="store_true")
    fast.add_argument(
        "--no-tests",
        action="store_true",
        help="Do not run the non-Python test suites the repository model detected.",
    )

    fast.add_argument("--pytest-args", default=None)
    fast.add_argument("--full-pytest", action="store_true")
    fast.add_argument("--mypy-args", default=None)
    fast.add_argument(
        "--python",
        default=None,
        help=(
            "Interpreter for the repository's own ruff, mypy and pytest runs "
            "(default: .venv or venv in the repository, then Poetry's or Pipenv's "
            "environment, then an activated virtualenv, then SDETKit's own interpreter)."
        ),
    )

    release = sub.add_parser("release")
    release.add_argument("--root", default=".")
    release.add_argument("--format", choices=["text", "json"], default="text")
    release.add_argument("--out", "--output", default=None)
    release.add_argument("--dry-run", action="store_true")
    release.add_argument("--profile", choices=["strict", "adoption"], default="strict")
    release.add_argument("--release-full", action="store_true")
    release.add_argument("--work-id", default="")
    release.add_argument("--work-context", action="append", default=[])
    release.add_argument(
        "--code-scan-out",
        default=None,
        help=(
            "Where the code-scanning SARIF is written "
            "(default: the project's folder in the user's cache; see SDETKIT_CACHE_DIR)"
        ),
    )
    release.add_argument("--code-scan-include-info", action="store_true")
    release.add_argument(
        "--reuse-fast",
        default=None,
        metavar="GATE_FAST_JSON",
        help=(
            "Reuse this `gate fast --format json` result instead of running gate fast again, "
            "when it was recorded on the current commit with a clean tree"
        ),
    )

    fast.add_argument("--work-id", default="")
    fast.add_argument("--work-context", action="append", default=[])

    trend = sub.add_parser("trend")
    trend.add_argument("--baseline", required=True, help="Baseline gate JSON artifact path.")
    trend.add_argument("--current", required=True, help="Current gate JSON artifact path.")
    trend.add_argument("--format", choices=["text", "json"], default="text")
    trend.add_argument("--out", "--output", default=None)

    ns = parser.parse_args(list(argv) if argv is not None else None)

    if ns.cmd == "fast":
        return _run_fast(ns)
    if ns.cmd == "release":
        return _run_release(ns)
    if ns.cmd == "trend":
        return _run_trend(ns)

    sys.stderr.write("unknown gate command\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
