"""Blameless memory tests: recent incidents become prompt context."""

from __future__ import annotations

import json
import os
from pathlib import Path

from triage_agent.config import Settings
from triage_agent.formatters import format_incident_report
from triage_agent.loop import _load_past_incidents, run
from triage_agent.providers import MockProvider, final_response

REPORT = {
    "severity": "SEV2",
    "summary": "Ingest halted because the data volume filled up.",
    "root_cause": "Disk full after log rotation stopped removing old archives.",
    "confidence": 0.9,
    "evidence": [{"source": "get_metric", "detail": "disk_pct 88 -> 100"}],
    "suggested_fix": "Clear old log archives and verify log rotation.",
    "past_context": "Matches incident-2026-11-03-disk_full.md.",
    "suspected_deploy": None,
}


def test_repository_incident_notes_are_loaded() -> None:
    context = _load_past_incidents()
    assert "incident-2026-11-03-disk_full.md" in context
    assert "log rotation failed" in context.lower()


def test_loads_only_the_three_most_recent_files(tmp_path: Path) -> None:
    for i in range(5):
        path = tmp_path / f"incident-{i}.md"
        path.write_text(f"summary for incident {i}", encoding="utf-8")
        os.utime(path, (i, i))

    context = _load_past_incidents(limit=3, directory=tmp_path)

    assert "summary for incident 4" in context
    assert "summary for incident 3" in context
    assert "summary for incident 2" in context
    assert "summary for incident 1" not in context
    assert "summary for incident 0" not in context
    assert context.index("incident 4") < context.index("incident 3") < context.index("incident 2")


def test_missing_incidents_folder_is_not_fatal(tmp_path: Path) -> None:
    assert _load_past_incidents(directory=tmp_path / "does-not-exist") == ""


def test_run_injects_past_incidents_into_the_system_prompt(monkeypatch) -> None:
    memory = "### incident-2026-11-03-disk_full.md\n\nLog rotation failed."
    monkeypatch.setattr("triage_agent.loop._load_past_incidents", lambda: memory)

    settings = Settings(provider="mock", model="mock-model", victim_root="victim")
    result = run(
        "Investigate.",
        provider=MockProvider([final_response(json.dumps(REPORT))]),
        settings=settings,
    )

    system = result.messages[0]
    assert system.role == "system"
    assert system.content is not None
    assert (
        "Here are past incidents. If the current symptoms match, cite them in your report."
        in system.content
    )
    assert memory in system.content
    assert result.report is not None
    assert result.report.past_context == "Matches incident-2026-11-03-disk_full.md."


def test_no_incidents_means_no_memory_line(monkeypatch) -> None:
    monkeypatch.setattr("triage_agent.loop._load_past_incidents", lambda: "")

    settings = Settings(provider="mock", model="mock-model", victim_root="victim")
    result = run(
        "Investigate.",
        provider=MockProvider([final_response(json.dumps(REPORT))]),
        settings=settings,
    )

    assert result.messages[0].content is not None
    assert "Here are past incidents" not in result.messages[0].content


def test_mock_provider_adds_past_context_from_the_prompt(monkeypatch) -> None:
    memory = (
        "### incident-2026-11-03-disk_full.md\n\n"
        "## Root Cause\n\n"
        "Log rotation failed and old archives filled the volume."
    )
    monkeypatch.setattr("triage_agent.loop._load_past_incidents", lambda: memory)

    report_without_memory = {k: v for k, v in REPORT.items() if k != "past_context"}
    settings = Settings(provider="mock", model="mock-model", victim_root="victim")
    result = run(
        "Investigate.",
        provider=MockProvider([final_response(json.dumps(report_without_memory))]),
        settings=settings,
    )

    assert result.report is not None
    assert result.report.past_context is not None
    assert "incident-2026-11-03-disk_full.md" in result.report.past_context
    assert "Log rotation failed" in result.report.past_context

    markdown = format_incident_report(result.report.model_dump())
    assert "**Past Context**" in markdown
    assert "incident-2026-11-03-disk_full.md" in markdown
