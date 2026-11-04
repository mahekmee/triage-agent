"""Scribe: turn a resolved incident into a blameless Room Document.

Usage::

    python -m triage_agent.scribe \
      --cause "Log rotation failed after the log path changed." \
      --timeline "02:16 alert; 02:22 root cause identified; 02:40 disk freed." \
      --impact "Ingest paused for 24 minutes; no data loss." \
      --resolution "Cleared old archives and reloaded logrotate." \
      --approved

The scribe never executes remediation and never accepts blameful language.
It only records what happened, in the same Markdown shape as the existing
files in ``incidents/``.
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import date
from pathlib import Path

INCIDENTS_DIR = Path(__file__).resolve().parents[2] / "incidents"

_ID_PATTERN = re.compile(r"^INC-(\d+)\.md$")
_ID_INPUT_PATTERN = re.compile(r"^INC-\d{3,}$")

# Explicit blame language is refused. The template itself is neutral; these
# checks stop the most common ways a well-meaning summary reintroduces blame.
_BLAME_PATTERNS = (
    re.compile(r"\b(?:blame|blamed|blaming|at fault|fault of)\b", re.IGNORECASE),
    re.compile(r"\b(?:negligence|negligent|careless|reckless)\b", re.IGNORECASE),
    re.compile(r"\b(?:human|operator|user)\s+error\b", re.IGNORECASE),
    re.compile(r"\b(?:Mr|Mrs|Ms|Dr)\.\s+[A-Z][a-z]+"),
    re.compile(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b"),
    re.compile(r"(?<!\w)@[A-Za-z0-9_]+"),
)


class ScribeError(Exception):
    """Base class for scribe refusals."""


class NotApprovedError(ScribeError):
    """The scribe never writes a Room Document without explicit approval."""


class IncidentExistsError(ScribeError):
    """The scribe refuses to overwrite an existing incident file."""


class BlamelessContentError(ScribeError):
    """The supplied text contains blameful language or identifying details."""


def next_incident_id(incidents_dir: Path | str = INCIDENTS_DIR) -> str:
    """Return the next zero-padded ``INC-NNN`` id in the incidents folder."""
    folder = Path(incidents_dir)
    highest = 0
    if folder.is_dir():
        for path in folder.iterdir():
            if not path.is_file():
                continue
            match = _ID_PATTERN.match(path.name)
            if match:
                highest = max(highest, int(match.group(1)))
    return f"INC-{highest + 1:03d}"


def _assert_blameless(**fields: str) -> None:
    for name, text in fields.items():
        for pattern in _BLAME_PATTERNS:
            if pattern.search(text):
                raise BlamelessContentError(
                    f"{name} contains blameful or identifying language; "
                    "rewrite it in system-focused, blameless terms"
                )


def _require_text(name: str, value: str) -> str:
    text = (value or "").strip()
    if not text:
        raise ScribeError(f"{name} is required")
    return text


def format_incident_document(
    incident_id: str,
    *,
    cause: str,
    timeline: str,
    impact: str,
    resolution: str,
    today: date | None = None,
) -> str:
    """Render one incident in the same Markdown shape as ``incidents/``."""
    recorded_on = today or date.today()
    return (
        f"# Incident: {incident_id} — {recorded_on.isoformat()}\n"
        "\n"
        "**Status:** Resolved\n"
        "\n"
        "## Cause\n"
        "\n"
        f"{cause}\n"
        "\n"
        "## Timeline\n"
        "\n"
        f"{timeline}\n"
        "\n"
        "## Impact\n"
        "\n"
        f"{impact}\n"
        "\n"
        "## Resolution\n"
        "\n"
        f"{resolution}\n"
        "\n"
        "> This document is blameless: it focuses on systems and contributing "
        "factors, not people.\n"
    )


def write_incident(
    *,
    cause: str,
    timeline: str,
    impact: str,
    resolution: str,
    approved: bool = False,
    incidents_dir: Path | str = INCIDENTS_DIR,
    incident_id: str | None = None,
    today: date | None = None,
) -> Path:
    """Write a new blameless incident document and return its path.

    ``approved`` must be explicitly true. The id is auto-incremented unless
    ``incident_id`` is supplied (useful for tests); even then, an existing file
    is never overwritten.
    """
    if not approved:
        raise NotApprovedError(
            "explicit approval required: pass --approved (or approved=True)"
        )

    cause = _require_text("cause", cause)
    timeline = _require_text("timeline", timeline)
    impact = _require_text("impact", impact)
    resolution = _require_text("resolution", resolution)
    _assert_blameless(
        cause=cause,
        timeline=timeline,
        impact=impact,
        resolution=resolution,
    )

    folder = Path(incidents_dir)
    folder.mkdir(parents=True, exist_ok=True)

    if incident_id is None:
        incident_id = next_incident_id(folder)
    elif not _ID_INPUT_PATTERN.match(incident_id):
        raise ScribeError("incident id must look like INC-NNN")

    path = folder / f"{incident_id}.md"
    if path.exists():
        raise IncidentExistsError(f"refusing to overwrite existing incident: {path}")

    content = format_incident_document(
        incident_id,
        cause=cause,
        timeline=timeline,
        impact=impact,
        resolution=resolution,
        today=today,
    )

    try:
        with path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
    except FileExistsError as exc:
        # Covers a race between the exists() check and the exclusive create.
        raise IncidentExistsError(
            f"refusing to overwrite existing incident: {path}"
        ) from exc

    return path


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m triage_agent.scribe",
        description="Write a blameless incident document into incidents/INC-NNN.md",
    )
    parser.add_argument("--cause", required=True, help="system-focused root cause")
    parser.add_argument("--timeline", required=True, help="what happened, in order")
    parser.add_argument("--impact", required=True, help="who/what was affected")
    parser.add_argument("--resolution", required=True, help="how the incident ended")
    parser.add_argument(
        "--approved",
        action="store_true",
        help="required: confirm a human approved writing this Room Document",
    )
    parser.add_argument(
        "--incidents-dir",
        type=Path,
        default=INCIDENTS_DIR,
        help=f"incident memory directory (default: {INCIDENTS_DIR})",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        path = write_incident(
            cause=args.cause,
            timeline=args.timeline,
            impact=args.impact,
            resolution=args.resolution,
            approved=args.approved,
            incidents_dir=args.incidents_dir,
        )
    except ScribeError as exc:
        print(f"scribe: {exc}", file=sys.stderr)
        return 1

    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
