"""Tests for the benchmark dataset, collector integration, metrics and live mode."""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from cairn.benchmark import (
    BENCHMARK_CATEGORIES,
    BenchmarkError,
    collect_case,
    default_dataset_path,
    format_benchmark_text,
    load_dataset,
    parse_dataset,
    run_benchmark,
)
from cairn.classification import CATEGORIES, classify_from_catalog
from cairn.config import DEFAULT_TOOLS, Settings
from cairn.providers import MockProvider, final_response, tool_call_response
from cairn.types import LLMResponse, Message, ToolSpec

SYNTHETIC_REPO = "benchmark/synthetic"
_LOG_EVIDENCE_RE = re.compile(
    r"^### (ev_[0-9a-f]{12}) \| github_log \| status=ok", re.MULTILINE
)
_DIFF_EVIDENCE_RE = re.compile(
    r"^### (ev_[0-9a-f]{12}) \| github_diff \| status=ok", re.MULTILINE
)


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "provider": "",
        "model": "",
        "anthropic_api_key": "",
        "base_url": "http://127.0.0.1:1/v1",
        "api_key": "",
        "repo_root": str(tmp_path),
        "fixture_path": "",
        "source_dir": "",
        "memory_dir": str(tmp_path / "incidents"),
        "allowed_tools": DEFAULT_TOOLS,
        "allow_run_cmd": False,
        "max_steps": 8,
        "max_cost_usd": 1.0,
        "tool_timeout_s": 5.0,
    }
    values.update(overrides)
    return Settings(**values)


def _usable_case() -> dict[str, Any]:
    return {
        "id": "SAMPLE-01",
        "category": "dependency",
        "title": "sample dependency failure",
        "log": (
            "Collecting libfoo==2.0.0\n"
            "Collecting libbar==0.9.0\n"
            "ERROR: ResolutionImpossible: conflicting dependency pin\n"
        ),
        "evidence_status": "ok",
        "incomplete_evidence": False,
        "ground_truth": {
            "failure_category": "dependency",
            "root_cause": "libfoo conflicts with the pinned libbar release",
            "resolution": "pin compatible versions",
            "root_cause_terms": [["libfoo"], ["libbar"], ["conflict", "resolution"]],
        },
        "planted_change": {
            "file_path": "requirements.txt",
            "patch": "@@ -1 +1 @@\n-libfoo==1.0\n+libfoo==2.0\n",
        },
        "distractor_changes": [
            {"file_path": "README.md", "patch": "@@ -1 +1 @@\n-a\n+b\n"}
        ],
    }


def _incomplete_case() -> dict[str, Any]:
    return {
        "id": "SAMPLE-02",
        "category": "test",
        "title": "sample expired log",
        "log": None,
        "evidence_status": "expired",
        "incomplete_evidence": True,
        "ground_truth": {
            "failure_category": "unknown",
            "root_cause": "unknown",
            "resolution": "re-run the job and capture logs",
            "root_cause_terms": [],
        },
    }


def _dataset_dict(*cases: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "name": "test-dataset",
        "description": "synthetic unit-test fixtures",
        "cases": list(cases) if cases else [_usable_case(), _incomplete_case()],
    }


def _mutated(mutate: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    data = _dataset_dict()
    mutate(data)
    return data


# --------------------------------------------------------------------------- #
# Dataset shape and validation
# --------------------------------------------------------------------------- #


def test_bundled_dataset_has_enough_cases_and_all_categories() -> None:
    dataset = load_dataset()
    assert dataset.name == "cairn-benchmark-v1"
    assert dataset.path is not None and dataset.path.is_file()
    assert len(dataset.cases) >= 50
    assert dataset.digest and len(dataset.digest) == 64
    counts = dataset.category_counts()
    assert list(BENCHMARK_CATEGORIES) == list(CATEGORIES)
    assert set(counts) == set(BENCHMARK_CATEGORIES)
    assert all(count >= 8 for count in counts.values())
    assert len({case.id for case in dataset.cases}) == len(dataset.cases)

    usable = [case for case in dataset.cases if not case.incomplete_evidence]
    incomplete = [case for case in dataset.cases if case.incomplete_evidence]
    no_change = [case for case in usable if case.planted_change is None]
    assert len(usable) == 106
    assert len(incomplete) == 6
    assert len(no_change) == 15
    assert len([case for case in usable if case.planted_change is not None]) == 91
    assert all(case.log for case in usable)
    assert all(case.ground_truth.root_cause_terms for case in usable)
    assert all(
        case.ground_truth.failure_category == case.category for case in usable
    )
    assert all(case.distractor_changes for case in no_change)
    assert all(case.log is None for case in incomplete)
    assert all(case.planted_change is None for case in incomplete)
    assert all(case.ground_truth.failure_category == "unknown" for case in incomplete)
    assert {case.evidence_status for case in incomplete} == {
        "expired",
        "missing",
        "permission_denied",
    }
    assert all(case.ground_truth.resolution for case in dataset.cases)

    multi_job = [case.id for case in dataset.cases if case.additional_jobs]
    assert multi_job == [
        "MULTI-01",
        "MULTI-02",
        "MULTI-03",
        "MULTI-04",
        "MULTI-05",
        "MULTI-06",
    ]
    for case in dataset.cases:
        for job in case.additional_jobs:
            if job.conclusion in ("success", "skipped", "cancelled", "neutral"):
                assert job.log is None


def test_parse_dataset_accepts_valid_shape_and_hashes_content() -> None:
    parsed = parse_dataset(_dataset_dict())
    assert parsed.name == "test-dataset"
    assert [case.id for case in parsed.cases] == ["SAMPLE-01", "SAMPLE-02"]
    assert parsed.category_counts() == {"dependency": 1, "test": 1}
    assert parsed.digest == parse_dataset(_dataset_dict()).digest
    changed = _dataset_dict()
    changed["description"] = "something else"
    assert parse_dataset(changed).digest != parsed.digest
    assert parsed.cases[0].job_name == "build-and-test"
    assert parsed.cases[0].additional_jobs == ()


def test_parse_dataset_accepts_multi_job_metadata() -> None:
    data = _dataset_dict()
    data["cases"][0]["job_name"] = "test (3.11)"
    data["cases"][0]["additional_jobs"] = [
        {"name": "test (3.12)", "conclusion": "success"},
        {"name": "deploy", "conclusion": "skipped"},
        {"name": "lint", "conclusion": "failure", "log": "lint failed\n"},
        {
            "name": "notify",
            "conclusion": "startup_failure",
            "evidence_status": "expired",
        },
    ]
    parsed = parse_dataset(data)
    case = parsed.cases[0]
    assert case.job_name == "test (3.11)"
    assert [(job.name, job.conclusion, job.log, job.evidence_status)
            for job in case.additional_jobs] == [
        ("test (3.12)", "success", None, "ok"),
        ("deploy", "skipped", None, "ok"),
        ("lint", "failure", "lint failed\n", "ok"),
        ("notify", "startup_failure", None, "expired"),
    ]


@pytest.mark.parametrize(
    ("mutate", "match"),
    [
        (lambda d: d.__setitem__("cases", "nope"), "non-empty 'cases' list"),
        (lambda d: d.__setitem__("cases", []), "non-empty 'cases' list"),
        (lambda d: d["cases"].append(dict(d["cases"][0])), "duplicate case id"),
        (lambda d: d["cases"][0].__setitem__("category", "bogus"), "is not one of"),
        (
            lambda d: d["cases"][0].__setitem__("title", ""),
            "title must be a non-empty string",
        ),
        (
            lambda d: d["cases"][0].__setitem__("log", ""),
            "log must be a non-empty string",
        ),
        (
            lambda d: d["cases"][0].__setitem__("incomplete_evidence", True),
            "both a log and incomplete_evidence",
        ),
        (
            lambda d: d["cases"][0].__setitem__("evidence_status", "expired"),
            "has a log but evidence_status='expired'",
        ),
        (
            lambda d: d["cases"][1].__setitem__("incomplete_evidence", False),
            "must set incomplete_evidence=true",
        ),
        (
            lambda d: d["cases"][1].__setitem__("evidence_status", "ok"),
            "must be one of",
        ),
        (
            lambda d: d["cases"][1]["ground_truth"].__setitem__(
                "failure_category", "test"
            ),
            "must have ground-truth category 'unknown'",
        ),
        (
            lambda d: d["cases"][0]["ground_truth"].__setitem__("root_cause_terms", []),
            "need ground_truth.root_cause_terms",
        ),
        (
            lambda d: d["cases"][0]["ground_truth"].__setitem__(
                "root_cause_terms", [[]]
            ),
            "must be a non-empty list",
        ),
        (
            lambda d: d["cases"][0]["ground_truth"].__setitem__(
                "root_cause_terms", [[""]]
            ),
            "must be a non-empty string",
        ),
        (
            lambda d: d["cases"][0]["ground_truth"].__setitem__(
                "root_cause_terms", "libfoo"
            ),
            "must be a list",
        ),
        (
            lambda d: d["cases"][0]["ground_truth"].pop("resolution"),
            "resolution must be a non-empty string",
        ),
        (
            lambda d: d["cases"][0].__setitem__("ground_truth", []),
            "ground_truth must be an object",
        ),
        (
            lambda d: d["cases"][0].__setitem__("planted_change", "requirements.txt"),
            "planted_change must be an object",
        ),
        (
            lambda d: d["cases"][0]["planted_change"].pop("patch"),
            "planted_change.patch must be a non-empty string",
        ),
        (
            lambda d: d["cases"][0]["distractor_changes"].append(
                {"file_path": "requirements.txt", "patch": "+x"}
            ),
            "duplicates planted file path",
        ),
        (
            lambda d: d["cases"][0]["distractor_changes"].append(
                {"file_path": "README.md", "patch": "+y"}
            ),
            "duplicate distractor file paths",
        ),
        (
            lambda d: d["cases"][1].__setitem__(
                "planted_change", {"file_path": "a.py", "patch": "+a"}
            ),
            "cannot carry planted_change",
        ),
        (
            lambda d: d["cases"][0].__setitem__("distractor_changes", "README.md"),
            "distractor_changes must be a list",
        ),
        (
            lambda d: d["cases"][0].__setitem__("job_name", ""),
            "job_name must be a non-empty string",
        ),
        (
            lambda d: d["cases"][0].__setitem__("additional_jobs", "deploy"),
            "additional_jobs must be a list",
        ),
        (
            lambda d: d["cases"][0].__setitem__("additional_jobs", ["deploy"]),
            "additional_jobs[0] must be an object",
        ),
        (
            lambda d: d["cases"][0].__setitem__(
                "additional_jobs", [{"conclusion": "success"}]
            ),
            "additional_jobs[0].name must be a non-empty string",
        ),
        (
            lambda d: d["cases"][0].__setitem__(
                "additional_jobs", [{"name": "build-and-test", "conclusion": "success"}]
            ),
            "duplicate job name 'build-and-test'",
        ),
        (
            lambda d: d["cases"][0].__setitem__(
                "additional_jobs",
                [
                    {"name": "lint", "conclusion": "success"},
                    {"name": "lint", "conclusion": "skipped"},
                ],
            ),
            "duplicate job name 'lint'",
        ),
        (
            lambda d: d["cases"][0].__setitem__(
                "additional_jobs", [{"name": "deploy", "conclusion": "weird"}]
            ),
            "is not one of",
        ),
        (
            lambda d: d["cases"][0].__setitem__(
                "additional_jobs",
                [{"name": "deploy", "conclusion": "skipped", "log": "nope"}],
            ),
            "non-failed jobs cannot carry a log",
        ),
        (
            lambda d: d["cases"][0].__setitem__(
                "additional_jobs",
                [
                    {
                        "name": "deploy",
                        "conclusion": "success",
                        "evidence_status": "expired",
                    }
                ],
            ),
            "non-failed jobs cannot carry an evidence_status",
        ),
        (
            lambda d: d["cases"][0].__setitem__(
                "additional_jobs",
                [
                    {
                        "name": "deploy",
                        "conclusion": "failure",
                        "log": "failed",
                        "evidence_status": "expired",
                    }
                ],
            ),
            "has a log but evidence_status='expired'",
        ),
        (
            lambda d: d["cases"][0].__setitem__(
                "additional_jobs", [{"name": "deploy", "conclusion": "failure"}]
            ),
            "has no log and evidence_status 'ok' must be one of",
        ),
        (
            lambda d: d["cases"][1].__setitem__(
                "additional_jobs", [{"name": "deploy", "conclusion": "success"}]
            ),
            "incomplete-evidence cases cannot carry additional jobs",
        ),
        (
            lambda d: d["cases"][1].__setitem__(
                "additional_jobs",
                [{"name": "deploy", "conclusion": "failure", "log": "boom"}],
            ),
            "incomplete-evidence cases cannot carry additional jobs",
        ),
        (lambda d: d["cases"].append("not an object"), "must be an object"),
    ],
)
def test_parse_dataset_rejects_invalid_cases(
    mutate: Callable[[dict[str, Any]], None], match: str
) -> None:
    with pytest.raises(BenchmarkError, match=re.escape(match)):
        parse_dataset(_mutated(mutate))


def test_parse_dataset_rejects_non_object_and_missing_case_fields() -> None:
    with pytest.raises(BenchmarkError, match="must be a JSON object"):
        parse_dataset([])
    data = _dataset_dict()
    data["cases"][0].pop("id")
    with pytest.raises(BenchmarkError, match="id must be a non-empty string"):
        parse_dataset(data)


def test_load_dataset_errors_and_env_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(BenchmarkError, match="not found"):
        load_dataset(tmp_path / "missing.json")

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not json", encoding="utf-8")
    with pytest.raises(BenchmarkError, match="not valid JSON"):
        load_dataset(bad_json)

    invalid = tmp_path / "invalid.json"
    invalid.write_text(json.dumps({"cases": [{"id": "X"}]}), encoding="utf-8")
    with pytest.raises(BenchmarkError):
        load_dataset(invalid)

    custom = tmp_path / "custom.json"
    custom.write_text(json.dumps(_dataset_dict()), encoding="utf-8")
    monkeypatch.setenv("CAIRN_BENCHMARK_DATASET", str(custom))
    assert default_dataset_path() == custom.resolve()
    loaded = load_dataset()
    assert loaded.path == custom.resolve()
    assert loaded.name == "test-dataset"

    monkeypatch.delenv("CAIRN_BENCHMARK_DATASET", raising=False)
    bundled = default_dataset_path()
    assert bundled.name == "dataset.json"
    assert bundled.parent.name == "benchmarks"


def test_default_dataset_path_falls_back_to_packaged_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cairn.benchmark as benchmark_module

    site = tmp_path / "site-packages"
    packaged = site / "cairn" / "_benchmarks" / "dataset.json"
    packaged.parent.mkdir(parents=True)
    packaged.write_text(json.dumps(_dataset_dict()), encoding="utf-8")
    fake_module = site / "cairn" / "benchmark.py"
    fake_module.write_text("", encoding="utf-8")

    monkeypatch.delenv("CAIRN_BENCHMARK_DATASET", raising=False)
    monkeypatch.setattr(benchmark_module, "__file__", str(fake_module))
    elsewhere = tmp_path / "empty"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    assert default_dataset_path() == packaged.resolve()
    loaded = load_dataset()
    assert loaded.path == packaged.resolve()
    assert loaded.name == "test-dataset"


# --------------------------------------------------------------------------- #
# Deterministic baseline: metrics, determinism, filtering
# --------------------------------------------------------------------------- #


def test_baseline_metrics_are_truthfully_labeled(tmp_path: Path) -> None:
    dataset = load_dataset()
    results = run_benchmark(dataset, settings=_settings(tmp_path))
    assert results["mode"] == "deterministic_baseline"
    assert results["live_model"] is False
    assert results["provider"] == "deterministic"
    assert results["model"] is None
    assert results["dataset"]["synthetic"] is True
    assert results["dataset"]["cases_evaluated"] == len(dataset.cases)
    assert results["dataset"]["digest"] == dataset.digest
    assert "no model was invoked" in results["note"]
    assert "must not be read as live-model accuracy" in results["note"]

    usable = [case for case in dataset.cases if not case.incomplete_evidence]
    incomplete = [case for case in dataset.cases if case.incomplete_evidence]
    no_change = [case for case in usable if case.planted_change is None]
    localized = [case for case in usable if case.planted_change is not None]
    distractors = sum(len(case.distractor_changes) for case in dataset.cases)
    metrics = results["metrics"]
    assert metrics["cases"] == len(dataset.cases)
    assert metrics["classification_accuracy"] == 1.0
    assert metrics["root_cause_accuracy"] == 0.0
    assert metrics["root_cause_cases"] == len(usable)
    assert metrics["commit_localization_cases"] == len(localized) == 91
    assert metrics["commit_localization_accuracy"] == 1.0
    assert metrics["no_change_cases"] == len(no_change) == 15
    assert metrics["no_change_false_attribution_rate"] == 0.0
    assert (
        metrics["evidence_items_total"]
        == metrics["evidence_items_relevant"] + distractors
    )
    assert metrics["evidence_precision"] == pytest.approx(
        metrics["evidence_items_relevant"] / metrics["evidence_items_total"], abs=1e-4
    )
    assert 0.0 < metrics["evidence_precision"] < 1.0
    assert metrics["claim_counts"]["total"] == 0
    assert metrics["unsupported_claim_rate"] is None
    assert metrics["inconclusive_rate"] == 1.0
    assert metrics["abstention_cases"] == len(incomplete)
    assert metrics["abstention_accuracy"] == 1.0
    assert metrics["cost_per_investigation_usd"] == 0.0
    assert metrics["total_cost_usd"] == 0.0
    assert metrics["tool_execution_failures"] == 0
    assert metrics["cases_with_tool_errors"] == 0
    assert metrics["median_latency_ms"] is not None

    assert set(results["by_category"]) == set(BENCHMARK_CATEGORIES)
    for summary in results["by_category"].values():
        assert summary["cases"] >= 8
        assert summary["classification_accuracy"] == 1.0
        assert summary["root_cause_accuracy"] == 0.0
    assert results["by_subset"]["usable_evidence"]["cases"] == len(usable)
    assert results["by_subset"]["usable_evidence"]["root_cause_accuracy"] == 0.0
    assert results["by_subset"]["incomplete_evidence"]["cases"] == len(incomplete)
    assert results["by_subset"]["incomplete_evidence"]["root_cause_accuracy"] is None
    assert results["by_subset"]["no_change"]["cases"] == len(no_change)
    assert results["by_subset"]["no_change"]["classification_accuracy"] == 1.0
    assert results["by_subset"]["no_change"]["root_cause_accuracy"] == 0.0

    outcomes = results["outcomes"]
    assert len(outcomes) == len(dataset.cases)
    assert all(o["transcript_mode"] == "deterministic_baseline" for o in outcomes)
    assert all(o["model_called"] is False for o in outcomes)
    assert all(o["result_status"] == "ok" for o in outcomes)
    assert all(o["report_status"] == "inconclusive" for o in outcomes)
    assert all(o["total_claims"] == 0 for o in outcomes)
    assert all(o["change_attributed"] is False for o in outcomes)
    cases_by_id = {case.id: case for case in dataset.cases}
    for outcome in outcomes:
        case = cases_by_id[outcome["case_id"]]
        assert outcome["expected_change"] == (case.planted_change is not None)
        if not case.incomplete_evidence and case.planted_change is None:
            assert outcome["commit_localized"] is None

    text = format_benchmark_text(results)
    assert "Cairn benchmark (deterministic_baseline)" in text
    assert "Mode: deterministic_baseline (no model invoked" in text
    assert "Failure classification accuracy : 1.000" in text
    assert f"Root-cause accuracy             : 0.000 ({len(usable)} usable-evidence cases)" in text
    assert "No-change false attribution" in text
    assert f"({len(no_change)} usable cases without a planted change)" in text
    assert "Abstention (incomplete evidence): 1.000" in text
    assert "By category" in text
    assert "Note: " in text and "no model was invoked" in text


def _strip_timing(payload: dict[str, Any]) -> dict[str, Any]:
    cleaned = copy.deepcopy(payload)
    cleaned["metrics"]["median_latency_ms"] = 0.0
    for outcome in cleaned["outcomes"]:
        outcome["latency_ms"] = 0.0
    return cleaned


def test_baseline_is_deterministic_across_runs(tmp_path: Path) -> None:
    dataset = load_dataset()
    first = run_benchmark(dataset, settings=_settings(tmp_path))
    second = run_benchmark(dataset, settings=_settings(tmp_path))
    assert first["dataset"]["digest"] == second["dataset"]["digest"]
    assert _strip_timing(first) == _strip_timing(second)


def test_filters_by_category_and_case_and_rejects_unknown(tmp_path: Path) -> None:
    dataset = load_dataset()
    settings = _settings(tmp_path)

    by_category = run_benchmark(dataset, settings=settings, categories=["test"])
    expected_count = dataset.category_counts()["test"]
    assert by_category["dataset"]["cases_evaluated"] == expected_count
    assert list(by_category["by_category"]) == ["test"]
    assert len(by_category["outcomes"]) == expected_count

    single = run_benchmark(dataset, settings=settings, case_ids=["DEP-01"])
    assert [o["case_id"] for o in single["outcomes"]] == ["DEP-01"]
    assert single["dataset"]["cases_evaluated"] == 1

    intersection = run_benchmark(
        dataset, settings=settings, categories=["test"], case_ids=["TEST-02"]
    )
    assert [o["case_id"] for o in intersection["outcomes"]] == ["TEST-02"]

    with pytest.raises(BenchmarkError, match="unknown category filter"):
        run_benchmark(dataset, settings=settings, categories=["nope"])
    with pytest.raises(BenchmarkError, match="unknown case id"):
        run_benchmark(dataset, settings=settings, case_ids=["NOPE-1"])
    with pytest.raises(BenchmarkError, match="no benchmark cases selected"):
        run_benchmark(
            dataset, settings=settings, categories=["test"], case_ids=["DEP-01"]
        )


# --------------------------------------------------------------------------- #
# Real collector over the synthetic transport
# --------------------------------------------------------------------------- #


def test_collect_case_uses_real_collector_and_tracks_distractor_evidence(
    tmp_path: Path,
) -> None:
    dataset = load_dataset()
    case = next(c for c in dataset.cases if c.id == "DEP-01")
    collection = collect_case(case)
    assert collection.repository == SYNTHETIC_REPO
    assert collection.collection_issues == ()

    by_type: dict[str, list[Any]] = {}
    for record in collection.catalog.records:
        by_type.setdefault(record.source_type, []).append(record)
    assert {"github_run", "github_job", "github_log", "github_commit",
            "github_diff", "github_history"} <= set(by_type)
    log_record = by_type["github_log"][0]
    assert log_record.collection_status == "ok"
    content = collection.catalog.content_for(log_record.evidence_id) or ""
    assert "ResolutionImpossible" in content
    diff_paths = {record.file_path for record in by_type["github_diff"]}
    assert diff_paths == {"requirements.txt", "README.md", "CHANGELOG.md"}
    assert by_type["github_diff"][0].commit_sha is not None

    results = run_benchmark(dataset, settings=_settings(tmp_path), case_ids=["DEP-01"])
    outcome = results["outcomes"][0]
    assert outcome["evidence_total"] == len(collection.catalog)
    assert outcome["evidence_relevant"] == len(collection.catalog) - 2
    assert outcome["commit_localized"] is True
    assert outcome["classification_correct"] is True
    assert outcome["root_cause_correct"] is False
    assert results["metrics"]["evidence_precision"] == pytest.approx(
        (len(collection.catalog) - 2) / len(collection.catalog), abs=1e-4
    )


def test_collect_case_records_missing_log_statuses_and_issues() -> None:
    dataset = load_dataset()
    expected = {
        "INC-01": "expired",
        "INC-02": "missing",
        "INC-03": "permission_denied",
    }
    for case_id, status in expected.items():
        case = next(c for c in dataset.cases if c.id == case_id)
        collection = collect_case(case)
        assert collection.repository == SYNTHETIC_REPO
        logs = [
            record
            for record in collection.catalog.records
            if record.source_type == "github_log"
        ]
        assert len(logs) == 1
        assert logs[0].collection_status == status
        assert collection.collection_issues
        assert any("unavailable" in issue for issue in collection.collection_issues)
        assert not any(
            record.source_type == "github_diff"
            for record in collection.catalog.records
        )


@pytest.mark.parametrize(
    ("case_id", "job_names", "conclusions", "failed_names", "log_count", "category"),
    [
        (
            "MULTI-01",
            ["build", "deploy"],
            ["failure", "skipped"],
            ["build"],
            1,
            "build",
        ),
        (
            "MULTI-02",
            ["test (3.11)", "test (3.12)"],
            ["failure", "success"],
            ["test (3.11)"],
            1,
            "test",
        ),
        (
            "MULTI-03",
            ["install (ubuntu-latest, 3.11)", "install (ubuntu-latest, 3.12)"],
            ["failure", "failure"],
            ["install (ubuntu-latest, 3.11)", "install (ubuntu-latest, 3.12)"],
            2,
            "dependency",
        ),
        (
            "MULTI-04",
            ["build", "package"],
            ["failure", "failure"],
            ["build", "package"],
            2,
            "build",
        ),
        (
            "MULTI-05",
            ["test (ubuntu-latest, 3.12)", "test (windows-latest, 3.12)"],
            ["failure", "timed_out"],
            ["test (ubuntu-latest, 3.12)", "test (windows-latest, 3.12)"],
            2,
            "test",
        ),
        (
            "MULTI-06",
            ["integration (shard 1)", "integration (shard 2)"],
            ["failure", "success"],
            ["integration (shard 1)"],
            1,
            "flaky_network",
        ),
    ],
)
def test_collect_case_handles_multi_job_and_matrix_runs(
    case_id: str,
    job_names: list[str],
    conclusions: list[str],
    failed_names: list[str],
    log_count: int,
    category: str,
) -> None:
    dataset = load_dataset()
    case = next(c for c in dataset.cases if c.id == case_id)
    collection = collect_case(case)
    assert collection.repository == SYNTHETIC_REPO
    assert collection.collection_issues == ()

    job_records = [
        record for record in collection.catalog.records if record.source_type == "github_job"
    ]
    parsed_jobs = [
        json.loads(collection.catalog.content_for(record.evidence_id) or "{}")
        for record in job_records
    ]
    assert [job["name"] for job in parsed_jobs] == job_names
    assert [job["conclusion"] for job in parsed_jobs] == conclusions

    log_records = [
        record for record in collection.catalog.records if record.source_type == "github_log"
    ]
    assert len(log_records) == log_count
    assert all(record.collection_status in ("ok", "truncated") for record in log_records)
    assert sorted(record.provenance["job"] for record in log_records) == sorted(failed_names)
    assert [job["name"] for job in collection.workflow["failed_jobs"]] == failed_names

    failed_ids = collection.refs["failed_job_ids"]
    assert len(failed_ids) == len(failed_names)
    for record in log_records:
        assert any(record.source_id.endswith(f"/job/{job_id}") for job_id in failed_ids)
    for record in job_records:
        job = json.loads(collection.catalog.content_for(record.evidence_id) or "{}")
        if job["conclusion"] not in ("failure", "timed_out", "startup_failure"):
            assert not any(
                log.source_id.endswith(f"/job/{job['id']}") for log in log_records
            )

    classification = classify_from_catalog(collection.catalog)
    assert classification.category == category


def test_collect_case_records_missing_extra_failed_job_log() -> None:
    data = _dataset_dict()
    case = next(c for c in data["cases"] if c["id"] == "SAMPLE-01")
    case["additional_jobs"] = [
        {
            "name": "deploy",
            "conclusion": "startup_failure",
            "evidence_status": "missing",
        }
    ]
    dataset = parse_dataset(data)
    collection = collect_case(dataset.cases[0])
    jobs = [
        record for record in collection.catalog.records if record.source_type == "github_job"
    ]
    logs = [
        record for record in collection.catalog.records if record.source_type == "github_log"
    ]
    assert len(jobs) == 2
    statuses = sorted(record.collection_status for record in logs)
    assert statuses == ["missing", "ok"]
    missing = next(record for record in logs if record.collection_status == "missing")
    assert missing.provenance["job"] == "deploy"
    assert any("unavailable (missing)" in issue for issue in collection.collection_issues)


def test_incomplete_cases_abstain(tmp_path: Path) -> None:
    dataset = load_dataset()
    results = run_benchmark(
        dataset,
        settings=_settings(tmp_path),
        case_ids=["INC-01", "INC-02", "INC-03"],
    )
    metrics = results["metrics"]
    assert metrics["abstention_cases"] == 3
    assert metrics["abstention_accuracy"] == 1.0
    assert results["by_subset"]["incomplete_evidence"]["cases"] == 3
    assert results["by_subset"]["incomplete_evidence"]["root_cause_accuracy"] is None
    for outcome in results["outcomes"]:
        assert outcome["incomplete_evidence"] is True
        assert outcome["root_cause_abstention_case"] is True
        assert outcome["root_cause_correct"] is True
        assert outcome["report_status"] == "inconclusive"
        assert outcome["commit_localized"] is None
        assert outcome["total_claims"] == 0


# --------------------------------------------------------------------------- #
# Opt-in live-model mode
# --------------------------------------------------------------------------- #


class _StubLiveProvider:
    """A non-Mock provider used to exercise the opt-in live benchmark path."""

    def __init__(
        self,
        *,
        responder: Callable[[list[Message]], LLMResponse] | None = None,
        plan: list[LLMResponse] | None = None,
    ) -> None:
        self._responder = responder
        self._plan = list(plan or [])
        self.calls: list[list[Message]] = []

    def complete(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        *,
        max_tokens: int = 2048,
        timeout_s: float = 60.0,
    ) -> LLMResponse:
        self.calls.append(list(messages))
        if self._plan:
            return self._plan.pop(0)
        assert self._responder is not None
        return self._responder(messages)


def _draft_response(messages: list[Message]) -> LLMResponse:
    match = _LOG_EVIDENCE_RE.search(messages[1].content or "")
    if match is None:
        draft: dict[str, Any] = {
            "summary": (
                "No usable failure log was collected, so the failure cannot be determined."
            ),
            "claims": [],
            "hypotheses": [],
            "missing_information": ["The failed job log was unavailable."],
            "recommended_next_steps": [{"step": "Re-run the job to capture logs."}],
        }
        return final_response(json.dumps(draft))
    evidence_id = match.group(1)
    draft = {
        "summary": (
            "The dependency install failed while resolving libfoo 2.0.0 with libbar 0.9.0."
        ),
        "claims": [
            {
                "statement": (
                    "pip reports ResolutionImpossible while resolving libfoo with libbar."
                ),
                "claim_type": "observation",
                "evidence_ids": [evidence_id],
                "confidence": 0.8,
            }
        ],
        "hypotheses": [
            {
                "statement": "libfoo 2.0.0 conflicts with the libbar 0.9.0 pin.",
                "kind": "root_cause",
                "evidence_ids": [evidence_id],
                "claim_ids": ["CL-01"],
                "explanation": "The dependency resolver reports a conflicting pin.",
                "confidence": 0.75,
            }
        ],
        "recommended_next_steps": [
            {"step": "Align the libfoo and libbar pins.", "evidence_ids": [evidence_id]}
        ],
    }
    return final_response(json.dumps(draft))


def test_live_benchmark_refuses_missing_and_mock_providers(tmp_path: Path) -> None:
    dataset = load_dataset()
    settings = _settings(tmp_path, provider="anthropic", model="claude-sonnet-4-5")
    with pytest.raises(BenchmarkError, match="requires a configured model provider"):
        run_benchmark(dataset, live=True, settings=settings, case_ids=["DEP-01"])
    mock = MockProvider([])
    with pytest.raises(BenchmarkError, match="refuses mock/replay providers"):
        run_benchmark(
            dataset,
            live=True,
            provider=mock,
            settings=settings,
            case_ids=["DEP-01"],
        )


def test_live_benchmark_scores_custom_provider_and_labels_mode(tmp_path: Path) -> None:
    dataset = load_dataset()
    settings = _settings(tmp_path, provider="anthropic", model="claude-sonnet-4-5")
    provider = _StubLiveProvider(responder=_draft_response)
    results = run_benchmark(
        dataset,
        live=True,
        provider=provider,
        settings=settings,
        case_ids=["DEP-01", "INC-05"],
    )
    assert results["mode"] == "live_model"
    assert results["live_model"] is True
    assert results["provider"] == "anthropic"
    assert results["model"] == "claude-sonnet-4-5"
    assert results["dataset"]["synthetic"] is True
    assert results["dataset"]["cases_evaluated"] == 2
    assert "non-deterministic" in results["note"]
    assert "not evidence of accuracy on real repositories" in results["note"]

    metrics = results["metrics"]
    assert metrics["cases"] == 2
    assert metrics["classification_accuracy"] == 1.0
    assert metrics["root_cause_cases"] == 1
    assert metrics["root_cause_accuracy"] == 1.0
    assert metrics["commit_localization_cases"] == 1
    assert metrics["commit_localization_accuracy"] == 1.0
    assert metrics["no_change_cases"] == 0
    assert metrics["no_change_false_attribution_rate"] is None
    assert metrics["claim_counts"] == {
        "total": 1,
        "verified": 1,
        "partially_supported": 0,
        "unsupported": 0,
        "inconclusive": 0,
        "causal": 0,
    }
    assert metrics["unsupported_claim_rate"] == 0.0
    assert metrics["inconclusive_rate"] == 0.5
    assert metrics["abstention_cases"] == 1
    assert metrics["abstention_accuracy"] == 1.0
    assert metrics["tool_execution_failures"] == 0
    assert metrics["cases_with_tool_errors"] == 0
    assert metrics["cost_per_investigation_usd"] > 0.0
    assert metrics["total_cost_usd"] == pytest.approx(
        metrics["cost_per_investigation_usd"] * 2, rel=1e-3
    )

    outcomes = {outcome["case_id"]: outcome for outcome in results["outcomes"]}
    usable = outcomes["DEP-01"]
    assert usable["classification_correct"] is True
    assert usable["root_cause_correct"] is True
    assert usable["root_cause_abstention_case"] is False
    assert usable["commit_localized"] is True
    assert usable["expected_change"] is True
    assert usable["change_attributed"] is False
    assert usable["report_status"] == "investigated"
    assert usable["result_status"] == "ok"
    assert usable["terminal_reason"] == "ok"
    assert usable["total_claims"] == 1
    assert usable["verified_claims"] == 1
    assert usable["transcript_mode"] == "live_model"
    assert usable["model_called"] is True
    assert usable["cost_usd"] > 0.0

    incomplete = outcomes["INC-05"]
    assert incomplete["incomplete_evidence"] is True
    assert incomplete["root_cause_abstention_case"] is True
    assert incomplete["root_cause_correct"] is True
    assert incomplete["report_status"] == "inconclusive"
    assert incomplete["commit_localized"] is None
    assert incomplete["total_claims"] == 0
    assert incomplete["model_called"] is True

    assert results["by_subset"]["usable_evidence"]["root_cause_accuracy"] == 1.0
    assert results["by_subset"]["usable_evidence"]["inconclusive_rate"] == 0.0
    assert results["by_subset"]["incomplete_evidence"]["root_cause_accuracy"] is None
    assert results["by_subset"]["incomplete_evidence"]["inconclusive_rate"] == 1.0
    assert results["by_subset"]["no_change"]["cases"] == 0

    text = format_benchmark_text(results)
    assert "Mode: live_model (provider=anthropic model=claude-sonnet-4-5)" in text
    assert "opt-in and non-deterministic" in text


def _attribution_responder(messages: list[Message]) -> LLMResponse:
    prompt = messages[1].content or ""
    match = _LOG_EVIDENCE_RE.search(prompt)
    assert match is not None
    log_id = match.group(1)
    if "packages.acme.internal" in prompt:
        diff_match = _DIFF_EVIDENCE_RE.search(prompt)
        assert diff_match is not None
        draft: dict[str, Any] = {
            "summary": (
                "The DNS lookup for packages.acme.internal failed; a recent README "
                "change is blamed as the cause."
            ),
            "claims": [
                {
                    "statement": (
                        "The build log reports that packages.acme.internal could not "
                        "be resolved."
                    ),
                    "claim_type": "observation",
                    "evidence_ids": [log_id],
                    "confidence": 0.8,
                }
            ],
            "hypotheses": [
                {
                    "statement": "The README change caused the DNS failure.",
                    "kind": "root_cause",
                    "evidence_ids": [diff_match.group(1)],
                    "claim_ids": ["CL-01"],
                    "explanation": (
                        "The README diff exists in the same commit as the DNS failure."
                    ),
                    "confidence": 0.6,
                }
            ],
            "recommended_next_steps": [
                {"step": "Revert the README change.", "evidence_ids": [diff_match.group(1)]}
            ],
        }
    else:
        draft = {
            "summary": (
                "The integration run lost its database connection, which looks like a "
                "transient network reset rather than a code change."
            ),
            "claims": [
                {
                    "statement": "The log reports that the database connection was reset.",
                    "claim_type": "observation",
                    "evidence_ids": [log_id],
                    "confidence": 0.8,
                }
            ],
            "hypotheses": [],
            "recommended_next_steps": [{"step": "Re-run the integration suite."}],
        }
    return final_response(json.dumps(draft))


def test_live_benchmark_measures_no_change_false_attribution(tmp_path: Path) -> None:
    dataset = load_dataset()
    settings = _settings(tmp_path, provider="anthropic", model="claude-sonnet-4-5")
    provider = _StubLiveProvider(responder=_attribution_responder)
    results = run_benchmark(
        dataset,
        live=True,
        provider=provider,
        settings=settings,
        case_ids=["NET-01", "NET-02"],
    )
    metrics = results["metrics"]
    assert metrics["cases"] == 2
    assert metrics["classification_accuracy"] == 1.0
    assert metrics["commit_localization_cases"] == 0
    assert metrics["commit_localization_accuracy"] is None
    assert metrics["no_change_cases"] == 2
    assert metrics["no_change_false_attribution_rate"] == 0.5

    outcomes = {outcome["case_id"]: outcome for outcome in results["outcomes"]}
    blamed = outcomes["NET-01"]
    assert blamed["expected_change"] is False
    assert blamed["commit_localized"] is None
    assert blamed["change_attributed"] is True
    not_blamed = outcomes["NET-02"]
    assert not_blamed["expected_change"] is False
    assert not_blamed["commit_localized"] is None
    assert not_blamed["change_attributed"] is False

    assert results["by_subset"]["no_change"]["cases"] == 2
    assert results["by_subset"]["no_change"]["root_cause_cases"] == 2
    assert results["by_subset"]["no_change"]["root_cause_accuracy"] == 0.0


def test_live_benchmark_counts_tool_execution_failures(tmp_path: Path) -> None:
    dataset = load_dataset()
    settings = _settings(tmp_path, provider="anthropic", model="claude-sonnet-4-5")
    provider = _StubLiveProvider(
        responder=_draft_response,
        plan=[tool_call_response("read_file", {"path": "../../etc/passwd"})],
    )
    results = run_benchmark(
        dataset,
        live=True,
        provider=provider,
        settings=settings,
        case_ids=["DEP-01"],
    )
    metrics = results["metrics"]
    assert len(provider.calls) == 2
    assert metrics["tool_execution_failures"] == 1
    assert metrics["cases_with_tool_errors"] == 1
    outcome = results["outcomes"][0]
    assert outcome["tool_errors"] == 1
    assert outcome["root_cause_correct"] is True
    assert outcome["report_status"] == "investigated"
