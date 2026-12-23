"""Regenerate the deterministic benchmark cassettes.

These are scripted benchmarks, not recordings of a live model: each script
calls real read-only tools against a freshly built demo repository and then
emits a report whose quotes are asserted to exist in the tool output. The
cassette still records request hashes, so prompt/tool/telemetry drift is caught
as `cassette_stale`.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for _p in (ROOT / "src", ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from fixtures.demo_repo.build import build_demo_repo  # noqa: E402

from cairn.config import DEFAULT_TOOLS, Settings  # noqa: E402
from cairn.guardrails import Policy  # noqa: E402
from cairn.loop import run  # noqa: E402
from cairn.providers import (  # noqa: E402
    MockProvider,
    RecordingProvider,
    final_response,
    tool_call_response,
)
from cairn.tools import build_registry  # noqa: E402
from cairn.types import Budget, ToolCall  # noqa: E402

FIXTURES = ROOT / "fixtures"
CASSETTES = ROOT / "evals" / "cassettes"


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="cairn-record-"))
    try:
        repo = tmp / "repo"
        shas = build_demo_repo(repo)
        policy = Policy(
            allowed_tools=frozenset(DEFAULT_TOOLS), allow_run_cmd=False, sandbox_root=repo
        )
        bad_task = "Alert: checkout error rate spiked to 35% at 14:05. Investigate."
        slow_task = "Alert: p99 latency 2400ms at 11:55. Investigate."
        disk_task = "Alert: ingest halted with write failures at 02:16. Investigate."
        scenarios = [
            ("bad_deploy", "bad_deploy.json", bad_task, _bad_deploy(repo, shas, policy)),
            ("slow_query", "slow_query.json", slow_task, _slow_query(repo, shas, policy)),
            ("disk_full", "disk_full.json", disk_task, _disk_full(repo, shas, policy)),
        ]
        for name, fixture, task, (calls, report) in scenarios:
            settings = Settings(
                provider="mock",
                model="mock-model",
                repo_root=str(repo),
                fixture_path=str(FIXTURES / "telemetry" / fixture),
                memory_dir=str(FIXTURES / "memory"),
                allowed_tools=frozenset(DEFAULT_TOOLS),
                max_steps=12,
                max_cost_usd=0.25,
            )
            script = [
                *(
                    tool_call_response(tool, args, f"c{i + 1}")
                    for i, (tool, args) in enumerate(calls)
                ),
                final_response(json.dumps(report)),
            ]
            path = CASSETTES / f"{name}.json"
            recorder = RecordingProvider(
                MockProvider(script),
                path,
                metadata={
                    "case": name,
                    "origin": "deterministic scripted benchmark (not a live-model recording)",
                    "model": "mock-model",
                    "task": task,
                },
            )
            result = run(
                task, provider=recorder, settings=settings,
                budget=Budget(max_steps=12, max_cost_usd=0.25),
            )
            if result.status != "ok":
                print(f"FAILED {name}: {result.status}: {result.reason}")
                return 1
            recorder.save()
            replay = run(
                task,
                provider=MockProvider.from_cassette(path),
                settings=settings,
                budget=Budget(max_steps=12, max_cost_usd=0.25),
            )
            expected_steps = result.budget.steps_used if result.budget else 0
            actual_steps = replay.budget.steps_used if replay.budget else 0
            if replay.status != "ok" or actual_steps != expected_steps:
                print(
                    f"REPLAY MISMATCH {name}: {replay.status} "
                    f"({replay.reason}) steps {actual_steps} != {expected_steps}"
                )
                return 1
            print(
                f"wrote {path.relative_to(ROOT)} "
                f"({len(recorder.responses)} turns, {actual_steps} steps)"
            )
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _tool_output(repo: Path, fixture: str, policy: Policy, tool: str, args: dict) -> str:
    registry = build_registry(policy, fixture_path=FIXTURES / "telemetry" / fixture)
    out = registry.dispatch(ToolCall("q", tool, args))
    if not out.ok:
        raise AssertionError(f"{tool} failed: {out.content}")
    return out.content


def _evidence(source: str, detail: str, quote: str, output: str, ref: str | None = None) -> dict:
    if quote not in output:
        raise AssertionError(f"quote not in {source} output:\n{quote}\n---\n{output}")
    item = {"source": source, "detail": detail, "quote": quote}
    if ref:
        item["ref"] = ref
    return item


def _bad_deploy(repo: Path, shas: dict[str, str], policy: Policy):
    fixture = "bad_deploy.json"
    calls = [
        ("list_deploys", {"limit": 5}),
        ("query_logs", {"level": "ERROR", "limit": 10}),
        ("get_metric", {"name": "error_rate_pct"}),
        ("recent_changes", {"limit": 5}),
        ("show_change", {"commit": shas["bad_deploy"], "path": "src/payments/client.py"}),
    ]
    outs = {
        f"{t}:{i}": _tool_output(repo, fixture, policy, t, a) for i, (t, a) in enumerate(calls)
    }
    commit = shas["bad_deploy"]
    report = {
        "severity": "SEV2",
        "summary": (
            "Checkout error rate rose to 35% after v2.4.1 deployed the unbounded "
            "payments retry change."
        ),
        "root_cause": (
            f"Commit {commit[:7]} (Refactor payments client retry policy) changed "
            "RetryPolicy.should_retry to always return True, so payment failures retried "
            "until the client budget was exhausted and checkout errors reached 35%."
        ),
        "confidence": 0.9,
        "evidence": [
            _evidence(
                "query_logs",
                "payment upstream failures followed by retry budget exhaustion",
                "2026-10-17T14:01:12Z ERROR upstream 500 from payments: connection reset by peer",
                outs["query_logs:1"],
            ),
            _evidence(
                "get_metric",
                "error_rate_pct climbed from 0.4 to 35.0",
                "14:05  35.0",
                outs["get_metric:2"],
            ),
            _evidence(
                "show_change",
                "should_retry now always returns True instead of checking max_retries",
                "+        return True  # retry until upstream recovers",
                outs["show_change:4"],
                ref="src/payments/client.py:16",
            ),
        ],
        "suggested_fix": (
            f"Roll back v2.4.1 (commit {commit[:7]}) and restore the bounded "
            "RetryPolicy.should_retry check."
        ),
        "causal_change": {
            "commit": commit,
            "path": "src/payments/client.py",
            "symbol": "should_retry",
            "summary": (
                "RetryPolicy.should_retry always returns True, removing the max_retries bound."
            ),
        },
        "past_context": None,
    }
    return calls, report


def _slow_query(repo: Path, shas: dict[str, str], policy: Policy):
    fixture = "slow_query.json"
    calls = [
        ("list_deploys", {"limit": 5}),
        ("query_logs", {"contains": "slow query", "limit": 10}),
        ("get_metric", {"name": "db_connections"}),
        ("pickaxe", {"string": "SELECT * FROM orders"}),
        ("show_change", {"commit": shas["slow_query"], "path": "src/orders/repository.py"}),
    ]
    outs = {
        f"{t}:{i}": _tool_output(repo, fixture, policy, t, a) for i, (t, a) in enumerate(calls)
    }
    commit = shas["slow_query"]
    report = {
        "severity": "SEV2",
        "summary": (
            "p99 latency reached 2400ms as the order database connection pool saturated "
            "to 100/100."
        ),
        "root_cause": (
            f"Commit {commit[:7]} (Use unbounded pending order scan) replaced the bounded "
            "pending-orders query with SELECT * and fetchall(), so slow scans held connections "
            "until the pool was exhausted and p99 latency hit 2400ms."
        ),
        "confidence": 0.88,
        "evidence": [
            _evidence(
                "query_logs",
                "a pending-orders query taking 4.1s held a database connection",
                "slow query (4120ms): SELECT * FROM orders WHERE status='pending'",
                outs["query_logs:1"],
            ),
            _evidence(
                "get_metric",
                "db_connections saturated at 100/100 and stayed there",
                "11:53  100.0",
                outs["get_metric:2"],
            ),
            _evidence(
                "show_change",
                "pending_orders switched to SELECT * and fetchall()",
                '+    query = "SELECT * FROM orders WHERE status = ?"',
                outs["show_change:4"],
                ref="src/orders/repository.py:8",
            ),
        ],
        "suggested_fix": (
            f"Roll back commit {commit[:7]} to restore the LIMIT 100/fetchmany query, or add "
            "a bounded query and index before re-enabling v3.1.0."
        ),
        "causal_change": {
            "commit": commit,
            "path": "src/orders/repository.py",
            "symbol": "pending_orders",
            "summary": (
                "pending_orders runs SELECT * with fetchall() instead of a bounded LIMIT query."
            ),
        },
        "past_context": None,
    }
    return calls, report


def _disk_full(repo: Path, shas: dict[str, str], policy: Policy):
    fixture = "disk_full.json"
    calls = [
        ("list_deploys", {"limit": 5}),
        ("query_logs", {"level": "ERROR", "limit": 10}),
        ("get_metric", {"name": "disk_pct"}),
        ("recent_changes", {"limit": 8}),
        ("show_change", {"commit": shas["disk_full"], "path": "src/ingest/config.py"}),
    ]
    outs = {
        f"{t}:{i}": _tool_output(repo, fixture, policy, t, a) for i, (t, a) in enumerate(calls)
    }
    commit = shas["disk_full"]
    report = {
        "severity": "SEV2",
        "summary": "Ingest halted at 02:16 after /data reached 99.6% and segment writes failed.",
        "root_cause": (
            f"Commit {commit[:7]} (Move ingest logs under the data volume) moved LOG_DIR to "
            "/data/ingest/logs without updating ops/logrotate.conf, so old logs accumulated on "
            "/data until disk_pct reached 99.6% and ingest writes failed."
        ),
        "confidence": 0.9,
        "evidence": [
            _evidence(
                "query_logs",
                "ingest segment write failed with no space left on device",
                "2026-10-17T02:16:05Z ERROR failed to write "
                "/data/segments/000123.seg: no space left on device",
                outs["query_logs:1"],
            ),
            _evidence(
                "get_metric",
                "disk_pct climbed from 88.0 to 99.6",
                "02:18  99.6",
                outs["get_metric:2"],
            ),
            _evidence(
                "show_change",
                "LOG_DIR moved from /var/log/ingest to /data/ingest/logs",
                '+LOG_DIR = "/data/ingest/logs"',
                outs["show_change:4"],
                ref="src/ingest/config.py:6",
            ),
        ],
        "suggested_fix": (
            f"Roll back commit {commit[:7]} or update ops/logrotate.conf to cover "
            "/data/ingest/logs, then clear the accumulated archives."
        ),
        "causal_change": {
            "commit": commit,
            "path": "src/ingest/config.py",
            "symbol": "LOG_DIR",
            "summary": "LOG_DIR moved under /data without updating the logrotate path.",
        },
        "past_context": (
            "incident-2026-11-03-disk_full.md: the prior disk-full was caused by log "
            "rotation not covering the service's log path."
        ),
    }
    return calls, report


if __name__ == "__main__":
    raise SystemExit(main())
