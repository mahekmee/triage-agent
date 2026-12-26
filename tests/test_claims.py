"""Claim verifier tests: validity is separated from causal support."""

from __future__ import annotations

import pytest

from cairn.claims import (
    CAUSAL_CONFIDENCE_CAP,
    ClaimDraft,
    EvidenceReferenceError,
    validate_claim_refs,
    verification_summary,
    verify_claim,
    verify_claims,
)
from cairn.evidence import EvidenceCatalog

LOG = (
    "2026-10-17T02:16:05Z ERROR failed to write /data/segments/000123.seg: "
    "no space left on device\n"
)


def _catalog() -> tuple[EvidenceCatalog, dict[str, str]]:
    catalog = EvidenceCatalog()
    log = catalog.add(
        source_type="local_log",
        source_id="failure.log",
        content=LOG,
        timestamp="2026-10-17T02:16:05Z",
        commit_sha="36a61634a10e793003315e56c23712bc71860919",
    )
    diff = catalog.add(
        source_type="github_diff",
        source_id="commit/4fd97a5",
        content="diff --git a/src/ingest/config.py\n+LOG_DIR = '/data/ingest/logs'\n",
        timestamp="2026-10-16T12:00:00Z",
        file_path="src/ingest/config.py",
        commit_sha="4fd97a5d6db7508393d68da8b9da757e7249acf5",
    )
    missing = catalog.add(
        source_type="github_log",
        source_id="run/1/job/999",
        content=None,
        collection_status="expired",
        provenance={"reason": "410 Gone"},
    )
    ids = {"log": log.evidence_id, "diff": diff.evidence_id, "missing": missing.evidence_id}
    return catalog, ids


def test_observation_with_valid_evidence_and_verbatim_quote_is_verified() -> None:
    catalog, ids = _catalog()
    claim = ClaimDraft(
        statement="The job failed with no space left on device.",
        claim_type="observation",
        evidence_ids=[ids["log"]],
        quotes=["no space left on device"],
        confidence=0.9,
        explanation="seen in the pytest output",
    )
    result = verify_claim("CL-01", claim, catalog, incident_time="2026-10-17T02:20:00Z")
    assert result.verification_status == "verified"
    assert result.evidence_validity == "valid"
    assert result.source_reliability == "high"
    assert result.temporal_correlation == "not_applicable"
    assert result.causal_support == "not_claimed"
    assert result.confidence == 0.9
    assert result.quotes_checked == 1 and result.quotes_matched == 1
    assert "verbatim" in result.explanation


def test_paraphrased_quote_cannot_verify_a_claim() -> None:
    catalog, ids = _catalog()
    claim = ClaimDraft(
        statement="The disk was completely full.",
        claim_type="observation",
        evidence_ids=[ids["log"]],
        quotes=["disk was completely full"],
        confidence=0.95,
    )
    result = verify_claim("CL-01", claim, catalog)
    assert result.verification_status == "unsupported"
    assert result.confidence == 0.0
    assert result.quotes_matched == 0
    assert "none of the quoted snippets" in result.explanation


def test_unknown_evidence_id_is_rejected_not_verified() -> None:
    catalog, ids = _catalog()
    draft = {
        "statement": "A made-up proof says the disk failed.",
        "claim_type": "observation",
        "evidence_ids": ["ev_ffffffffffff"],
        "quotes": ["no space left on device"],
        "confidence": 0.9,
    }
    errors = validate_claim_refs([draft], catalog)
    assert len(errors) == 1 and "unknown evidence ID" in errors[0]
    with pytest.raises(EvidenceReferenceError):
        verify_claims([draft], catalog, require_known_refs=True)

    result = verify_claim("CL-01", ClaimDraft.model_validate(draft), catalog)
    assert result.verification_status == "unsupported"
    assert result.evidence_validity == "invalid"
    assert result.confidence == 0.0
    assert "unknown evidence" in result.explanation


def test_claim_with_no_evidence_is_unsupported() -> None:
    catalog, _ = _catalog()
    claim = ClaimDraft(
        statement="Something probably went wrong somewhere.",
        claim_type="observation",
        evidence_ids=[],
        confidence=0.8,
    )
    result = verify_claim("CL-01", claim, catalog)
    assert result.verification_status == "unsupported"
    assert result.evidence_validity == "missing"
    assert result.causal_support == "not_claimed"


def test_reference_to_missing_expired_evidence_is_inconclusive() -> None:
    catalog, ids = _catalog()
    claim = ClaimDraft(
        statement="The expired job log would show the failure.",
        claim_type="observation",
        evidence_ids=[ids["missing"]],
        confidence=0.8,
    )
    result = verify_claim("CL-01", claim, catalog)
    assert result.verification_status == "inconclusive"
    assert result.evidence_validity == "missing"
    assert result.source_reliability == "unusable"
    assert result.confidence <= 0.25
    assert "expired" in result.explanation


def test_partial_evidence_marks_claim_partially_supported() -> None:
    catalog, ids = _catalog()
    claim = ClaimDraft(
        statement="No space left on device stopped the segment write.",
        claim_type="observation",
        evidence_ids=[ids["log"], ids["missing"]],
        quotes=["no space left on device"],
        confidence=0.9,
    )
    result = verify_claim("CL-01", claim, catalog)
    assert result.verification_status == "partially_supported"
    assert result.evidence_validity == "partial"
    assert result.confidence <= 0.7


def test_causal_claim_with_log_and_prior_change_is_never_verified() -> None:
    catalog, ids = _catalog()
    claim = ClaimDraft(
        statement="Commit 4fd97a5 caused the failure by moving LOG_DIR under /data.",
        claim_type="causal",
        evidence_ids=[ids["log"], ids["diff"]],
        quotes=["no space left on device", "LOG_DIR = '/data/ingest/logs'"],
        confidence=0.95,
    )
    result = verify_claim("CL-01", claim, catalog, incident_time="2026-10-17T02:20:00Z")
    assert result.verification_status == "partially_supported"
    assert result.causal_support == "correlated_only"
    assert result.temporal_correlation == "before_failure"
    assert result.confidence <= CAUSAL_CONFIDENCE_CAP
    assert "does not prove" in result.explanation
    assert "only correlated" in result.remaining_uncertainty


def test_causal_claim_with_only_a_log_is_inconclusive() -> None:
    catalog, ids = _catalog()
    claim = ClaimDraft(
        statement="The disk filled up and caused the job to fail.",
        claim_type="causal",
        evidence_ids=[ids["log"]],
        quotes=["no space left on device"],
        confidence=0.9,
    )
    result = verify_claim("CL-01", claim, catalog, incident_time="2026-10-17T02:20:00Z")
    assert result.verification_status == "inconclusive"
    assert result.causal_support == "insufficient"
    assert result.temporal_correlation == "unknown"


def test_commit_after_failure_contradicts_causal_claim() -> None:
    catalog = EvidenceCatalog()
    log = catalog.add(
        source_type="local_log",
        source_id="failure.log",
        content=LOG,
        timestamp="2026-10-17T02:16:05Z",
    )
    later = catalog.add(
        source_type="github_diff",
        source_id="commit/later",
        content="diff --git a/a.py b/a.py\n+x = 1\n",
        timestamp="2026-10-17T03:00:00Z",
        file_path="a.py",
    )
    claim = ClaimDraft(
        statement="The later commit caused the failure.",
        claim_type="causal",
        evidence_ids=[log.evidence_id, later.evidence_id],
        confidence=0.8,
    )
    result = verify_claim("CL-01", claim, catalog, incident_time="2026-10-17T02:20:00Z")
    assert result.verification_status == "unsupported"
    assert result.causal_support == "contradicted"
    assert result.temporal_correlation == "after_failure"
    assert result.confidence == 0.0


def test_change_after_failure_without_change_timestamp_is_unknown_timing() -> None:
    catalog = EvidenceCatalog()
    log = catalog.add(source_type="local_log", source_id="f", content=LOG)
    diff = catalog.add(
        source_type="github_diff",
        source_id="commit/a",
        content="diff --git a/a.py b/a.py\n+x = 1\n",
    )
    claim = ClaimDraft(
        statement="A code change caused the failure.",
        claim_type="causal",
        evidence_ids=[log.evidence_id, diff.evidence_id],
        confidence=0.8,
    )
    result = verify_claim("CL-01", claim, catalog, incident_time="2026-10-17T02:20:00Z")
    assert result.verification_status == "partially_supported"
    assert result.temporal_correlation == "unknown"
    assert "timing" in result.remaining_uncertainty.lower()


def test_duplicate_evidence_ids_are_deduplicated() -> None:
    catalog, ids = _catalog()
    claim = ClaimDraft(
        statement="No space left on device appeared in the log.",
        claim_type="observation",
        evidence_ids=[ids["log"], ids["log"]],
        confidence=0.8,
    )
    result = verify_claim("CL-01", claim, catalog)
    assert result.evidence_ids == [ids["log"]]
    assert result.verification_status == "verified"


def test_verify_claims_assigns_stable_ids_and_summary() -> None:
    catalog, ids = _catalog()
    claims = verify_claims(
        [
            {
                "statement": "The log reports no space left on device.",
                "claim_type": "observation",
                "evidence_ids": [ids["log"]],
                "confidence": 0.8,
            },
            {
                "statement": "The change likely caused the failure.",
                "claim_type": "causal",
                "evidence_ids": [ids["log"], ids["diff"]],
                "confidence": 0.8,
            },
        ],
        catalog,
        incident_time="2026-10-17T02:20:00Z",
    )
    assert [c.claim_id for c in claims] == ["CL-01", "CL-02"]
    assert claims[1].verification_status == "partially_supported"
    assert verification_summary(claims) == {
        "verified": 1,
        "partially_supported": 1,
        "unsupported": 0,
        "inconclusive": 0,
    }


def test_claim_draft_rejects_model_supplied_status_fields() -> None:
    with pytest.raises(ValueError):
        ClaimDraft.model_validate(
            {
                "statement": "The log reports no space left on device.",
                "claim_type": "observation",
                "evidence_ids": ["ev_000000000000"],
                "confidence": 0.9,
                "verification_status": "verified",
            }
        )
