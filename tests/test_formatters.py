"""Markdown formatting and CLI presentation tests."""

from __future__ import annotations

import json

from cairn.formatters import format_incident_report

REPORT = {
    "severity": "SEV2",
    "summary": "Checkout began failing after the 13:58 deploy, affecting ~35% of traffic.",
    "root_cause": "Commit 98169d3 regressed the payments retry policy, causing a 35% error rate.",
    "confidence": 0.82,
    "evidence": [
        {
            "source": "list_deploys",
            "detail": "v2.4.1 deployed at 13:58, minutes before onset",
            "quote": "2026-10-17T13:58:10Z INFO  deploy",
        },
        {
            "source": "show_change",
            "detail": "should_retry always returns True",
            "quote": "+        return True  # retry until upstream recovers",
            "ref": "src/payments/client.py:16",
        },
    ],
    "suggested_fix": "Roll back to v2.4.0 and investigate the payments client change.",
    "causal_change": {
        "commit": "98169d3642dc042f3b926ba9021edc80762c088b",
        "path": "src/payments/client.py",
        "symbol": "should_retry",
        "summary": "RetryPolicy.should_retry no longer checks max_retries.",
    },
    "past_context": None,
}


def test_formats_full_report_as_markdown() -> None:
    markdown = format_incident_report(REPORT)
    lines = markdown.splitlines()

    assert lines[0] == "🚨 **INCIDENT REPORT**"
    assert "**Severity:** SEV2" in lines
    assert "**Confidence:** 82.0%" in lines
    assert "**Summary**" in lines
    assert "**Root Cause**" in lines
    assert "**Causal Change**" in lines
    assert "- Commit: `98169d3642dc042f3b926ba9021edc80762c088b`" in lines
    assert "- File: `src/payments/client.py`" in lines
    assert "- Symbol: `should_retry`" in lines
    assert "- What changed: RetryPolicy.should_retry no longer checks max_retries." in lines
    assert "**Evidence**" in lines
    assert "- v2.4.1 deployed at 13:58, minutes before onset (source: list_deploys)" in lines
    assert (
        "- should_retry always returns True (source: show_change, ref: src/payments/client.py:16)"
        in lines
    )
    assert "  > +        return True  # retry until upstream recovers" in lines
    assert "**Proposed Action**" in lines
    assert "*Waiting for human review and approval before executing.*" in lines
    assert "**Past Context**" not in lines
    assert "suspected_deploy" not in markdown

    order = [
        markdown.index("**Summary**"),
        markdown.index("**Root Cause**"),
        markdown.index("**Causal Change**"),
        markdown.index("**Evidence**"),
        markdown.index("**Proposed Action**"),
    ]
    assert order == sorted(order)


def test_confidence_is_rendered_as_a_percentage() -> None:
    markdown = format_incident_report({**REPORT, "confidence": 0.075})
    assert "**Confidence:** 7.5%" in markdown


def test_optional_sections_are_omitted_when_absent() -> None:
    minimal = {
        **REPORT,
        "causal_change": None,
        "past_context": None,
        "evidence": [
            {"source": "query_logs", "detail": "error line", "quote": "ERROR boom"}
        ],
    }
    markdown = format_incident_report(minimal)
    assert "**Causal Change**" not in markdown
    assert "**Past Context**" not in markdown
    assert "  > ERROR boom" in markdown


def test_past_context_section_is_included_only_when_present() -> None:
    past = "incident-2026-11-03-disk_full.md: prior disk-full caused by failed log rotation."
    markdown = format_incident_report({**REPORT, "past_context": past})

    assert f"**Past Context**\n{past}" in markdown
    assert markdown.index("**Root Cause**") < markdown.index("**Past Context**")
    assert markdown.index("**Past Context**") < markdown.index("**Evidence**")
    assert "**Past Context**" not in format_incident_report(REPORT)


def test_uncertainties_section_is_included_only_when_present() -> None:
    questions = [
        "Other jobs in the workflow were not inspected.",
        "Raw runner disk metrics were unavailable.",
    ]
    markdown = format_incident_report({**REPORT, "uncertainties": questions})
    assert (
        "**Uncertainties**\n"
        "- Other jobs in the workflow were not inspected.\n"
        "- Raw runner disk metrics were unavailable."
    ) in markdown
    assert markdown.index("**Evidence**") < markdown.index("**Uncertainties**")
    assert markdown.index("**Uncertainties**") < markdown.index("**Proposed Action**")

    assert "**Uncertainties**" not in format_incident_report({**REPORT, "uncertainties": []})
    assert "**Uncertainties**" not in format_incident_report(REPORT)
    no_questions = {**REPORT, "uncertainties": ["  ", ""]}
    assert "**Uncertainties**" not in format_incident_report(no_questions)


def _patch_cli(monkeypatch, result):
    from cairn.config import Settings

    # Some environments shadow `run`; always patch the CLI's imported name.
    settings = Settings(provider="mock", model="mock-model", repo_root=".")
    monkeypatch.setattr("cairn.cli.load_settings", lambda: settings)
    monkeypatch.setattr("cairn.cli.run", lambda *args, **kwargs: result)


def test_cli_markdown_flag_replaces_raw_json(monkeypatch, capsys) -> None:
    from cairn.cli import main
    from cairn.loop import AgentResult
    from cairn.output import IncidentReport

    _patch_cli(monkeypatch, AgentResult(status="ok", report=IncidentReport.model_validate(REPORT)))
    assert main(["--format", "markdown", "Investigate the incident."]) == 0

    captured = capsys.readouterr()
    assert "**INCIDENT REPORT**" in captured.out
    assert "**Severity:** SEV2" in captured.out
    assert "GROUNDING: verified" in captured.out
    assert '"severity": "SEV2"' not in captured.out


def test_cli_quiet_prints_only_the_markdown_report(monkeypatch, capsys) -> None:
    from cairn.cli import main
    from cairn.loop import AgentResult
    from cairn.output import IncidentReport

    report = IncidentReport.model_validate(REPORT)
    _patch_cli(monkeypatch, AgentResult(status="ok", report=report))
    assert main(["--quiet", "--format", "markdown", "Investigate."]) == 0

    captured = capsys.readouterr()
    assert captured.out == format_incident_report(REPORT) + "\n"
    assert captured.err == ""
    assert "TRACE" not in captured.out
    assert "RESULT:" not in captured.out
    assert '"run_id"' not in captured.out


def test_cli_quiet_defaults_to_markdown(monkeypatch, capsys) -> None:
    from cairn.cli import main
    from cairn.loop import AgentResult
    from cairn.output import IncidentReport

    _patch_cli(monkeypatch, AgentResult(status="ok", report=IncidentReport.model_validate(REPORT)))
    assert main(["--quiet", "Investigate."]) == 0

    out = capsys.readouterr().out
    assert out.startswith("🚨 **INCIDENT REPORT**\n")
    assert '"severity"' not in out


def test_cli_quiet_explicit_json_is_pure_json(monkeypatch, capsys) -> None:
    from cairn.cli import main
    from cairn.loop import AgentResult
    from cairn.output import IncidentReport

    _patch_cli(monkeypatch, AgentResult(status="ok", report=IncidentReport.model_validate(REPORT)))
    assert main(["--quiet", "--format", "json", "Investigate."]) == 0

    captured = capsys.readouterr()
    parsed = json.loads(captured.out)
    assert captured.err == ""
    assert parsed["severity"] == "SEV2"
    assert "**INCIDENT REPORT**" not in captured.out
    assert "TRACE" not in captured.out


def test_cli_quiet_keeps_stdout_clean_on_failure(monkeypatch, capsys) -> None:
    from cairn.cli import main
    from cairn.loop import AgentResult

    _patch_cli(
        monkeypatch,
        AgentResult(status="invalid_output", reason="schema validation failed"),
    )
    assert main(["--quiet", "--format", "markdown", "Investigate."]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "schema validation failed" in captured.err
