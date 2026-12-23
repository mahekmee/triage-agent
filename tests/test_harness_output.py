"""End-to-end CLI tests: replay cassettes and verify stdout contracts.

These exercise argument parsing, replay-provider hash verification, grounding
verification, retrieval memory, and the Markdown/JSON presentation layers.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cairn.cli import main

ROOT = Path(__file__).resolve().parents[1]
CASSETTES = ROOT / "evals" / "cassettes"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "CAIRN_PROVIDER",
        "CAIRN_MODEL",
        "CAIRN_REPO",
        "CAIRN_FIXTURE",
        "CAIRN_MEMORY_DIR",
        "CAIRN_ALLOWED_TOOLS",
        "CAIRN_ALLOW_RUN_CMD",
        "CAIRN_MAX_STEPS",
        "CAIRN_MAX_COST_USD",
        "CAIRN_BASE_URL",
        "CAIRN_API_KEY",
        "ANTHROPIC_API_KEY",
        "CAIRN_PRICE_INPUT_PER_M",
        "CAIRN_PRICE_OUTPUT_PER_M",
    ):
        monkeypatch.delenv(name, raising=False)


def _replay_args(
    case: str,
    repo_root: Path,
    telemetry_dir: Path,
    memory_dir: Path,
    *extra: str,
) -> list[str]:
    fixture = {
        "bad_deploy": "bad_deploy.json",
        "slow_query": "slow_query.json",
        "disk_full": "disk_full.json",
    }[case]
    task = {
        "bad_deploy": "Alert: checkout error rate spiked to 35% at 14:05. Investigate.",
        "slow_query": "Alert: p99 latency 2400ms at 11:55. Investigate.",
        "disk_full": "Alert: ingest halted with write failures at 02:16. Investigate.",
    }[case]
    return [
        "triage",
        "--replay",
        str(CASSETTES / f"{case}.json"),
        "--repo",
        str(repo_root),
        "--fixture",
        str(telemetry_dir / fixture),
        "--memory-dir",
        str(memory_dir),
        *extra,
        task,
    ]


def test_markdown_format_produces_a_grounded_chat_report(
    repo_root: Path,
    telemetry_dir: Path,
    memory_fixture_dir: Path,
    repo_shas: dict[str, str],
    capsys,
) -> None:
    args = _replay_args(
        "disk_full", repo_root, telemetry_dir, memory_fixture_dir, "--format", "markdown"
    )
    assert main(args) == 0

    captured = capsys.readouterr()
    out = captured.out
    assert captured.err == ""
    assert "TRACE" in out
    assert "RESULT: ok" in out
    assert "GROUNDING: verified" in out
    assert "**INCIDENT REPORT**" in out
    assert "**Severity:** SEV2" in out
    assert "**Root Cause**" in out
    assert "**Causal Change**" in out
    assert repo_shas["disk_full"] in out
    assert "**Past Context**" in out and "incident-2026-11-03-disk_full.md" in out
    assert "**Evidence**" in out
    assert "  > 2026-10-17T02:16:05Z ERROR failed to write" in out
    assert out.rstrip().endswith("*Waiting for human review and approval before executing.*")
    assert out.index("RESULT: ok") < out.index("**INCIDENT REPORT**")


def test_quiet_stdout_contains_only_the_markdown_report(
    repo_root: Path, telemetry_dir: Path, memory_fixture_dir: Path, capsys
) -> None:
    args = _replay_args(
        "disk_full", repo_root, telemetry_dir, memory_fixture_dir, "--quiet", "--format", "markdown"
    )
    assert main(args) == 0

    captured = capsys.readouterr()
    out = captured.out
    assert captured.err == ""
    assert out.startswith("🚨 **INCIDENT REPORT**\n")
    assert out.count("**INCIDENT REPORT**") == 1
    assert "TRACE" not in out
    assert "RESULT:" not in out
    assert "run_" not in out
    assert "$0.0000" not in out
    assert '"severity"' not in out
    assert "**Past Context**" in out
    assert out.rstrip().endswith("*Waiting for human review and approval before executing.*")


def test_quiet_defaults_to_markdown(
    repo_root: Path, telemetry_dir: Path, memory_fixture_dir: Path, capsys
) -> None:
    args = _replay_args("bad_deploy", repo_root, telemetry_dir, memory_fixture_dir, "--quiet")
    assert main(args) == 0

    out = capsys.readouterr().out
    assert out.startswith("🚨 **INCIDENT REPORT**\n")
    assert '"severity"' not in out
    assert "**Causal Change**" in out


def test_quiet_with_explicit_json_is_pure_json(
    repo_root: Path,
    telemetry_dir: Path,
    memory_fixture_dir: Path,
    repo_shas: dict[str, str],
    capsys,
) -> None:
    args = _replay_args(
        "slow_query", repo_root, telemetry_dir, memory_fixture_dir, "--quiet", "--format", "json"
    )
    assert main(args) == 0

    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert captured.err == ""
    assert report["severity"] == "SEV2"
    assert report["causal_change"]["commit"] == repo_shas["slow_query"]
    assert report["causal_change"]["path"] == "src/orders/repository.py"
    assert "**INCIDENT REPORT**" not in captured.out
    assert "TRACE" not in captured.out


def test_inline_alert_without_verb_maps_to_triage(
    repo_root: Path, telemetry_dir: Path, memory_fixture_dir: Path, capsys
) -> None:
    args = _replay_args("bad_deploy", repo_root, telemetry_dir, memory_fixture_dir, "--quiet")
    assert args[0] == "triage"
    assert main(args[1:]) == 0
    assert capsys.readouterr().out.startswith("🚨 **INCIDENT REPORT**")


def test_stale_cassette_fails_loudly_when_telemetry_changes(
    repo_root: Path, telemetry_dir: Path, memory_fixture_dir: Path, tmp_path: Path, capsys
) -> None:
    data = json.loads((telemetry_dir / "bad_deploy.json").read_text(encoding="utf-8"))
    data["logs"].append("2026-10-17T14:06:00Z ERROR new log line changed the tool output")
    changed = tmp_path / "changed.json"
    changed.write_text(json.dumps(data), encoding="utf-8")

    args = _replay_args(
        "bad_deploy", repo_root, telemetry_dir, memory_fixture_dir, "--quiet"
    )
    args += ["--fixture", str(changed)]  # last --fixture wins
    assert main(args) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "cassette" in captured.err.lower() and "stale" in captured.err.lower()


def test_stale_cassette_fails_when_memory_retrieval_changes(
    repo_root: Path, telemetry_dir: Path, tmp_path: Path, capsys
) -> None:
    # The disk_full cassette was recorded with the fixture memory supplied;
    # removing it changes the system prompt, which the request hash must catch.
    args = _replay_args("disk_full", repo_root, telemetry_dir, tmp_path / "empty-memory", "--quiet")
    assert main(args) == 1
    captured = capsys.readouterr()
    assert "stale" in captured.err.lower()


def test_record_requires_a_live_provider(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("CAIRN_PROVIDER", "mock")
    code = main(["triage", "--record", str(tmp_path / "out.json"), "Alert: something broke."])
    assert code == 2
    assert "--record needs a live model" in capsys.readouterr().err
    assert not (tmp_path / "out.json").exists()


def test_alert_only_without_verb_maps_to_triage(
    repo_root: Path, telemetry_dir: Path, memory_fixture_dir: Path, capsys
) -> None:
    # `cairn --replay ... "alert"` is treated as `cairn triage --replay ... "alert"`.
    args = _replay_args("bad_deploy", repo_root, telemetry_dir, memory_fixture_dir, "--quiet")
    alias = [*args[1:]]  # drop the explicit triage verb
    assert main(alias) == 0
    assert capsys.readouterr().out.startswith("🚨 **INCIDENT REPORT**")
