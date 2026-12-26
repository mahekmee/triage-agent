"""Deterministic collection of SARIF static-analysis reports.

SARIF JSON is read as untrusted data: input bytes, run count, retained findings
and rendered text lengths are bounded, the schema version is checked, and every
rendered string is scrubbed before it enters the evidence catalog. Parsing uses
only the standard library JSON decoder and never calls a model, so the same
input produces byte-identical evidence.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from cairn.evidence import EvidenceCatalog, EvidenceError, EvidenceRecord
from cairn.scrubbing import scrub_text

MAX_SARIF_BYTES = 2 * 1024 * 1024
MAX_SARIF_RUNS = 10
MAX_SARIF_FINDINGS = 20
MAX_SARIF_RULES = 200
MAX_SARIF_TOOL_CHARS = 80
MAX_SARIF_TOOL_VERSION_CHARS = 60
MAX_SARIF_RULE_ID_CHARS = 120
MAX_SARIF_MESSAGE_CHARS = 400
MAX_SARIF_LOCATION_CHARS = 300
MAX_SARIF_RAW_RULE_KEY_CHARS = 300

SUPPORTED_SARIF_VERSIONS = frozenset({"2.1.0", "2.0.0"})

SarifLevel = Literal["error", "warning", "note", "none"]
_LEVELS = frozenset({"error", "warning", "note", "none"})


class SarifParseError(ValueError):
    """The supplied SARIF report is not supported, well-formed SARIF."""


@dataclass(frozen=True)
class SarifFinding:
    """One bounded finding extracted from a SARIF report."""

    level: SarifLevel
    rule_id: str | None
    message: str
    file: str | None = None
    line: int | None = None
    column: int | None = None


@dataclass(frozen=True)
class SarifSummary:
    """Bounded, deterministic summary of one SARIF report."""

    tool: str
    schema_version: str
    tool_version: str | None = None
    runs: int = 0
    runs_analyzed: int = 0
    results_total: int = 0
    errors: int = 0
    warnings: int = 0
    notes: int = 0
    other: int = 0
    findings: tuple[SarifFinding, ...] = ()
    omitted_findings: int = 0
    truncated: bool = False
    clipped: bool = False
    timestamp: str | None = None
    redactions: int = 0


def _reject_constant(value: str) -> None:
    raise ValueError(f"non-finite number {value}")


def _clean_str(
    value: object,
    limit: int,
    redactions: list[int],
    clipped: list[bool],
) -> str | None:
    if not isinstance(value, str):
        return None
    scrubbed, count = scrub_text(value)
    redactions[0] += count
    cleaned = " ".join(scrubbed.split())
    if not cleaned:
        return None
    if len(cleaned) > limit:
        clipped[0] = True
        return cleaned[:limit] + "..."
    return cleaned


def _clean_timestamp(value: object, redactions: list[int]) -> str | None:
    if not isinstance(value, str):
        return None
    scrubbed, count = scrub_text(value)
    redactions[0] += count
    cleaned = " ".join(scrubbed.split())
    if not cleaned or len(cleaned) > 64:
        return None
    return cleaned


def _normalise_level(value: object) -> SarifLevel | None:
    if isinstance(value, str):
        level = value.strip().lower()
        if level in _LEVELS:
            return level  # type: ignore[return-value]
    return None


def _rule_default_levels(driver: dict[str, object], index: int) -> dict[str, SarifLevel]:
    rules = driver.get("rules")
    if rules is None:
        return {}
    if not isinstance(rules, list):
        raise SarifParseError(f"run {index} tool.driver.rules must be an array")
    levels: dict[str, SarifLevel] = {}
    for rule in rules[:MAX_SARIF_RULES]:
        if not isinstance(rule, dict):
            continue
        rule_id = rule.get("id")
        if not isinstance(rule_id, str):
            continue
        key = rule_id.strip()[:MAX_SARIF_RAW_RULE_KEY_CHARS]
        if not key:
            continue
        config = rule.get("defaultConfiguration")
        if isinstance(config, dict):
            level = _normalise_level(config.get("level"))
            if level is not None:
                levels[key] = level
    return levels


def _rule_id_parts(
    result: dict[str, object], rule_levels: dict[str, SarifLevel]
) -> tuple[str | None, SarifLevel | None]:
    raw = result.get("ruleId")
    if not isinstance(raw, str) or not raw.strip():
        rule = result.get("rule")
        raw = rule.get("id") if isinstance(rule, dict) else None
    if not isinstance(raw, str) or not raw.strip():
        return None, None
    key = raw.strip()[:MAX_SARIF_RAW_RULE_KEY_CHARS]
    return key, rule_levels.get(key)


def _result_message(
    result: dict[str, object], redactions: list[int], clipped: list[bool]
) -> str:
    message = result.get("message")
    if isinstance(message, dict):
        for key in ("text", "markdown"):
            cleaned = _clean_str(message.get(key), MAX_SARIF_MESSAGE_CHARS, redactions, clipped)
            if cleaned:
                return cleaned
    return "(no message)"


def _finding_location(
    result: dict[str, object], redactions: list[int], clipped: list[bool]
) -> tuple[str | None, int | None, int | None]:
    locations = result.get("locations")
    if not isinstance(locations, list):
        return None, None, None
    for location in locations[:10]:
        if not isinstance(location, dict):
            continue
        physical = location.get("physicalLocation")
        if not isinstance(physical, dict):
            continue
        file_value: str | None = None
        artifact = physical.get("artifactLocation")
        if isinstance(artifact, dict):
            uri = artifact.get("uri")
            if isinstance(uri, str) and uri.strip():
                file_value = _clean_str(uri, MAX_SARIF_LOCATION_CHARS, redactions, clipped)
        line: int | None = None
        column: int | None = None
        region = physical.get("region")
        if isinstance(region, dict):
            start_line = region.get("startLine")
            if (
                isinstance(start_line, int)
                and not isinstance(start_line, bool)
                and 0 < start_line <= 10**9
            ):
                line = start_line
            start_column = region.get("startColumn")
            if (
                isinstance(start_column, int)
                and not isinstance(start_column, bool)
                and 0 < start_column <= 10**9
            ):
                column = start_column
        if file_value is not None or line is not None or column is not None:
            return file_value, line, column
    return None, None, None


def _run_timestamp(run: dict[str, object], redactions: list[int]) -> str | None:
    invocations = run.get("invocations")
    if not isinstance(invocations, list):
        return None
    for invocation in invocations[:5]:
        if isinstance(invocation, dict):
            cleaned = _clean_timestamp(invocation.get("startTimeUtc"), redactions)
            if cleaned is not None:
                return cleaned
    return None


def parse_sarif(text: str) -> SarifSummary:
    """Parse one SARIF document into a bounded, deterministic summary."""
    if not isinstance(text, str):
        raise SarifParseError("SARIF input must be text")
    try:
        data = json.loads(text, parse_constant=_reject_constant)
    except json.JSONDecodeError as exc:
        raise SarifParseError(
            f"malformed JSON at line {exc.lineno} column {exc.colno}: {exc.msg}"
        ) from exc
    except (ValueError, RecursionError) as exc:
        raise SarifParseError(f"malformed JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise SarifParseError("SARIF report root must be a JSON object")
    version = data.get("version")
    if not isinstance(version, str) or not version.strip():
        raise SarifParseError("SARIF report is missing a version string")
    schema_version = version.strip()
    if schema_version not in SUPPORTED_SARIF_VERSIONS:
        shown = schema_version[:40]
        raise SarifParseError(f"unsupported SARIF version {shown!r}; expected 2.1.0 or 2.0.0")
    runs = data.get("runs")
    if not isinstance(runs, list) or not runs:
        raise SarifParseError("SARIF report must contain a non-empty runs array")

    redactions = [0]
    clipped = [False]
    findings: list[SarifFinding] = []
    errors = warnings = notes = other = 0
    results_total = 0
    tool_names: list[str] = []
    tool_versions: dict[str, str] = {}
    timestamp: str | None = None
    runs_analyzed = min(len(runs), MAX_SARIF_RUNS)

    for index, run in enumerate(runs[:MAX_SARIF_RUNS], start=1):
        if not isinstance(run, dict):
            raise SarifParseError(f"run {index} is not an object")
        tool_obj = run.get("tool")
        driver = tool_obj.get("driver") if isinstance(tool_obj, dict) else None
        if not isinstance(driver, dict):
            raise SarifParseError(f"run {index} is missing tool.driver")
        tool_name = _clean_str(driver.get("name"), MAX_SARIF_TOOL_CHARS, redactions, clipped)
        if tool_name is None:
            raise SarifParseError(f"run {index} tool.driver.name must be a non-empty string")
        if tool_name not in tool_names:
            tool_names.append(tool_name)
        if tool_name not in tool_versions:
            tool_version = _clean_str(
                driver.get("version"), MAX_SARIF_TOOL_VERSION_CHARS, redactions, clipped
            )
            if tool_version:
                tool_versions[tool_name] = tool_version
        if index == 1:
            timestamp = _run_timestamp(run, redactions)
        rule_levels = _rule_default_levels(driver, index)
        results = run.get("results")
        if results is None:
            results = []
        elif not isinstance(results, list):
            raise SarifParseError(f"run {index} results must be an array")
        for result in results:
            if not isinstance(result, dict):
                raise SarifParseError(f"run {index} contains a result that is not an object")
            results_total += 1
            rule_key, rule_level = _rule_id_parts(result, rule_levels)
            raw_level = result.get("level")
            level: SarifLevel
            if raw_level is None:
                level = rule_level or "warning"
            else:
                level = _normalise_level(raw_level) or "none"
            if level == "error":
                errors += 1
            elif level == "warning":
                warnings += 1
            elif level == "note":
                notes += 1
            else:
                other += 1
            if len(findings) >= MAX_SARIF_FINDINGS:
                continue
            rule_id = (
                _clean_str(rule_key, MAX_SARIF_RULE_ID_CHARS, redactions, clipped)
                if rule_key is not None
                else None
            )
            message = _result_message(result, redactions, clipped)
            file_value, line, column = _finding_location(result, redactions, clipped)
            findings.append(
                SarifFinding(
                    level=level,
                    rule_id=rule_id,
                    message=message,
                    file=file_value,
                    line=line,
                    column=column,
                )
            )

    omitted_findings = max(0, results_total - len(findings))
    tool = ", ".join(tool_names)
    tool_limit = MAX_SARIF_TOOL_CHARS * 2
    if len(tool) > tool_limit:
        clipped[0] = True
        tool = tool[:tool_limit] + "..."
    tool_version_value = tool_versions.get(tool_names[0]) if len(tool_names) == 1 else None
    truncated = omitted_findings > 0 or runs_analyzed < len(runs) or clipped[0]
    return SarifSummary(
        tool=tool or "unknown",
        schema_version=schema_version,
        tool_version=tool_version_value,
        runs=len(runs),
        runs_analyzed=runs_analyzed,
        results_total=results_total,
        errors=errors,
        warnings=warnings,
        notes=notes,
        other=other,
        findings=tuple(findings),
        omitted_findings=omitted_findings,
        truncated=truncated,
        clipped=clipped[0],
        timestamp=timestamp,
        redactions=redactions[0],
    )


def _format_location(finding: SarifFinding) -> str:
    if finding.file:
        location = finding.file
        if finding.line is not None:
            location += f":{finding.line}"
            if finding.column is not None:
                location += f":{finding.column}"
        return location
    if finding.line is not None:
        if finding.column is not None:
            return f"line {finding.line}:{finding.column}"
        return f"line {finding.line}"
    return "(no location)"


def render_sarif_summary(name: str, summary: SarifSummary) -> str:
    """Render a deterministic text view of a parsed SARIF report."""
    tool_line = f"tool: {summary.tool}"
    if summary.tool_version:
        tool_line += f" {summary.tool_version}"
    lines = [
        f"SARIF report: {name}",
        tool_line,
        f"schema version: {summary.schema_version}",
    ]
    runs_line = f"runs: {summary.runs}"
    if summary.runs_analyzed < summary.runs:
        runs_line += f" ({summary.runs_analyzed} analyzed)"
    lines.append(runs_line)
    lines.append(
        f"results: {summary.results_total}, errors: {summary.errors}, "
        f"warnings: {summary.warnings}, notes: {summary.notes}, none: {summary.other}"
    )
    if summary.truncated:
        lines.append(
            "note: collection limits were reached; counts or findings below may be incomplete"
        )
    if not summary.findings:
        lines.append("")
        lines.append("No findings were recorded in this report.")
        return "\n".join(lines) + "\n"
    lines.append("")
    shown = len(summary.findings)
    if summary.omitted_findings:
        lines.append(f"Findings ({shown} shown of {summary.results_total} recorded):")
    else:
        lines.append(f"Findings ({shown} recorded):")
    for index, finding in enumerate(summary.findings, start=1):
        rule = finding.rule_id or "(no rule)"
        lines.append(f"{index}. [{finding.level}] {rule} at {_format_location(finding)}")
        lines.append(f"   message: {finding.message}")
    if summary.omitted_findings:
        lines.append(f"... {summary.omitted_findings} additional finding(s) not shown")
    return "\n".join(lines) + "\n"


def _source_name(value: object, default: str) -> str:
    scrubbed, _ = scrub_text(str(value))
    cleaned = " ".join(scrubbed.split())[:120]
    return cleaned or default


def _safe_reason(exc: object) -> str:
    return scrub_text(str(exc))[0][:500]


def collect_sarif_reports(
    catalog: EvidenceCatalog,
    sarif_paths: Sequence[Path | str],
    *,
    repository: str | None = None,
    commit_sha: str | None = None,
    max_bytes: int = MAX_SARIF_BYTES,
) -> tuple[list[EvidenceRecord], list[str]]:
    """Collect SARIF report(s) as evidence; return (records, issues).

    A missing, unreadable, oversized or malformed report is still recorded as a
    non-ok evidence item plus a collection issue; nothing is silently dropped.
    """
    records: list[EvidenceRecord] = []
    seen_records: set[str] = set()
    issues: list[str] = []

    def record(
        *,
        source_id: str,
        status: str,
        provenance: dict[str, str],
        content: str | None = None,
        timestamp: str | None = None,
    ) -> None:
        try:
            added = catalog.add(
                source_type="sarif_report",
                source_id=source_id,
                content=content,
                collection_status=status,  # type: ignore[arg-type]
                timestamp=timestamp,
                repository=repository,
                commit_sha=commit_sha,
                provenance=provenance,
            )
        except EvidenceError as exc:
            issues.append(
                f"SARIF report {source_id} could not be catalogued: {_safe_reason(exc)}"
            )
            return
        if added.evidence_id not in seen_records:
            seen_records.add(added.evidence_id)
            records.append(added)

    for raw_path in sarif_paths:
        try:
            path = Path(raw_path).expanduser()
        except (TypeError, ValueError, RuntimeError) as exc:
            reason = _safe_reason(exc)
            issues.append(f"SARIF report path is invalid: {reason}")
            record(
                source_id="local-sarif/invalid",
                status="error",
                provenance={"collector": "local-sarif", "reason": reason},
            )
            continue
        name = _source_name(path.name, "report.sarif")
        source_id = f"local-sarif/{name}"
        try:
            exists = path.exists()
        except OSError as exc:
            reason = _safe_reason(exc)
            issues.append(f"SARIF report path {name} could not be checked: {reason}")
            record(
                source_id=source_id,
                status="error",
                provenance={"collector": "local-sarif", "reason": reason},
            )
            continue
        if not exists:
            issues.append(f"SARIF report does not exist: {name}")
            record(
                source_id=source_id,
                status="missing",
                provenance={
                    "collector": "local-sarif",
                    "reason": "SARIF report does not exist",
                },
            )
            continue
        if not path.is_file():
            issues.append(f"SARIF report is not a regular file: {name}")
            record(
                source_id=source_id,
                status="error",
                provenance={
                    "collector": "local-sarif",
                    "reason": "path is not a regular file",
                },
            )
            continue
        try:
            with path.open("rb") as handle:
                raw = handle.read(max_bytes + 1)
        except OSError as exc:
            reason = _safe_reason(exc)
            issues.append(f"SARIF report {name} could not be read: {reason}")
            record(
                source_id=source_id,
                status="error",
                provenance={"collector": "local-sarif", "reason": reason},
            )
            continue
        if len(raw) > max_bytes:
            reason = f"SARIF report {name} exceeds {max_bytes} bytes and was not parsed"
            issues.append(reason)
            try:
                original_size = str(path.stat().st_size)
            except OSError:
                original_size = f">{max_bytes}"
            record(
                source_id=source_id,
                status="truncated",
                provenance={
                    "collector": "local-sarif",
                    "reason": reason,
                    "original_size_bytes": original_size,
                    "max_bytes": str(max_bytes),
                },
            )
            continue
        text = raw.decode("utf-8-sig", errors="replace")
        try:
            summary = parse_sarif(text)
        except SarifParseError as exc:
            reason = _safe_reason(exc)
            issues.append(f"SARIF report {name} could not be parsed: {reason}")
            record(
                source_id=source_id,
                status="error",
                provenance={"collector": "local-sarif", "reason": reason},
            )
            continue

        rendered = render_sarif_summary(name, summary)
        content, redactions = scrub_text(rendered)
        status = "truncated" if summary.truncated else "ok"
        provenance = {
            "collector": "local-sarif",
            "file": name,
            "tool": summary.tool,
            "schema_version": summary.schema_version,
            "runs": str(summary.runs),
            "results_total": str(summary.results_total),
            "errors": str(summary.errors),
            "warnings": str(summary.warnings),
            "notes": str(summary.notes),
            "none": str(summary.other),
            "findings_retained": str(len(summary.findings)),
            "redactions": str(summary.redactions + redactions),
        }
        if summary.tool_version:
            provenance["tool_version"] = summary.tool_version
        if summary.runs_analyzed < summary.runs:
            provenance["runs_analyzed"] = str(summary.runs_analyzed)
        if summary.truncated:
            reasons: list[str] = []
            if summary.omitted_findings:
                reasons.append(
                    f"{summary.omitted_findings} finding(s) were not retained "
                    f"(max {MAX_SARIF_FINDINGS})"
                )
            skipped_runs = summary.runs - summary.runs_analyzed
            if skipped_runs:
                reasons.append(f"{skipped_runs} run(s) were not analyzed (max {MAX_SARIF_RUNS})")
            if summary.clipped:
                reasons.append("some text was clipped to collection limits")
            reason_text = "; ".join(reasons) or "collection limits were reached"
            provenance["capped"] = "true"
            provenance["max_findings"] = str(MAX_SARIF_FINDINGS)
            provenance["reason"] = reason_text
            issues.append(f"SARIF report {name} exceeded collection limits: {reason_text}")
        record(
            source_id=source_id,
            status=status,
            content=content,
            timestamp=summary.timestamp,
            provenance=provenance,
        )
    return records, issues


__all__ = [
    "MAX_SARIF_BYTES",
    "MAX_SARIF_FINDINGS",
    "MAX_SARIF_LOCATION_CHARS",
    "MAX_SARIF_MESSAGE_CHARS",
    "MAX_SARIF_RAW_RULE_KEY_CHARS",
    "MAX_SARIF_RULE_ID_CHARS",
    "MAX_SARIF_RULES",
    "MAX_SARIF_RUNS",
    "MAX_SARIF_TOOL_CHARS",
    "MAX_SARIF_TOOL_VERSION_CHARS",
    "SUPPORTED_SARIF_VERSIONS",
    "SarifFinding",
    "SarifLevel",
    "SarifParseError",
    "SarifSummary",
    "collect_sarif_reports",
    "parse_sarif",
    "render_sarif_summary",
]
