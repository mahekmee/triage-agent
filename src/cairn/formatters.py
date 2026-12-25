"""Render validated, grounded incident reports for humans.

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
    """Convert an incident report dict into chat-ready Markdown."""
    lines = [
        "🚨 **INCIDENT REPORT**",
        f"**Severity:** {report_json['severity']}",
        f"**Confidence:** {_format_confidence(report_json['confidence'])}",
        "",
        "**Summary**",
        report_json["summary"],
        "",
        "**Root Cause**",
        report_json["root_cause"],
    ]

    change = report_json.get("causal_change")
    if change:
        lines += ["", "**Causal Change**", f"- Commit: `{change['commit']}`"]
        if change.get("path"):
            lines.append(f"- File: `{change['path']}`")
        if change.get("symbol"):
            lines.append(f"- Symbol: `{change['symbol']}`")
        if change.get("summary"):
            lines.append(f"- What changed: {change['summary']}")

    past_context = str(report_json.get("past_context") or "").strip()
    if past_context:
        lines += ["", "**Past Context**", past_context]

    lines += ["", "**Evidence**"]
    for item in report_json.get("evidence", []):
        ref = f", ref: {item['ref']}" if item.get("ref") else ""
        lines.append(f"- {item['detail']} (source: {item['source']}{ref})")
        quote = str(item.get("quote") or "").strip()
        if quote:
            for quote_line in quote.splitlines():
                lines.append(f"  > {quote_line}")

    uncertainties = [str(item).strip() for item in report_json.get("uncertainties") or []]
    uncertainties = [item for item in uncertainties if item]
    if uncertainties:
        lines += ["", "**Uncertainties**"]
        lines.extend(f"- {item}" for item in uncertainties)

    lines += [
        "",
        "**Proposed Action**",
        report_json["suggested_fix"],
        "",
        "*Waiting for human review and approval before executing.*",
    ]
    return "\n".join(lines)
