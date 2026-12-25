"""CLI tests for approved incident memory and revalidation."""

from __future__ import annotations

import json
from pathlib import Path

from cairn.cli import main


def _report(commit: str, **overrides) -> dict:
    data = {
        "severity": "SEV2",
        "summary": "Ingest halted at 02:16 after /data reached 99.6%.",
        "root_cause": (
            f"Commit {commit[:7]} moved LOG_DIR under /data without updating logrotate, "
            "so old logs filled the volume."
        ),
        "confidence": 0.9,
        "evidence": [
            {
                "source": "query_logs",
                "detail": "segment write failed with no space left on device",
                "quote": "no space left on device",
            },
            {
                "source": "show_change",
                "detail": "LOG_DIR moved under /data",
                "quote": '+LOG_DIR = "/data/ingest/logs"',
                "ref": "src/ingest/config.py:6",
            },
        ],
        "suggested_fix": (
            "Update logrotate to cover the new log directory, then clear old archives."
        ),
        "causal_change": {
            "commit": commit,
            "path": "src/ingest/config.py",
            "symbol": "LOG_DIR",
            "summary": "LOG_DIR moved under /data without updating logrotate.",
        },
        "past_context": None,
    }
    data.update(overrides)
    return data


def _write_report(tmp_path: Path, data: dict) -> Path:
    path = tmp_path / "report.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_remember_requires_explicit_approval_and_verifiable_change(
    tmp_path: Path, repo_root: Path, repo_shas: dict[str, str], capsys
) -> None:
    report = _write_report(tmp_path, _report(repo_shas["disk_full"]))
    memory = tmp_path / "memory"

    code = main(
        [
            "remember",
            "--report",
            str(report),
            "--approved-by",
            "   ",
            "--repo",
            str(repo_root),
            "--memory-dir",
            str(memory),
        ]
    )
    assert code == 1
    assert "approval required" in capsys.readouterr().err
    assert not memory.exists() or list(memory.glob("*.md")) == []

    tampered = _write_report(tmp_path, _report("0" * 40))
    code = main(
        [
            "remember",
            "--report",
            str(tampered),
            "--approved-by",
            "alice",
            "--repo",
            str(repo_root),
            "--memory-dir",
            str(memory),
        ]
    )
    assert code == 2
    assert "unverifiable causal change" in capsys.readouterr().err
    assert list(memory.glob("*.md")) == []


def test_remember_writes_note_and_memory_verify_detects_tampering(
    tmp_path: Path, repo_root: Path, repo_shas: dict[str, str], capsys
) -> None:
    report = _write_report(tmp_path, _report(repo_shas["disk_full"]))
    memory = tmp_path / "memory"

    code = main(
        [
            "remember",
            "--report",
            str(report),
            "--approved-by",
            "alice",
            "--resolution",
            "Updated logrotate and cleared archives.",
            "--repo",
            str(repo_root),
            "--memory-dir",
            str(memory),
        ]
    )
    assert code == 0, capsys.readouterr().err
    path = Path(capsys.readouterr().out.strip())
    assert path == memory / "INC-001.md"
    text = path.read_text(encoding="utf-8")
    assert "approved_by: alice" in text
    assert f"causal_commit: {repo_shas['disk_full']}" in text
    assert "## Resolution" in text

    code = main(
        ["memory", "--memory-dir", str(memory), "--repo", str(repo_root), "--verify"]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "INC-001.md" in out
    assert "verify: ok" in out

    code = main(
        [
            "memory",
            "data",
            "logrotate",
            "--memory-dir",
            str(memory),
            "--repo",
            str(repo_root),
        ]
    )
    assert code == 0
    assert "INC-001.md" in capsys.readouterr().out

    path.write_text(text.replace(repo_shas["disk_full"], "0" * 40), encoding="utf-8")
    code = main(
        ["memory", "--memory-dir", str(memory), "--repo", str(repo_root), "--verify"]
    )
    assert code == 1
    assert "STALE" in capsys.readouterr().out


def test_memory_why_and_forget(
    tmp_path: Path, repo_root: Path, repo_shas: dict[str, str], capsys
) -> None:
    report = _write_report(tmp_path, _report(repo_shas["disk_full"]))
    memory = tmp_path / "memory"
    code = main(
        [
            "remember",
            "--report",
            str(report),
            "--approved-by",
            "alice",
            "--repo",
            str(repo_root),
            "--memory-dir",
            str(memory),
        ]
    )
    assert code == 0, capsys.readouterr().err
    text = (memory / "INC-001.md").read_text(encoding="utf-8")
    assert "approved_at: " in text
    assert "report_sha256: " in text
    assert "signature: " in text
    assert (memory / "index.jsonl").is_file()

    code = main(
        [
            "memory",
            "ingest",
            "disk",
            "logrotate",
            "--why",
            "--memory-dir",
            str(memory),
            "--repo",
            str(repo_root),
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "INC-001.md" in out
    assert "why: score=" in out
    assert "matched=" in out

    code = main(["forget", "INC-001", "--memory-dir", str(memory)])
    assert code == 0
    assert capsys.readouterr().out.strip() == str(memory / "INC-001.md")
    assert not (memory / "INC-001.md").exists()
    assert (memory / "index.jsonl").read_text(encoding="utf-8") == ""

    code = main(["forget", "INC-001", "--memory-dir", str(memory)])
    assert code == 1
    assert "no such incident note" in capsys.readouterr().err


def test_remember_refuses_blameful_content(
    tmp_path: Path, repo_root: Path, repo_shas: dict[str, str], capsys
) -> None:
    report = _write_report(
        tmp_path,
        _report(
            repo_shas["disk_full"],
            summary="Ingest halted because Bob broke the log configuration.",
        ),
    )
    memory = tmp_path / "memory"

    code = main(
        [
            "remember",
            "--report",
            str(report),
            "--approved-by",
            "alice",
            "--repo",
            str(repo_root),
            "--memory-dir",
            str(memory),
        ]
    )
    assert code == 1
    assert "blameful or identifying language" in capsys.readouterr().err
    assert list(memory.glob("*.md")) == []


ROOT = Path(__file__).resolve().parents[1]


def test_triage_saves_report_and_transcript_for_standalone_verify(
    tmp_path: Path,
    repo_root: Path,
    repo_shas: dict[str, str],
    telemetry_dir: Path,
    memory_fixture_dir: Path,
    capsys,
) -> None:
    report_path = tmp_path / "report.json"
    transcript_path = tmp_path / "transcript.json"
    code = main(
        [
            "triage",
            "--replay",
            str(ROOT / "evals" / "cassettes" / "disk_full.json"),
            "--repo",
            str(repo_root),
            "--fixture",
            str(telemetry_dir / "disk_full.json"),
            "--memory-dir",
            str(memory_fixture_dir),
            "--quiet",
            "--save-report",
            str(report_path),
            "--save-transcript",
            str(transcript_path),
            "Alert: ingest halted with write failures at 02:16. Investigate.",
        ]
    )
    assert code == 0, capsys.readouterr().err
    assert report_path.is_file() and transcript_path.is_file()
    capsys.readouterr()

    saved_report = json.loads(report_path.read_text(encoding="utf-8"))
    transcript = json.loads(transcript_path.read_text(encoding="utf-8"))
    assert saved_report["causal_change"]["commit"] == repo_shas["disk_full"]
    assert transcript["version"] == 1
    assert transcript["task"].startswith("Alert: ingest halted")
    assert "query_logs" in transcript["tool_outputs"]
    assert "incident-2026-11-03-disk_full.md" in transcript["known_memories"]
    assert all(isinstance(v, str) for values in transcript["tool_outputs"].values() for v in values)

    code = main(
        [
            "verify",
            "--report",
            str(report_path),
            "--transcript",
            str(transcript_path),
            "--repo",
            str(repo_root),
        ]
    )
    assert code == 0
    assert "PASS: report is grounded in the transcript" in capsys.readouterr().out

    code = main(
        [
            "verify",
            "--report",
            str(report_path),
            "--transcript",
            str(transcript_path),
            "--repo",
            str(repo_root),
            "--format",
            "json",
        ]
    )
    assert code == 0
    verdict = json.loads(capsys.readouterr().out)
    assert verdict == {"ok": True, "errors": []}

    tampered = json.loads(json.dumps(saved_report))
    tampered["evidence"][0]["quote"] = "the volume was completely full"
    tampered_path = tmp_path / "tampered.json"
    tampered_path.write_text(json.dumps(tampered), encoding="utf-8")
    code = main(
        [
            "verify",
            "--report",
            str(tampered_path),
            "--transcript",
            str(transcript_path),
            "--repo",
            str(repo_root),
        ]
    )
    assert code == 1
    out = capsys.readouterr().out
    assert out.startswith("FAIL: ")
    assert "not a verbatim substring" in out


def test_verify_cli_structural_gate_and_bad_inputs(
    tmp_path: Path,
    repo_root: Path,
    repo_shas: dict[str, str],
    capsys,
) -> None:
    commit = repo_shas["bad_deploy"]
    transcript = {
        "version": 1,
        "task": "Investigate.",
        "tool_outputs": {
            "query_logs": ["no space left on device"],
            "show_change": [
                f"commit {commit}\n"
                "src/orders/repository.py\n"
                "+pending_orders\n"
                '+LOG_DIR = "/data/ingest/logs"\n'
                "src/ingest/config.py:6\n"
            ],
        },
        "known_memories": [],
    }
    report = _report(
        commit,
        causal_change={
            "commit": commit,
            "path": "src/orders/repository.py",
            "symbol": "pending_orders",
            "summary": "Claims an unrelated file and symbol changed.",
        },
    )
    report_path = tmp_path / "report.json"
    transcript_path = tmp_path / "transcript.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    transcript_path.write_text(json.dumps(transcript), encoding="utf-8")

    # Transcript-only grounding accepts the fabricated path/symbol pair...
    code = main(
        ["verify", "--report", str(report_path), "--transcript", str(transcript_path)]
    )
    assert code == 0
    assert "PASS:" in capsys.readouterr().out

    # ...but supplying the repository catches that the commit never changed it.
    code = main(
        [
            "verify",
            "--report",
            str(report_path),
            "--transcript",
            str(transcript_path),
            "--repo",
            str(repo_root),
        ]
    )
    assert code == 1
    out = capsys.readouterr().out
    assert "did not change src/orders/repository.py" in out

    bad_report = tmp_path / "bad-report.json"
    bad_report.write_text("{not json", encoding="utf-8")
    bad_transcript = tmp_path / "bad-transcript.json"
    bad_transcript.write_text(
        json.dumps({"version": 2, "tool_outputs": {}}), encoding="utf-8"
    )
    code = main(
        [
            "verify",
            "--report",
            str(bad_report),
            "--transcript",
            str(transcript_path),
        ]
    )
    assert code == 2
    assert "not a valid IncidentReport JSON" in capsys.readouterr().err

    code = main(
        [
            "verify",
            "--report",
            str(report_path),
            "--transcript",
            str(bad_transcript),
        ]
    )
    assert code == 2
    assert "unsupported transcript version" in capsys.readouterr().err

    code = main(["verify", "--report", "-", "--transcript", "-"])
    assert code == 2
    assert "only one of --report or --transcript" in capsys.readouterr().err
