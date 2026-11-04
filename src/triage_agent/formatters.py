"""Render validated incident reports for humans.

The JSON report is the machine contract; this module turns it into a compact
Markdown block suitable for a chat room or a review comment. Keep rendering
separate from the agent loop: presentation must never change what the agent
decided.
"""

from __future__ import annotations


def _format_confidence(confidence: float) -> str:
    """Render 0.82 as '82.0%' while avoiding float artifacts like 7.000...1."""
    return f"{round(float(confidence) * 100, 2)}%"


def format_incident_report(report_json: dict) -> str:
    """Convert an incident report dict into Markdown.

    `report_json` is the JSON shape emitted by the CLI / model, e.g.::

        {
          "severity": "SEV2",
          "summary": "...",
          "root_cause": "...",
          "confidence": 0.82,
          "evidence": [{"source": "query_logs", "detail": "..."}],
          "suggested_fix": "..."
        }
    """
    evidence = "\n".join(
        f"- {item['detail']} (Source: {item['source']})"
        for item in report_json.get("evidence", [])
    )
    past_context = str(report_json.get("past_context") or "").strip()
    past_block = f"\n\n**Past Context**\n{past_context}" if past_context else ""

    return (
        "🚨 **INCIDENT REPORT**\n"
        f"**Severity:** {report_json['severity']}\n"
        f"**Confidence:** {_format_confidence(report_json['confidence'])}\n"
        "\n"
        "**Summary**\n"
        f"{report_json['summary']}\n"
        "\n"
        "**Root Cause**\n"
        f"{report_json['root_cause']}"
        f"{past_block}\n"
        "\n"
        "**Evidence**\n"
        f"{evidence}\n"
        "\n"
        "**Proposed Action**\n"
        f"{report_json['suggested_fix']}\n"
        "\n"
        "*Waiting for @reviewer and human approval before executing.*"
    )
