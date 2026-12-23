"""Incident memory tests: retrieval, approval, blamelessness, revalidation."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from cairn.memory import (
    ApprovalRequiredError,
    BlamelessContentError,
    IncidentExistsError,
    format_context,
    format_incident_document,
    load_entries,
    next_incident_id,
    parse_note,
    retrieve,
    revalidate,
    write_incident,
)
from cairn.output import IncidentReport


def make_report(**overrides) -> IncidentReport:
    data = {
        "severity": "SEV2",
        "summary": "Ingest halted because the data volume filled up.",
        "root_cause": (
            "The data volume filled after log rotation stopped covering the new log path."
        ),
        "confidence": 0.9,
        "evidence": [
            {
                "source": "get_metric",
                "detail": "disk_pct climbed from 88 to 99.6",
                "quote": "02:18  99.6",
                "ref": "disk_pct",
            }
        ],
        "suggested_fix": "Update logrotate to cover the new path and clear old archives.",
        "causal_change": {
            "commit": "4fd97a5d6db7508393d68da8b9da757e7249acf5",
            "path": "src/ingest/config.py",
            "symbol": "LOG_DIR",
            "summary": "LOG_DIR moved under /data.",
        },
        "past_context": None,
    }
    data.update(overrides)
    return IncidentReport.model_validate(data)


def test_retrieve_matches_disk_full_note_for_disk_alert(memory_fixture_dir: Path) -> None:
    entries = retrieve(
        "Alert: ingest halted with write failures due to disk space",
        memory_fixture_dir,
    )
    assert [e.name for e in entries] == ["incident-2026-11-03-disk_full.md"]
    assert entries[0].score >= 2
    assert "SEV2" in entries[0].body


def test_retrieve_returns_nothing_for_unrelated_alert(memory_fixture_dir: Path) -> None:
    assert retrieve("Alert: checkout error rate spiked to 35%.", memory_fixture_dir) == []


def test_retrieve_ranks_best_match_first_and_is_limited(tmp_path: Path) -> None:
    (tmp_path / "disk.md").write_text("disk full log rotation disk volume", encoding="utf-8")
    (tmp_path / "weak.md").write_text("disk only mentioned once here", encoding="utf-8")
    (tmp_path / "other.md").write_text("unrelated network outage", encoding="utf-8")
    entries = retrieve("disk full log rotation", tmp_path, limit=1)
    assert len(entries) == 1
    assert entries[0].name == "disk.md"


def test_missing_memory_directory_is_not_fatal(tmp_path: Path) -> None:
    assert load_entries(tmp_path / "missing") == []
    assert retrieve("disk full", tmp_path / "missing") == []


def test_parse_note_splits_frontmatter_and_format_context() -> None:
    meta, body = parse_note("---\nid: INC-001\nseverity: SEV2\n---\n# Incident\n\nBody text\n")
    assert meta == {"id": "INC-001", "severity": "SEV2"}
    assert body.startswith("# Incident")
    plain_meta, plain_body = parse_note("# No frontmatter\n")
    assert plain_meta == {} and plain_body.startswith("# No frontmatter")

    entries = retrieve("disk full", Path(__file__).resolve().parent / "does-not-exist")
    assert entries == []
    text = format_context([entry_for("a.md", "body a"), entry_for("b.md", "body b")])
    assert "### a.md" in text and "### b.md" in text and "body a" in text


def entry_for(name: str, body: str):
    from cairn.memory import MemoryEntry

    return MemoryEntry(name=name, path=Path(name), body=body)


def test_next_incident_id_uses_highest_existing_number(tmp_path: Path) -> None:
    assert next_incident_id(tmp_path) == "INC-001"
    (tmp_path / "INC-002.md").write_text("two", encoding="utf-8")
    (tmp_path / "INC-007.md").write_text("seven", encoding="utf-8")
    (tmp_path / "notes.md").write_text("ignored", encoding="utf-8")
    assert next_incident_id(tmp_path) == "INC-008"


def test_write_incident_requires_explicit_approval(tmp_path: Path) -> None:
    with pytest.raises(ApprovalRequiredError):
        write_incident(make_report(), approved_by="  ", incidents_dir=tmp_path)
    with pytest.raises(ApprovalRequiredError):
        write_incident(make_report(), approved_by="", incidents_dir=tmp_path)
    assert list(tmp_path.glob("*.md")) == []


def test_write_incident_creates_approved_grounded_note(tmp_path: Path) -> None:
    path = write_incident(
        make_report(),
        approved_by="alice",
        incidents_dir=tmp_path,
        resolution="Updated logrotate and cleared archives.",
        today=date(2026, 11, 4),
    )
    assert path == tmp_path / "INC-001.md"
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\nid: INC-001\ndate: 2026-11-04\nseverity: SEV2\n")
    assert "approved_by: alice" in text
    assert "causal_commit: 4fd97a5d6db7508393d68da8b9da757e7249acf5" in text
    assert "causal_path: src/ingest/config.py" in text
    assert "causal_symbol: LOG_DIR" in text
    assert "> 02:18  99.6" in text
    assert "## Resolution" in text and "Updated logrotate" in text
    assert "blameless" in text.lower()

    second = write_incident(make_report(), approved_by="bob", incidents_dir=tmp_path)
    assert second.name == "INC-002.md"
    assert "approved_by: bob" in second.read_text(encoding="utf-8")


def test_write_incident_refuses_blame_language(tmp_path: Path) -> None:
    bad_reports = [
        make_report(root_cause="Alice broke the deployment configuration."),
        make_report(summary="Ingest halted because of human error during the change."),
        make_report(suggested_fix="Ask who was at fault and retrain them."),
        make_report(evidence=[
            {
                "source": "get_metric",
                "detail": "drop caused by Bob",
                "quote": "02:18  99.6",
            }
        ]),
    ]
    for report in bad_reports:
        with pytest.raises(BlamelessContentError):
            write_incident(report, approved_by="alice", incidents_dir=tmp_path)
    assert list(tmp_path.glob("*.md")) == []


def test_write_incident_allows_ordinary_caused_by_phrase(tmp_path: Path) -> None:
    report = make_report(
        past_context=(
            "incident-2026-11-03-disk_full.md: the prior disk-full was caused by "
            "log rotation not covering the service's log path."
        )
    )
    path = write_incident(report, approved_by="alice", incidents_dir=tmp_path)
    assert path.is_file()


def test_write_incident_does_not_overwrite_existing_note(tmp_path: Path) -> None:
    path = tmp_path / "INC-001.md"
    path.write_text("existing", encoding="utf-8")
    write_incident(make_report(), approved_by="alice", incidents_dir=tmp_path)
    assert path.read_text(encoding="utf-8") == "existing"
    assert (tmp_path / "INC-002.md").is_file()


def test_write_incident_exclusive_create_guards_races(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "INC-001.md"
    path.write_text("existing", encoding="utf-8")
    monkeypatch.setattr("cairn.memory.next_incident_id", lambda _: "INC-001")
    with pytest.raises(IncidentExistsError):
        write_incident(make_report(), approved_by="alice", incidents_dir=tmp_path)
    assert path.read_text(encoding="utf-8") == "existing"


def test_format_document_quotes_multiline_evidence_and_omits_missing_change() -> None:
    report = make_report(
        causal_change=None,
        past_context="incident-2026-11-03-disk_full.md: similar log rotation failure",
    )
    text = format_incident_document(
        "INC-009", report, approved_by="alice", today=date(2026, 11, 4)
    )
    assert "## Causal Change" not in text
    assert "causal_commit: -" in text
    assert "## Past Context" in text
    assert "incident-2026-11-03-disk_full.md" in text


def test_revalidate_stored_causal_change(repo_root: Path, repo_shas: dict[str, str]) -> None:
    ok, note = revalidate(
        {
            "causal_commit": repo_shas["disk_full"],
            "causal_path": "src/ingest/config.py",
            "causal_symbol": "LOG_DIR",
        },
        repo_root,
    )
    assert ok is True and repo_shas["disk_full"][:7] in note

    ok, note = revalidate({"causal_commit": "-"}, repo_root)
    assert ok is True and "no causal change" in note

    missing_commit, note = revalidate({"causal_commit": "0" * 40}, repo_root)
    assert missing_commit is False and "not found" in note

    wrong_symbol, note = revalidate(
        {
            "causal_commit": repo_shas["disk_full"],
            "causal_path": "src/ingest/config.py",
            "causal_symbol": "NOT_A_SYMBOL",
        },
        repo_root,
    )
    assert wrong_symbol is False and "NOT_A_SYMBOL" in note

    wrong_path, note = revalidate(
        {
            "causal_commit": repo_shas["disk_full"],
            "causal_path": "src/ingest/missing.py",
            "causal_symbol": "LOG_DIR",
        },
        repo_root,
    )
    assert wrong_path is False and "could not revalidate" in note
