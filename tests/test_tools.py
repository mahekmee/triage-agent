"""Tool-layer tests: schemas, bounded results, and guarded dispatch."""

from __future__ import annotations

import time
from pathlib import Path

from cairn.guardrails import Policy
from cairn.tools import ALL_SPECS, build_registry, truncate_result
from cairn.types import ToolCall


def test_unknown_tool_is_returned_not_raised(policy: Policy) -> None:
    reg = build_registry(policy)
    out = reg.dispatch(ToolCall("c1", "does_not_exist", {}))
    assert out.ok is False
    assert out.error == "unknown_tool"
    assert "no tool named" in out.content


def test_missing_file_is_returned_not_raised(policy: Policy) -> None:
    reg = build_registry(policy)
    out = reg.dispatch(ToolCall("c1", "read_file", {"path": "nope.txt"}))
    assert out.ok is False
    assert out.error == "tool_exception"
    assert "ERROR" in out.content


def test_bad_arguments_are_caught(policy: Policy) -> None:
    reg = build_registry(policy)
    out = reg.dispatch(ToolCall("c1", "get_metric", {"wrong_arg": 1}))
    assert out.ok is False
    assert out.error == "bad_arguments"


def test_read_file_is_confined_to_repo_root(policy: Policy) -> None:
    reg = build_registry(policy)
    ok = reg.dispatch(ToolCall("c1", "read_file", {"path": "src/payments/client.py"}))
    assert ok.ok is True
    assert "class PaymentsClient" in ok.content

    # Telemetry fixtures hold the answer key and live outside the sandbox.
    denied = reg.dispatch(
        ToolCall("c2", "read_file", {"path": "../../fixtures/telemetry/bad_deploy.json"})
    )
    assert denied.ok is False
    assert denied.error == "permission_denied"
    assert "DENIED" in denied.content


def test_runtime_tools_read_the_configured_fixture(policy: Policy, telemetry_dir: Path) -> None:
    reg = build_registry(policy, fixture_path=telemetry_dir / "bad_deploy.json")
    deploys = reg.dispatch(ToolCall("c1", "list_deploys", {"limit": 5}))
    assert deploys.ok is True
    assert "v2.4.1" in deploys.content

    logs = reg.dispatch(ToolCall("c2", "query_logs", {"level": "ERROR", "limit": 2}))
    assert logs.ok is True
    assert "ERROR" in logs.content
    assert len(logs.content.splitlines()) == 2

    metric = reg.dispatch(ToolCall("c3", "get_metric", {"name": "error_rate_pct"}))
    assert metric.ok is True
    assert "14:05  35.0" in metric.content

    assert reg.dispatch(ToolCall("c4", "get_metric", {"name": "cpu_pct"})).ok is True


def test_missing_fixture_yields_clear_empty_results(policy: Policy) -> None:
    reg = build_registry(policy, fixture_path=None)
    out = reg.dispatch(ToolCall("c1", "query_logs", {}))
    assert out.ok is True
    assert "no matching log lines" in out.content


def test_code_tools_are_wired_to_the_repo(
    policy: Policy, repo_shas: dict[str, str]
) -> None:
    reg = build_registry(policy)

    search = reg.dispatch(ToolCall("c1", "search_code", {"pattern": "should_retry"}))
    assert search.ok is True
    assert "src/payments/client.py" in search.content

    recent = reg.dispatch(ToolCall("c2", "recent_changes", {"limit": 3}))
    assert recent.ok is True
    assert repo_shas["bad_deploy"] in recent.content

    shown = reg.dispatch(
        ToolCall(
            "c3",
            "show_change",
            {"commit": repo_shas["bad_deploy"], "path": "src/payments/client.py"},
        )
    )
    assert shown.ok is True
    assert "+        return True  # retry until upstream recovers" in shown.content

    picked = reg.dispatch(ToolCall("c4", "pickaxe", {"string": "SELECT * FROM orders"}))
    assert picked.ok is True
    assert repo_shas["slow_query"] in picked.content

    blamed = reg.dispatch(
        ToolCall("c5", "blame", {"path": "src/orders/repository.py", "line": 9})
    )
    assert blamed.ok is True
    assert repo_shas["slow_query"] in blamed.content

    bad = reg.dispatch(ToolCall("c6", "show_change", {"commit": "not-a-sha"}))
    assert bad.ok is False
    assert bad.error == "tool_exception"


def test_truncate_keeps_head_and_tail() -> None:
    text = "START" + ("x" * 10_000) + "END"
    out, truncated = truncate_result(text, 400)
    assert truncated is True
    assert out.startswith("START")
    assert out.endswith("END")
    assert "omitted" in out


def test_truncate_noop_when_small() -> None:
    out, truncated = truncate_result("short", 400)
    assert out == "short" and truncated is False


def test_specs_hide_dangerous_tool_when_disabled(policy: Policy) -> None:
    reg = build_registry(policy)
    names = {s.name for s in reg.specs()}
    assert "run_cmd" not in names
    assert "run_cmd" in ALL_SPECS
    assert {"search_code", "recent_changes", "show_change", "pickaxe", "blame"} <= names


def test_run_cmd_requires_policy_opt_in_and_allowlisted_argv(repo_root: Path) -> None:
    policy = Policy(
        allowed_tools=frozenset({"run_cmd"}),
        allow_run_cmd=False,
        sandbox_root=repo_root,
    )
    reg = build_registry(policy)
    out = reg.dispatch(ToolCall("c1", "run_cmd", {"argv": ["ls"]}))
    assert out.ok is False
    assert out.error == "permission_denied"
    assert "disabled" in out.content

    enabled = Policy(
        allowed_tools=frozenset({"run_cmd"}),
        allow_run_cmd=True,
        sandbox_root=repo_root,
    )
    reg2 = build_registry(enabled)
    denied = reg2.dispatch(ToolCall("c2", "run_cmd", {"argv": ["curl", "http://evil"]}))
    assert denied.ok is False
    assert denied.error == "permission_denied"
    assert "not allowlisted" in denied.content


def test_tool_timeout_is_returned_not_raised(policy: Policy) -> None:
    reg = build_registry(policy)

    def slow(**_kwargs):
        time.sleep(0.25)
        return "late"

    reg.register("get_metric", slow)
    out = reg.dispatch_with_timeout(
        ToolCall("c1", "get_metric", {"name": "cpu_pct"}), timeout_s=0.02
    )
    assert out.ok is False
    assert out.error == "timeout"
    assert "timed out" in out.content
