"""Harness-level tests for chat Markdown, ``--quiet``, and Blameless Memory.

These run the real CLI with the deterministic mock provider. Unlike the
formatter unit tests, they exercise prompt loading, tool calls, report
validation, and the final stdout contract end to end.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from triage_agent.cli import main

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def mock_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the provider and sandbox so ambient shell variables cannot leak in."""
    monkeypatch.setenv("TRIAGE_PROVIDER", "mock")
    monkeypatch.setenv("TRIAGE_MODEL", "mock-model")
    monkeypatch.setenv("TRIAGE_VICTIM_ROOT", str(ROOT / "victim"))
    monkeypatch.setenv("TRIAGE_ALLOW_RUN_CMD", "0")
    monkeypatch.setenv("TRIAGE_MAX_STEPS", "25")
    monkeypatch.setenv("TRIAGE_MAX_COST_USD", "1.0")


def test_markdown_format_produces_a_chat_ready_report(capsys) -> None:
    assert main(["--format", "markdown", "Checkout errors spiked to 35%."]) == 0

    captured = capsys.readouterr()
    out = captured.out

    assert "TRACE" in out
    assert "RESULT: ok" in out
    assert "🚨 **INCIDENT REPORT**" in out
    assert "**Severity:** SEV2" in out
    assert "**Root Cause**" in out
    assert "**Evidence**" in out
    assert out.rstrip().endswith("*Waiting for @reviewer and human approval before executing.*")
    # The report itself is Markdown; the preceding trace summary is JSON by design.
    assert out.index("RESULT: ok") < out.index("🚨 **INCIDENT REPORT**")


def test_quiet_stdout_contains_only_the_markdown_report(capsys) -> None:
    assert main(["--quiet", "--format", "markdown", "Checkout errors spiked to 35%."]) == 0

    captured = capsys.readouterr()
    out = captured.out

    assert captured.err == ""
    assert out.startswith("🚨 **INCIDENT REPORT**\n")
    assert out.count("🚨 **INCIDENT REPORT**") == 1
    assert "TRACE" not in out
    assert "RESULT:" not in out
    assert "run_" not in out
    assert "$0.0000" not in out
    assert '"severity"' not in out
    assert out.rstrip().endswith("*Waiting for @reviewer and human approval before executing.*")


def test_quiet_defaults_to_markdown(capsys) -> None:
    assert main(["--quiet", "Checkout errors spiked to 35%."]) == 0

    out = capsys.readouterr().out
    assert out.startswith("🚨 **INCIDENT REPORT**")
    assert '"severity"' not in out


def test_quiet_with_explicit_json_is_pure_json(capsys) -> None:
    assert main(["--quiet", "--format", "json", "Checkout errors spiked to 35%."]) == 0

    captured = capsys.readouterr()
    report = json.loads(captured.out)

    assert captured.err == ""
    assert report["severity"] == "SEV2"
    assert "🚨 **INCIDENT REPORT**" not in captured.out
    assert "TRACE" not in captured.out


def test_quiet_report_cites_incident_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    (tmp_path / "incident-2026-11-03-disk_full.md").write_text(
        "# Incident: Disk Full\n\n"
        "## Root Cause\n\n"
        "Log rotation failed and old archives filled the volume.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("triage_agent.loop.INCIDENTS_DIR", tmp_path)

    assert main(["--quiet", "Alert: ingest halted with 'no space left on device'."]) == 0

    out = capsys.readouterr().out

    assert "**Past Context**" in out
    assert "incident-2026-11-03-disk_full.md" in out
    assert "Log rotation failed" in out
    assert out.index("**Root Cause**") < out.index("**Past Context**")
    assert out.index("**Past Context**") < out.index("**Evidence**")


def test_quiet_report_cites_only_the_three_newest_incident_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    for index, name in enumerate(
        ["incident-oldest.md", "incident-old.md", "incident-new.md", "incident-newest.md"]
    ):
        path = tmp_path / name
        path.write_text(
            f"# Incident\n\n## Root Cause\n\nCause recorded in {name}.",
            encoding="utf-8",
        )
        os.utime(path, (index, index))

    monkeypatch.setattr("triage_agent.loop.INCIDENTS_DIR", tmp_path)

    assert main(["--quiet", "Alert: ingest halted."]) == 0

    out = capsys.readouterr().out
    assert "**Past Context**" in out
    assert "incident-newest.md" in out
    assert "incident-new.md" in out
    assert "incident-old.md" in out
    assert "incident-oldest.md" not in out


def test_no_incident_memory_means_no_past_context_section(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setattr("triage_agent.loop.INCIDENTS_DIR", tmp_path / "missing")

    assert main(["--quiet", "Alert: ingest halted."]) == 0

    out = capsys.readouterr().out
    assert "**Past Context**" not in out
