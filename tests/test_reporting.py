"""Structured report tests: verification, assembly, Markdown, round-trip."""

from __future__ import annotations

import json

from cairn.claims import verify_claims
from cairn.classification import classify_from_catalog
from cairn.collection import CollectionResult
from cairn.evidence import EvidenceCatalog
from cairn.reporting import (
    DraftReport,
    ExecutionMetadata,
    InvestigationReport,
    build_report,
    format_report_markdown,
    parse_draft,
    validate_draft_refs,
    verify_hypotheses,
)

SHA = "4fd97a5d6db7508393d68da8b9da757e7249acf5"
LOG = (
    "tests/test_ingest.py::test_write_segment FAILED\n"
    "FAILED tests/test_ingest.py::test_write_segment - OSError: no space left on device\n"
    "ERROR failed to write /data/segments/000123.seg: no space left on device\n"
)
DIFF = (
    "diff --git a/src/ingest/config.py b/src/ingest/config.py\n"
     "@@ -1,1 +1,1 @@\n"
    "-LOG_DIR = '/data/logs'\n"
    "+LOG_DIR = '/data/ingest/logs'\n"
)


def _collection(*, with_log: bool = True) -> tuple[CollectionResult, dict[str, str]]:
    catalog = EvidenceCatalog()
    ids: dict[str, str] = {}
    if with_log:
        ids["log"] = catalog.add(
            source_type="local_log",
            source_id="local-log/failure.log",
            content=LOG,
            timestamp="2026-10-17T02:16:05Z",
            repository="acme/app",
            commit_sha=SHA,
        ).evidence_id
    ids["missing"] = catalog.add(
        source_type="github_log",
        source_id="acme/app/run/1/job/2",
        content=None,
        collection_status="expired",
        timestamp="2026-10-17T02:19:00Z",
        repository="acme/app",
        commit_sha=SHA,
        provenance={"reason": "410 Gone", "job": "test (3.12)"},
    ).evidence_id
    ids["diff"] = catalog.add(
        source_type="github_diff",
        source_id="acme/app/commit/4fd97a5/file/0",
        content=DIFF,
        timestamp="2026-10-16T12:00:00Z",
        repository="acme/app",
        commit_sha=SHA,
        file_path="src/ingest/config.py",
    ).evidence_id
    collection = CollectionResult(
        catalog=catalog,
        source="github_actions" if not with_log else "local",
        task="Investigate the failure.",
        repository="acme/app",
        commit_sha=SHA,
        incident_time="2026-10-17T02:20:00Z",
        collection_issues=("logs for job 2 unavailable (expired): gone",),
        workflow={
            "provider": "github_actions",
            "repository": "acme/app",
            "run_id": 123456,
            "run_attempt": 2,
            "workflow_name": "ci",
            "conclusion": "failure",
            "head_sha": SHA,
            "failed_jobs": [
                {"id": 2, "name": "test (3.12)", "conclusion": "failure",
                 "completed_at": "2026-10-17T02:19:00Z"}
            ],
            "associated_pull_requests": [42],
        },
    )
    return collection, ids


def _execution(**overrides) -> ExecutionMetadata:
    data = {
        "cairn_version": "test",
        "transcript_mode": "replay",
        "live_model": False,
        "provider": "replay",
        "model": "scripted",
    }
    data.update(overrides)
    return ExecutionMetadata(**data)


def _draft(ids: dict[str, str]) -> DraftReport:
    return DraftReport.model_validate(
        {
            "summary": "The job ran out of disk space. <script>alert(1)</script>",
            "claims": [
                {
                    "statement": "The job failed with no space left on device.",
                    "claim_type": "observation",
                    "evidence_ids": [ids["log"]],
                    "quotes": ["no space left on device"],
                    "confidence": 0.9,
                    "explanation": "The pytest output reports ENOSPC.",
                },
                {
                    "statement": "The LOG_DIR change caused the disk to fill.",
                    "claim_type": "causal",
                    "evidence_ids": [ids["log"], ids["diff"]],
                    "quotes": ["no space left on device", "LOG_DIR = '/data/ingest/logs'"],
                    "confidence": 0.9,
                    "explanation": "The change moved logs under /data.",
                    "remaining_uncertainty": "No proof the log growth came from this change.",
                },
            ],
            "hypotheses": [
                {
                    "statement": "The LOG_DIR change exhausted the data volume.",
                    "kind": "root_cause",
                    "evidence_ids": [ids["log"], ids["diff"]],
                    "claim_ids": ["CL-01", "CL-02"],
                    "explanation": "Likely link.",
                    "falsification_test": "Check disk usage before and after the change.",
                    "confidence": 0.9,
                },
                {
                    "statement": "An unrelated runner outage caused the failure.",
                    "kind": "alternative",
                    "claim_ids": [],
                    "evidence_ids": [ids["missing"]],
                    "confidence": 0.4,
                },
            ],
            "alternative_explanations": ["A shared runner disk was already full."],
            "missing_information": ["Disk usage history for /data."],
            "recommended_next_steps": [
                {
                    "step": "Inspect disk usage metrics for /data around 02:16Z.",
                    "rationale": "Tests whether the change filled the volume.",
                    "evidence_ids": [ids["log"], ids["diff"]],
                }
            ],
        }
    )


def test_parse_draft_accepts_fenced_json_and_reports_schema_errors() -> None:
    text = "Here is the draft:\n```json\n" + json.dumps({"summary": "A summary."}) + "\n```"
    draft, error = parse_draft(text)
    assert draft is not None and error is None
    assert draft.summary == "A summary."
    assert draft.claims == []

    bad, error = parse_draft('{"summary": "ok", "claims": [{"statement": "x"}]}')
    assert bad is None and error is not None and "schema validation failed" in error
    bad, error = parse_draft("not json at all")
    assert bad is None and "could not parse JSON" in (error or "")


def test_draft_rejects_model_supplied_status_fields() -> None:
    bad, error = parse_draft(
        json.dumps(
            {
                "summary": "summary text",
                "claims": [
                    {
                        "statement": "claim",
                        "evidence_ids": ["ev_000000000000"],
                        "confidence": 0.5,
                        "verification_status": "verified",
                    }
                ],
            }
        )
    )
    assert bad is None and error is not None


def test_validate_draft_refs_flags_unknown_evidence_and_claims() -> None:
    collection, ids = _collection()
    draft = DraftReport.model_validate(
        {
            "summary": "summary",
            "claims": [
                {
                    "statement": "a claim",
                    "evidence_ids": ["ev_ffffffffffff"],
                    "confidence": 0.5,
                }
            ],
            "hypotheses": [
                {
                    "statement": "a hypothesis statement",
                    "evidence_ids": ["ev_eeeeeeeeeeee"],
                    "claim_ids": ["CL-09"],
                    "confidence": 0.4,
                }
            ],
            "recommended_next_steps": [
                {"step": "do a thing", "evidence_ids": ["ev_dddddddddddd"]}
            ],
        }
    )
    errors = validate_draft_refs(draft, collection.catalog)
    joined = "\n".join(errors)
    assert "unknown evidence ID 'ev_ffffffffffff'" in joined
    assert "unknown evidence ID 'ev_eeeeeeeeeeee'" in joined
    assert "unknown claim ID 'CL-09'" in joined
    assert "unknown evidence ID 'ev_dddddddddddd'" in joined

    valid = _draft(ids)
    assert validate_draft_refs(valid, collection.catalog) == []


def test_verify_hypotheses_derives_status_and_never_establishes_cause() -> None:
    collection, ids = _collection()
    draft = _draft(ids)
    claims = verify_claims(
        draft.claims, collection.catalog, incident_time=collection.incident_time
    )
    hypotheses = verify_hypotheses(draft.hypotheses, claims, collection.catalog)
    assert [h.hypothesis_id for h in hypotheses] == ["H-01", "H-02"]
    main = hypotheses[0]
    assert main.status == "supported_by_correlation_only"
    assert main.is_established is False
    assert main.confidence <= 0.55
    assert "not established" in main.explanation or "not promoted" in main.explanation
    # the alternative cites only expired evidence and no claims
    alt = hypotheses[1]
    assert alt.status == "unsupported"
    assert alt.confidence == 0.0
    assert alt.evidence_ids == [ids["missing"]]

    # An observation-only hypothesis is supported by evidence but still not a root cause.
    obs = DraftReport.model_validate(
        {
            "summary": "observed",
            "claims": [
                {
                    "statement": "The job failed with no space left on device.",
                    "claim_type": "observation",
                    "evidence_ids": [ids["log"]],
                    "quotes": ["no space left on device"],
                    "confidence": 0.9,
                }
            ],
            "hypotheses": [
                {
                    "statement": "The job ran out of disk space.",
                    "claim_ids": ["CL-01"],
                    "confidence": 0.95,
                }
            ],
        }
    )
    obs_claims = verify_claims(
        obs.claims, collection.catalog, incident_time=collection.incident_time
    )
    obs_hyp = verify_hypotheses(obs.hypotheses, obs_claims, collection.catalog)[0]
    assert obs_hyp.status == "supported_by_evidence"
    assert obs_hyp.confidence <= 0.8
    assert obs_hyp.is_established is False


def test_build_report_separates_verified_claims_from_hypotheses() -> None:
    collection, ids = _collection()
    draft = _draft(ids)
    claims = verify_claims(
        draft.claims, collection.catalog, incident_time=collection.incident_time
    )
    hypotheses = verify_hypotheses(draft.hypotheses, claims, collection.catalog)
    report = build_report(
        collection=collection,
        classification=classify_from_catalog(collection.catalog),
        claims=claims,
        hypotheses=hypotheses,
        draft=draft,
        execution=_execution(),
        terminal_reason="ok",
    )

    assert isinstance(report, InvestigationReport)
    assert report.investigation_status == "investigated"
    assert report.summary.established_root_cause is None
    assert report.summary.root_cause_established is False
    assert report.summary.failure_category == "test"
    assert report.summary.repository == "acme/app"
    assert report.summary.confidence <= 0.9

    by_id = {claim.claim_id: claim for claim in report.verification.claims}
    assert by_id["CL-01"].verification_status == "verified"
    assert by_id["CL-02"].verification_status == "partially_supported"
    assert by_id["CL-02"].causal_support == "correlated_only"
    assert by_id["CL-02"].confidence <= 0.55
    assert report.verification.summary == {
        "verified": 1,
        "partially_supported": 1,
        "unsupported": 0,
        "inconclusive": 0,
    }
    assert report.verification.causal_claims == 1
    assert report.verification.rules

    assert [item.hypothesis_id for item in report.hypotheses] == ["H-01", "H-02"]
    assert report.hypotheses[0].status == "supported_by_correlation_only"
    assert report.hypotheses[0].is_established is False
    assert all(item.is_established is False for item in report.hypotheses)

    # Sections are populated from the catalog.
    assert {log.evidence_id for log in report.relevant_logs} == {
        ids["log"], ids["missing"]
    }
    missing_log = next(log for log in report.relevant_logs if log.evidence_id == ids["missing"])
    assert missing_log.collection_status == "expired"
    assert missing_log.excerpt is None
    assert missing_log.note and "410 Gone" in missing_log.note
    assert [change.evidence_id for change in report.relevant_code_changes] == [ids["diff"]]

    refs = {item.evidence_id: item.referenced_by for item in report.supporting_evidence}
    assert set(refs) == {ids["log"], ids["missing"], ids["diff"]}
    assert "CL-01" in refs[ids["log"]] and "H-01" in refs[ids["log"]]
    assert refs[ids["diff"]] == ["CL-02", "H-01"]

    missing_text = " ".join(item.detail for item in report.missing_information)
    assert "logs for job 2 unavailable" in missing_text
    assert "expired" in missing_text
    assert "Disk usage history for /data." in missing_text
    assert "No proof the log growth" in missing_text

    assert report.alternative_explanations == ["A shared runner disk was already full."]
    assert report.next_investigation_steps[0].step.startswith("Inspect disk usage")
    assert report.workflow.run_id == 123456
    assert report.workflow.failed_jobs[0].name == "test (3.12)"
    assert report.workflow.associated_pull_requests == [42]

    # Stable JSON round-trip.
    payload = report.to_json()
    assert payload == report.to_json()
    reparsed = InvestigationReport.model_validate_json(payload)
    assert reparsed == report
    assert json.loads(payload)["summary"]["established_root_cause"] is None

    markdown = report.to_markdown()
    for heading in (
        "## 1. Incident summary",
        "## 2. Workflow information",
        "## 3. Failure classification",
        "## 4. Relevant logs",
        "## 5. Relevant code changes",
        "## 6. Hypotheses (not established root cause)",
        "## 7. Supporting evidence",
        "## 8. Claim verification results",
        "## 9. Alternative explanations",
        "## 10. Missing information",
        "## 11. Next investigation steps",
        "## 12. Execution metadata",
    ):
        assert heading in markdown
    assert "Established root cause:** not established" in markdown
    assert "[supported_by_correlation_only]" in markdown
    assert "**partially_supported**" in markdown
    assert "<script>" not in markdown
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in markdown
    assert "no space left on device" in markdown
    assert "expired" in markdown
    assert "Mode:** replay (no live model used)" in markdown
    assert format_report_markdown(report) == markdown


def test_inconclusive_when_no_usable_failure_log() -> None:
    collection, ids = _collection(with_log=False)
    draft = DraftReport.model_validate(
        {
            "summary": "Logs were expired, so the failure cannot be explained.",
            "claims": [
                {
                    "statement": "The expired log would show a disk failure.",
                    "claim_type": "observation",
                    "evidence_ids": [ids["missing"]],
                    "confidence": 0.8,
                }
            ],
            "hypotheses": [],
            "missing_information": ["Job log contents."],
            "recommended_next_steps": [
                {"step": "Re-run the job with log upload enabled.", "rationale": "Restores logs."}
            ],
        }
    )
    claims = verify_claims(
        draft.claims, collection.catalog, incident_time=collection.incident_time
    )
    assert claims[0].verification_status == "inconclusive"
    assert claims[0].confidence <= 0.25

    report = build_report(
        collection=collection,
        classification=classify_from_catalog(collection.catalog),
        claims=claims,
        hypotheses=verify_hypotheses(draft.hypotheses, claims, collection.catalog),
        draft=draft,
        execution=_execution(),
        terminal_reason="ok",
    )
    assert report.investigation_status == "inconclusive"
    assert report.summary.status == "inconclusive"
    assert report.summary.confidence <= 0.25
    assert report.failure_classification.category == "unknown"
    assert report.verification.summary["inconclusive"] == 1
    steps = " ".join(step.step for step in report.next_investigation_steps)
    assert "Re-run the job with log upload enabled." in steps
    assert "Obtain the failed job's log" in steps
    markdown = report.to_markdown()
    assert "**Status:** inconclusive" in markdown


def test_missing_draft_from_failed_investigation_is_reported_honestly() -> None:
    collection, _ids = _collection()
    report = build_report(
        collection=collection,
        classification=classify_from_catalog(collection.catalog),
        execution=_execution(
            transcript_mode="none", provider="anthropic", live_model=False
        ),
        terminal_reason="provider_error",
    )
    assert report.investigation_status == "inconclusive"
    assert report.summary.status == "inconclusive"
    assert report.verification.total_claims == 0
    assert report.hypotheses == []
    details = " ".join(item.detail for item in report.missing_information)
    assert "provider failed" in details
    assert any(
        item.source == "workflow" and "provider" in item.detail.lower()
        for item in report.missing_information
    )
    steps = " ".join(step.step for step in report.next_investigation_steps)
    assert "Re-run the investigation" in steps
    # Deterministic classification still reported.
    assert report.failure_classification.category == "test"


def test_markdown_fences_cannot_be_broken_by_backticks_in_content() -> None:
    catalog = EvidenceCatalog()
    tricky = "line one ```\n</code> injected\n````\nno space left on device\n"
    catalog.add(
        source_type="local_log",
        source_id="local-log/tricky.log",
        content=tricky,
    )
    collection = CollectionResult(
        catalog=catalog,
        source="local",
        task="Investigate.",
        repository="acme/app",
    )
    report = build_report(
        collection=collection,
        classification=classify_from_catalog(catalog),
        execution=_execution(),
        terminal_reason="deterministic_baseline",
    )
    markdown = report.to_markdown()
    # The fence surrounding the excerpt must be longer than any backtick run inside.
    assert "`````text\n" in markdown
    assert "\n`````\n" in markdown
    assert "&lt;script" not in markdown  # inside a code fence, HTML is inert


def test_investigation_report_rejects_extra_top_level_fields() -> None:
    collection, _ids = _collection()
    report = build_report(
        collection=collection,
        classification=classify_from_catalog(collection.catalog),
        execution=_execution(),
        terminal_reason="provider_error",
    )
    payload = report.to_dict()
    payload["established_root_cause"] = "Commit abc caused it"
    try:
        InvestigationReport.model_validate(payload)
    except ValueError:
        pass
    else:  # pragma: no cover
        raise AssertionError("extra top-level field was accepted")
