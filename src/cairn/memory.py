"""Incident memory: retrieve relevant notes, write approved grounded records.

This replaces "dump the three newest files into the prompt" with:

  * retrieval — rank incident notes by token overlap with the alert;
  * a grounded write path — `write_incident` only accepts a schema-validated,
    verifier-passed report plus an explicit `approved_by` identity;
  * revalidation — a stored causal commit can be checked against the repo.

Notes are plain Markdown with a small `---` frontmatter block so they stay
human-readable and git-diffable.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

from cairn.codeintel import (
    GitError,
    changed_paths,
    commit_exists,
    has_symbol,
    normalize_relpath,
    read_at_commit,
    show_change,
)
from cairn.output import IncidentReport

MAX_NOTE_BYTES = 1024 * 1024
MAX_APPROVER_CHARS = 200
MAX_RESOLUTION_CHARS = 2000

_WORD_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "from", "that", "this", "was", "were", "are",
        "has", "have", "had", "not", "but", "into", "after", "before", "over",
        "under", "about", "alert", "investigate", "incident", "service", "please",
        "you", "your", "our", "its", "they", "them", "then", "than", "when",
    }
)
_ID_RE = re.compile(r"^INC-(\d+)\.md$")
_METRIC_RE = re.compile(r"\b([a-z][a-z0-9_]*_(?:pct|ms|connections|count))\b")
# Deterministic failure-class vocabulary used to build a memory signature at
# write time and to explain retrieval. Keep it small and explicit.
_FAILURE_CLASSES: dict[str, tuple[str, ...]] = {
    "database": (
        "db_connections", "connection pool", "database", "slow query", "fetchall",
    ),
    "disk_space": (
        "disk_pct", "no space left", "disk", "volume", "write failure", "write failures",
    ),
    "error_rate": (
        "error_rate_pct", "error rate", "upstream 500", "http 500", "retry",
    ),
    "latency": (
        "request_latency_p99_ms", "latency", "p99", "slow",
    ),
    "memory": ("mem_pct", "out of memory", "oom"),
    "cpu": ("cpu_pct", "cpu saturation"),
}
# System-focused phrases are matched case-insensitively, but person-name
# patterns rely on capitalization (e.g. "by Bob") and must stay case-sensitive,
# otherwise ordinary phrases like "caused by log rotation" look like a name.
_BLAME_PATTERNS = (
    re.compile(
        r"\b(?:at fault|to blame|blame[ds]?|culprit|scapegoat)\b", re.IGNORECASE
    ),
    re.compile(
        r"\b(?:careless|negligent|incompetent|reckless|human error)\b", re.IGNORECASE
    ),
    re.compile(r"\b[A-Z][a-z]{2,}\s+(?:was\s+)?(?:broke|forgot|misconfigured|deleted|overwrote)\b"),
    re.compile(
        r"\b(?:he|she|they)\s+(?:broke|forgot|misconfigured|deleted|overwrote)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b[Bb]y\s+[A-Z][a-z]{2,}\b"),
)


class MemoryError(RuntimeError):
    """Base error for refusing to write an unsafe or unapproved record."""


class ApprovalRequiredError(MemoryError):
    """No approving human identity was supplied."""


class BlamelessContentError(MemoryError):
    """The record contains explicit blame or identifying language."""


class IncidentExistsError(MemoryError):
    """Refuse to overwrite an existing incident document."""


@dataclass
class MemoryEntry:
    name: str
    path: Path
    meta: dict[str, str] = field(default_factory=dict)
    body: str = ""
    score: float = 0
    matched: tuple[str, ...] = ()
    signature: tuple[str, ...] = ()


def tokenize(text: str) -> set[str]:
    return {
        token
        for token in _WORD_RE.findall(text.lower())
        if len(token) >= 3 and token not in _STOPWORDS
    }


def parse_note(text: str) -> tuple[dict[str, str], str]:
    """Split optional `---` frontmatter from the Markdown body."""
    normalized = text.replace("\r\n", "\n")
    if not normalized.startswith("---\n"):
        return {}, normalized
    end = normalized.find("\n---\n", 4)
    if end == -1:
        return {}, normalized
    meta: dict[str, str] = {}
    for line in normalized[4:end].splitlines():
        key, sep, value = line.partition(":")
        if sep:
            meta[key.strip()] = value.strip()
    return meta, normalized[end + 5 :].lstrip("\n")


def _read_note(path: Path) -> str | None:
    """Read a regular, non-symlink Markdown note within the size cap."""
    try:
        if path.is_symlink() or not path.is_file():
            return None
        info = path.stat()
        if info.st_size > MAX_NOTE_BYTES:
            return None
        with path.open("rb") as handle:
            raw = handle.read(MAX_NOTE_BYTES + 1)
    except OSError:
        return None
    if len(raw) > MAX_NOTE_BYTES:
        return None
    return raw.decode("utf-8")


def load_entries(directory: Path) -> list[MemoryEntry]:
    """Read every regular `.md` note under `directory`; other entries are skipped."""
    try:
        paths = sorted(
            p
            for p in directory.iterdir()
            if p.suffix == ".md" and not p.is_symlink() and p.is_file()
        )
    except OSError:
        return []
    entries: list[MemoryEntry] = []
    for path in paths:
        try:
            text = _read_note(path)
        except UnicodeDecodeError:
            text = None
        if text is None:
            continue
        meta, body = parse_note(text)
        entries.append(MemoryEntry(name=path.name, path=path, meta=meta, body=body))
    return entries


def _signature_tokens(meta: dict[str, str]) -> set[str]:
    tokens: set[str] = set()
    for item in meta.get("signature", "").split():
        value = item.split(":", 1)[1] if ":" in item else item
        tokens |= tokenize(value)
    return tokens


def _age_decay(meta: dict[str, str], today: date) -> float:
    """Mild recency decay: one year old halves the score, no date means 1.0."""
    raw = meta.get("date", "").strip()
    if not raw:
        return 1.0
    try:
        recorded = date.fromisoformat(raw[:10])
    except ValueError:
        return 1.0
    age_days = max(0, (today - recorded).days)
    return 1.0 / (1.0 + age_days / 365.0)


def retrieve(
    task: str, directory: Path, limit: int = 3, today: date | None = None
) -> list[MemoryEntry]:
    """Rank notes by token + signature overlap; no match means no memory."""
    query = tokenize(task)
    if not query:
        return []
    today = today or date.today()
    ranked: list[MemoryEntry] = []
    for entry in load_entries(directory):
        meta_without_sig = {k: v for k, v in entry.meta.items() if k != "signature"}
        meta_tokens = tokenize(" ".join(meta_without_sig.values()))
        body_tokens = tokenize(entry.body)
        name_tokens = tokenize(entry.name)
        sig_tokens = _signature_tokens(entry.meta)
        matched_sig = query & sig_tokens
        base = (
            len(query & name_tokens) * 2
            + len(query & meta_tokens) * 2
            + len(query & body_tokens)
            + len(matched_sig) * 2
        )
        # Two shared terms keeps a single generic word ("error", "latency")
        # from injecting an unrelated incident note into every prompt.
        if base >= 2:
            decay = _age_decay(entry.meta, today)
            score = round(base * decay, 3)
            matched = tuple(
                sorted((query & name_tokens) | (query & meta_tokens)
                       | (query & body_tokens) | matched_sig)
            )
            signature = tuple(entry.meta.get("signature", "").split())
            ranked.append(
                MemoryEntry(
                    name=entry.name,
                    path=entry.path,
                    meta=entry.meta,
                    body=entry.body,
                    score=score,
                    matched=matched,
                    signature=signature,
                )
            )
    ranked.sort(key=lambda e: (-e.score, e.name))
    return ranked[: max(1, limit)]


def format_context(entries: list[MemoryEntry]) -> str:
    return "\n\n".join(f"### {entry.name}\n\n{entry.body.strip()}" for entry in entries)


def next_incident_id(incidents_dir: Path) -> str:
    highest = 0
    try:
        names = [p.name for p in incidents_dir.iterdir() if p.is_file()]
    except OSError:
        names = []
    for name in names:
        match = _ID_RE.match(name)
        if match:
            highest = max(highest, int(match.group(1)))
    return f"INC-{highest + 1:03d}"


def _check_blameless(label: str, text: str) -> None:
    for pattern in _BLAME_PATTERNS:
        if pattern.search(text):
            raise BlamelessContentError(
                f"{label} contains blameful or identifying language; rewrite it in "
                "system-focused, blameless terms"
            )


def _one_line(value: str | None) -> str:
    cleaned = " ".join((value or "").split())
    return cleaned if cleaned else "-"


def _canonical_report_json(report: IncidentReport) -> str:
    return json.dumps(
        report.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=True
    )


def report_sha256(report: IncidentReport) -> str:
    """Stable hash of the exact approved report (canonical JSON)."""
    return hashlib.sha256(_canonical_report_json(report).encode("utf-8")).hexdigest()


def _service_from_path(path: str | None) -> str | None:
    if not path:
        return None
    parts = [p for p in path.replace("\\", "/").split("/") if p and p != "."]
    if len(parts) >= 3 and parts[0] == "src":
        return parts[1]
    if len(parts) >= 2:
        return parts[0]
    return None


def extract_signature(report: IncidentReport) -> list[str]:
    """Deterministic retrieval signature: metrics, failure class, service, path."""
    parts = [
        report.summary,
        report.root_cause,
        report.suggested_fix,
        report.past_context or "",
    ]
    for ev in report.evidence:
        parts.extend((ev.detail, ev.quote, ev.ref or ""))
    change = report.causal_change
    if change:
        parts.extend((change.path or "", change.symbol or "", change.summary))
    text = " ".join(parts).lower()
    terms: set[str] = set()
    for metric in _METRIC_RE.findall(text):
        terms.add(f"metric:{metric}")
    for failure_class, phrases in sorted(_FAILURE_CLASSES.items()):
        if any(phrase in text for phrase in phrases):
            terms.add(f"failure:{failure_class}")
    if change:
        if change.path:
            service = _service_from_path(change.path)
            if service:
                terms.add(f"service:{service}")
            terms.add(f"path:{change.path}")
        if change.symbol:
            terms.add(f"symbol:{change.symbol}")
    return sorted(terms)


def format_incident_document(
    incident_id: str,
    report: IncidentReport,
    *,
    approved_by: str,
    today: date,
    resolution: str | None = None,
    approved_at: str | None = None,
) -> str:
    change = report.causal_change
    signature = " ".join(extract_signature(report)) or "-"
    canonical = _canonical_report_json(report)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    meta = [
        "---",
        f"id: {incident_id}",
        f"date: {today.isoformat()}",
        f"severity: {report.severity}",
        f"approved_by: {_one_line(approved_by)}",
        f"approved_at: {approved_at or f'{today.isoformat()}T00:00:00+00:00'}",
        f"report_sha256: {digest}",
        f"report_json: {canonical}",
        f"signature: {signature}",
        f"causal_commit: {_one_line(change.commit if change else None)}",
        f"causal_path: {_one_line(change.path if change else None)}",
        f"causal_symbol: {_one_line(change.symbol if change else None)}",
        "---",
    ]
    lines = [
        *meta,
        f"# Incident: {incident_id} — {today.isoformat()}",
        "",
        "**Status:** Resolved",
        f"**Approved by:** {_one_line(approved_by)}",
        "",
        "## Summary",
        "",
        report.summary,
        "",
        "## Root Cause",
        "",
        report.root_cause,
    ]
    if change:
        lines += ["", "## Causal Change", ""]
        lines.append(f"- Commit: `{change.commit}`")
        if change.path:
            lines.append(f"- File: `{change.path}`")
        if change.symbol:
            lines.append(f"- Symbol: `{change.symbol}`")
        if change.summary:
            lines.append(f"- What changed: {change.summary}")
    lines += ["", "## Evidence", ""]
    for ev in report.evidence:
        ref = f", ref: {ev.ref}" if ev.ref else ""
        lines.append(f"- {ev.detail} (source: `{ev.source}`{ref})")
        for quote_line in ev.quote.strip().splitlines() or [""]:
            lines.append(f"  > {quote_line}")
    if report.past_context:
        lines += ["", "## Past Context", "", report.past_context]
    lines += ["", "## Proposed Action", "", report.suggested_fix]
    if resolution:
        lines += ["", "## Resolution", "", resolution]
    lines += [
        "",
        "> This document is blameless: it focuses on systems and contributing factors, not people.",
        "",
    ]
    return "\n".join(lines)


def write_incident(
    report: IncidentReport,
    *,
    approved_by: str,
    incidents_dir: Path,
    resolution: str | None = None,
    today: date | None = None,
) -> Path:
    """Write an approved, grounded report as `INC-NNN.md` (exclusive create)."""
    approver = (approved_by or "").strip()
    if not approver:
        raise ApprovalRequiredError("explicit approval required: pass --approved-by <name>")
    if len(approver) > MAX_APPROVER_CHARS:
        raise ApprovalRequiredError(f"approver name is too long (max {MAX_APPROVER_CHARS})")
    if resolution and len(resolution) > MAX_RESOLUTION_CHARS:
        raise MemoryError(f"resolution is too long (max {MAX_RESOLUTION_CHARS} characters)")
    if not report.evidence:
        raise MemoryError("cannot remember a report without grounded evidence")
    fields = {
        "summary": report.summary,
        "root cause": report.root_cause,
        "proposed action": report.suggested_fix,
        "past context": report.past_context or "",
        "resolution": resolution or "",
    }
    for ev in report.evidence:
        fields["evidence detail"] = ev.detail
        fields["evidence quote"] = ev.quote
    if report.causal_change and report.causal_change.summary:
        fields["change summary"] = report.causal_change.summary
    for label, text in fields.items():
        _check_blameless(label, text)

    incidents_dir.mkdir(parents=True, exist_ok=True)
    incident_id = next_incident_id(incidents_dir)
    day = today or date.today()
    approved_at = (
        f"{day.isoformat()}T00:00:00+00:00"
        if today is not None
        else datetime.now(UTC).isoformat(timespec="seconds")
    )
    text = format_incident_document(
        incident_id,
        report,
        approved_by=approver,
        today=day,
        resolution=resolution,
        approved_at=approved_at,
    )
    encoded_size = len(text.encode("utf-8"))
    if encoded_size > MAX_NOTE_BYTES:
        raise MemoryError(
            f"incident note would be {encoded_size} bytes; limit is {MAX_NOTE_BYTES}"
        )
    path = incidents_dir / f"{incident_id}.md"
    try:
        with path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
    except FileExistsError as exc:
        raise IncidentExistsError(f"refusing to overwrite existing {path.name}") from exc
    refresh_index(incidents_dir)
    return path


def refresh_index(incidents_dir: Path) -> Path:
    """Write the derived `index.jsonl` (signatures + metadata; Markdown stays canonical)."""
    rows: list[str] = []
    for entry in load_entries(incidents_dir):
        rows.append(
            json.dumps(
                {
                    "name": entry.name,
                    "id": entry.meta.get("id", ""),
                    "date": entry.meta.get("date", ""),
                    "severity": entry.meta.get("severity", ""),
                    "report_sha256": entry.meta.get("report_sha256", ""),
                    "signature": entry.meta.get("signature", "").split(),
                },
                sort_keys=True,
            )
        )
    path = incidents_dir / "index.jsonl"
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise MemoryError(f"refusing to write derived index through {path}")
    payload = "\n".join(rows) + ("\n" if rows else "")
    handle, tmp_name = tempfile.mkstemp(prefix=".index-", suffix=".tmp", dir=incidents_dir)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(payload)
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise
    return path


def forget_incident(incidents_dir: Path, incident_ref: str) -> Path:
    """Delete one incident note by id (`INC-001` or `INC-001.md`) and refresh the index."""
    raw = (incident_ref or "").strip()
    if raw.endswith(".md"):
        candidate = raw
    else:
        digits = raw.upper().removeprefix("INC-").removeprefix("-")
        if not digits.isdigit():
            raise MemoryError("incident id must look like INC-001")
        candidate = f"INC-{int(digits):03d}.md"
    if not _ID_RE.match(candidate):
        raise MemoryError("incident id must look like INC-001")
    path = incidents_dir / candidate
    if not path.is_file():
        raise MemoryError(f"no such incident note: {candidate}")
    path.unlink()
    refresh_index(incidents_dir)
    return path


def _meta_change_value(value: str | None) -> str | None:
    text = (value or "").strip()
    return None if not text or text == "-" else text


def _check_report_binding(meta: dict[str, str]) -> tuple[bool, str]:
    """Recompute the approved report hash from the report embedded in the note."""
    raw = (meta.get("report_json") or "").strip()
    recorded = (meta.get("report_sha256") or "").strip()
    if not raw:
        if recorded and not re.fullmatch(r"[0-9a-fA-F]{64}", recorded):
            return False, "report_sha256 is not a SHA-256 hex digest"
        return True, ""
    try:
        report = IncidentReport.model_validate_json(raw)
    except ValueError:
        return False, "embedded approved report is not a valid IncidentReport"
    canonical = _canonical_report_json(report)
    if canonical != raw:
        return False, "embedded approved report is not in canonical form"
    actual = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    if not recorded or actual != recorded.lower():
        return False, "report_sha256 does not match the embedded approved report"
    change = report.causal_change
    expected = {
        "causal_commit": _meta_change_value(change.commit if change else None),
        "causal_path": _meta_change_value(change.path if change else None),
        "causal_symbol": _meta_change_value(change.symbol if change else None),
    }
    for key, want in expected.items():
        if _meta_change_value(meta.get(key)) != want:
            return False, f"{key} does not match the embedded approved report"
    return True, ""


def _check_index_row(
    incidents_dir: Path, name: str | None, recorded: str
) -> tuple[bool, str]:
    if not name:
        return False, "incident filename is needed to verify index.jsonl"
    path = incidents_dir / "index.jsonl"
    try:
        if path.is_symlink() or not path.is_file():
            raise OSError("missing")
        if path.stat().st_size > MAX_NOTE_BYTES:
            raise OSError("too large")
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False, f"derived index.jsonl is missing or unreadable for {name}"
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            return False, "derived index.jsonl contains malformed JSON"
        if isinstance(row, dict) and row.get("name") == name:
            if str(row.get("report_sha256", "")).lower() == recorded.lower():
                return True, ""
            return False, f"index.jsonl row for {name} does not match report_sha256"
    return False, f"index.jsonl has no row for {name}"


def revalidate(
    meta: dict[str, str],
    repo_root: Path,
    *,
    name: str | None = None,
    incidents_dir: Path | None = None,
) -> tuple[bool, str]:
    """Check a stored record: git change, embedded report hash and derived index."""
    commit = meta.get("causal_commit", "").strip()
    has_change = bool(commit and commit != "-")
    if has_change:
        path = meta.get("causal_path", "").strip()
        symbol = meta.get("causal_symbol", "").strip()
        try:
            if not commit_exists(repo_root, commit):
                return False, f"causal commit {commit} not found in {repo_root}"
            if path and path != "-":
                content = read_at_commit(repo_root, commit, path)
                rel = normalize_relpath(path)
                if rel not in changed_paths(repo_root, commit):
                    return False, (
                        f"causal commit {commit[:7]} did not change {rel} in {repo_root}"
                    )
                if symbol and symbol != "-" and not has_symbol(symbol, content):
                    return False, f"symbol {symbol} not found in {path} at {commit[:7]}"
            elif symbol and symbol != "-" and not has_symbol(
                symbol, show_change(repo_root, commit)
            ):
                return False, f"symbol {symbol} not found in commit {commit[:7]} diff"
        except GitError as exc:
            return False, f"could not revalidate {commit[:7]}: {exc}"

    ok, note = _check_report_binding(meta)
    if not ok:
        return False, note
    if incidents_dir is not None and meta.get("report_sha256"):
        ok, note = _check_index_row(
            incidents_dir, name, meta.get("report_sha256", "").strip()
        )
        if not ok:
            return False, note
    if has_change:
        return True, f"causal change {commit[:7]} verified"
    return True, "no causal change recorded"
