"""Deterministic failure classification tests."""

from __future__ import annotations

import pytest

from cairn.classification import (
    CATEGORIES,
    classify_failure,
    classify_from_catalog,
)
from cairn.evidence import EvidenceCatalog

SAMPLES: dict[str, str] = {
    "dependency": (
        "Collecting requests\n"
        "ERROR: Could not find a version that satisfies the requirement foo==9.9\n"
        "ERROR: No matching distribution found for foo==9.9\n"
    ),
    "dependency_npm": (
        "npm error code ERESOLVE\n"
        "npm error ERESOLVE unable to resolve dependency tree\n"
    ),
    "dependency_python": "ModuleNotFoundError: No module named 'yaml'\nImportError: bad\n",
    "test": (
        "tests/test_ingest.py::test_write_segment FAILED\n"
        "FAILED tests/test_ingest.py::test_write_segment - AssertionError\n"
        "=========================== short test summary info ============================\n"
        "1 failed in 0.42s\n"
    ),
    "type_check": (
        "src/app.py:12: error: Incompatible types in assignment "
        "[assignment]\nFound 1 error in 1 file (checked 3 source files)\n"
    ),
    "type_check_ts": "src/index.ts(4,5): error TS2322: Type 'string' is not assignable.\n",
    "build": (
        "error: could not compile `engine` (lib) due to previous error\n"
        "error[E0308]: mismatched types\n"
    ),
    "build_java": "[ERROR] BUILD FAILURE\n[ERROR] Compilation failed\n",
    "docker_environment": (
        "ERROR: failed to solve: process \"/bin/sh -c pip install\" did not complete\n"
        "write /var/lib/docker/tmp: no space left on device\n"
    ),
    "deployment_config": (
        "error: unable to recognize \"deploy.yaml\": Missing required secret DATABASE_URL\n"
        "Error: release upgrade failed\n"
    ),
    "static_analysis": (
        "SARIF report: report.sarif\n"
        "tool: Ruff 0.8.4\n"
        "schema version: 2.1.0\n"
        "runs: 1\n"
        "results: 2, errors: 1, warnings: 1, notes: 0, none: 0\n"
        "1. [warning] F401 at src/app.py:3:1\n"
        "2. [error] F821 at src/app.py:12:5\n"
    ),
}

EXPECTED: dict[str, str] = {
    "dependency": "dependency",
    "dependency_npm": "dependency",
    "dependency_python": "dependency",
    "test": "test",
    "type_check": "type_check",
    "type_check_ts": "type_check",
    "build": "build",
    "build_java": "build",
    "docker_environment": "docker_environment",
    "deployment_config": "deployment_config",
    "static_analysis": "static_analysis",
}


@pytest.mark.parametrize(("name", "category"), sorted(EXPECTED.items()))
def test_rule_table_classifies_each_category(name: str, category: str) -> None:
    result = classify_failure(SAMPLES[name])
    assert result.category == category, (name, result.category, result.matched_signals)
    assert result.confidence >= 0.45
    assert result.matched_signals
    assert all(signal.startswith(category) for signal in result.matched_signals)
    assert result.explanation


def test_every_category_is_covered_by_samples() -> None:
    assert set(EXPECTED.values()) == set(CATEGORIES)


def test_unknown_when_no_signature_matches() -> None:
    result = classify_failure("All systems nominal.\nEverything looks fine.\n")
    assert result.category == "unknown"
    assert result.confidence == 0.0
    assert result.matched_signals == []
    assert result.secondary_categories == []


def test_generic_word_alone_is_below_threshold() -> None:
    # "pytest" alone (weight 1) is not enough to classify as a test failure.
    result = classify_failure("collecting pytest plugins\n")
    assert result.category == "unknown"


def test_tie_break_is_stable_and_reports_secondary_categories() -> None:
    # "FAILED tests/test_a.py" (test=3+1) vs "no space left on device" (docker=3).
    text = "FAILED tests/test_a.py::test_x - OSError\nno space left on device\n"
    first = classify_failure(text, evidence_ids=["ev_aaaaaaaaaaaa"])
    second = classify_failure(text, evidence_ids=["ev_aaaaaaaaaaaa"])
    assert first == second
    assert first.category == "test"
    assert "docker_environment" in first.secondary_categories
    assert first.evidence_ids == ["ev_aaaaaaaaaaaa"]


def test_non_string_input_is_handled() -> None:
    result = classify_failure(None)  # type: ignore[arg-type]
    assert result.category == "unknown"


def test_classify_from_catalog_uses_only_usable_failure_logs() -> None:
    catalog = EvidenceCatalog()
    expired = catalog.add(
        source_type="github_log",
        source_id="run/1/job/2",
        content=None,
        collection_status="expired",
    )
    result = classify_from_catalog(catalog)
    assert result.category == "unknown"
    assert result.evidence_ids == []
    assert "No usable failure log evidence" in result.explanation
    assert not catalog.has(expired.evidence_id) or expired.collection_status == "expired"

    ok = catalog.add(
        source_type="local_log",
        source_id="local-log/failure.log",
        content=SAMPLES["docker_environment"],
    )
    result = classify_from_catalog(catalog)
    assert result.category == "docker_environment"
    assert result.evidence_ids == [ok.evidence_id]


def test_classify_from_catalog_includes_tool_query_logs() -> None:
    catalog = EvidenceCatalog()
    catalog.add(
        source_type="tool",
        source_id="tool/read_file/abc123",
        content="ERESOLVE unable to resolve dependency tree inside a readme",
    )
    # A generic tool result is not failure evidence; only query_logs counts.
    assert classify_from_catalog(catalog).category == "unknown"

    other = EvidenceCatalog()
    tool = other.add(
        source_type="tool",
        source_id="tool/query_logs/abc123",
        content="ERROR pnpm install: ERESOLVE unable to resolve dependency tree",
    )
    result = classify_from_catalog(other)
    assert result.category == "dependency"
    assert result.evidence_ids == [tool.evidence_id]
