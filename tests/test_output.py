"""Output validation tests: the model is untrusted input."""

from __future__ import annotations

import json

from cairn.output import parse_report, retry_message

VALID = {
    "severity": "SEV2",
    "summary": "Checkout error rate spiked to 35% after the 13:58 deploy.",
    "root_cause": "Deploy v2.4.1 regressed the payments client.",
    "confidence": 0.8,
    "evidence": [
        {
            "source": "get_metric",
            "detail": "error_rate_pct 0.4 -> 35.0",
            "quote": "14:05  35.0",
        }
    ],
    "suggested_fix": "Roll back to v2.4.0.",
    "causal_change": None,
    "past_context": None,
}


def test_parses_bare_json() -> None:
    report, err = parse_report(json.dumps(VALID))
    assert err is None and report is not None
    assert report.severity == "SEV2"
    assert report.evidence[0].quote == "14:05  35.0"
    assert report.causal_change is None


def test_parses_fenced_json_with_prose() -> None:
    text = "Here is the report:\n```json\n" + json.dumps(VALID) + "\n```\nHope that helps!"
    report, err = parse_report(text)
    assert err is None and report is not None


def test_rejects_missing_evidence() -> None:
    bad = {**VALID, "evidence": []}
    report, err = parse_report(json.dumps(bad))
    assert report is None
    assert err is not None and "evidence" in err


def test_rejects_evidence_without_quote() -> None:
    bad = {**VALID, "evidence": [{"source": "get_metric", "detail": "metric rose"}]}
    report, err = parse_report(json.dumps(bad))
    assert report is None
    assert err is not None and "quote" in err


def test_rejects_bad_confidence() -> None:
    bad = {**VALID, "confidence": 1.7}
    report, err = parse_report(json.dumps(bad))
    assert report is None
    assert err is not None and "confidence" in err


def test_rejects_non_json() -> None:
    report, err = parse_report("I could not determine the cause.")
    assert report is None
    assert err is not None and "JSON" in err


def test_accepts_optional_past_context() -> None:
    report, err = parse_report(
        json.dumps({**VALID, "past_context": "Matches the 2026-11-03 disk-full incident."})
    )
    assert err is None and report is not None
    assert report.past_context == "Matches the 2026-11-03 disk-full incident."


def test_accepts_causal_change_and_rejects_missing_commit() -> None:
    change = {
        "commit": "98169d3642dc042f3b926ba9021edc80762c088b",
        "path": "src/payments/client.py",
        "symbol": "should_retry",
        "summary": "RetryPolicy.should_retry always returns True.",
    }
    report, err = parse_report(json.dumps({**VALID, "causal_change": change}))
    assert err is None and report is not None
    assert report.causal_change is not None
    assert report.causal_change.symbol == "should_retry"

    report, err = parse_report(json.dumps({**VALID, "causal_change": {"path": "src/a.py"}}))
    assert report is None
    assert err is not None and "commit" in err


def test_accepts_optional_uncertainties_and_defaults_to_empty() -> None:
    report, err = parse_report(json.dumps(VALID))
    assert err is None and report is not None
    assert report.uncertainties == []

    open_questions = [
        "Only the failed job log was inspected; other jobs were not checked.",
        "Runner disk metrics were not available in the normalized log excerpt.",
    ]
    report, err = parse_report(json.dumps({**VALID, "uncertainties": open_questions}))
    assert err is None and report is not None
    assert report.uncertainties == open_questions


def test_rejects_malformed_or_unbounded_uncertainties() -> None:
    too_many = [f"open question number {i}" for i in range(11)]
    for bad in (
        {"uncertainties": too_many},
        {"uncertainties": ["no"]},
        {"uncertainties": ["x" * 401]},
        {"uncertainties": "nothing was checked"},
    ):
        report, err = parse_report(json.dumps({**VALID, **bad}))
        assert report is None, bad
        assert err is not None and "uncertainties" in err


def test_retry_message_contains_error_and_required_shape() -> None:
    msg = retry_message("evidence.0.quote: missing")
    assert "evidence.0.quote: missing" in msg
    assert "Required shape" in msg
    assert "causal_change" in msg
