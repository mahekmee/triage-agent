"""Offline `cairn demo`: the bundled failed GitHub Actions workflow sample."""

from __future__ import annotations

import json
from pathlib import Path

from cairn.cli import main


def test_demo_investigates_bundled_failed_workflow_offline(tmp_path: Path, capsys) -> None:
    repo = tmp_path / "demo-repo"
    code = main(["demo", "--repo", str(repo)])
    assert code == 0

    captured = capsys.readouterr()
    out = captured.out
    assert captured.err == ""
    assert "CAIRN DEMO - failed GitHub Actions workflow" in out
    assert "synthetic failed job log" in out
    assert "deterministic scripted replay, offline, no live model" in out
    assert "RESULT: ok" in out
    assert "GROUNDING: verified" in out
    assert "🚨 **INCIDENT REPORT**" in out
    assert "**Root Cause**" in out
    assert "**Causal Change**" in out
    assert "4fd97a5d6db7508393d68da8b9da757e7249acf5" in out
    assert "src/ingest/config.py" in out
    assert "LOG_DIR" in out
    assert "**Uncertainties**" in out
    assert "**Past Context**" not in out
    assert "**Proposed Action**" in out
    assert out.index("**Uncertainties**") < out.index("**Proposed Action**")
    assert f"demo repository kept at: {repo.resolve()}" in out
    assert (repo / ".git").is_dir()


def test_demo_quiet_json_and_standalone_verify(tmp_path: Path, capsys) -> None:
    repo = tmp_path / "demo-repo"
    report_path = tmp_path / "report.json"
    transcript_path = tmp_path / "transcript.json"
    code = main(
        [
            "demo",
            "--repo",
            str(repo),
            "--quiet",
            "--format",
            "json",
            "--save-report",
            str(report_path),
            "--save-transcript",
            str(transcript_path),
        ]
    )
    assert code == 0
    captured = capsys.readouterr()
    assert captured.err == ""

    report = json.loads(captured.out)
    assert report["severity"] == "SEV2"
    assert report["causal_change"]["commit"] == (
        "4fd97a5d6db7508393d68da8b9da757e7249acf5"
    )
    assert report["causal_change"]["path"] == "src/ingest/config.py"
    assert report["causal_change"]["symbol"] == "LOG_DIR"
    assert report["past_context"] is None
    assert len(report["evidence"]) == 4
    assert len(report["uncertainties"]) == 2
    assert any("normalised job-log excerpt" in item for item in report["uncertainties"])
    assert json.loads(report_path.read_text(encoding="utf-8")) == report

    transcript = json.loads(transcript_path.read_text(encoding="utf-8"))
    assert transcript["version"] == 1
    assert "query_logs" in transcript["tool_outputs"]
    assert "read_file" in transcript["tool_outputs"]
    assert "sha256" not in captured.out

    code = main(
        [
            "verify",
            "--report",
            str(report_path),
            "--transcript",
            str(transcript_path),
            "--repo",
            str(repo),
        ]
    )
    assert code == 0
    assert "PASS: report is grounded in the transcript" in capsys.readouterr().out

    tampered = json.loads(report_path.read_text(encoding="utf-8"))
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
            str(repo),
        ]
    )
    assert code == 1
    assert "not a verbatim substring" in capsys.readouterr().out


def test_demo_refuses_a_non_empty_repository_directory(tmp_path: Path, capsys) -> None:
    repo = tmp_path / "busy"
    repo.mkdir()
    (repo / "keep.txt").write_text("user data", encoding="utf-8")

    code = main(["demo", "--repo", str(repo), "--quiet"])
    assert code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "not empty" in captured.err
    assert (repo / "keep.txt").read_text(encoding="utf-8") == "user data"
