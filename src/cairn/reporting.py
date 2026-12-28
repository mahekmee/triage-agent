"""Stable investigation report: schema, deterministic assembly, JSON and Markdown.

The report separates what was *verified* (immutable evidence records and the
deterministic result of checking each claim against them) from what is only a
*hypothesis*. An established root cause is never emitted: causal claims are
capped at ``partially_supported`` with ``correlated_only`` support, and the
report's ``established_root_cause`` field is always ``null``.

Output is reproducible for the same collection, classification, claims and
draft: field order is fixed, there are no random or wall-clock fields beyond
measured execution metadata, and Markdown is a pure function of the JSON model.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from cairn.claims import (
    CAUSAL_CONFIDENCE_CAP,
    ClaimDraft,
    VerifiedClaim,
    is_change_evidence,
    is_failure_evidence,
    validate_claim_refs,
    verification_summary,
)
from cairn.classification import CATEGORY_LABELS, FailureClassification
from cairn.collection import CollectionResult
from cairn.evidence import EvidenceCatalog, EvidenceRecord
from cairn.output import extract_json
from cairn.scrubbing import scrub_text

REPORT_SCHEMA_VERSION = "1.0"
MAX_EXCERPT_CHARS = 4000
MAX_CODE_EXCERPT_CHARS = 1600
MAX_MISSING_ITEMS = 20
MAX_MODEL_STRINGS = 12

TranscriptMode = Literal["live_model", "replay", "deterministic_baseline", "partial", "none"]
HypothesisStatus = Literal[
    "supported_by_evidence",
    "supported_by_correlation_only",
    "unresolved",
    "unsupported",
]
InvestigationStatus = Literal["investigated", "inconclusive"]

USABLE_STATUSES = frozenset({"ok", "truncated"})

VERIFICATION_RULES: tuple[str, ...] = (
    "Claims are checked only against immutable evidence records in this report.",
    "An unknown evidence ID makes a claim unsupported; it is never silently ignored.",
    "Evidence must have collection_status ok or truncated to be usable.",
    "Quoted snippets are checked verbatim against stored evidence content; a mismatch "
    "prevents a verified status.",
    "Causal claims are never verified. With usable failure and code-change evidence they "
    f"are capped at partially_supported, causal_support=correlated_only, confidence <= "
    f"{CAUSAL_CONFIDENCE_CAP}.",
    "A cited change timestamped after the failure contradicts a causal claim.",
    "Hypotheses are derived from verified claims and are never marked as an established "
    "root cause.",
)


# --------------------------------------------------------------------------- #
# Draft schema (untrusted model output; extra fields are rejected)
# --------------------------------------------------------------------------- #


class HypothesisDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    statement: str = Field(min_length=8, max_length=800)
    kind: Literal["root_cause", "contributing_factor", "alternative"] = "root_cause"
    evidence_ids: list[str] = Field(default_factory=list, max_length=12)
    claim_ids: list[str] = Field(default_factory=list, max_length=8)
    explanation: str = Field(default="", max_length=1000)
    falsification_test: str = Field(default="", max_length=500)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


class NextStepDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step: str = Field(min_length=3, max_length=400)
    rationale: str = Field(default="", max_length=500)
    evidence_ids: list[str] = Field(default_factory=list, max_length=8)


class DraftReport(BaseModel):
    """The model's proposed investigation result before deterministic checks."""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=5, max_length=1200)
    claims: list[ClaimDraft] = Field(default_factory=list, max_length=20)
    hypotheses: list[HypothesisDraft] = Field(default_factory=list, max_length=8)
    alternative_explanations: list[Annotated[str, Field(min_length=3, max_length=600)]] = (
        Field(default_factory=list, max_length=MAX_MODEL_STRINGS)
    )
    missing_information: list[Annotated[str, Field(min_length=3, max_length=500)]] = Field(
        default_factory=list, max_length=MAX_MODEL_STRINGS
    )
    recommended_next_steps: list[NextStepDraft] = Field(default_factory=list, max_length=10)


def _compact_errors(exc: ValidationError) -> str:
    lines: list[str] = []
    for err in exc.errors()[:8]:
        loc = ".".join(str(part) for part in err["loc"]) or "<root>"
        lines.append(f"  - {loc}: {err['msg']}")
    return "\n".join(lines)


def parse_draft(text: str) -> tuple[DraftReport | None, str | None]:
    """Parse untrusted model text into a DraftReport, or return a clear error."""
    try:
        raw = extract_json(text)
    except (ValueError, json.JSONDecodeError, RecursionError) as exc:
        return None, f"could not parse JSON: {exc}"
    try:
        return DraftReport.model_validate(raw), None
    except ValidationError as exc:
        return None, f"schema validation failed:\n{_compact_errors(exc)}"


def validate_draft_refs(draft: DraftReport, catalog: EvidenceCatalog) -> list[str]:
    """Return every unknown evidence or claim reference in a draft."""
    errors = list(validate_claim_refs(draft.claims, catalog))
    known_claims = {f"CL-{index:02d}" for index in range(1, len(draft.claims) + 1)}
    for index, hypothesis in enumerate(draft.hypotheses, start=1):
        for evidence_id in hypothesis.evidence_ids:
            if not isinstance(evidence_id, str) or not catalog.has(evidence_id):
                errors.append(
                    f"hypothesis H-{index:02d} references unknown evidence ID "
                    f"{evidence_id!r}; use only catalog evidence IDs"
                )
        for claim_id in hypothesis.claim_ids:
            if claim_id not in known_claims:
                errors.append(
                    f"hypothesis H-{index:02d} references unknown claim ID {claim_id!r}; "
                    f"known claim IDs: {sorted(known_claims)}"
                )
    for index, step in enumerate(draft.recommended_next_steps, start=1):
        for evidence_id in step.evidence_ids:
            if not isinstance(evidence_id, str) or not catalog.has(evidence_id):
                errors.append(
                    f"next step {index} references unknown evidence ID {evidence_id!r}; "
                    "use only catalog evidence IDs"
                )
    return errors


# --------------------------------------------------------------------------- #
# Report schema
# --------------------------------------------------------------------------- #


class FailedJob(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int | None = None
    name: str | None = None
    conclusion: str | None = None
    completed_at: str | None = None


class WorkflowInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str = "local"
    repository: str | None = None
    run_id: int | None = None
    run_attempt: int | None = None
    workflow_id: int | None = None
    workflow_name: str | None = None
    event: str | None = None
    head_branch: str | None = None
    head_sha: str | None = None
    status: str | None = None
    conclusion: str | None = None
    html_url: str | None = None
    failed_jobs: list[FailedJob] = Field(default_factory=list)
    associated_pull_requests: list[int] = Field(default_factory=list)


class EvidenceItem(BaseModel):
    """One collected normalized evidence record, as exposed in the report."""

    model_config = ConfigDict(extra="forbid")

    evidence_id: str
    source_type: str
    source_id: str
    timestamp: str | None = None
    repository: str | None = None
    commit_sha: str | None = None
    file_path: str | None = None
    collection_status: str
    content_hash: str
    content_ref: str | None = None
    content: str | None = None
    provenance: dict[str, str] = Field(default_factory=dict)
    referenced_by: list[str] = Field(default_factory=list)


class LogExcerpt(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence_id: str
    source_type: str
    source_id: str
    collection_status: str
    timestamp: str | None = None
    job: str | None = None
    excerpt: str | None = None
    note: str | None = None


class CodeChangeItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence_id: str
    source_type: str
    source_id: str
    collection_status: str
    commit_sha: str | None = None
    file_path: str | None = None
    timestamp: str | None = None
    excerpt: str | None = None
    note: str | None = None


class Hypothesis(BaseModel):
    """A proposed explanation. Never an established root cause."""

    model_config = ConfigDict(extra="forbid")

    hypothesis_id: str
    statement: str
    kind: Literal["root_cause", "contributing_factor", "alternative"]
    status: HypothesisStatus
    evidence_ids: list[str] = Field(default_factory=list)
    claim_ids: list[str] = Field(default_factory=list)
    explanation: str = ""
    falsification_test: str = ""
    confidence: float = Field(ge=0.0, le=1.0)
    is_established: bool = False


class MissingInformation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    detail: str
    source: Literal["model", "collection", "deterministic", "verifier", "workflow"]
    evidence_ids: list[str] = Field(default_factory=list)


class NextStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step: str
    rationale: str = ""
    evidence_ids: list[str] = Field(default_factory=list)


class VerificationResults(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: dict[str, int]
    total_claims: int
    causal_claims: int
    unknown_evidence_rejected: int
    causal_confidence_cap: float = CAUSAL_CONFIDENCE_CAP
    claims: list[VerifiedClaim]
    rules: list[str] = Field(default_factory=lambda: list(VERIFICATION_RULES))


class IncidentSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    summary: str
    status: InvestigationStatus
    failure_category: str
    repository: str | None = None
    commit_sha: str | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    root_cause_established: bool = False
    established_root_cause: None = None


class ExecutionMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = REPORT_SCHEMA_VERSION
    cairn_version: str
    transcript_mode: TranscriptMode = "none"
    live_model: bool = False
    provider: str | None = None
    model: str | None = None
    terminal_reason: str = "ok"
    model_called: bool = False
    steps: int = 0
    output_retries: int = 0
    tool_calls: int = 0
    tool_errors: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    wall_ms: float = 0.0
    evidence_count: int = 0
    collection_issues: int = 0


class InvestigationReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = REPORT_SCHEMA_VERSION
    investigation_status: InvestigationStatus
    summary: IncidentSummary
    workflow: WorkflowInfo
    failure_classification: FailureClassification
    relevant_logs: list[LogExcerpt] = Field(default_factory=list)
    relevant_code_changes: list[CodeChangeItem] = Field(default_factory=list)
    hypotheses: list[Hypothesis] = Field(default_factory=list)
    supporting_evidence: list[EvidenceItem] = Field(default_factory=list)
    verification: VerificationResults
    alternative_explanations: list[str] = Field(default_factory=list)
    missing_information: list[MissingInformation] = Field(default_factory=list)
    next_investigation_steps: list[NextStep] = Field(default_factory=list)
    execution: ExecutionMetadata

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)

    def to_markdown(self) -> str:
        return format_report_markdown(self)


# --------------------------------------------------------------------------- #
# Hypothesis verification (deterministic)
# --------------------------------------------------------------------------- #


def verify_hypotheses(
    drafts: Sequence[HypothesisDraft],
    claims: Sequence[VerifiedClaim],
    catalog: EvidenceCatalog,
) -> list[Hypothesis]:
    """Assign each hypothesis a status derived from verified claims only."""
    by_claim = {claim.claim_id: claim for claim in claims}
    results: list[Hypothesis] = []
    for index, draft in enumerate(drafts, start=1):
        claim_ids = list(dict.fromkeys(cid for cid in draft.claim_ids if cid in by_claim))
        cited_claims = [by_claim[cid] for cid in claim_ids]
        evidence_ids = list(
            dict.fromkeys(eid for eid in draft.evidence_ids if catalog.has(eid))
        )
        cited_records = [catalog.require(eid) for eid in evidence_ids]
        usable_evidence = [
            record for record in cited_records if record.collection_status in USABLE_STATUSES
        ]

        status: HypothesisStatus
        notes: list[str] = []
        if not cited_claims and not evidence_ids:
            status = "unresolved"
            notes.append("No evidence ID or claim ID supports this hypothesis.")
        elif cited_claims and all(
            claim.verification_status == "unsupported" for claim in cited_claims
        ):
            status = "unsupported"
            notes.append(
                "Every cited claim was rejected by deterministic verification "
                "(unknown or unusable evidence, or an unmatched quote)."
            )
        elif any(
            claim.claim_type == "causal"
            and claim.verification_status == "partially_supported"
            and claim.causal_support == "correlated_only"
            for claim in cited_claims
        ):
            status = "supported_by_correlation_only"
            notes.append(
                "A cited causal claim has correlation-only support: failure evidence and a "
                "code change coexist, but causation is not established."
            )
        elif cited_claims and any(
            claim.verification_status == "verified" for claim in cited_claims
        ) and all(
            claim.verification_status in ("verified", "partially_supported")
            for claim in cited_claims
        ):
            status = "supported_by_evidence"
            notes.append(
                "Supported by verified observation claim(s); this establishes the cited "
                "observations, not that the hypothesis is a complete explanation."
            )
        elif cited_claims and all(
            claim.verification_status == "inconclusive" for claim in cited_claims
        ):
            status = "unresolved"
            notes.append("Every cited claim is inconclusive given the collected evidence.")
        elif cited_claims:
            status = "unresolved"
            notes.append(
                "Cited claims are mixed or only partially supported; the hypothesis is "
                "not established."
            )
        elif usable_evidence:
            status = "unresolved"
            notes.append(
                "Cited evidence is usable, but no claim verifies what it means; the "
                "hypothesis remains untested."
            )
        else:
            status = "unsupported"
            notes.append("Cited evidence exists but none of it was collected successfully.")

        max_claim_confidence = max(
            (claim.confidence for claim in cited_claims), default=0.0
        )
        if status == "supported_by_evidence":
            confidence = min(float(draft.confidence), max_claim_confidence, 0.8)
        elif status == "supported_by_correlation_only":
            confidence = min(float(draft.confidence), CAUSAL_CONFIDENCE_CAP)
        elif status == "unresolved":
            confidence = min(float(draft.confidence), 0.25)
        else:
            confidence = 0.0

        explanation, _ = scrub_text(draft.explanation)
        explanation = " ".join(explanation.split())[:800]
        combined = " ".join(part for part in (explanation, *notes) if part)[:1200]
        if status == "supported_by_correlation_only":
            combined = (
                f"{combined} Correlation-only: no automated observation of this run can "
                "promote the hypothesis to an established root cause."
            )[:1400]

        results.append(
            Hypothesis(
                hypothesis_id=f"H-{index:02d}",
                statement=scrub_text(" ".join(draft.statement.split()))[0][:800],
                kind=draft.kind,
                status=status,
                evidence_ids=evidence_ids,
                claim_ids=claim_ids,
                explanation=combined,
                falsification_test=scrub_text(
                    " ".join(draft.falsification_test.split())
                )[0][:500],
                confidence=round(max(0.0, min(1.0, confidence)), 3),
                is_established=False,
            )
        )
    return results


# --------------------------------------------------------------------------- #
# Report assembly (pure)
# --------------------------------------------------------------------------- #


def _excerpt(text: str | None, limit: int) -> str | None:
    if text is None:
        return None
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [{len(text) - limit} chars omitted from this excerpt]"


def _record_note(record: EvidenceRecord) -> str | None:
    if record.collection_status == "ok":
        return None
    reason = record.provenance.get("reason") or record.provenance.get("full_content")
    return (
        f"collection_status={record.collection_status}"
        + (f": {reason}" if reason else "")
    )


def _relevant_logs(catalog: EvidenceCatalog) -> list[LogExcerpt]:
    items: list[LogExcerpt] = []
    for record in catalog.records:
        is_log = record.source_type in ("github_log", "local_log") or (
            record.source_type == "tool" and record.source_id == "query_logs"
        )
        if not is_log and not is_failure_evidence(record):
            continue
        content = catalog.content_for(record.evidence_id)
        items.append(
            LogExcerpt(
                evidence_id=record.evidence_id,
                source_type=record.source_type,
                source_id=record.source_id,
                collection_status=record.collection_status,
                timestamp=record.timestamp,
                job=record.provenance.get("job") or None,
                excerpt=_excerpt(content, MAX_EXCERPT_CHARS),
                note=_record_note(record),
            )
        )
    return items


def _relevant_code_changes(catalog: EvidenceCatalog) -> list[CodeChangeItem]:
    items: list[CodeChangeItem] = []
    for record in catalog.records:
        if record.source_type == "github_history":
            # History is a list of commits; keep it in supporting evidence only.
            continue
        if not is_change_evidence(record) or record.source_type in (
            "github_history",
            "git_history",
        ):
            continue
        content = catalog.content_for(record.evidence_id)
        items.append(
            CodeChangeItem(
                evidence_id=record.evidence_id,
                source_type=record.source_type,
                source_id=record.source_id,
                collection_status=record.collection_status,
                commit_sha=record.commit_sha,
                file_path=record.file_path,
                timestamp=record.timestamp,
                excerpt=_excerpt(content, MAX_CODE_EXCERPT_CHARS),
                note=_record_note(record),
            )
        )
    return items


def _evidence_items(
    catalog: EvidenceCatalog,
    claims: Sequence[VerifiedClaim],
    hypotheses: Sequence[Hypothesis],
) -> list[EvidenceItem]:
    referenced: dict[str, list[str]] = {}
    for claim in claims:
        for evidence_id in claim.evidence_ids:
            referenced.setdefault(evidence_id, []).append(claim.claim_id)
    for hypothesis in hypotheses:
        for evidence_id in hypothesis.evidence_ids:
            referenced.setdefault(evidence_id, []).append(hypothesis.hypothesis_id)
    items: list[EvidenceItem] = []
    for record in catalog.records:
        items.append(
            EvidenceItem(
                evidence_id=record.evidence_id,
                source_type=record.source_type,
                source_id=record.source_id,
                timestamp=record.timestamp,
                repository=record.repository,
                commit_sha=record.commit_sha,
                file_path=record.file_path,
                collection_status=record.collection_status,
                content_hash=record.content_hash,
                content_ref=record.content_ref,
                content=record.content,
                provenance=dict(sorted(record.provenance.items())),
                referenced_by=sorted(set(referenced.get(record.evidence_id, []))),
            )
        )
    return items


def _workflow_info(collection: CollectionResult) -> WorkflowInfo:
    info = collection.workflow_info()
    failed_jobs: list[FailedJob] = []
    for item in info.get("failed_jobs") or []:
        if not isinstance(item, dict):
            continue
        job_id = item.get("id")
        failed_jobs.append(
            FailedJob(
                id=job_id if isinstance(job_id, int) else None,
                name=item.get("name") if isinstance(item.get("name"), str) else None,
                conclusion=(
                    item.get("conclusion")
                    if isinstance(item.get("conclusion"), str)
                    else None
                ),
                completed_at=(
                    item.get("completed_at")
                    if isinstance(item.get("completed_at"), str)
                    else None
                ),
            )
        )
    pull_numbers: list[int] = []
    for number in info.get("associated_pull_requests") or []:
        if isinstance(number, int) and number not in pull_numbers:
            pull_numbers.append(number)
    return WorkflowInfo(
        provider=str(info.get("provider") or collection.source),
        repository=info.get("repository"),
        run_id=info.get("run_id"),
        run_attempt=info.get("run_attempt"),
        workflow_id=info.get("workflow_id"),
        workflow_name=info.get("workflow_name"),
        event=info.get("event"),
        head_branch=info.get("head_branch"),
        head_sha=info.get("head_sha", collection.commit_sha),
        status=info.get("status"),
        conclusion=info.get("conclusion"),
        html_url=info.get("html_url"),
        failed_jobs=failed_jobs,
        associated_pull_requests=pull_numbers,
    )


def _default_steps(
    collection: CollectionResult,
    classification: FailureClassification,
    collection_issues: Sequence[str],
    failed_evidence: Sequence[EvidenceRecord],
    terminal_reason: str,
) -> list[NextStep]:
    steps: list[NextStep] = []
    missing_logs = [
        record.evidence_id
        for record in failed_evidence
        if record.source_type in (
            "github_log", "github_step_log", "github_annotation", "local_log",
            "junit_report", "build_log", "container_build_log", "sarif_report",
            "github_run",
        )
    ]
    if classification.category == "unknown" or not classification.evidence_ids:
        steps.append(
            NextStep(
                step=(
                    "Obtain the failed job's log (re-run the job, or extend the log "
                    "retention window) and collect it again."
                ),
                rationale=(
                    "No usable failure log was available, so the failure cannot be "
                    "classified or tested against evidence."
                ),
                evidence_ids=missing_logs[:5],
            )
        )
    if collection_issues:
        steps.append(
            NextStep(
                step=(
                    "Resolve the collection gaps listed under missing information and "
                    "re-run the investigation."
                ),
                rationale=(
                    f"{len(collection_issues)} collection issue(s) were recorded; "
                    "incomplete collection weakens every claim."
                ),
                evidence_ids=[],
            )
        )
    if terminal_reason == "deterministic_baseline":
        steps.append(
            NextStep(
                step=(
                    "Run the model-assisted investigation with a configured provider to "
                    "propose and verify claims and hypotheses from this evidence."
                ),
                rationale=(
                    "Deterministic baseline mode classifies collected evidence but "
                    "deliberately calls no model, so no root-cause hypothesis was tested."
                ),
                evidence_ids=classification.evidence_ids[:3],
            )
        )
    elif terminal_reason in (
        "invalid_output",
        "ungrounded",
        "provider_error",
        "budget_exhausted",
        "unexpected_error",
    ):
        steps.append(
            NextStep(
                step=(
                    "Re-run the investigation with a reachable, schema-compliant model "
                    "provider; evidence collection, classification and verification "
                    "output in this report remain valid."
                ),
                rationale=(
                    "The model did not produce a valid, evidence-grounded draft "
                    f"(terminal reason: {terminal_reason}), so no hypotheses were "
                    "evaluated."
                ),
                evidence_ids=[],
            )
        )
    if classification.evidence_ids and not missing_logs:
        steps.append(
            NextStep(
                step=(
                    "Confirm or falsify the recorded hypotheses using the "
                    "falsification tests, then collect logs from related jobs or services."
                ),
                rationale=(
                    "Deterministic classification is available; hypotheses require "
                    "independent confirmation before being treated as causation."
                ),
                evidence_ids=classification.evidence_ids[:3],
            )
        )
    return steps[:8]


def _missing_items(
    collection: CollectionResult,
    classification: FailureClassification,
    claims: Sequence[VerifiedClaim],
    draft: DraftReport | None,
    terminal_reason: str,
) -> list[MissingInformation]:
    items: list[MissingInformation] = []
    seen: set[str] = set()

    def add(detail: str, source: str, evidence_ids: Sequence[str] = ()) -> None:
        cleaned, _ = scrub_text(" ".join(detail.split()))
        cleaned = cleaned[:500]
        if not cleaned or cleaned in seen:
            return
        seen.add(cleaned)
        items.append(
            MissingInformation(
                detail=cleaned,
                source=source,  # type: ignore[arg-type]
                evidence_ids=list(evidence_ids)[:8],
            )
        )

    for issue in collection.collection_issues:
        add(issue, "collection")
    for record in collection.catalog.records:
        if record.collection_status not in USABLE_STATUSES:
            add(
                f"Evidence {record.evidence_id} ({record.source_type} "
                f"{record.source_id}) is not usable: collection_status="
                f"{record.collection_status}"
                + (
                    f" ({record.provenance['reason']})"
                    if "reason" in record.provenance
                    else ""
                ),
                "collection",
                [record.evidence_id],
            )
    if classification.category == "unknown":
        add(
            "No deterministic failure signature matched; the failure category is "
            "unclassified.",
            "deterministic",
            classification.evidence_ids[:4],
        )
    if terminal_reason != "ok":
        detail = {
            "provider_error": "The model provider failed, so no model-assisted hypotheses "
            "could be evaluated.",
            "budget_exhausted": "The investigation budget was exhausted before a valid draft "
            "could be verified.",
            "invalid_output": "The model did not produce schema-valid output after retries, "
            "so no claims or hypotheses were accepted.",
            "ungrounded": "The model draft cited unknown evidence IDs after retries; those "
            "citations were rejected by verification.",
            "unexpected_error": "The investigation stopped on an unexpected internal error; "
            "only deterministic analysis is reported.",
            "deterministic_baseline": "Deterministic baseline mode: no model was invoked, so "
            "there are no model-proposed claims or hypotheses.",
        }.get(terminal_reason, f"The investigation ended with status {terminal_reason}.")
        add(detail, "workflow")
    if draft is not None:
        for text in draft.missing_information:
            add(text, "model")
    elif terminal_reason == "deterministic_baseline":
        add(
            "No model was invoked in deterministic baseline mode; only collected evidence "
            "and the deterministic failure classification are reported.",
            "workflow",
        )
    else:
        add(
            "No model-proposed missing information is available because no validated draft "
            "was accepted.",
            "workflow",
        )
    for claim in claims:
        if claim.verification_status in ("inconclusive", "unsupported", "partially_supported"):
            reason = claim.remaining_uncertainty or claim.explanation
            add(
                f"{claim.claim_id} is {claim.verification_status}: {reason}",
                "verifier",
                claim.evidence_ids,
            )
    return items[:MAX_MISSING_ITEMS]


def build_report(
    *,
    collection: CollectionResult,
    classification: FailureClassification,
    claims: Sequence[VerifiedClaim] = (),
    hypotheses: Sequence[Hypothesis] = (),
    draft: DraftReport | None = None,
    execution: ExecutionMetadata,
    terminal_reason: str = "ok",
    summary_override: str | None = None,
) -> InvestigationReport:
    """Deterministically assemble the structured report from verified inputs."""
    catalog = collection.catalog
    claim_list = list(claims)
    hypothesis_list = list(hypotheses)
    usable_failure = any(
        is_failure_evidence(record)
        and record.collection_status in USABLE_STATUSES
        and catalog.content_for(record.evidence_id)
        for record in catalog.records
    )
    supported_claim = any(
        claim.verification_status in ("verified", "partially_supported")
        for claim in claim_list
    )
    investigated = bool(
        usable_failure
        and draft is not None
        and supported_claim
        and terminal_reason == "ok"
    )
    status: InvestigationStatus = "investigated" if investigated else "inconclusive"

    if summary_override is not None:
        model_summary, _ = scrub_text(" ".join(summary_override.split()))
    elif draft is not None:
        model_summary, _ = scrub_text(" ".join(draft.summary.split()))
    elif usable_failure:
        model_summary = (
            f"Deterministic analysis classified the failure as "
            f"{CATEGORY_LABELS[classification.category].lower()}; no model-verified "
            "claim was produced."
        )
    else:
        model_summary = (
            "No usable failure evidence was collected, so the failure cannot be "
            "explained from evidence."
        )
    if status == "inconclusive" and terminal_reason not in ("ok",):
        model_summary = (
            f"{model_summary} Investigation status is inconclusive "
            f"({terminal_reason})."
        )
    model_summary = model_summary[:1200]

    if status == "investigated":
        confidence = max(
            (
                claim.confidence
                for claim in claim_list
                if claim.verification_status in ("verified", "partially_supported")
            ),
            default=0.0,
        )
    else:
        confidence = min(0.25, max((c.confidence for c in claim_list), default=0.0))
    confidence = round(max(0.0, min(1.0, confidence)), 2)

    repo = collection.repository
    run_id = collection.workflow.get("run_id")
    title = (
        f"{CATEGORY_LABELS[classification.category]} in {repo or 'repository'}"
        + (f" — workflow run {run_id}" if run_id else "")
    )

    workflow = _workflow_info(collection)
    supporting = _evidence_items(catalog, claim_list, hypothesis_list)
    logs = _relevant_logs(catalog)
    changed = _relevant_code_changes(catalog)

    causal = [claim for claim in claim_list if claim.claim_type == "causal"]
    unknown_rejected = sum(
        1 for claim in claim_list if claim.evidence_validity == "invalid"
    )
    verification = VerificationResults(
        summary=verification_summary(claim_list),
        total_claims=len(claim_list),
        causal_claims=len(causal),
        unknown_evidence_rejected=unknown_rejected,
        claims=claim_list,
    )

    missing = _missing_items(
        collection, classification, claim_list, draft, terminal_reason
    )

    alternatives: list[str] = []
    if draft is not None:
        for text in draft.alternative_explanations:
            cleaned, _ = scrub_text(" ".join(text.split()))
            if cleaned and cleaned not in alternatives:
                alternatives.append(cleaned[:500])

    steps: list[NextStep] = []
    if draft is not None:
        for step in draft.recommended_next_steps:
            cleaned_step, _ = scrub_text(" ".join(step.step.split()))
            cleaned_why, _ = scrub_text(" ".join(step.rationale.split()))
            if not cleaned_step:
                continue
            steps.append(
                NextStep(
                    step=cleaned_step[:400],
                    rationale=cleaned_why[:500],
                    evidence_ids=[
                        eid for eid in dict.fromkeys(step.evidence_ids)
                        if catalog.has(eid)
                    ],
                )
            )
    model_failed = draft is None or terminal_reason != "ok"
    failed_evidence = [
        record
        for record in catalog.records
        if record.collection_status not in USABLE_STATUSES
    ]
    if draft is not None and not model_failed and steps and status == "investigated":
        deduped_steps = steps
    else:
        steps.extend(
            _default_steps(
                collection, classification, collection.collection_issues,
                failed_evidence, terminal_reason,
            )
        )
        deduped_steps = []
        seen_steps: set[str] = set()
        for step in steps:
            if step.step in seen_steps:
                continue
            seen_steps.add(step.step)
            deduped_steps.append(step)

    execution = execution.model_copy(
        update={
            "schema_version": REPORT_SCHEMA_VERSION,
            "evidence_count": len(catalog),
            "collection_issues": len(collection.collection_issues),
            "terminal_reason": terminal_reason,
        }
    )

    return InvestigationReport(
        investigation_status=status,
        summary=IncidentSummary(
            title=title[:300],
            summary=model_summary,
            status=status,
            failure_category=classification.category,
            repository=repo,
            commit_sha=collection.commit_sha,
            confidence=confidence,
            root_cause_established=False,
            established_root_cause=None,
        ),
        workflow=workflow,
        failure_classification=classification,
        relevant_logs=logs,
        relevant_code_changes=changed,
        hypotheses=hypothesis_list,
        supporting_evidence=supporting,
        verification=verification,
        alternative_explanations=alternatives,
        missing_information=missing,
        next_investigation_steps=deduped_steps[:10],
        execution=execution,
    )


# --------------------------------------------------------------------------- #
# Markdown rendering
# --------------------------------------------------------------------------- #


def _one_line(text: object) -> str:
    if text is None:
        return ""
    return " ".join(str(text).split())


def _esc(text: object) -> str:
    """Escape untrusted text for Markdown prose (no raw HTML, no table breaks)."""
    if text is None:
        return ""
    cleaned, _ = scrub_text(_one_line(text))
    return (
        cleaned.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("|", "\\|")
    )


def _code(text: str) -> str:
    """Inline code span that cannot be broken by backticks in the content."""
    cleaned = _one_line(text)
    if "`" not in cleaned:
        return f"`{cleaned}`"
    fence = "``"
    while fence in cleaned:
        fence += "`"
    return f"{fence} {cleaned} {fence}"


def _fence(text: str) -> str:
    longest = max((len(match) for match in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    body = text if text.endswith("\n") else text + "\n"
    return f"{fence}text\n{body}{fence}"


def _value(value: object) -> str:
    return "—" if value is None or value == "" else _esc(value)


def _table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> list[str]:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(row) + " |")
    return lines


def format_report_markdown(report: InvestigationReport) -> str:
    """Render the structured report as readable, injection-safe Markdown."""
    s = report.summary
    w = report.workflow
    c = report.failure_classification
    v = report.verification
    x = report.execution
    lines: list[str] = []
    add = lines.append

    add("# Cairn CI failure investigation report")
    add("")
    add(f"**Status:** {s.status}  ")
    add("**Established root cause:** not established (hypotheses are never promoted to "
        "root cause by this report)  ")
    add(f"**Failure category:** {_esc(CATEGORY_LABELS[c.category])} (`{c.category}`)  ")
    add(f"**Confidence:** {s.confidence:.2f}  ")
    add(f"**Repository:** {_value(s.repository)}  ")
    add(f"**Commit:** {_value(s.commit_sha)}  ")
    add(f"**Report schema:** {report.schema_version} · **Mode:** {x.transcript_mode}"
        + ("" if x.live_model else " (no live model used)"))
    add("")

    add("## 1. Incident summary")
    add("")
    add(f"**{_esc(s.title)}**")
    add("")
    add(_esc(s.summary))
    add("")
    add("> This report separates verified observations (Section 8) from hypotheses "
        "(Section 6). No claim of causation is verified.")
    add("")

    add("## 2. Workflow information")
    add("")
    wf_rows = [
        ["Provider", _value(w.provider)],
        ["Repository", _value(w.repository)],
        ["Run ID", _value(w.run_id)],
        ["Run attempt", _value(w.run_attempt)],
        ["Workflow", _value(w.workflow_name) + (
            f" (id {w.workflow_id})" if w.workflow_id is not None else ""
        )],
        ["Event", _value(w.event)],
        ["Head branch", _value(w.head_branch)],
        ["Head SHA", _value(w.head_sha)],
        ["Status / conclusion", f"{_value(w.status)} / {_value(w.conclusion)}"],
        ["Run URL", _value(w.html_url)],
        ["Associated pull requests", (
            ", ".join(f"#{n}" for n in w.associated_pull_requests) or "—"
        )],
    ]
    lines.extend(_table(["Field", "Value"], wf_rows))
    add("")
    if w.failed_jobs:
        add("**Failed jobs**")
        add("")
        lines.extend(
            _table(
                ["Job ID", "Name", "Conclusion", "Completed at"],
                [
                    [_value(job.id), _value(job.name), _value(job.conclusion),
                     _value(job.completed_at)]
                    for job in w.failed_jobs
                ],
            )
        )
        add("")

    add("## 3. Failure classification")
    add("")
    add("Classification is a deterministic rule-table result computed from collected "
        "log evidence, not model output.")
    add("")
    add(f"- **Category:** `{c.category}` — {_esc(CATEGORY_LABELS[c.category])}")
    add("- **Secondary candidates:** "
        + (", ".join(f"`{item}`" for item in c.secondary_categories) or "none"))
    add(f"- **Rule confidence:** {c.confidence:.2f}")
    add("- **Matched signals:** "
        + ("; ".join(_esc(signal) for signal in c.matched_signals) or "none"))
    add("- **Basis evidence:** "
        + (", ".join(_code(eid) for eid in c.evidence_ids) or "none"))
    add(f"- **Explanation:** {_esc(c.explanation)}")
    add("")

    add("## 4. Relevant logs")
    add("")
    if not report.relevant_logs:
        add("_No log evidence was collected._")
        add("")
    for log in report.relevant_logs:
        add(f"### {_code(log.evidence_id)} — {_esc(log.source_type)} · "
            f"{_code(log.source_id)}")
        add("")
        meta = [f"- **Status:** `{log.collection_status}`"]
        if log.timestamp:
            meta.append(f"- **Timestamp:** {_esc(log.timestamp)}")
        if log.job:
            meta.append(f"- **Job:** {_esc(log.job)}")
        if log.note:
            meta.append(f"- **Note:** {_esc(log.note)}")
        lines.extend(meta)
        add("")
        if log.excerpt:
            add(_fence(log.excerpt))
            add("")
        else:
            add("_No log content was retained for this evidence item._")
            add("")

    add("## 5. Relevant code changes")
    add("")
    if not report.relevant_code_changes:
        add("_No code-change evidence was collected or referenced._")
        add("")
    for change in report.relevant_code_changes:
        heading = (
            f"### {_code(change.evidence_id)} — {_esc(change.source_type)}"
            + (f" · {_code(change.file_path)}" if change.file_path else "")
        )
        add(heading)
        add("")
        meta = [f"- **Status:** `{change.collection_status}`"]
        if change.commit_sha:
            meta.append(f"- **Commit:** {_code(change.commit_sha)}")
        if change.timestamp:
            meta.append(f"- **Timestamp:** {_esc(change.timestamp)}")
        if change.note:
            meta.append(f"- **Note:** {_esc(change.note)}")
        lines.extend(meta)
        add("")
        if change.excerpt:
            add(_fence(change.excerpt))
            add("")

    add("## 6. Hypotheses (not established root cause)")
    add("")
    if not report.hypotheses:
        add("_No verified or proposed hypotheses are available._")
        add("")
    for h in report.hypotheses:
        add(f"### {h.hypothesis_id} — [{h.status}] {_esc(h.statement)}")
        add("")
        add(f"- **Kind:** `{h.kind}`")
        add(f"- **Status:** `{h.status}` (established root cause: no)")
        add(f"- **Confidence:** {h.confidence:.2f}"
            + (" (causal cap applies)" if h.status == "supported_by_correlation_only"
               else ""))
        add("- **Cited claims:** "
            + (", ".join(_code(cid) for cid in h.claim_ids) or "none"))
        add("- **Cited evidence:** "
            + (", ".join(_code(eid) for eid in h.evidence_ids) or "none"))
        add(f"- **Explanation:** {_esc(h.explanation)}")
        if h.falsification_test:
            add(f"- **How to test / falsify:** {_esc(h.falsification_test)}")
        add("")

    add("## 7. Supporting evidence")
    add("")
    add("All normalized evidence collected for this investigation. "
        "`Referenced by` shows which claims or hypotheses cite each item.")
    add("")
    if report.supporting_evidence:
        lines.extend(
            _table(
                ["Evidence ID", "Source", "Source ID", "Status", "Timestamp",
                 "File / Commit", "Content hash", "Referenced by"],
                [
                    [
                        _code(item.evidence_id),
                        _esc(item.source_type),
                        _code(item.source_id),
                        f"`{item.collection_status}`",
                        _value(item.timestamp),
                        _esc(item.file_path or (
                            item.commit_sha[:12] if item.commit_sha else None
                        )),
                        _code(item.content_hash[:16]),
                        ", ".join(item.referenced_by) or "—",
                    ]
                    for item in report.supporting_evidence
                ],
            )
        )
    else:
        add("_No evidence was collected._")
    add("")

    add("## 8. Claim verification results")
    add("")
    add(
        f"**{v.total_claims} claim(s):** "
        + ", ".join(f"{count} {key}" for key, count in v.summary.items())
        + f"; causal claims: {v.causal_claims} (never verified, cap {v.causal_confidence_cap}); "
        f"unknown evidence references rejected: {v.unknown_evidence_rejected}."
    )
    add("")
    if v.claims:
        lines.extend(
            _table(
                ["Claim", "Type", "Status", "Evidence validity", "Reliability",
                 "Temporal", "Causal support", "Confidence"],
                [
                    [
                        claim.claim_id,
                        f"`{claim.claim_type}`",
                        f"**{claim.verification_status}**",
                        f"`{claim.evidence_validity}`",
                        f"`{claim.source_reliability}`",
                        f"`{claim.temporal_correlation}`",
                        f"`{claim.causal_support}`",
                        f"{claim.confidence:.2f}",
                    ]
                    for claim in v.claims
                ],
            )
        )
        add("")
        for claim in v.claims:
            add(f"### {claim.claim_id} — {_esc(claim.statement)}")
            add("")
            add(f"- **Type / status:** `{claim.claim_type}` / "
                f"`{claim.verification_status}`")
            add("- **Evidence:** "
                + (", ".join(_code(eid) for eid in claim.evidence_ids) or "none"))
            add(f"- **Quotes checked / matched:** {claim.quotes_checked} / "
                f"{claim.quotes_matched}")
            add(f"- **Explanation:** {_esc(claim.explanation)}")
            if claim.remaining_uncertainty:
                add(f"- **Remaining uncertainty:** {_esc(claim.remaining_uncertainty)}")
            add("")
    else:
        add("_No claims were accepted for verification._")
        add("")
    add("**Verification rules applied**")
    add("")
    for rule in v.rules:
        add(f"- {rule}")
    add("")

    add("## 9. Alternative explanations")
    add("")
    if report.alternative_explanations:
        for item in report.alternative_explanations:
            add(f"- {_esc(item)}")
    else:
        add("_None proposed._")
    add("")

    add("## 10. Missing information")
    add("")
    if report.missing_information:
        for item in report.missing_information:
            suffix = (
                f" (evidence: {', '.join(item.evidence_ids)})"
                if item.evidence_ids
                else ""
            )
            add(f"- [{item.source}] {_esc(item.detail)}{_esc(suffix)}")
    else:
        add("_Nothing material is missing._")
    add("")

    add("## 11. Next investigation steps")
    add("")
    if report.next_investigation_steps:
        for index, step in enumerate(report.next_investigation_steps, start=1):
            line = f"{index}. {_esc(step.step)}"
            if step.rationale:
                line += f" — {_esc(step.rationale)}"
            if step.evidence_ids:
                line += " (evidence: " + ", ".join(step.evidence_ids) + ")"
            add(line)
    else:
        add("_No next steps were recorded._")
    add("")

    add("## 12. Execution metadata")
    add("")
    lines.extend(
        _table(
            ["Field", "Value"],
            [
                ["Mode", f"`{x.transcript_mode}`"],
                ["Live model used", "yes" if x.live_model else "no"],
                ["Provider / model", f"{_value(x.provider)} / {_value(x.model)}"],
                ["Terminal reason", _value(x.terminal_reason)],
                ["Model called", "yes" if x.model_called else "no"],
                ["Steps", str(x.steps)],
                ["Output retries", str(x.output_retries)],
                ["Tool calls / errors", f"{x.tool_calls} / {x.tool_errors}"],
                ["Tokens (input / output)", f"{x.input_tokens} / {x.output_tokens}"],
                ["Reported cost (USD)", f"{x.cost_usd:.6f}"],
                ["Wall time (ms)", f"{x.wall_ms:.1f}"],
                ["Evidence items / collection issues",
                 f"{x.evidence_count} / {x.collection_issues}"],
                ["Cairn version", _value(x.cairn_version)],
            ],
        )
    )
    add("")
    return "\n".join(lines).rstrip() + "\n"


__all__ = [
    "DraftReport",
    "EvidenceItem",
    "ExecutionMetadata",
    "Hypothesis",
    "HypothesisDraft",
    "IncidentSummary",
    "InvestigationReport",
    "NextStep",
    "NextStepDraft",
    "REPORT_SCHEMA_VERSION",
    "VERIFICATION_RULES",
    "VerificationResults",
    "WorkflowInfo",
    "build_report",
    "format_report_markdown",
    "parse_draft",
    "validate_draft_refs",
    "verify_hypotheses",
]
