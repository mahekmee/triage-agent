"""Deterministic collection of structured build-tool and container build logs.

Build-tool output (Maven, Gradle, npm, yarn, pip, Cargo, Go, MSBuild, Make,
CMake, webpack) and container build logs (Docker/BuildKit, Podman) are
untrusted text: bytes, line length, recognized diagnostic count and retained
text are bounded, the whole input is scrubbed before parsing, and parsing
never calls a model. The same input produces byte-identical evidence content.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from cairn.evidence import EvidenceCatalog, EvidenceError, EvidenceRecord
from cairn.scrubbing import scrub_text

MAX_BUILD_LOG_BYTES = 2 * 1024 * 1024
MAX_BUILD_DIAGNOSTICS = 20
MAX_BUILD_LINE_CHARS = 400
MAX_FAILED_STEP_CHARS = 300

BuildLogKind = Literal["build", "container"]


@dataclass(frozen=True)
class LogDiagnostic:
    """One bounded diagnostic line retained from an untrusted build log."""

    line: int
    text: str


@dataclass(frozen=True)
class BuildLogSummary:
    """Bounded, deterministic summary of one build-tool log."""

    tool: str
    diagnostics: tuple[LogDiagnostic, ...] = ()
    matched: int = 0
    omitted: int = 0
    truncated: bool = False
    fallback: bool = False
    redactions: int = 0


@dataclass(frozen=True)
class ContainerLogSummary:
    """Bounded, deterministic summary of one container build log."""

    tool: str
    failed_step: str | None = None
    diagnostics: tuple[LogDiagnostic, ...] = ()
    matched: int = 0
    omitted: int = 0
    truncated: bool = False
    fallback: bool = False
    redactions: int = 0


# --------------------------------------------------------------------------- #
# Pattern tables
# --------------------------------------------------------------------------- #

_BUILD_TOOL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "gradle",
        re.compile(
            r"FAILURE: Build failed with an exception|Execution failed for task ':|"
            r"> Task :\S+ FAILED|What went wrong:|BUILD FAILED"
        ),
    ),
    (
        "maven",
        re.compile(
            r"Failed to execute goal|\[INFO\] (?:Scanning for projects|BUILD FAILURE)|"
            r"maven-(?:compiler|surefire|jar)-plugin",
            re.I,
        ),
    ),
    (
        "cargo",
        re.compile(r"error\[E\d{4}\]|error: could not compile|Compiling \S+ v\d+\.\d+"),
    ),
    (
        "npm",
        re.compile(r"\bnpm (?:ERR!|error\b)|ERR_PNPM|\bnpm (?:ci|install|run build)\b", re.I),
    ),
    ("yarn", re.compile(r"\byarn (?:error|run)\b|error Command failed", re.I)),
    (
        "msbuild",
        re.compile(
            r"\bMSBuild\b|Microsoft \(R\) Build Engine|"
            r"\berror (?:MSB|CS|CA|NETSDK|NU)\d{4,6}\b",
            re.I,
        ),
    ),
    ("go", re.compile(r"\.go:\d+:\d+:|go (?:build|test|vet)\b|^# \S+", re.M)),
    ("make", re.compile(r"make(?:\[\d+\])?: \*\*\*")),
    ("cmake", re.compile(r"CMake (?:Error|Warning)|cmake --build", re.I)),
    (
        "pip",
        re.compile(
            r"ERROR: Could not find a version|error: subprocess-exited-with-error|"
            r"pip install|Collecting [A-Za-z0-9_.-]+",
            re.I,
        ),
    ),
    ("python", re.compile(r"Traceback \(most recent call last\)|python -m build")),
    ("webpack", re.compile(r"\bwebpack\b|Module build failed|Module not found: Error", re.I)),
)

_BUILD_ERROR_LINE = re.compile(
    r"^(?:"
    r"\[ERROR\]|\[error\]|\[INFO\] BUILD FAILURE\b|FAILURE:|BUILD FAILED\b|BUILD FAILURE\b|"
    r"\* What went wrong:|> Task .* FAILED$|Execution failed for task |"
    r"npm (?:ERR!|error\b)|ERR_PNPM|yarn error|"
    r"ERROR:|ERROR in |Error: |FATAL: |Fatal error|"
    r"error(?:\[E\d{4}\])?:|error TS\d{4,6}:|"
    r"[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception):|"
    r".*:\d+(?::\d+)?:\s*(?:error|fatal error):|"
    r".*\.go:\d+(?::\d+)?:|"
    r".*\berror [A-Z]+\d{4,6}:|"
    r"make(?:\[\d+\])?: \*\*\*|"
    r"CMake Error|"
    r"Module build failed|Module not found: Error|"
    r"undefined reference to |ld returned \d+ exit status|"
    r"panic:|Segmentation fault"
    r")",
    re.I,
)

_CONTAINER_TOOL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "buildkit",
        re.compile(r"failed to solve|(?m:^#\d+\s+\[\d+/\d+\])|buildkit", re.I),
    ),
    (
        "docker",
        re.compile(
            r"(?m:^Step \d+/\d+ :)|returned a non-zero code|Successfully built|"
            r"Successfully tagged|Sending build context|docker build",
            re.I,
        ),
    ),
    (
        "podman",
        re.compile(
            r"(?m:^STEP \d+/\d+:)|error building at STEP|podman build|buildah",
            re.I,
        ),
    ),
)

_STEP_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^#\d+\s+\[(?P<step>[^\]\n]{1,60})\]\s+(?P<instruction>.+?)\s*$"),
    re.compile(r"^>\s*\[(?P<step>[^\]\n]{1,60})\]\s+(?P<instruction>.+?):?\s*$"),
    re.compile(r"^Step (?P<step>\d+/\d+) :\s*(?P<instruction>.+?)\s*$"),
    re.compile(r"^STEP (?P<step>\d+/\d+):\s*(?P<instruction>.+?)\s*$", re.I),
)

_CONTAINER_ERROR_LINE = re.compile(
    r"^(?:"
    r"ERROR:|error:|FATAL:|fatal:|"
    r"#\d+ ERROR\b|"
    r".*\b(?:executor failed running|failed to solve|failed to build|"
    r"failed to register layer|failed to compute cache key|"
    r"failed to create LLB definition|failed to export|failed to resolve|"
    r"failed to read dockerfile|pull access denied|manifest unknown|toomanyrequests|"
    r"returned a non-zero code|error building at STEP|"
    r"no space left on device|permission denied|unknown instruction|"
    r"Cannot connect to the Docker daemon|Cannot connect to the Podman socket)\b|"
    r".*\bexit code: [1-9]\d*\b|"
    r"Dockerfile:\d+|"
    r"The command '.*' returned a non-zero code: \d+"
    r")",
    re.I,
)


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #


def _clip(value: str, limit: int) -> tuple[str, bool]:
    if len(value) > limit:
        return value[:limit] + "...", True
    return value, False


def _clean_line(raw: str) -> tuple[str, bool]:
    cleaned = " ".join(raw.split())
    if not cleaned:
        return "", False
    return _clip(cleaned, MAX_BUILD_LINE_CHARS)


def _split_lines(text: str) -> tuple[list[str], int]:
    scrubbed, redactions = scrub_text(text)
    return scrubbed.replace("\r\n", "\n").replace("\r", "\n").split("\n"), redactions


def _detect_tool(
    text: str, patterns: Sequence[tuple[str, re.Pattern[str]]]
) -> str:
    for tool, pattern in patterns:
        if pattern.search(text):
            return tool
    return "unknown"


def _fallback_tail(lines: Sequence[str]) -> list[LogDiagnostic]:
    tail: list[LogDiagnostic] = []
    for number in range(len(lines), 0, -1):
        cleaned, _ = _clean_line(lines[number - 1])
        if not cleaned:
            continue
        tail.append(LogDiagnostic(line=number, text=cleaned))
        if len(tail) >= MAX_BUILD_DIAGNOSTICS:
            break
    tail.reverse()
    return tail


def normalize_build_log(text: str) -> BuildLogSummary:
    """Extract bounded tool diagnostics from an untrusted build-tool log."""
    if not isinstance(text, str):
        raise ValueError("build log input must be text")
    lines, redactions = _split_lines(text)
    tool = _detect_tool("\n".join(lines), _BUILD_TOOL_PATTERNS)
    diagnostics: list[LogDiagnostic] = []
    matched = 0
    omitted = 0
    clipped = False
    for number, raw_line in enumerate(lines, start=1):
        cleaned, line_clipped = _clean_line(raw_line)
        if not cleaned or not _BUILD_ERROR_LINE.search(cleaned):
            continue
        matched += 1
        if len(diagnostics) < MAX_BUILD_DIAGNOSTICS:
            diagnostics.append(LogDiagnostic(line=number, text=cleaned))
            if line_clipped:
                clipped = True
        else:
            omitted += 1
    fallback = False
    if matched == 0:
        fallback = True
        diagnostics = _fallback_tail(lines)
    return BuildLogSummary(
        tool=tool,
        diagnostics=tuple(diagnostics),
        matched=matched,
        omitted=omitted,
        truncated=clipped or omitted > 0,
        fallback=fallback,
        redactions=redactions,
    )


def normalize_container_log(text: str) -> ContainerLogSummary:
    """Extract bounded failure details from an untrusted container build log."""
    if not isinstance(text, str):
        raise ValueError("container build log input must be text")
    lines, redactions = _split_lines(text)
    tool = _detect_tool("\n".join(lines), _CONTAINER_TOOL_PATTERNS)
    diagnostics: list[LogDiagnostic] = []
    failed_step: str | None = None
    matched = 0
    omitted = 0
    clipped = False
    for number, raw_line in enumerate(lines, start=1):
        cleaned, line_clipped = _clean_line(raw_line)
        if not cleaned:
            continue
        for pattern in _STEP_PATTERNS:
            step_match = pattern.match(cleaned)
            if step_match:
                step_text = f"[{step_match.group('step')}] {step_match.group('instruction')}"
                step_text, step_clipped = _clip(step_text, MAX_FAILED_STEP_CHARS)
                failed_step = step_text
                if step_clipped:
                    clipped = True
                break
        if not _CONTAINER_ERROR_LINE.search(cleaned):
            continue
        matched += 1
        if len(diagnostics) < MAX_BUILD_DIAGNOSTICS:
            diagnostics.append(LogDiagnostic(line=number, text=cleaned))
            if line_clipped:
                clipped = True
        else:
            omitted += 1
    fallback = False
    if matched == 0:
        fallback = True
        diagnostics = _fallback_tail(lines)
    return ContainerLogSummary(
        tool=tool,
        failed_step=failed_step,
        diagnostics=tuple(diagnostics),
        matched=matched,
        omitted=omitted,
        truncated=clipped or omitted > 0,
        fallback=fallback,
        redactions=redactions,
    )


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #


def _diagnostic_lines(
    summary: BuildLogSummary | ContainerLogSummary, matched_label: str
) -> list[str]:
    lines: list[str] = []
    if summary.fallback:
        lines.append(
            f"No recognized error lines; showing last {len(summary.diagnostics)} "
            "non-empty line(s)."
        )
    elif summary.diagnostics:
        omitted = f"; {summary.omitted} omitted" if summary.omitted else ""
        lines.append(
            f"{matched_label}: {summary.matched} "
            f"(showing {len(summary.diagnostics)}{omitted})"
        )
    else:
        lines.append("No non-empty lines were found in this log.")
    if summary.truncated:
        lines.append("note: collection limits were reached; this summary is incomplete")
    if summary.diagnostics:
        lines.append("")
        lines.extend(
            f"line {diagnostic.line}: {diagnostic.text}"
            for diagnostic in summary.diagnostics
        )
    return lines


def render_build_log_summary(name: str, summary: BuildLogSummary) -> str:
    """Render a deterministic text view of a build-tool log for the catalog."""
    lines = [
        f"Build tool log: {name}",
        f"tool: {summary.tool}",
        *_diagnostic_lines(summary, "error lines"),
    ]
    return "\n".join(lines) + "\n"


def render_container_log_summary(name: str, summary: ContainerLogSummary) -> str:
    """Render a deterministic text view of a container build log for the catalog."""
    lines = [
        f"Container build log: {name}",
        f"tool: {summary.tool}",
    ]
    if summary.failed_step:
        lines.append(f"failed step: {summary.failed_step}")
    lines.extend(_diagnostic_lines(summary, "error lines"))
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- #
# Collection
# --------------------------------------------------------------------------- #


def _safe_name(value: object, default: str) -> str:
    scrubbed, _ = scrub_text(str(value))
    cleaned = " ".join(scrubbed.split())[:120]
    return cleaned or default


def _safe_reason(exc: object) -> str:
    return scrub_text(str(exc))[0][:500]


def _collect_logs(
    catalog: EvidenceCatalog,
    paths: Sequence[Path | str],
    *,
    kind: BuildLogKind,
    repository: str | None,
    commit_sha: str | None,
    max_bytes: int,
) -> tuple[list[EvidenceRecord], list[str]]:
    if kind == "build":
        source_type = "build_log"
        collector = "local-build"
        prefix = "local-build"
        label = "Build log"
        default_name = "build.log"
    else:
        source_type = "container_build_log"
        collector = "local-container"
        prefix = "local-container"
        label = "Container build log"
        default_name = "container.log"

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
                source_type=source_type,
                source_id=source_id,
                content=content,
                collection_status=status,  # type: ignore[arg-type]
                timestamp=timestamp,
                repository=repository,
                commit_sha=commit_sha,
                provenance=provenance,
            )
        except EvidenceError as exc:
            issues.append(f"{label} {source_id} could not be catalogued: {_safe_reason(exc)}")
            return
        if added.evidence_id not in seen_records:
            seen_records.add(added.evidence_id)
            records.append(added)

    for raw_path in paths:
        try:
            path = Path(raw_path).expanduser()
        except (TypeError, ValueError, RuntimeError) as exc:
            reason = _safe_reason(exc)
            issues.append(f"{label} path is invalid: {reason}")
            record(
                source_id=f"{prefix}/invalid",
                status="error",
                provenance={"collector": collector, "reason": reason},
            )
            continue
        name = _safe_name(path.name, default_name)
        source_id = f"{prefix}/{name}"
        try:
            exists = path.exists()
        except OSError as exc:
            reason = _safe_reason(exc)
            issues.append(f"{label} path {name} could not be checked: {reason}")
            record(
                source_id=source_id,
                status="error",
                provenance={"collector": collector, "reason": reason},
            )
            continue
        if not exists:
            issues.append(f"{label} does not exist: {name}")
            record(
                source_id=source_id,
                status="missing",
                provenance={
                    "collector": collector,
                    "reason": f"{label} does not exist",
                },
            )
            continue
        if not path.is_file():
            issues.append(f"{label} is not a regular file: {name}")
            record(
                source_id=source_id,
                status="error",
                provenance={
                    "collector": collector,
                    "reason": "path is not a regular file",
                },
            )
            continue
        try:
            with path.open("rb") as handle:
                raw = handle.read(max_bytes + 1)
        except OSError as exc:
            reason = _safe_reason(exc)
            issues.append(f"{label} {name} could not be read: {reason}")
            record(
                source_id=source_id,
                status="error",
                provenance={"collector": collector, "reason": reason},
            )
            continue

        size_truncated = len(raw) > max_bytes
        if size_truncated:
            raw = raw[:max_bytes]
        text = raw.decode("utf-8-sig", errors="replace")
        if kind == "build":
            build_summary = normalize_build_log(text)
            rendered = render_build_log_summary(name, build_summary)
            tool = build_summary.tool
            matched = build_summary.matched
            redactions = build_summary.redactions
            summary_truncated = build_summary.truncated
            failed_step = None
            fallback = build_summary.fallback
        else:
            container_summary = normalize_container_log(text)
            rendered = render_container_log_summary(name, container_summary)
            tool = container_summary.tool
            matched = container_summary.matched
            redactions = container_summary.redactions
            summary_truncated = container_summary.truncated
            failed_step = container_summary.failed_step
            fallback = container_summary.fallback

        capped = size_truncated or summary_truncated
        status = "truncated" if capped else "ok"
        reasons: list[str] = []
        provenance: dict[str, str] = {
            "collector": collector,
            "file": name,
            "tool": tool,
            "diagnostics_matched": str(matched),
            "redactions": str(redactions),
        }
        if failed_step:
            provenance["failed_step"] = failed_step
        if fallback:
            provenance["fallback"] = "tail"
        if size_truncated:
            try:
                original_size = str(path.stat().st_size)
            except OSError:
                original_size = f">{max_bytes}"
            provenance["truncated_at_bytes"] = str(max_bytes)
            provenance["original_size_bytes"] = original_size
            reasons.append(f"{label} {name} exceeded {max_bytes} bytes and was truncated")
        if summary_truncated:
            provenance["capped"] = "true"
            provenance["max_diagnostics"] = str(MAX_BUILD_DIAGNOSTICS)
            reasons.append(
                f"{label} {name} exceeded collection limits; diagnostics may be incomplete"
            )
        if reasons:
            provenance["reason"] = "; ".join(reasons)
            issues.extend(reasons)
        record(
            source_id=source_id,
            status=status,
            content=rendered,
            provenance=provenance,
        )
    return records, issues


def collect_build_tool_logs(
    catalog: EvidenceCatalog,
    build_log_paths: Sequence[Path | str],
    *,
    repository: str | None = None,
    commit_sha: str | None = None,
    max_bytes: int = MAX_BUILD_LOG_BYTES,
) -> tuple[list[EvidenceRecord], list[str]]:
    """Collect build-tool log(s) as evidence; return (records, issues)."""
    return _collect_logs(
        catalog,
        build_log_paths,
        kind="build",
        repository=repository,
        commit_sha=commit_sha,
        max_bytes=max_bytes,
    )


def collect_container_build_logs(
    catalog: EvidenceCatalog,
    container_log_paths: Sequence[Path | str],
    *,
    repository: str | None = None,
    commit_sha: str | None = None,
    max_bytes: int = MAX_BUILD_LOG_BYTES,
) -> tuple[list[EvidenceRecord], list[str]]:
    """Collect container build log(s) as evidence; return (records, issues)."""
    return _collect_logs(
        catalog,
        container_log_paths,
        kind="container",
        repository=repository,
        commit_sha=commit_sha,
        max_bytes=max_bytes,
    )


__all__ = [
    "BuildLogKind",
    "BuildLogSummary",
    "ContainerLogSummary",
    "LogDiagnostic",
    "MAX_BUILD_DIAGNOSTICS",
    "MAX_BUILD_LINE_CHARS",
    "MAX_BUILD_LOG_BYTES",
    "MAX_FAILED_STEP_CHARS",
    "collect_build_tool_logs",
    "collect_container_build_logs",
    "normalize_build_log",
    "normalize_container_log",
    "render_build_log_summary",
    "render_container_log_summary",
]
