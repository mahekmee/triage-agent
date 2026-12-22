"""The eval gate, as a pytest test.

This is the file that runs in CI. It fails the build if the agent stops
localizing a planted repository change correctly, or if a cassette goes stale.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from evals.runner import DATASET, run_all

PASS_THRESHOLD = 1.0  # require every golden case to pass


@pytest.fixture(scope="module")
def scores():
    return run_all(Path(__file__).resolve().parent / "cassettes")


def test_dataset_is_non_empty() -> None:
    assert DATASET, "no eval cases defined"


def test_all_cases_produce_a_grounded_report(scores) -> None:
    bad = [s.case for s in scores if s.status != "ok"]
    assert not bad, (
        f"cases failed to produce a grounded report: {bad}; "
        + "; ".join(f"{s.case}: {s.notes}" for s in scores if s.status != "ok")
    )


def test_localization_accuracy_meets_threshold(scores) -> None:
    passed = sum(s.passed for s in scores)
    rate = passed / len(scores)
    failures = [
        f"{s.case} (missing: {', '.join(s.missing) or '-'}; notes: {'; '.join(s.notes) or '-'})"
        for s in scores
        if not s.passed
    ]
    assert rate >= PASS_THRESHOLD, (
        f"accuracy {rate:.0%} below threshold {PASS_THRESHOLD:.0%}: " + ", ".join(failures)
    )


def test_no_case_blows_its_step_budget(scores) -> None:
    """A correct answer reached in 40 steps is a failure with extra cost."""
    for score in scores:
        assert score.steps <= 12, f"{score.case} used {score.steps} steps"
