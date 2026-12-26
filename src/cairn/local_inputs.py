"""Deterministic collection of structured local CI inputs (JUnit XML).

JUnit XML is read as untrusted data: bytes, test-case count, attribute/stack
lengths and retained failing cases are bounded, DTD/entity declarations are
rejected, and every rendered string is scrubbed before it enters the evidence
catalog. Parsing never calls a model and produces byte-identical content for
the same input file.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from cairn.evidence import EvidenceCatalog, EvidenceError, EvidenceRecord
from cairn.scrubbing import scrub_text

MAX_JUNIT_BYTES = 2 * 1024 * 1024
MAX_JUNIT_TESTCASES = 5000
MAX_JUNIT_FAILING_CASES = 15
MAX_JUNIT_ATTRIBUTE_CHARS = 300
MAX_JUNIT_MESSAGE_CHARS = 400
MAX_JUNIT_DETAIL_CHARS = 1000

JUnitStatus = Literal["failed", "error"]

_DTD_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)


class JUnitParseError(ValueError):
    """The supplied JUnit XML is not a supported, well-formed report."""


@dataclass(frozen=True)
class JUnitFailure:
    """One failed or errored test case extracted from a JUnit report."""

    status: JUnitStatus
    suite: str | None
    classname: str | None
    name: str | None
    file: str | None
    time: str | None
    test_type: str | None
    message: str | None
    detail: str | None


@dataclass(frozen=True)
class JUnitSummary:
    """Bounded, deterministic summary of one JUnit XML report."""

    suites: int
    tests: int
    failures: int
    errors: int
    skipped: int
    failing: tuple[JUnitFailure, ...] = ()
    omitted_failing: int = 0
    truncated: bool = False
    timestamp: str | None = None
    redactions: int = 0


@dataclass
class _WalkState:
    suites: int = 0
    tests: int = 0
    failures: int = 0
    errors: int = 0
    skipped: int = 0
    failing: list[JUnitFailure] = field(default_factory=list)
    truncated: bool = False
    timestamp: str | None = None
    redactions: list[int] = field(default_factory=lambda: [0])


def _local(tag: object) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _clean(
    value: str | None, limit: int, redactions: list[int] | None = None
) -> str | None:
    """Scrub, collapse whitespace and bound an XML attribute."""
    if value is None:
        return None
    scrubbed, count = scrub_text(str(value))
    if redactions is not None:
        redactions[0] += count
    cleaned = " ".join(scrubbed.split())
    if not cleaned:
        return None
    if len(cleaned) > limit:
        return cleaned[:limit] + "..."
    return cleaned


def _clean_text(
    value: str | None, limit: int, redactions: list[int] | None = None
) -> str | None:
    """Scrub, normalise newlines and bound stack-trace text."""
    if value is None:
        return None
    scrubbed, count = scrub_text(str(value))
    if redactions is not None:
        redactions[0] += count
    normalised = scrubbed.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalised:
        return None
    if len(normalised) > limit:
        return (
            normalised[:limit]
            + f"\n... [{len(normalised) - limit} chars omitted from JUnit detail]"
        )
    return normalised


def _attr(
    element: ET.Element,
    name: str,
    limit: int = MAX_JUNIT_ATTRIBUTE_CHARS,
    redactions: list[int] | None = None,
) -> str | None:
    return _clean(element.get(name), limit, redactions)


def _failure_child(element: ET.Element) -> tuple[JUnitStatus, ET.Element] | None:
    for child in list(element):
        tag = _local(child.tag)
        if tag == "failure":
            return "failed", child
        if tag == "error":
            return "error", child
    return None


def parse_junit_xml(text: str) -> JUnitSummary:
    """Parse one JUnit XML document without resolving any external entity."""
    if not isinstance(text, str):
        raise JUnitParseError("JUnit XML input must be text")
    if _DTD_RE.search(text):
        raise JUnitParseError("DOCTYPE/ENTITY declarations are not allowed in JUnit XML")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise JUnitParseError(f"malformed XML: {exc}") from exc
    except (ValueError, RecursionError) as exc:
        raise JUnitParseError(f"invalid XML: {exc}") from exc
    root_tag = _local(root.tag)
    if root_tag not in ("testsuites", "testsuite", "testcase"):
        raise JUnitParseError(
            f"unsupported root element <{root_tag or 'unknown'}>; expected testsuites or testsuite"
        )

    state = _WalkState()
    stack: list[tuple[ET.Element, str | None]] = [(root, None)]
    while stack:
        element, inherited_suite = stack.pop()
        tag = _local(element.tag)
        suite = inherited_suite
        if tag == "testsuite":
            state.suites += 1
            suite = _attr(element, "name", redactions=state.redactions) or inherited_suite
            if state.timestamp is None:
                state.timestamp = _attr(element, "timestamp", 64, state.redactions)
        elif tag == "testcase":
            if state.tests >= MAX_JUNIT_TESTCASES:
                state.truncated = True
                break
            state.tests += 1
            if any(_local(child.tag) == "skipped" for child in list(element)):
                state.skipped += 1
                continue
            found = _failure_child(element)
            if found is None:
                continue
            status, failure = found
            if status == "failed":
                state.failures += 1
            else:
                state.errors += 1
            if len(state.failing) < MAX_JUNIT_FAILING_CASES:
                state.failing.append(
                    JUnitFailure(
                        status=status,
                        suite=suite,
                        classname=_attr(element, "classname", redactions=state.redactions),
                        name=_attr(element, "name", redactions=state.redactions),
                        file=_attr(element, "file", redactions=state.redactions),
                        time=_attr(element, "time", 32, state.redactions),
                        test_type=_attr(failure, "type", redactions=state.redactions),
                        message=_clean(
                            failure.get("message"),
                            MAX_JUNIT_MESSAGE_CHARS,
                            state.redactions,
                        ),
                        detail=_clean_text(
                            failure.text, MAX_JUNIT_DETAIL_CHARS, state.redactions
                        ),
                    )
                )
            else:
                state.truncated = True
            continue
        for child in reversed(list(element)):
            stack.append((child, suite))

    total_failing = state.failures + state.errors
    return JUnitSummary(
        suites=state.suites,
        tests=state.tests,
        failures=state.failures,
        errors=state.errors,
        skipped=state.skipped,
        failing=tuple(state.failing),
        omitted_failing=max(0, total_failing - len(state.failing)),
        truncated=state.truncated,
        timestamp=state.timestamp,
        redactions=state.redactions[0],
    )


def render_junit_summary(name: str, summary: JUnitSummary) -> str:
    """Render a deterministic text view of a parsed report for the catalog."""
    lines = [
        f"JUnit XML report: {name}",
        f"test suites: {summary.suites}",
        (
            f"tests: {summary.tests}, failures: {summary.failures}, "
            f"errors: {summary.errors}, skipped: {summary.skipped}"
        ),
    ]
    if summary.truncated:
        lines.append(
            "note: collection limits were reached; counts or failing cases below may be incomplete"
        )
    if not summary.failing:
        lines.append("")
        lines.append("No failing or errored test cases were recorded.")
        return "\n".join(lines) + "\n"
    lines.append("")
    total = summary.failures + summary.errors
    lines.append(
        f"Failing or errored test cases ({len(summary.failing)} shown of {total} recorded):"
    )
    for index, failure in enumerate(summary.failing, start=1):
        parts = [failure.classname, failure.name]
        identity = ".".join(part for part in parts if part) or "(unnamed test case)"
        suite_prefix = f"{failure.suite} :: " if failure.suite else ""
        header = f"{index}. [{failure.status}] {suite_prefix}{identity}"
        if failure.test_type:
            header += f" ({failure.test_type})"
        lines.append(header)
        meta: list[str] = []
        if failure.file:
            meta.append(f"file={failure.file}")
        if failure.time:
            meta.append(f"time={failure.time}")
        if meta:
            lines.append("   " + " ".join(meta))
        if failure.message:
            lines.append(f"   message: {failure.message}")
        if failure.detail:
            lines.append("   detail:")
            lines.extend(f"     {line}" for line in failure.detail.split("\n"))
    if summary.omitted_failing:
        lines.append(f"... {summary.omitted_failing} additional failing case(s) not shown")
    return "\n".join(lines) + "\n"


def _record_source_id(name: str) -> str:
    return f"local-junit/{name}"


def _safe_reason(exc: object) -> str:
    return scrub_text(str(exc))[0][:500]


def collect_junit_reports(
    catalog: EvidenceCatalog,
    junit_paths: Sequence[Path | str],
    *,
    repository: str | None = None,
    commit_sha: str | None = None,
    max_bytes: int = MAX_JUNIT_BYTES,
) -> tuple[list[EvidenceRecord], list[str]]:
    """Collect JUnit XML report(s) as evidence; return (records, issues).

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
                source_type="junit_report",
                source_id=source_id,
                content=content,
                collection_status=status,  # type: ignore[arg-type]
                timestamp=timestamp,
                repository=repository,
                commit_sha=commit_sha,
                provenance=provenance,
            )
        except EvidenceError as exc:
            issues.append(f"JUnit report {source_id} could not be catalogued: {_safe_reason(exc)}")
            return
        if added.evidence_id not in seen_records:
            seen_records.add(added.evidence_id)
            records.append(added)

    for raw_path in junit_paths:
        try:
            path = Path(raw_path).expanduser()
        except (TypeError, ValueError, RuntimeError) as exc:
            issues.append(f"JUnit XML path is invalid: {_safe_reason(exc)}")
            record(
                source_id="local-junit/invalid",
                status="error",
                provenance={"collector": "local-junit", "reason": _safe_reason(exc)},
            )
            continue
        name = _clean(path.name, 120) or "junit.xml"
        source_id = _record_source_id(name)
        try:
            exists = path.exists()
        except OSError as exc:
            exists = False
            reason = _safe_reason(exc)
            issues.append(f"JUnit XML path {name} could not be checked: {reason}")
            record(
                source_id=source_id,
                status="error",
                provenance={"collector": "local-junit", "reason": reason},
            )
            continue
        if not exists:
            issues.append(f"JUnit XML report does not exist: {name}")
            record(
                source_id=source_id,
                status="missing",
                provenance={
                    "collector": "local-junit",
                    "reason": "JUnit XML report does not exist",
                },
            )
            continue
        if not path.is_file():
            issues.append(f"JUnit XML report is not a regular file: {name}")
            record(
                source_id=source_id,
                status="error",
                provenance={
                    "collector": "local-junit",
                    "reason": "path is not a regular file",
                },
            )
            continue
        try:
            with path.open("rb") as handle:
                raw = handle.read(max_bytes + 1)
        except OSError as exc:
            reason = _safe_reason(exc)
            issues.append(f"JUnit XML report {name} could not be read: {reason}")
            record(
                source_id=source_id,
                status="error",
                provenance={"collector": "local-junit", "reason": reason},
            )
            continue
        if len(raw) > max_bytes:
            reason = f"JUnit XML report {name} exceeds {max_bytes} bytes and was not parsed"
            issues.append(reason)
            try:
                original_size = str(path.stat().st_size)
            except OSError:
                original_size = f">{max_bytes}"
            record(
                source_id=source_id,
                status="truncated",
                provenance={
                    "collector": "local-junit",
                    "reason": reason,
                    "original_size_bytes": original_size,
                    "max_bytes": str(max_bytes),
                },
            )
            continue
        text = raw.decode("utf-8-sig", errors="replace")
        try:
            summary = parse_junit_xml(text)
        except JUnitParseError as exc:
            reason = _safe_reason(exc)
            issues.append(f"JUnit XML report {name} could not be parsed: {reason}")
            record(
                source_id=source_id,
                status="error",
                provenance={"collector": "local-junit", "reason": reason},
            )
            continue

        rendered = render_junit_summary(name, summary)
        content, redactions = scrub_text(rendered)
        status = "truncated" if summary.truncated else "ok"
        provenance = {
            "collector": "local-junit",
            "file": _clean(path.name, 120) or "junit.xml",
            "suites": str(summary.suites),
            "tests": str(summary.tests),
            "failures": str(summary.failures),
            "errors": str(summary.errors),
            "skipped": str(summary.skipped),
            "redactions": str(summary.redactions + redactions),
        }
        if summary.truncated:
            provenance["capped"] = "true"
            provenance["max_failing_cases"] = str(MAX_JUNIT_FAILING_CASES)
            issues.append(
                f"JUnit XML report {name} exceeded collection limits; "
                f"{summary.omitted_failing} failing case(s) were not retained"
            )
        record(
            source_id=source_id,
            status=status,
            content=content,
            timestamp=summary.timestamp,
            provenance=provenance,
        )
    return records, issues


__all__ = [
    "JUnitFailure",
    "JUnitParseError",
    "JUnitSummary",
    "MAX_JUNIT_BYTES",
    "MAX_JUNIT_FAILING_CASES",
    "MAX_JUNIT_TESTCASES",
    "collect_junit_reports",
    "parse_junit_xml",
    "render_junit_summary",
]
