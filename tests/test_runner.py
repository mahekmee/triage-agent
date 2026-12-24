"""Benchmark scorecard tests: metrics and the memory-precision dimension."""

from __future__ import annotations

import pytest
from evals.runner import _percentile, scorecard_totals


def test_percentile_handles_small_samples() -> None:
    assert _percentile([], 0.95) == 0.0
    assert _percentile([6], 0.95) == 6
    assert _percentile([1, 2, 100], 0.5) == 2
    assert _percentile([1, 2, 100], 0.95) == pytest.approx(90.2)


def test_eval_scorecard_reports_cost_tokens_steps_and_memory() -> None:
    from evals.runner import run_all

    scores = run_all()
    totals = scorecard_totals(scores)
    assert totals["cases"] == 3
    assert totals["passed"] == 3
    assert totals["memory_ok"] == 3
    assert totals["steps_p50"] == 6
    assert totals["steps_p95"] == 6
    assert totals["input_tokens"] > 0
    assert totals["output_tokens"] > 0
    assert totals["wall_ms"] >= 0
    assert all(score.input_tokens > 0 and score.output_tokens > 0 for score in scores)
    assert all(score.memory_ok for score in scores)
