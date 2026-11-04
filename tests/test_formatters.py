"""Markdown formatting tests: chat output must be stable and human-readable."""

from __future__ import annotations

from triage_agent.formatters import format_incident_report

REPORT = {
    "severity": "SEV2",
    "summary": "Checkout began failing after the 13:58 deploy, affecting ~35% of traffic.",
    "root_cause": "Deploy v2.4.1 regressed the payments client, causing a 35% error rate.",
    "confidence": 0.82,
    "evidence": [
        {
            "source": "list_deploys",
            "detail": "v2.4.1 deployed at 13:58, minutes before onset",
        },
        {
            "source": "query_logs",
            "detail": "ERROR 'upstream 500 from payments' after 14:00",
        },
    ],
    "suggested_fix": "Roll back to v2.4.0 and investigate the payments client change.",
    "suspected_deploy": "v2.4.1",
}


def test_formats_full_report_as_markdown() -> None:
    expected = (
        "🚨 **INCIDENT REPORT**\n"
        "**Severity:** SEV2\n"
        "**Confidence:** 82.0%\n"
        "\n"
        "**Summary**\n"
        "Checkout began failing after the 13:58 deploy, affecting ~35% of traffic.\n"
        "\n"
        "**Root Cause**\n"
        "Deploy v2.4.1 regressed the payments client, causing a 35% error rate.\n"
        "\n"
        "**Evidence**\n"
        "- v2.4.1 deployed at 13:58, minutes before onset (Source: list_deploys)\n"
        "- ERROR 'upstream 500 from payments' after 14:00 (Source: query_logs)\n"
        "\n"
        "**Proposed Action**\n"
        "Roll back to v2.4.0 and investigate the payments client change.\n"
        "\n"
        "*Waiting for @reviewer and human approval before executing.*"
    )

    assert format_incident_report(REPORT) == expected


def test_confidence_is_rendered_as_a_percentage() -> None:
    markdown = format_incident_report({**REPORT, "confidence": 0.075})
    assert "**Confidence:** 7.5%" in markdown


def test_past_context_section_is_included_only_when_present() -> None:
    past = "incident-2026-11-03-disk_full.md: prior disk-full caused by failed log rotation."
    markdown = format_incident_report({**REPORT, "past_context": past})

    assert f"**Past Context**\n{past}" in markdown
    assert markdown.index("**Root Cause**") < markdown.index("**Past Context**")
    assert markdown.index("**Past Context**") < markdown.index("**Evidence**")

    markdown_without = format_incident_report(REPORT)
    assert "**Past Context**" not in markdown_without


def test_cli_markdown_flag_replaces_raw_json(monkeypatch, capsys) -> None:
    from triage_agent.cli import main
    from triage_agent.config import Settings
    from triage_agent.loop import AgentResult
    from triage_agent.output import IncidentReport

    settings = Settings(provider="mock", model="mock-model", victim_root="victim")
    report = IncidentReport.model_validate(REPORT)
    monkeypatch.setattr("triage_agent.cli.load_settings", lambda: settings)
    monkeypatch.setattr(
        "triage_agent.cli.run",
        lambda *args, **kwargs: AgentResult(status="ok", report=report),
    )

    assert main(["--format", "markdown", "Investigate the incident."]) == 0

    out = capsys.readouterr().out
    assert "🚨 **INCIDENT REPORT**" in out
    assert "**Severity:** SEV2" in out
    assert '"severity": "SEV2"' not in out


def test_cli_quiet_prints_only_the_markdown_report(monkeypatch, capsys) -> None:
    from triage_agent.cli import main
    from triage_agent.config import Settings
    from triage_agent.loop import AgentResult
    from triage_agent.output import IncidentReport

    settings = Settings(provider="mock", model="mock-model", victim_root="victim")
    report = IncidentReport.model_validate(REPORT)
    monkeypatch.setattr("triage_agent.cli.load_settings", lambda: settings)
    monkeypatch.setattr(
        "triage_agent.cli.run",
        lambda *args, **kwargs: AgentResult(status="ok", report=report),
    )

    assert main(["--quiet", "--format", "markdown", "Investigate."]) == 0

    captured = capsys.readouterr()
    assert captured.out == format_incident_report(REPORT) + "\n"
    assert captured.err == ""
    assert "TRACE" not in captured.out
    assert "RESULT:" not in captured.out
    assert '"run_id"' not in captured.out


def test_cli_quiet_defaults_to_markdown(monkeypatch, capsys) -> None:
    from triage_agent.cli import main
    from triage_agent.config import Settings
    from triage_agent.loop import AgentResult
    from triage_agent.output import IncidentReport

    settings = Settings(provider="mock", model="mock-model", victim_root="victim")
    report = IncidentReport.model_validate(REPORT)
    monkeypatch.setattr("triage_agent.cli.load_settings", lambda: settings)
    monkeypatch.setattr(
        "triage_agent.cli.run",
        lambda *args, **kwargs: AgentResult(status="ok", report=report),
    )

    assert main(["--quiet", "Investigate."]) == 0

    out = capsys.readouterr().out
    assert out.startswith("🚨 **INCIDENT REPORT**")


def test_cli_quiet_keeps_stdout_clean_on_failure(monkeypatch, capsys) -> None:
    from triage_agent.cli import main
    from triage_agent.config import Settings
    from triage_agent.loop import AgentResult

    settings = Settings(provider="mock", model="mock-model", victim_root="victim")
    monkeypatch.setattr("triage_agent.cli.load_settings", lambda: settings)
    monkeypatch.setattr(
        "triage_agent.cli.run",
        lambda *args, **kwargs: AgentResult(
            status="invalid_output", reason="schema validation failed"
        ),
    )

    assert main(["--quiet", "--format", "markdown", "Investigate."]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "schema validation failed" in captured.err
