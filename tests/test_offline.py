"""Offline guarantees: the test suite and replay path make no network calls."""

from __future__ import annotations

import socket
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _block_network(monkeypatch) -> None:
    def blocked(*_args, **_kwargs):
        raise AssertionError("network access attempted during an offline test")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)


def test_eval_runner_runs_without_network(monkeypatch) -> None:
    _block_network(monkeypatch)
    from evals.runner import run_all

    scores = run_all()
    assert len(scores) == 4
    assert all(score.passed for score in scores)


def test_demo_runs_without_network(monkeypatch, tmp_path: Path) -> None:
    _block_network(monkeypatch)
    from cairn.cli import main

    repo = tmp_path / "demo-repo"
    code = main(["demo", "--repo", str(repo), "--quiet", "--format", "json"])
    assert code == 0
    assert (repo / ".git").is_dir()


def test_replay_triage_runs_without_network(
    repo_root: Path,
    telemetry_dir: Path,
    memory_fixture_dir: Path,
    monkeypatch,
    capsys,
) -> None:
    _block_network(monkeypatch)
    from cairn.cli import main

    code = main(
        [
            "triage",
            "--replay",
            str(ROOT / "evals" / "cassettes" / "bad_deploy.json"),
            "--repo",
            str(repo_root),
            "--fixture",
            str(telemetry_dir / "bad_deploy.json"),
            "--memory-dir",
            str(memory_fixture_dir),
            "--quiet",
            "Alert: checkout error rate spiked to 35% at 14:05. Investigate.",
        ]
    )
    assert code == 0
    assert "**INCIDENT REPORT**" in capsys.readouterr().out
