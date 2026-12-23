"""Telemetry source tests: JSON fixture and the zero-dependency files connector."""

from __future__ import annotations

from pathlib import Path

from cairn.config import Settings
from cairn.guardrails import Policy
from cairn.telemetry import EMPTY, FilesSource, FixtureSource, build_source
from cairn.tools import build_registry
from cairn.types import ToolCall


def _write_source_tree(root: Path) -> None:
    (root / "logs.txt").write_text(
        "2026-10-17T14:00:00Z INFO  boot ok\n"
        "2026-10-17T14:05:00Z ERROR checkout failed\n",
        encoding="utf-8",
    )
    nested = root / "archive"
    nested.mkdir()
    (nested / "app.log").write_text(
        "2026-10-17T14:06:00Z WARN  retry budget low\n",
        encoding="utf-8",
    )
    (root / "deploys.json").write_text(
        '[{"ts": "2026-10-17T13:58:00Z", "version": "v2.4.1", "commit": "bad deploy"}]',
        encoding="utf-8",
    )
    (root / "metrics.json").write_text(
        '{"error_rate_pct": [["14:00", 0.4], ["14:05", 35.0]]}',
        encoding="utf-8",
    )
    metrics = root / "metrics"
    metrics.mkdir()
    (metrics / "cpu_pct.json").write_text("[[\"14:05\", 91.5]]", encoding="utf-8")
    (metrics / "db_connections.csv").write_text(
        "14:00,40\n14:05,98.5\n", encoding="utf-8"
    )


def test_files_source_reads_logs_deploys_and_metrics(tmp_path: Path) -> None:
    _write_source_tree(tmp_path)
    state = FilesSource(tmp_path).state()
    assert any("boot ok" in line for line in state.logs)
    assert any("retry budget low" in line for line in state.logs)
    assert state.deploys == (
        {"ts": "2026-10-17T13:58:00Z", "version": "v2.4.1", "commit": "bad deploy"},
    )
    assert state.metrics["error_rate_pct"] == [["14:00", 0.4], ["14:05", 35.0]]
    assert state.metrics["cpu_pct"] == [["14:05", 91.5]]
    assert state.metrics["db_connections"] == [["14:00", 40], ["14:05", 98.5]]


def test_files_source_supports_deploys_jsonl_and_metrics_wrapper(tmp_path: Path) -> None:
    (tmp_path / "deploys.jsonl").write_text(
        '{"ts": "t1", "version": "v1"}\n\n{"ts": "t2", "version": "v2"}\n',
        encoding="utf-8",
    )
    (tmp_path / "metrics.json").write_text(
        '{"metrics": {"mem_pct": [["01:00", 55]]}}', encoding="utf-8"
    )
    state = FilesSource(tmp_path).state()
    assert [d["version"] for d in state.deploys] == ["v1", "v2"]
    assert state.metrics["mem_pct"] == [["01:00", 55]]
    assert state.logs == ()


def test_files_source_missing_or_malformed_is_empty_not_fatal(tmp_path: Path) -> None:
    assert FilesSource(tmp_path / "missing").state() == EMPTY
    (tmp_path / "deploys.json").write_text("{not json", encoding="utf-8")
    (tmp_path / "metrics.json").write_text("[1, 2, 3]", encoding="utf-8")
    (tmp_path / "metrics").mkdir()
    (tmp_path / "metrics" / "broken.json").write_text("nope", encoding="utf-8")
    state = FilesSource(tmp_path).state()
    assert state.deploys == ()
    assert state.metrics == {}
    assert state.logs == ()


def test_build_source_prefers_files_directory_over_fixture(
    telemetry_dir: Path, tmp_path: Path
) -> None:
    _write_source_tree(tmp_path)
    source = build_source(telemetry_dir / "bad_deploy.json", tmp_path)
    assert isinstance(source, FilesSource)
    fixture_only = build_source(telemetry_dir / "bad_deploy.json", None)
    assert isinstance(fixture_only, FixtureSource)
    assert fixture_only.state().logs


def test_files_connector_is_wired_into_tools_and_overrides_fixture(
    policy: Policy, telemetry_dir: Path, tmp_path: Path
) -> None:
    _write_source_tree(tmp_path)
    reg = build_registry(
        policy,
        fixture_path=telemetry_dir / "bad_deploy.json",
        source_dir=tmp_path,
    )
    logs = reg.dispatch(ToolCall("c1", "query_logs", {"level": "ERROR", "limit": 5}))
    assert logs.ok is True and "checkout failed" in logs.content
    deploys = reg.dispatch(ToolCall("c2", "list_deploys", {"limit": 5}))
    assert deploys.ok is True and "v2.4.1" in deploys.content
    metric = reg.dispatch(ToolCall("c3", "get_metric", {"name": "db_connections"}))
    assert metric.ok is True and "14:05  98.5" in metric.content
    missing = reg.dispatch(ToolCall("c4", "get_metric", {"name": "disk_pct"}))
    assert missing.ok is True and "unknown metric" in missing.content


def test_settings_read_source_dir_environment(monkeypatch) -> None:
    monkeypatch.setenv("CAIRN_SOURCE_DIR", "telemetry-dir")
    assert Settings().source_dir == "telemetry-dir"
