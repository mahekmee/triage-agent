"""CLI tests for investigate, github investigate, report and benchmark verbs."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest

from cairn.cli import main
from cairn.collection import collect_local_failure
from cairn.config import DEFAULT_TOOLS, Settings
from cairn.investigate import investigate_collected, investigate_local
from cairn.providers import ProviderError

TOKEN = "cli-secret-token-7c1f9e2a"
LOG_FIXTURE = Path("fixtures/ci/failed-workflow/logs.txt")
SHA = "4fd97a5d6db7508393d68da8b9da757e7249acf5"


def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "CAIRN_PROVIDER",
        "CAIRN_MODEL",
        "CAIRN_API_KEY",
        "CAIRN_BASE_URL",
        "ANTHROPIC_API_KEY",
        "CAIRN_REPO",
        "CAIRN_FIXTURE",
        "CAIRN_SOURCE_DIR",
        "CAIRN_MEMORY_DIR",
        "CAIRN_ALLOW_RUN_CMD",
        "CAIRN_FIXTURE",
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "GITHUB_REPOSITORY",
        "GITHUB_EVENT_NAME",
        "GITHUB_API_URL",
        "CAIRN_BENCHMARK_DATASET",
    ):
        monkeypatch.delenv(key, raising=False)


def _event_payload(
    *, conclusion: str = "failure", action: str = "completed", repository: str = "acme/app"
) -> dict[str, Any]:
    return {
        "action": action,
        "repository": {"full_name": repository},
        "workflow_run": {
            "id": 123456,
            "name": "ci",
            "workflow_id": 99,
            "run_attempt": 1,
            "event": "push",
            "status": "completed",
            "conclusion": conclusion,
            "head_branch": "main",
            "head_sha": SHA,
            "html_url": "https://github.com/acme/app/actions/runs/123456",
            "pull_requests": [],
        },
    }


def _write_event(tmp_path: Path, payload: dict[str, Any], name: str = "event.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _failure_log(tmp_path: Path) -> Path:
    return Path(LOG_FIXTURE).resolve()


def _settings_no_provider(tmp_path: Path) -> Settings:
    return Settings(
        provider="",
        model="",
        anthropic_api_key="",
        base_url="http://127.0.0.1:1/v1",
        api_key="",
        repo_root=str(tmp_path),
        fixture_path="",
        source_dir="",
        memory_dir=str(tmp_path / "incidents"),
        allowed_tools=DEFAULT_TOOLS,
        allow_run_cmd=False,
        max_steps=8,
        max_cost_usd=1.0,
        tool_timeout_s=5.0,
    )


# --------------------------------------------------------------------------- #
# Help / discovery
# --------------------------------------------------------------------------- #


def test_top_level_help_lists_new_verbs(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        main(["--help"])
    assert caught.value.code == 0
    out = capsys.readouterr().out
    for verb in ("investigate", "github", "report", "benchmark"):
        assert verb in out


def test_investigate_help_explains_modes(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        main(["investigate", "--help"])
    assert caught.value.code == 0
    out = capsys.readouterr().out
    assert "--failure" in out
    assert "--deterministic" in out
    assert "--replay" in out
    assert "--save-report" in out


# --------------------------------------------------------------------------- #
# cairn investigate
# --------------------------------------------------------------------------- #


def test_investigate_local_deterministic_json(
    tmp_path: Path, repo_root: Path, capsys: pytest.CaptureFixture[str], monkeypatch
) -> None:
    _clean_env(monkeypatch)
    log = _failure_log(tmp_path)
    code = main(
        [
            "investigate",
            "--repo",
            str(repo_root),
            "--failure",
            str(log),
            "--deterministic",
            "--format",
            "json",
            "--quiet",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert captured.err == ""
    report = json.loads(captured.out)
    assert report["schema_version"] == "1.0"
    assert report["investigation_status"] == "inconclusive"
    assert report["failure_classification"]["category"] == "test"
    assert report["execution"]["transcript_mode"] == "deterministic_baseline"
    assert report["execution"]["live_model"] is False
    assert report["execution"]["model_called"] is False
    assert report["execution"]["terminal_reason"] == "deterministic_baseline"
    assert report["summary"]["root_cause_established"] is False
    assert report["summary"]["established_root_cause"] is None
    assert report["relevant_logs"][0]["collection_status"] == "ok"
    assert TOKEN not in captured.out and TOKEN not in captured.err


def test_investigate_reports_progress_on_stderr_without_quiet(
    repo_root: Path, capsys: pytest.CaptureFixture[str], monkeypatch
) -> None:
    _clean_env(monkeypatch)
    code = main(
        [
            "investigate",
            "--repo",
            str(repo_root),
            "--failure",
            str(_failure_log(Path("."))),
            "--deterministic",
            "--format",
            "markdown",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "collecting local failure log" in captured.err
    assert "status=ok investigation=inconclusive category=test" in captured.err
    assert "Mode:** deterministic_baseline (no live model used)" in captured.out
    assert "Established root cause:** not established" in captured.out


def test_investigate_missing_failure_file_is_exit_2(
    repo_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch
) -> None:
    _clean_env(monkeypatch)
    code = main(
        [
            "investigate",
            "--repo",
            str(repo_root),
            "--failure",
            str(tmp_path / "nope.log"),
            "--deterministic",
            "--quiet",
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert "does not exist" in captured.err


def test_investigate_without_provider_requires_deterministic_or_config(
    repo_root: Path, capsys: pytest.CaptureFixture[str], monkeypatch
) -> None:
    _clean_env(monkeypatch)
    code = main(
        [
            "investigate",
            "--repo",
            str(repo_root),
            "--failure",
            str(_failure_log(Path("."))),
            "--quiet",
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert "no model provider configured" in captured.err
    assert "--deterministic" in captured.err


def test_investigate_bad_replay_cassette_is_exit_2(
    repo_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch
) -> None:
    _clean_env(monkeypatch)
    code = main(
        [
            "investigate",
            "--repo",
            str(repo_root),
            "--failure",
            str(_failure_log(tmp_path)),
            "--replay",
            str(tmp_path / "missing-cassette.json"),
            "--quiet",
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert "cannot load replay cassette" in captured.err


def test_investigate_saves_report_and_returns_1_on_terminal_failure(
    repo_root: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clean_env(monkeypatch)
    log = _failure_log(tmp_path)
    settings = _settings_no_provider(repo_root)
    collection = collect_local_failure(repo_root, log)
    failed = investigate_collected(collection, provider=None, settings=settings)
    assert failed.status == "provider_error"

    monkeypatch.setattr("cairn.cli._structured_provider", lambda args, s: (object(), None))
    monkeypatch.setattr("cairn.cli.investigate_local", lambda *a, **k: failed)
    save_path = tmp_path / "out" / "report.json"
    save_path.parent.mkdir()
    code = main(
        [
            "investigate",
            "--repo",
            str(repo_root),
            "--failure",
            str(log),
            "--format",
            "json",
            "--quiet",
            "--save-report",
            str(save_path),
        ]
    )
    captured = capsys.readouterr()
    assert code == 1
    report = json.loads(captured.out)
    assert report["investigation_status"] == "inconclusive"
    assert report["execution"]["terminal_reason"] == "provider_error"
    assert any("provider failed" in item["detail"] for item in report["missing_information"])
    assert json.loads(save_path.read_text(encoding="utf-8")) == report


# --------------------------------------------------------------------------- #
# cairn report
# --------------------------------------------------------------------------- #


def _sample_report(tmp_path: Path, repo_root: Path, monkeypatch, capsys) -> tuple[str, Path]:
    _clean_env(monkeypatch)
    save_path = tmp_path / "investigation-report.json"
    code = main(
        [
            "investigate",
            "--repo",
            str(repo_root),
            "--failure",
            str(_failure_log(tmp_path)),
            "--deterministic",
            "--format",
            "json",
            "--quiet",
            "--save-report",
            str(save_path),
        ]
    )
    capsys.readouterr()
    assert code == 0
    return save_path.read_text(encoding="utf-8"), save_path


def test_report_renders_markdown_and_json_from_file(
    tmp_path: Path,
    repo_root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw, path = _sample_report(tmp_path, repo_root, monkeypatch, capsys)
    code = main(["report", str(path), "--format", "markdown", "--quiet"])
    captured = capsys.readouterr()
    assert code == 0
    assert captured.err == ""
    assert "# Cairn CI failure investigation report" in captured.out
    assert "**Status:** inconclusive" in captured.out
    assert "**Established root cause:** not established" in captured.out
    assert "## 12." in captured.out
    assert "Mode:** deterministic_baseline (no live model used)" in captured.out

    code = main(["report", str(path), "--format", "json", "--quiet"])
    captured = capsys.readouterr()
    assert code == 0
    assert json.loads(captured.out) == json.loads(raw)


def test_report_reads_stdin_and_writes_output_file(
    tmp_path: Path,
    repo_root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw, _path = _sample_report(tmp_path, repo_root, monkeypatch, capsys)
    monkeypatch.setattr("sys.stdin", io.StringIO(raw))
    code = main(["report", "--format", "markdown", "--quiet"])
    captured = capsys.readouterr()
    assert code == 0
    assert "**Status:** inconclusive" in captured.out

    out_path = tmp_path / "rendered.md"
    code = main(
        [
            "report",
            str(tmp_path / "investigation-report.json"),
            "--format",
            "markdown",
            "--output",
            str(out_path),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == ""
    assert "wrote" in captured.err
    assert "Established root cause:** not established" in out_path.read_text(encoding="utf-8")


def test_report_rejects_invalid_and_missing_input(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{\"not\": \"a report\"}", encoding="utf-8")
    assert main(["report", str(bad), "--quiet"]) == 2
    captured = capsys.readouterr()
    assert "not a valid InvestigationReport JSON" in captured.err

    assert main(["report", str(tmp_path / "missing.json"), "--quiet"]) == 2
    captured = capsys.readouterr()
    assert "cannot read investigation report" in captured.err


# --------------------------------------------------------------------------- #
# cairn github investigate
# --------------------------------------------------------------------------- #


def test_github_investigate_requires_target_without_event(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _clean_env(monkeypatch)
    code = main(["github", "investigate", "--quiet"])
    captured = capsys.readouterr()
    assert code == 2
    assert "requires --repository and --run-id" in captured.err


def test_github_investigate_invalid_repo_and_run_id_are_configuration_errors(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _clean_env(monkeypatch)
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    code = main(
        [
            "github",
            "investigate",
            "--repository",
            "not-a-repo",
            "--run-id",
            "1",
            "--deterministic",
            "--quiet",
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert "configuration" in captured.err
    assert TOKEN not in captured.err and TOKEN not in captured.out

    code = main(
        [
            "github",
            "investigate",
            "--repository",
            "acme/app",
            "--run-id",
            "abc",
            "--deterministic",
            "--quiet",
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert "configuration" in captured.err
    assert TOKEN not in captured.err and TOKEN not in captured.out


def test_github_investigate_event_path_skips_non_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _clean_env(monkeypatch)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_run")
    event = _write_event(tmp_path, _event_payload(conclusion="success"))

    def _must_not_run(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("GitHub API must not be called for a successful run")

    monkeypatch.setattr("cairn.cli.investigate_github", _must_not_run)
    code = main(
        [
            "github",
            "investigate",
            "--event-path",
            str(event),
            "--deterministic",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == ""
    assert "skipping workflow run 123456" in captured.err
    assert "conclusion 'success' is not a failure" in captured.err


def test_github_investigate_event_path_validates_event_type_and_mismatch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _clean_env(monkeypatch)
    event = _write_event(tmp_path, _event_payload())

    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    assert main(
        ["github", "investigate", "--event-path", str(event), "--deterministic", "--quiet"]
    ) == 2
    captured = capsys.readouterr()
    assert "workflow_run events only" in captured.err

    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_run")
    assert main(
        [
            "github",
            "investigate",
            "--event-path",
            str(event),
            "--repository",
            "other/repo",
            "--deterministic",
            "--quiet",
        ]
    ) == 2
    captured = capsys.readouterr()
    assert "does not match event repository" in captured.err

    assert main(
        [
            "github",
            "investigate",
            "--event-path",
            str(event),
            "--run-id",
            "999",
            "--deterministic",
            "--quiet",
        ]
    ) == 2
    captured = capsys.readouterr()
    assert "does not match event run id" in captured.err

    bad_event = _write_event(tmp_path, {"action": "completed"}, "bad.json")
    assert main(
        ["github", "investigate", "--event-path", str(bad_event), "--deterministic", "--quiet"]
    ) == 2
    captured = capsys.readouterr()
    assert "malformed workflow_run event" in captured.err


def test_github_investigate_event_path_plumbs_args_without_leaking_token(
    tmp_path: Path,
    repo_root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clean_env(monkeypatch)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_run")
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    event = _write_event(tmp_path, _event_payload())
    deterministic = investigate_local(
        repo_root, _failure_log(tmp_path), deterministic=True
    )
    seen: dict[str, Any] = {}

    def fake_investigate_github(repository: str, run_id: Any, **kwargs: Any) -> Any:
        seen.update({"repository": repository, "run_id": run_id, **kwargs})
        return deterministic

    monkeypatch.setattr("cairn.cli.investigate_github", fake_investigate_github)
    code = main(
        [
            "github",
            "investigate",
            "--event-path",
            str(event),
            "--deterministic",
            "--format",
            "json",
            "--quiet",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert seen["repository"] == "acme/app"
    assert str(seen["run_id"]) == "123456"
    assert seen["token"] == TOKEN
    assert seen["deterministic"] is True
    assert seen["provider"] is None
    assert seen["budget"] is None
    report = json.loads(captured.out)
    assert report["failure_classification"]["category"] == "test"
    assert TOKEN not in captured.out and TOKEN not in captured.err


def test_github_investigate_uses_env_repository_and_missing_token_notice(
    tmp_path: Path,
    repo_root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clean_env(monkeypatch)
    monkeypatch.setenv("GITHUB_REPOSITORY", "acme/app")
    deterministic = investigate_local(
        repo_root, _failure_log(tmp_path), deterministic=True
    )
    seen: dict[str, Any] = {}

    def fake_investigate_github(repository: str, run_id: Any, **kwargs: Any) -> Any:
        seen.update({"repository": repository, "run_id": run_id, **kwargs})
        return deterministic

    monkeypatch.setattr("cairn.cli.investigate_github", fake_investigate_github)
    code = main(
        [
            "github",
            "investigate",
            "--run-id",
            "777",
            "--deterministic",
            "--format",
            "markdown",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert seen["repository"] == "acme/app"
    assert str(seen["run_id"]) == "777"
    assert seen["token"] == ""
    assert "GITHUB_TOKEN/GH_TOKEN is not set" in captured.err
    assert "Mode:** deterministic_baseline (no live model used)" in captured.out


# --------------------------------------------------------------------------- #
# cairn benchmark run
# --------------------------------------------------------------------------- #


def test_benchmark_run_json_filters_and_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _clean_env(monkeypatch)
    out_path = tmp_path / "bench.json"
    code = main(
        [
            "benchmark",
            "run",
            "--format",
            "json",
            "--category",
            "test",
            "--quiet",
            "--output",
            str(out_path),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert json.loads(out_path.read_text(encoding="utf-8")) == payload
    assert payload["mode"] == "deterministic_baseline"
    assert payload["live_model"] is False
    assert payload["dataset"]["synthetic"] is True
    assert payload["dataset"]["cases_evaluated"] == 11
    assert payload["dataset"]["cases_total"] >= 50
    assert list(payload["by_category"]) == ["test"]
    assert payload["metrics"]["cases"] == 11
    assert payload["metrics"]["classification_accuracy"] == 1.0
    assert payload["metrics"]["root_cause_accuracy"] == 0.0
    assert payload["metrics"]["unsupported_claim_rate"] is None
    assert payload["metrics"]["inconclusive_rate"] == 1.0
    assert payload["metrics"]["cost_per_investigation_usd"] == 0.0
    assert payload["metrics"]["tool_execution_failures"] == 0
    assert "deterministic_baseline" in payload["note"]
    assert "no model was invoked" in payload["note"]
    assert len(payload["outcomes"]) == 11
    assert all(o["transcript_mode"] == "deterministic_baseline" for o in payload["outcomes"])
    assert all(o["model_called"] is False for o in payload["outcomes"])


def test_benchmark_run_single_case_text_and_errors(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _clean_env(monkeypatch)
    code = main(["benchmark", "run", "--case", "DEP-01", "--quiet"])
    captured = capsys.readouterr()
    assert code == 0
    assert "Mode: deterministic_baseline (no model invoked" in captured.out
    assert "Failure classification accuracy : 1.000" in captured.out
    assert "Root-cause accuracy             : 0.000" in captured.out
    assert "Synthetic labeled fixtures" in captured.out

    assert main(["benchmark", "run", "--case", "NOPE-99", "--quiet"]) == 2
    captured = capsys.readouterr()
    assert "unknown case id" in captured.err

    assert main(["benchmark", "run", "--category", "not-a-category", "--quiet"]) == 2
    captured = capsys.readouterr()
    assert "unknown category filter" in captured.err

    assert main(["benchmark", "run", "--dataset", "does-not-exist.json", "--quiet"]) == 2
    captured = capsys.readouterr()
    assert "benchmark dataset not found" in captured.err


def test_benchmark_live_requires_live_provider(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _clean_env(monkeypatch)
    code = main(["benchmark", "run", "--live", "--case", "DEP-01", "--quiet"])
    captured = capsys.readouterr()
    assert code == 2
    assert "no model provider configured" in captured.err

    # The mock provider is test-only and cannot be used as a live provider.
    def _mock_provider(settings: Settings) -> Any:
        raise ProviderError("the mock provider is test-only")

    monkeypatch.setattr("cairn.loop.build_provider", _mock_provider)
    code = main(["benchmark", "run", "--live", "--case", "DEP-01", "--quiet"])
    captured = capsys.readouterr()
    assert code == 2
    assert "mock provider is test-only" in captured.err
