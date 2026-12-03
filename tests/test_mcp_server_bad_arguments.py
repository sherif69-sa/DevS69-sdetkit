"""A badly typed argument or a broken tool is an error reply, and the MCP session goes on."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest

from sdetkit import mcp_server


def _call(server: mcp_server.Server, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
    )
    assert response is not None and "result" in response, response
    return response["result"]


def _serve(lines: list[dict[str, Any]], cwd: Path) -> list[dict[str, Any]]:
    stdin = io.StringIO("".join(json.dumps(line) + "\n" for line in lines))
    stdout = io.StringIO()
    mcp_server.serve(stdin, stdout, cwd=cwd, timeout=60)
    return [json.loads(line) for line in stdout.getvalue().splitlines()]


def _ping(request_id: int) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "method": "ping"}


def test_a_bad_argument_is_answered_and_the_next_request_too(tmp_path: Path) -> None:
    replies = _serve(
        [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "run_polyglot_tests", "arguments": {"timeout": "abc"}},
            },
            _ping(2),
        ],
        tmp_path,
    )

    assert [reply["id"] for reply in replies] == [1, 2]
    assert replies[0]["result"]["isError"] is True
    assert "timeout must be an integer" in replies[0]["result"]["content"][0]["text"]
    assert replies[1]["result"] == {}


@pytest.mark.parametrize(
    ("tool", "arguments", "message"),
    [
        ("hunt_flakes", {"shuffle": "false"}, "shuffle must be a boolean"),
        ("heal_workspace", {"apply": "false"}, "apply must be a boolean"),
        ("heal_workspace", {"verify": "no"}, "verify must be a boolean"),
        ("shard_test_suite", {"use_cache": "false"}, "use_cache must be a boolean"),
        ("run_polyglot_tests", {"fail_fast": "true"}, "fail_fast must be a boolean"),
        ("run_polyglot_tests", {"timeout": "abc"}, "timeout must be an integer"),
        ("run_polyglot_tests", {"timeout": 0}, "timeout must be an integer"),
        ("run_polyglot_tests", {"timeout": True}, "timeout must be an integer"),
        ("profile_performance_regression", {"timeout": "60"}, "timeout must be an integer"),
        ("audit_supply_chain_provenance", {"allow_unpinned": 1}, "allow_unpinned must be"),
        ("audit_test_suite_bloat", {"strict": "false"}, "strict must be a boolean"),
        ("audit_mock_purity", {"strict": "false"}, "strict must be a boolean"),
        (
            "manage_test_quarantine",
            {"action": "add", "test_id": "tests/test_x.py::test_x", "ttl_days": "7"},
            "ttl_days must be an integer",
        ),
        (
            "manage_test_quarantine",
            {"action": "graduate", "test_id": "tests/test_x.py::test_x", "runs": "ten"},
            "runs must be an integer",
        ),
    ],
)
def test_a_badly_typed_argument_is_a_tool_error(
    tmp_path: Path, tool: str, arguments: dict[str, Any], message: str
) -> None:
    result = _call(mcp_server.Server(cwd=tmp_path), tool, arguments)

    assert result["isError"] is True
    assert message in result["content"][0]["text"]


def test_the_text_false_does_not_apply_fixes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sdetkit.auto_fix

    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(sdetkit.auto_fix, "heal_workspace", lambda *a, **k: calls.append(k))

    result = _call(mcp_server.Server(cwd=tmp_path), "heal_workspace", {"apply": "false"})

    assert result["isError"] is True
    assert calls == []


def test_a_tool_that_breaks_is_an_error_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(arguments: Any, *, cwd: Path, timeout: int) -> Any:
        raise KeyError("checks")

    monkeypatch.setitem(mcp_server.HANDLERS, "gate_fast", broken)

    replies = _serve(
        [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "gate_fast", "arguments": {}},
            },
            _ping(2),
        ],
        tmp_path,
    )

    assert [reply["id"] for reply in replies] == [1, 2]
    assert replies[0]["result"]["isError"] is True
    assert "gate_fast failed: KeyError" in replies[0]["result"]["content"][0]["text"]
    assert replies[1]["result"] == {}


def test_params_that_are_not_an_object_are_invalid(tmp_path: Path) -> None:
    replies = _serve(
        [{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": [1, 2]}, _ping(2)],
        tmp_path,
    )

    assert [reply["id"] for reply in replies] == [1, 2]
    assert replies[0]["error"]["code"] == mcp_server.INVALID_PARAMS
    assert replies[1]["result"] == {}
