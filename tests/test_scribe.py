"""Scribe tests: id generation, document format, and refusal behavior."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from triage_agent.scribe import (
    BlamelessContentError,
    IncidentExistsError,
    NotApprovedError,
    ScribeError,
    format_incident_document,
    main,
    next_incident_id,
    write_incident,
)

SUMMARY = {
    "cause": "Log rotation failed after the service log path changed.",
    "timeline": "02:16 alert; 02:22 cause identified; 02:40 disk usage restored.",
    "impact": "Ingest paused for 24 minutes; no data loss.",
    "resolution": "Old archives were cleared and logrotate was reloaded.",
}


def test_next_incident_id_starts_at_001(tmp_path: Path) -> None:
    assert next_incident_id(tmp_path) == "INC-001"


def test_next_incident_id_uses_the_highest_existing_number(tmp_path: Path) -> None:
    (tmp_path / "INC-001.md").write_text("one", encoding="utf-8")
    (tmp_path / "INC-007.md").write_text("seven", encoding="utf-8")
    (tmp_path / "INC-003.md").write_text("three", encoding="utf-8")
    (tmp_path / "incident-2026-11-03-disk_full.md").write_text("legacy", encoding="utf-8")

    assert next_incident_id(tmp_path) == "INC-008"


def test_write_incident_creates_the_expected_markdown(tmp_path: Path) -> None:
    path = write_incident(
        **SUMMARY,
        approved=True,
        incidents_dir=tmp_path,
        today=date(2026, 11, 4),
    )

    assert path == tmp_path / "INC-001.md"
    text = path.read_text(encoding="utf-8")

    assert text.startswith("# Incident: INC-001 — 2026-11-04\n")
    assert "**Status:** Resolved" in text
    for heading in ("## Cause", "## Timeline", "## Impact", "## Resolution"):
        assert heading in text
    assert SUMMARY["cause"] in text
    assert SUMMARY["timeline"] in text
    assert SUMMARY["impact"] in text
    assert SUMMARY["resolution"] in text
    assert "blameless" in text.lower()
    assert text.endswith("\n")


def test_format_incident_document_is_deterministic() -> None:
    rendered = format_incident_document(
        "INC-042",
        **SUMMARY,
        today=date(2026, 11, 4),
    )
    assert rendered == format_incident_document(
        "INC-042",
        **SUMMARY,
        today=date(2026, 11, 4),
    )
    assert "# Incident: INC-042 — 2026-11-04" in rendered


def test_second_incident_auto_increments_without_overwriting(tmp_path: Path) -> None:
    first = write_incident(
        **SUMMARY,
        approved=True,
        incidents_dir=tmp_path,
        today=date(2026, 11, 4),
    )
    second = write_incident(
        **{**SUMMARY, "impact": "A different impact."},
        approved=True,
        incidents_dir=tmp_path,
        today=date(2026, 11, 5),
    )

    assert first.name == "INC-001.md"
    assert second.name == "INC-002.md"
    assert first.read_text(encoding="utf-8") != second.read_text(encoding="utf-8")


def test_write_incident_requires_explicit_approval(tmp_path: Path) -> None:
    with pytest.raises(NotApprovedError, match="--approved"):
        write_incident(**SUMMARY, incidents_dir=tmp_path)

    assert list(tmp_path.glob("INC-*.md")) == []


def test_write_incident_refuses_to_overwrite(tmp_path: Path) -> None:
    existing = tmp_path / "INC-001.md"
    existing.write_text("keep this document", encoding="utf-8")

    with pytest.raises(IncidentExistsError, match="refusing to overwrite"):
        write_incident(
            **SUMMARY,
            approved=True,
            incidents_dir=tmp_path,
            incident_id="INC-001",
        )

    assert existing.read_text(encoding="utf-8") == "keep this document"


def test_write_incident_refuses_blameful_language(tmp_path: Path) -> None:
    with pytest.raises(BlamelessContentError, match="blameful"):
        write_incident(
            **{**SUMMARY, "cause": "Alice was at fault for the change."},
            approved=True,
            incidents_dir=tmp_path,
        )

    assert list(tmp_path.glob("INC-*.md")) == []


@pytest.mark.parametrize("field", ["cause", "timeline", "impact", "resolution"])
def test_write_incident_requires_all_summary_fields(tmp_path: Path, field: str) -> None:
    with pytest.raises(ScribeError, match=f"{field} is required"):
        write_incident(
            **{**SUMMARY, field: "   "},
            approved=True,
            incidents_dir=tmp_path,
        )


def test_cli_requires_the_approved_flag(tmp_path: Path, capsys) -> None:
    code = main(
        [
            "--cause",
            SUMMARY["cause"],
            "--timeline",
            SUMMARY["timeline"],
            "--impact",
            SUMMARY["impact"],
            "--resolution",
            SUMMARY["resolution"],
            "--incidents-dir",
            str(tmp_path),
        ]
    )

    captured = capsys.readouterr()
    assert code == 1
    assert "--approved" in captured.err
    assert list(tmp_path.glob("INC-*.md")) == []


def test_cli_writes_when_approved(tmp_path: Path, capsys) -> None:
    code = main(
        [
            "--cause",
            SUMMARY["cause"],
            "--timeline",
            SUMMARY["timeline"],
            "--impact",
            SUMMARY["impact"],
            "--resolution",
            SUMMARY["resolution"],
            "--approved",
            "--incidents-dir",
            str(tmp_path),
        ]
    )

    captured = capsys.readouterr()
    assert code == 0
    assert "INC-001.md" in captured.out
    assert (tmp_path / "INC-001.md").is_file()
