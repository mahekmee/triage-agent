"""Deterministic claim verification: separate evidence validity from causation.

Schema validation proves a claim is well-formed. This module proves what can
actually be proven from the immutable evidence catalog:

  * every referenced evidence ID exists and was collected successfully;
  * quoted snippets (when supplied) occur verbatim in the cited evidence;
  * source reliability and temporal order are computed, not asserted by the model;
  * a valid log quote does not prove causation and a real commit predating the
    failure does not prove the commit caused it. Causal claims are therefore
    never ``verified``: with failure evidence plus a code change they are capped
    at ``partially_supported`` with causal support ``correlated_only``.

Statuses: verified, partially_supported, unsupported, inconclusive.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from cairn.evidence import EvidenceCatalog, EvidenceRecord

ClaimType = Literal["observation", "correlation", "causal"]
VerificationStatus = Literal["verified", "partially_supported", "unsupported", "inconclusive"]
CausalSupport = Literal["not_claimed", "correlated_only", "insufficient", "contradicted"]
EvidenceValidity = Literal["valid", "partial", "invalid", "missing"]
SourceReliability = Literal["high", "medium", "low", "unusable"]
TemporalCorrelation = Literal["before_failure", "after_failure", "unknown", "not_applicable"]

USABLE_STATUSES = frozenset({"ok", "truncated"})
FAILURE_SOURCES = frozenset(
    {
        "github_log",
        "github_step_log",
        "github_annotation",
        "local_log",
        "junit_report",
        "build_log",
        "container_build_log",
        "sarif_report",
    }
)
CHANGE_SOURCES = frozenset(
    {"github_diff", "github_commit", "github_history", "github_pr", "git_history", "git_diff"}
)
CHANGE_TOOL_NAMES = frozenset({"recent_changes", "show_change", "pickaxe", "blame"})

SOURCE_RELIABILITY: dict[str, SourceReliability] = {
    "github_run": "high",
    "github_job": "high",
    "github_log": "high",
    "github_step_log": "high",
    "github_commit": "high",
    "github_diff": "high",
    "github_history": "high",
    "github_pr": "medium",
    "github_workflow": "high",
    "github_artifacts": "high",
    "github_annotation": "high",
    "local_log": "high",
    "junit_report": "high",
    "build_log": "high",
    "container_build_log": "high",
    "sarif_report": "high",
    "git_history": "high",
    "git_diff": "high",
    "tool": "medium",
    "memory": "low",
    "config": "medium",
}
TOOL_RELIABILITY: dict[str, SourceReliability] = {
    "query_logs": "high",
    "read_file": "high",
    "show_change": "high",
    "recent_changes": "high",
    "pickaxe": "high",
    "blame": "high",
    "search_code": "medium",
    "list_deploys": "medium",
    "get_metric": "medium",
}
_RELIABILITY_RANK = {"high": 3, "medium": 2, "low": 1, "unusable": 0}

CAUSAL_CONFIDENCE_CAP = 0.55

Quote = Annotated[str, Field(min_length=4, max_length=600)]


class ClaimDraft(BaseModel):
    """Untrusted claim shape proposed by the model (no status fields allowed)."""

    model_config = ConfigDict(extra="forbid")

    statement: str = Field(min_length=5, max_length=800)
    claim_type: ClaimType = "observation"
    evidence_ids: list[str] = Field(default_factory=list, max_length=12)
    quotes: list[Quote] = Field(default_factory=list, max_length=8)
    confidence: float = Field(ge=0.0, le=1.0)
    explanation: str = Field(default="", max_length=1200)
    remaining_uncertainty: str = Field(default="", max_length=600)


class VerifiedClaim(BaseModel):
    """A claim after deterministic verification; status is set by Cairn only."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    claim_id: str
    statement: str
    claim_type: ClaimType
    evidence_ids: list[str]
    verification_status: VerificationStatus
    evidence_validity: EvidenceValidity
    source_reliability: SourceReliability
    temporal_correlation: TemporalCorrelation
    causal_support: CausalSupport
    confidence: float = Field(ge=0.0, le=1.0)
    explanation: str
    remaining_uncertainty: str
    quotes_checked: int = 0
    quotes_matched: int = 0


class EvidenceReferenceError(ValueError):
    """Raised when a caller explicitly requires all evidence refs to resolve."""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = errors


def validate_claim_refs(
    claims: Sequence[ClaimDraft | dict], catalog: EvidenceCatalog
) -> list[str]:
    """Return a list of unknown-evidence errors; empty means every ref resolves."""
    errors: list[str] = []
    seen_claim_ids: set[str] = set()
    for index, raw in enumerate(claims, start=1):
        claim = raw if isinstance(raw, ClaimDraft) else ClaimDraft.model_validate(raw)
        for evidence_id in claim.evidence_ids:
            if not isinstance(evidence_id, str) or not catalog.has(evidence_id):
                label = f"C{index}" if not seen_claim_ids else f"C{index}"
                errors.append(
                    f"claim {label} references unknown evidence ID {evidence_id!r}; "
                    "use only evidence IDs from the catalog"
                )
        seen_claim_ids.add(f"C{index}")
    return errors


def _parse_time(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def tool_name(record: EvidenceRecord) -> str | None:
    """Return the tool name for tool evidence, supporting catalog source IDs."""
    if record.source_type != "tool":
        return None
    parts = record.source_id.split("/")
    if parts and parts[0] == "tool" and len(parts) >= 2:
        return parts[1]
    return record.source_id


def is_change_evidence(record: EvidenceRecord) -> bool:
    if record.source_type in CHANGE_SOURCES:
        return True
    return record.source_type == "tool" and tool_name(record) in CHANGE_TOOL_NAMES


def is_failure_evidence(record: EvidenceRecord) -> bool:
    if record.source_type in FAILURE_SOURCES:
        return True
    return record.source_type == "tool" and tool_name(record) == "query_logs"


def record_reliability(record: EvidenceRecord) -> SourceReliability:
    if record.collection_status not in USABLE_STATUSES:
        return "unusable"
    if record.source_type == "tool":
        base = TOOL_RELIABILITY.get(tool_name(record) or "", "medium")
    else:
        base = SOURCE_RELIABILITY.get(record.source_type, "medium")
    if record.collection_status == "truncated" and base == "high":
        return "medium"
    return base


def _weakest(reliabilities: list[SourceReliability]) -> SourceReliability:
    if not reliabilities:
        return "unusable"
    return min(reliabilities, key=lambda item: _RELIABILITY_RANK[item])


def _temporal(
    change_records: list[EvidenceRecord], incident_time: str | datetime | None
) -> TemporalCorrelation:
    incident_dt = (
        incident_time
        if isinstance(incident_time, datetime)
        else _parse_time(incident_time)
    )
    if incident_dt is not None and incident_dt.tzinfo is None:
        incident_dt = incident_dt.replace(tzinfo=UTC)
    stamps = [stamp for r in change_records if (stamp := _parse_time(r.timestamp))]
    if incident_dt is None or not stamps:
        return "unknown"
    return "after_failure" if min(stamps) > incident_dt else "before_failure"


def _causal_support(
    claim_type: ClaimType,
    usable: list[EvidenceRecord],
    temporal: TemporalCorrelation,
) -> CausalSupport:
    if claim_type != "causal":
        return "not_claimed"
    if not usable:
        return "insufficient"
    if temporal == "after_failure":
        return "contradicted"
    change = any(is_change_evidence(record) for record in usable)
    failure = any(is_failure_evidence(record) for record in usable)
    if change and failure:
        return "correlated_only"
    return "insufficient"


def verify_claim(
    claim_id: str,
    claim: ClaimDraft,
    catalog: EvidenceCatalog,
    *,
    incident_time: str | datetime | None = None,
) -> VerifiedClaim:
    """Verify one claim against the immutable catalog; never raises on bad refs."""
    cited_ids: list[str] = []
    for evidence_id in claim.evidence_ids:
        if evidence_id not in cited_ids:
            cited_ids.append(evidence_id)

    unknown = [eid for eid in cited_ids if not catalog.has(eid)]
    records = [catalog.require(eid) for eid in cited_ids if catalog.has(eid)]
    usable = [r for r in records if r.collection_status in USABLE_STATUSES]
    unusable = [r for r in records if r.collection_status not in USABLE_STATUSES]

    # Evidence validity: existence and successful collection are separate facts.
    if unknown:
        validity: EvidenceValidity = "invalid"
    elif not cited_ids or not usable:
        validity = "missing"
    elif unusable:
        validity = "partial"
    else:
        validity = "valid"

    reliability = _weakest([record_reliability(r) for r in usable])

    # Verbatim quote checks against full evidence content when a blob exists.
    checked = len(claim.quotes)
    matched = 0
    for raw_quote in claim.quotes:
        quote = raw_quote.strip()
        if any(
            (content := catalog.content_for(record.evidence_id)) is not None
            and quote in content
            for record in usable
        ):
            matched += 1

    temporal: TemporalCorrelation = "not_applicable"
    if claim.claim_type == "causal":
        if usable:
            temporal = _temporal(
                [r for r in usable if is_change_evidence(r)], incident_time
            )
        else:
            temporal = "unknown"
    causal = _causal_support(claim.claim_type, usable, temporal)

    notes: list[str] = []
    if validity == "invalid":
        notes.append(
            "Rejected: references unknown evidence ID(s) "
            + ", ".join(unknown)
            + "; only catalog evidence may be cited."
        )
    elif not cited_ids:
        notes.append("Unsupported: claim cites no evidence.")
    elif validity == "missing":
        notes.append(
            "Inconclusive: referenced evidence exists in the catalog but none of it "
            "was collected successfully ("
            + ", ".join(f"{r.evidence_id}={r.collection_status}" for r in records)
            + ")."
        )
    else:
        usable_note = (
            f"All {len(records)} referenced evidence item(s) are valid and collected."
            if not unusable
            else f"{len(usable)} of {len(records)} referenced evidence items are usable; "
            f"{len(unusable)} were not collected successfully."
        )
        notes.append(usable_note)
        notes.append(f"Source reliability: {reliability} (weakest cited source).")
        if checked:
            notes.append(
                f"{matched} of {checked} quoted snippet(s) matched the cited evidence verbatim."
            )
        else:
            notes.append("No quoted snippets were supplied; validity rests on the evidence ID.")

    if claim.claim_type == "causal":
        if causal == "correlated_only":
            notes.append(
                "Causal support is correlation only: a failure observation and a code "
                "change are both cited, which supports a hypothesis but does not prove "
                "the change caused the failure."
            )
        elif causal == "contradicted":
            notes.append(
                "Causal support is contradicted: the cited change is timestamped after "
                "the failure."
            )
        elif causal == "insufficient":
            notes.append(
                "Causal support is insufficient: the claim does not cite both usable "
                "failure evidence and usable code-change evidence."
            )

    # Status rules: verified applies only to non-causal claims.
    if validity == "invalid" or not cited_ids:
        status: VerificationStatus = "unsupported"
    elif validity == "missing":
        status = "inconclusive"
    elif checked and matched == 0:
        status = "unsupported"
        notes.append("Unsupported: none of the quoted snippets occur in the cited evidence.")
    elif claim.claim_type == "causal":
        if causal in ("contradicted",):
            status = "unsupported"
        elif causal == "correlated_only":
            if validity == "valid" and (not checked or matched == checked):
                status = "partially_supported"
            else:
                status = "partially_supported" if usable else "inconclusive"
        else:
            status = "inconclusive"
    elif matched < checked or validity == "partial":
        status = "partially_supported"
    else:
        status = "verified"

    base = float(claim.confidence)
    if status == "unsupported":
        confidence = 0.0
    elif status == "inconclusive":
        confidence = min(base, 0.25)
    elif status == "partially_supported":
        confidence = min(base, CAUSAL_CONFIDENCE_CAP if claim.claim_type == "causal" else 0.7)
    else:
        confidence = min(base, 0.95 if reliability in ("high", "medium") else 0.6)
    confidence = round(confidence, 3)

    analyst_note = " ".join(claim.explanation.split())
    if analyst_note:
        notes.append(f"Analyst note: {analyst_note}")

    caveats: list[str] = []
    if claim.claim_type == "causal":
        if causal == "correlated_only":
            caveats.append(
                "Causation is not established; the code change is only correlated "
                "with the failure."
            )
        elif causal == "contradicted":
            caveats.append("The cited change postdates the failure.")
        elif causal == "insufficient":
            caveats.append("No usable failure-plus-change evidence pair supports causation.")
        if temporal == "unknown" and usable:
            caveats.append("Change timing relative to the failure is unknown.")
    uncertainty_parts = [claim.remaining_uncertainty.strip(), *caveats]
    uncertainty = " ".join(part for part in uncertainty_parts if part)[:800]

    return VerifiedClaim(
        claim_id=claim_id,
        statement=claim.statement,
        claim_type=claim.claim_type,
        evidence_ids=cited_ids,
        verification_status=status,
        evidence_validity=validity,
        source_reliability=reliability,
        temporal_correlation=temporal,
        causal_support=causal,
        confidence=confidence,
        explanation=" ".join(notes),
        remaining_uncertainty=uncertainty,
        quotes_checked=checked,
        quotes_matched=matched,
    )


def verify_claims(
    claims: Sequence[ClaimDraft | dict],
    catalog: EvidenceCatalog,
    *,
    incident_time: str | datetime | None = None,
    require_known_refs: bool = False,
) -> list[VerifiedClaim]:
    """Verify a sequence of claims, assigning stable IDs ``CL-01``, ``CL-02``..."""
    drafts = [
        raw if isinstance(raw, ClaimDraft) else ClaimDraft.model_validate(raw)
        for raw in claims
    ]
    if require_known_refs:
        errors = validate_claim_refs(drafts, catalog)
        if errors:
            raise EvidenceReferenceError(errors)
    return [
        verify_claim(f"CL-{index:02d}", draft, catalog, incident_time=incident_time)
        for index, draft in enumerate(drafts, start=1)
    ]


def verification_summary(claims: Sequence[VerifiedClaim]) -> dict[str, int]:
    counts: dict[str, int] = {
        "verified": 0,
        "partially_supported": 0,
        "unsupported": 0,
        "inconclusive": 0,
    }
    for claim in claims:
        counts[claim.verification_status] += 1
    return counts


__all__ = [
    "CAUSAL_CONFIDENCE_CAP",
    "ClaimDraft",
    "EvidenceReferenceError",
    "VerifiedClaim",
    "is_change_evidence",
    "is_failure_evidence",
    "record_reliability",
    "tool_name",
    "validate_claim_refs",
    "verification_summary",
    "verify_claim",
    "verify_claims",
]
