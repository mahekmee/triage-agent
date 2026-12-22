"""Grounding verifier: the model's report is checked against what tools saw.

Schema validation (output.py) proves a report is well-formed. This module
proves it is true to the transcript:

  1. Every `source` is a tool that was actually called successfully.
  2. Every `quote` is a verbatim substring of that tool's result.
  3. A `causal_change` names a commit/path/symbol actually returned by a code
     tool, and is backed by at least one code-tool evidence item.
  4. A `past_context` citation names an incident note supplied to the model.

Failures are returned as plain strings so the loop can feed them back to the
model and retry before giving up.
"""

from __future__ import annotations

import re

from cairn.output import IncidentReport

CODE_TOOLS = frozenset({"search_code", "recent_changes", "show_change", "pickaxe", "blame"})
_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
_ROOT_COMMIT_RE = re.compile(r"\b(?:commit|sha)\s+`?([0-9a-fA-F]{7,40})`?", re.IGNORECASE)


def _preview(text: str, limit: int = 70) -> str:
    one_line = " ".join(text.split())
    return one_line if len(one_line) <= limit else one_line[:limit] + "..."


def verify_report(
    report: IncidentReport,
    tool_outputs: dict[str, list[str]],
    known_memories: tuple[str, ...] = (),
) -> list[str]:
    """Return a list of grounding errors; empty means the report is grounded."""
    errors: list[str] = []

    for index, ev in enumerate(report.evidence):
        outputs = tool_outputs.get(ev.source, [])
        if not outputs:
            called = ", ".join(sorted(tool_outputs)) or "(none)"
            errors.append(
                f"evidence[{index}].source '{ev.source}' was not called successfully; "
                f"called tools: {called}"
            )
            continue
        quote = ev.quote.strip()
        if len(quote) < 4:
            errors.append(f"evidence[{index}].quote is too short to verify")
        elif not any(quote in out for out in outputs):
            errors.append(
                f"evidence[{index}].quote is not a verbatim substring of any "
                f"{ev.source} result: {_preview(ev.quote)!r}. Copy an exact snippet "
                "from the tool output in the conversation."
            )

    code_outputs = [
        (name, text)
        for name in sorted(CODE_TOOLS)
        for text in tool_outputs.get(name, [])
    ]

    change = report.causal_change
    if change is not None:
        if not _SHA_RE.match(change.commit.strip()):
            errors.append(
                f"causal_change.commit must be a 7-40 char hex SHA, got {change.commit!r}"
            )
        if not any(ev.source in CODE_TOOLS for ev in report.evidence):
            errors.append(
                "causal_change requires at least one evidence item whose source is a "
                f"code tool ({', '.join(sorted(CODE_TOOLS))})"
            )
        if not code_outputs:
            errors.append(
                "causal_change requires a code tool result; call recent_changes, "
                "show_change, pickaxe, blame or search_code first"
            )
        else:
            commit = change.commit.strip().lower()
            needle = commit[:7]
            matching = [
                (name, text)
                for name, text in code_outputs
                if needle in text.lower()
                and (not change.path or change.path in text)
            ]
            if not matching:
                detail = f"commit {needle}"
                if change.path:
                    detail += f" and path {change.path!r}"
                errors.append(
                    f"causal_change: no code tool result contains {detail}. "
                    "Use a commit and path actually printed by the code tools."
                )
            elif change.symbol and not any(change.symbol in text for _, text in matching):
                errors.append(
                    f"causal_change.symbol {change.symbol!r} does not appear in the "
                    "code tool output for that commit; omit it or quote a real symbol"
                )

    for sha in _ROOT_COMMIT_RE.findall(report.root_cause):
        if change is None or not change.commit.strip().lower().startswith(sha.lower()):
            errors.append(
                f"root_cause references commit {sha} but causal_change does not name it"
            )

    past = (report.past_context or "").strip()
    if past:
        if not known_memories:
            errors.append("past_context is set but no prior incident note was supplied")
        elif not any(name in past for name in known_memories):
            errors.append(
                "past_context must cite an incident note that was supplied; known: "
                + ", ".join(known_memories)
            )

    return errors
