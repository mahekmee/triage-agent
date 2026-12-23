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

import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from cairn.codeintel import GitError, commit_exists, read_at_commit
from cairn.output import IncidentReport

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
    score: int = 0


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


def load_entries(directory: Path) -> list[MemoryEntry]:
    """Read every `.md` note under `directory`; unreadable files are skipped."""
    try:
        paths = sorted(p for p in directory.iterdir() if p.is_file() and p.suffix == ".md")
    except OSError:
        return []
    entries: list[MemoryEntry] = []
    for path in paths:
        try:
            meta, body = parse_note(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            continue
        entries.append(MemoryEntry(name=path.name, path=path, meta=meta, body=body))
    return entries


def retrieve(task: str, directory: Path, limit: int = 3) -> list[MemoryEntry]:
    """Rank notes by token overlap with the alert; no match means no memory."""
    query = tokenize(task)
    if not query:
        return []
    ranked: list[MemoryEntry] = []
    for entry in load_entries(directory):
        meta_tokens = tokenize(" ".join(entry.meta.values()))
        body_tokens = tokenize(entry.body)
        name_tokens = tokenize(entry.name)
        score = (
            len(query & name_tokens) * 2
            + len(query & meta_tokens) * 2
            + len(query & body_tokens)
        )
        # Two shared terms keeps a single generic word ("error", "latency")
        # from injecting an unrelated incident note into every prompt.
        if score >= 2:
            ranked.append(MemoryEntry(entry.name, entry.path, entry.meta, entry.body, score))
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


def format_incident_document(
    incident_id: str,
    report: IncidentReport,
    *,
    approved_by: str,
    today: date,
    resolution: str | None = None,
) -> str:
    change = report.causal_change
    meta = [
        "---",
        f"id: {incident_id}",
        f"date: {today.isoformat()}",
        f"severity: {report.severity}",
        f"approved_by: {_one_line(approved_by)}",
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
    text = format_incident_document(
        incident_id,
        report,
        approved_by=approver,
        today=today or date.today(),
        resolution=resolution,
    )
    path = incidents_dir / f"{incident_id}.md"
    try:
        with path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
    except FileExistsError as exc:
        raise IncidentExistsError(f"refusing to overwrite existing {path.name}") from exc
    return path


def revalidate(meta: dict[str, str], repo_root: Path) -> tuple[bool, str]:
    """Check a stored causal change still exists in the repository."""
    commit = meta.get("causal_commit", "").strip()
    if not commit or commit == "-":
        return True, "no causal change recorded"
    path = meta.get("causal_path", "").strip()
    symbol = meta.get("causal_symbol", "").strip()
    try:
        if not commit_exists(repo_root, commit):
            return False, f"causal commit {commit} not found in {repo_root}"
        if path and path != "-":
            content = read_at_commit(repo_root, commit, path)
            if symbol and symbol != "-" and symbol not in content:
                return False, f"symbol {symbol} not found in {path} at {commit[:7]}"
        return True, f"causal change {commit[:7]} verified"
    except GitError as exc:
        return False, f"could not revalidate {commit[:7]}: {exc}"
