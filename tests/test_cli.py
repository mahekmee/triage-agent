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
