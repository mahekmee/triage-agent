"""Grounding verifier tests: no claim without a quote from a real tool."""

from __future__ import annotations

from cairn.output import IncidentReport
from cairn.verify import (
    TRANSCRIPT_VERSION,
    build_transcript,
    parse_transcript,
    verify_report,
)

SHA = "abcdef1234567890abcdef1234567890abcdef12"


def make_report(**overrides) -> IncidentReport:
    data = {
        "severity": "SEV2",
        "summary": "Ingest halted because writes to /data failed at 02:16.",
        "root_cause": "The data volume filled up and writes failed.",
        "confidence": 0.8,
        "evidence": [
            {
                "source": "query_logs",
                "detail": "segment write failed",
                "quote": "no space left on device",
            }
        ],
        "suggested_fix": "Clear old logs and verify rotation.",
        "causal_change": None,
        "past_context": None,
    }
    data.update(overrides)
    return IncidentReport.model_validate(data)


def test_grounded_report_has_no_errors() -> None:
    outputs = {"query_logs": ["failed to write: no space left on device"]}
    assert verify_report(make_report(), outputs) == []


def test_uncalled_source_is_rejected() -> None:
    errors = verify_report(make_report(), {"get_metric": ["disk_pct 99"]})
    assert any("was not called successfully" in e for e in errors)
    assert "get_metric" in errors[0]


def test_paraphrased_quote_is_rejected() -> None:
    outputs = {"query_logs": ["failed to write: no space left on device"]}
    report = make_report(
        evidence=[
            {
                "source": "query_logs",
                "detail": "disk was full",
                "quote": "the disk was totally full",
            }
        ]
    )
    errors = verify_report(report, outputs)
    assert any("not a verbatim substring" in e for e in errors)


def test_quote_must_match_the_specific_source_not_any_tool() -> None:
    outputs = {
        "query_logs": ["no space left on device"],
        "get_metric": ["disk_pct 99.6"],
    }
    report = make_report(
        evidence=[
            {"source": "get_metric", "detail": "write failed", "quote": "no space left on device"}
        ]
    )
    assert any("not a verbatim substring" in e for e in verify_report(report, outputs))


def test_matching_quote_among_multiple_calls_to_same_tool() -> None:
    outputs = {"get_metric": ["disk_pct: 88", "disk_pct: 99.6"]}
    report = make_report(
        evidence=[{"source": "get_metric", "detail": "disk full", "quote": "99.6"}]
    )
    assert verify_report(report, outputs) == []


def test_causal_change_requires_code_tool_evidence_and_output() -> None:
    outputs = {"query_logs": ["no space left on device"]}
    report = make_report(
        causal_change={
            "commit": SHA,
            "path": "src/ingest/config.py",
            "symbol": "LOG_DIR",
        }
    )
    errors = verify_report(report, outputs)
    assert any("code tool" in e for e in errors)
    assert any("requires a code tool result" in e for e in errors)


def test_causal_change_must_match_code_output_exactly() -> None:
    outputs = {
        "recent_changes": [f"commit {SHA} 2026-10-15 Move logs\n  src/ingest/config.py"],
        "show_change": [
            "diff --git a/src/ingest/config.py b/src/ingest/config.py\n"
            f"commit {SHA}\n+LOG_DIR = \"/data/ingest/logs\""
        ],
        "query_logs": ["no space left on device"],
    }
    report = make_report(
        evidence=[
            {
                "source": "query_logs",
                "detail": "segment write failed",
                "quote": "no space left on device",
            },
            {
                "source": "show_change",
                "detail": "LOG_DIR moved",
                "quote": '+LOG_DIR = "/data/ingest/logs"',
            },
        ],
        causal_change={
            "commit": SHA,
            "path": "src/ingest/config.py",
            "symbol": "LOG_DIR",
        },
    )
    assert verify_report(report, outputs) == []

    wrong_path = report.model_copy(
        update={"causal_change": report.causal_change.model_copy(update={"path": "src/other.py"})}
    )
    assert any("no code tool result contains" in e for e in verify_report(wrong_path, outputs))

    wrong_symbol = report.model_copy(
        update={"causal_change": report.causal_change.model_copy(update={"symbol": "OTHER"})}
    )
    assert any("symbol" in e for e in verify_report(wrong_symbol, outputs))


def test_causal_change_rejects_non_sha() -> None:
    outputs = {
        "recent_changes": ["commit HEAD is not a sha"],
        "query_logs": ["no space left on device"],
    }
    report = make_report(
        evidence=[
            {"source": "query_logs", "detail": "write failed", "quote": "no space left on device"},
            {"source": "recent_changes", "detail": "recent", "quote": "HEAD"},
        ],
        causal_change={"commit": "not-a-sha"},
    )
    errors = verify_report(report, outputs)
    assert any("7-40 char hex SHA" in e for e in errors)


def test_root_cause_commit_reference_must_match_causal_change() -> None:
    outputs = {
        "recent_changes": [f"commit {SHA} Move logs\n  src/ingest/config.py"],
        "query_logs": ["no space left on device"],
    }
    base_evidence = [
        {"source": "query_logs", "detail": "write failed", "quote": "no space left on device"},
        {"source": "recent_changes", "detail": "commit", "quote": SHA[:7]},
    ]
    without_change = make_report(
        root_cause=f"Commit {SHA[:7]} moved logs.",
        evidence=base_evidence,
    )
    errors = verify_report(without_change, outputs)
    assert any("causal_change does not name it" in e for e in errors)

    with_change = make_report(
        root_cause=f"Commit {SHA[:7]} moved logs.",
        evidence=base_evidence,
        causal_change={"commit": SHA, "path": "src/ingest/config.py"},
    )
    assert verify_report(with_change, outputs) == []


def test_past_context_must_cite_a_supplied_memory() -> None:
    outputs = {"query_logs": ["no space left on device"]}
    report = make_report(
        past_context="incident-2026-11-03-disk_full.md: similar log rotation failure",
    )
    assert (
        verify_report(
            report, outputs, known_memories=("incident-2026-11-03-disk_full.md",)
        )
        == []
    )
    assert any(
        "must cite an incident note" in e
        for e in verify_report(report, outputs, known_memories=("other.md",))
    )
    assert any(
        "no prior incident note was supplied" in e
        for e in verify_report(report, outputs, known_memories=())
    )


def test_transcript_roundtrip_and_validation() -> None:
    transcript = build_transcript(
        "Investigate the alert.",
        {"query_logs": ["second", "first"], "get_metric": ["99.6"]},
        ("incident-2026-11-03-disk_full.md",),
    )
    assert transcript == {
        "version": TRANSCRIPT_VERSION,
        "task": "Investigate the alert.",
        "tool_outputs": {
            "get_metric": ["99.6"],
            "query_logs": ["second", "first"],
        },
        "known_memories": ["incident-2026-11-03-disk_full.md"],
    }
    task, outputs, known = parse_transcript(transcript)
    assert task == "Investigate the alert."
    assert outputs == {"get_metric": ["99.6"], "query_logs": ["second", "first"]}
    assert known == ("incident-2026-11-03-disk_full.md",)

    bad_payloads = [
        ["not", "an", "object"],
        {"version": 2, "tool_outputs": {}},
        {"version": True, "tool_outputs": {}},
        {"version": 1, "tool_outputs": []},
        {"version": 1, "tool_outputs": {"query_logs": "not a list"}},
        {"version": 1, "tool_outputs": {"query_logs": [1]}},
        {"version": 1, "tool_outputs": {}, "task": 5},
        {"version": 1, "tool_outputs": {}, "known_memories": "x.md"},
    ]
    for payload in bad_payloads:
        try:
            parse_transcript(payload)
        except ValueError:
            pass
        else:  # pragma: no cover - assertion guard
            raise AssertionError(f"accepted malformed transcript: {payload!r}")


def test_verifier_structural_checks_are_optional_but_repo_grounded(
    repo_root, repo_shas: dict[str, str]
) -> None:
    commit = repo_shas["bad_deploy"]
    real_output = (
        f"commit {commit}\n--- a/src/payments/client.py\n+should_retry()\n"
    )
    good = make_report(
        evidence=[
            {
                "source": "query_logs",
                "detail": "write failed",
                "quote": "no space left on device",
            },
            {
                "source": "show_change",
                "detail": "should_retry changed",
                "quote": "should_retry()",
            },
        ],
        causal_change={
            "commit": commit,
            "path": "src/payments/client.py",
            "symbol": "should_retry",
        },
    )
    good_outputs = {
        "query_logs": ["no space left on device"],
        "show_change": [real_output],
    }
    assert verify_report(good, good_outputs) == []
    assert verify_report(good, good_outputs, repo=repo_root) == []

    fake_wrong_path_output = (
        f"commit {commit}\nsrc/orders/repository.py\n+pending_orders\n"
    )
    wrong_path = make_report(
        evidence=[
            {
                "source": "query_logs",
                "detail": "write failed",
                "quote": "no space left on device",
            },
            {
                "source": "show_change",
                "detail": "claimed change",
                "quote": "pending_orders",
            },
        ],
        causal_change={
            "commit": commit,
            "path": "src/orders/repository.py",
            "symbol": "pending_orders",
        },
    )
    wrong_path_outputs = {
        "query_logs": ["no space left on device"],
        "show_change": [fake_wrong_path_output],
    }
    assert verify_report(wrong_path, wrong_path_outputs) == []
    errors = verify_report(wrong_path, wrong_path_outputs, repo=repo_root)
    assert any("did not change" in e for e in errors)

    fake_wrong_symbol_output = (
        f"commit {commit}\nsrc/payments/client.py\n+LOG_DIR\n"
    )
    wrong_symbol = make_report(
        evidence=[
            {
                "source": "query_logs",
                "detail": "write failed",
                "quote": "no space left on device",
            },
            {
                "source": "show_change",
                "detail": "claimed symbol",
                "quote": "LOG_DIR",
            },
        ],
        causal_change={
            "commit": commit,
            "path": "src/payments/client.py",
            "symbol": "LOG_DIR",
        },
    )
    wrong_symbol_outputs = {
        "query_logs": ["no space left on device"],
        "show_change": [fake_wrong_symbol_output],
    }
    assert verify_report(wrong_symbol, wrong_symbol_outputs) == []
    errors = verify_report(wrong_symbol, wrong_symbol_outputs, repo=repo_root)
    assert any("token-boundary symbol" in e for e in errors)

    missing_commit = "0" * 40
    missing_output = (
        f"commit {missing_commit}\nsrc/payments/client.py\n+LOG_DIR\n"
    )
    missing_change = make_report(
        evidence=wrong_symbol.evidence,
        causal_change=wrong_symbol.causal_change.model_copy(
            update={"commit": missing_commit}
        ),
    )
    missing_outputs = dict(
        wrong_symbol_outputs, show_change=[missing_output]
    )
    assert verify_report(missing_change, missing_outputs) == []
    errors = verify_report(missing_change, missing_outputs, repo=repo_root)
    assert any("does not exist" in e for e in errors)
