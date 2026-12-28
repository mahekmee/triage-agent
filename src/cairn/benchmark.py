"""Benchmark runner for Cairn's CI failure investigator.

Two modes, never conflated:

  * ``deterministic_baseline`` (default): no model is invoked. It measures
    evidence collection, deterministic failure classification, evidence
    relevance, commit localization and abstention when evidence is missing.
    Root-cause accuracy, unsupported-claim rate and claim verification are not
    exercised by this mode and are reported as such.
  * ``live_model`` (``live=True``): opt-in evaluation with a configured live
    provider. It costs tokens, is non-deterministic, and is refused for mock or
    replay providers so scripted output is never presented as live accuracy.

Every benchmark case is a synthetic, labeled fixture. Cases never touch the
network: each case is served through an in-memory GitHub transport into the
real deterministic collector, then investigated. Results from this synthetic
suite are not evidence of accuracy on real repositories.
"""

from __future__ import annotations

import hashlib
import json
import os
import statistics
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Literal

from cairn.collection import CollectionResult
from cairn.config import Settings, load_settings
from cairn.github_actions import (
    FAILED_JOB_CONCLUSIONS,
    GitHubClient,
    collect_github_actions,
)
from cairn.investigate import (
    InvestigationResult,
    investigate_collected,
    provider_metadata,
    run_deterministic_investigation,
)
from cairn.reporting import InvestigationReport
from cairn.types import Budget

BENCHMARK_SCHEMA_VERSION = "1.0"
BENCHMARK_REPOSITORY = "benchmark/synthetic"
DATASET_FILENAME = "dataset.json"
BENCHMARK_CATEGORIES: tuple[str, ...] = (
    "dependency",
    "test",
    "type_check",
    "build",
    "docker_environment",
    "deployment_config",
    "static_analysis",
    "flaky_network",
    "permissions",
    "cache",
    "resource_limit",
)
_KNOWN_FAILURE_CATEGORIES = frozenset(BENCHMARK_CATEGORIES) | {"unknown"}
_INCOMPLETE_STATUSES = frozenset(
    {"expired", "missing", "permission_denied", "rate_limited", "error"}
)
_NON_FAILED_JOB_CONCLUSIONS = frozenset(
    {"success", "skipped", "cancelled", "neutral"}
)
_FAKE_CHANGE_TIME = "2026-10-16T12:00:00Z"
_FAKE_JOB_STARTED = "2026-10-17T02:15:00Z"
_FAKE_FAILURE_TIME = "2026-10-17T02:20:00Z"

BenchmarkMode = Literal["deterministic_baseline", "live_model"]


class BenchmarkError(ValueError):
    """Invalid benchmark input: dataset, filters or configuration."""


# --------------------------------------------------------------------------- #
# Dataset model and loading
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class GroundTruth:
    failure_category: str
    root_cause: str
    resolution: str
    root_cause_terms: tuple[tuple[str, ...], ...] = ()


@dataclass(frozen=True)
class FileChange:
    file_path: str
    patch: str


@dataclass(frozen=True)
class BenchmarkJob:
    """An additional job in the synthetic run (matrix leg, skipped downstream job)."""

    name: str
    conclusion: str = "failure"
    log: str | None = None
    evidence_status: str = "ok"


@dataclass(frozen=True)
class BenchmarkCase:
    id: str
    category: str
    title: str
    log: str | None
    evidence_status: str
    incomplete_evidence: bool
    ground_truth: GroundTruth
    planted_change: FileChange | None = None
    distractor_changes: tuple[FileChange, ...] = ()
    job_name: str = "build-and-test"
    additional_jobs: tuple[BenchmarkJob, ...] = ()


@dataclass(frozen=True)
class BenchmarkDataset:
    name: str
    description: str
    cases: tuple[BenchmarkCase, ...]
    digest: str
    path: Path | None = None

    def case_ids(self) -> list[str]:
        return [case.id for case in self.cases]

    def category_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for case in self.cases:
            counts[case.category] = counts.get(case.category, 0) + 1
        return dict(sorted(counts.items()))


def default_dataset_path() -> Path:
    env = os.environ.get("CAIRN_BENCHMARK_DATASET", "").strip()
    if env:
        return Path(env).expanduser().resolve()
    checkout = Path(__file__).resolve().parents[2] / "benchmarks" / DATASET_FILENAME
    if checkout.is_file():
        return checkout
    packaged = Path(__file__).resolve().parent / "_benchmarks" / DATASET_FILENAME
    if packaged.is_file():
        return packaged
    cwd = Path.cwd() / "benchmarks" / DATASET_FILENAME
    if cwd.is_file():
        return cwd
    return checkout


def _require_str(value: object, label: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise BenchmarkError(f"{label} must be a non-empty string")
    return value


def _parse_change(value: object, label: str) -> FileChange:
    if not isinstance(value, dict):
        raise BenchmarkError(f"{label} must be an object")
    file_path = _require_str(value.get("file_path"), f"{label}.file_path")
    patch = _require_str(value.get("patch"), f"{label}.patch")
    return FileChange(file_path=file_path, patch=patch)


def _parse_case(raw: object, index: int) -> BenchmarkCase:
    if not isinstance(raw, dict):
        raise BenchmarkError(f"cases[{index}] must be an object")
    case_id = _require_str(raw.get("id"), f"cases[{index}].id")
    label = f"case {case_id}"
    category = _require_str(raw.get("category"), f"{label}.category")
    if category not in BENCHMARK_CATEGORIES:
        raise BenchmarkError(
            f"{label}.category {category!r} is not one of {list(BENCHMARK_CATEGORIES)}"
        )
    title = _require_str(raw.get("title"), f"{label}.title")

    log = raw.get("log")
    if log is not None:
        log = _require_str(log, f"{label}.log")
    incomplete = raw.get("incomplete_evidence", False)
    if not isinstance(incomplete, bool):
        raise BenchmarkError(f"{label}.incomplete_evidence must be a boolean")
    evidence_status = raw.get("evidence_status", "ok")
    evidence_status = _require_str(evidence_status, f"{label}.evidence_status")
    if log is not None:
        if incomplete:
            raise BenchmarkError(f"{label} has both a log and incomplete_evidence=true")
        if evidence_status != "ok":
            raise BenchmarkError(f"{label} has a log but evidence_status={evidence_status!r}")
    else:
        if not incomplete:
            raise BenchmarkError(f"{label} has no log and must set incomplete_evidence=true")
        if evidence_status not in _INCOMPLETE_STATUSES:
            raise BenchmarkError(
                f"{label}.evidence_status {evidence_status!r} must be one of "
                f"{sorted(_INCOMPLETE_STATUSES)}"
            )

    gt_raw = raw.get("ground_truth")
    if not isinstance(gt_raw, dict):
        raise BenchmarkError(f"{label}.ground_truth must be an object")
    failure_category = _require_str(
        gt_raw.get("failure_category"), f"{label}.ground_truth.failure_category"
    )
    if failure_category not in _KNOWN_FAILURE_CATEGORIES:
        raise BenchmarkError(
            f"{label}.ground_truth.failure_category {failure_category!r} is not valid"
        )
    root_cause = _require_str(gt_raw.get("root_cause"), f"{label}.ground_truth.root_cause")
    resolution = _require_str(gt_raw.get("resolution"), f"{label}.ground_truth.resolution")
    terms_raw = gt_raw.get("root_cause_terms", [])
    if not isinstance(terms_raw, list):
        raise BenchmarkError(f"{label}.ground_truth.root_cause_terms must be a list")
    terms: list[tuple[str, ...]] = []
    for term_index, group in enumerate(terms_raw):
        if not isinstance(group, list) or not group:
            raise BenchmarkError(
                f"{label}.ground_truth.root_cause_terms[{term_index}] must be a non-empty list"
            )
        terms.append(
            tuple(
                _require_str(term, f"{label}.root_cause_terms[{term_index}]") for term in group
            )
        )
    ground_truth = GroundTruth(
        failure_category=failure_category,
        root_cause=root_cause,
        resolution=resolution,
        root_cause_terms=tuple(terms),
    )
    if incomplete:
        if failure_category != "unknown":
            raise BenchmarkError(
                f"{label}: incomplete-evidence cases must have ground-truth category 'unknown'"
            )
    elif not ground_truth.root_cause_terms:
        raise BenchmarkError(
            f"{label}: usable-evidence cases need ground_truth.root_cause_terms"
        )

    planted_raw = raw.get("planted_change")
    planted = (
        _parse_change(planted_raw, f"{label}.planted_change")
        if planted_raw is not None
        else None
    )
    if planted is not None and incomplete:
        raise BenchmarkError(
            f"{label}: incomplete-evidence cases cannot carry planted_change"
        )
    distractors_raw = raw.get("distractor_changes", [])
    if not isinstance(distractors_raw, list):
        raise BenchmarkError(f"{label}.distractor_changes must be a list")
    distractors = tuple(
        _parse_change(item, f"{label}.distractor_changes[{i}]")
        for i, item in enumerate(distractors_raw)
    )
    paths = [item.file_path for item in distractors]
    if len(set(paths)) != len(paths):
        raise BenchmarkError(f"{label}: duplicate distractor file paths")
    if planted is not None and planted.file_path in paths:
        raise BenchmarkError(f"{label}: distractor duplicates planted file path")

    job_name = _require_str(
        raw.get("job_name", "build-and-test"), f"{label}.job_name"
    )
    additional_raw = raw.get("additional_jobs", [])
    if not isinstance(additional_raw, list):
        raise BenchmarkError(f"{label}.additional_jobs must be a list")
    additional_jobs: list[BenchmarkJob] = []
    job_names = {job_name}
    for job_index, job_raw in enumerate(additional_raw):
        job_label = f"{label}.additional_jobs[{job_index}]"
        if not isinstance(job_raw, dict):
            raise BenchmarkError(f"{job_label} must be an object")
        additional_name = _require_str(job_raw.get("name"), f"{job_label}.name")
        if additional_name in job_names:
            raise BenchmarkError(f"{label}: duplicate job name {additional_name!r}")
        job_names.add(additional_name)
        conclusion = _require_str(
            job_raw.get("conclusion", "failure"), f"{job_label}.conclusion"
        )
        if not (
            conclusion in FAILED_JOB_CONCLUSIONS
            or conclusion in _NON_FAILED_JOB_CONCLUSIONS
        ):
            raise BenchmarkError(
                f"{job_label}.conclusion {conclusion!r} is not one of "
                f"{sorted(FAILED_JOB_CONCLUSIONS | _NON_FAILED_JOB_CONCLUSIONS)}"
            )
        job_log = job_raw.get("log")
        if job_log is not None:
            job_log = _require_str(job_log, f"{job_label}.log")
        job_status = _require_str(
            job_raw.get("evidence_status", "ok"), f"{job_label}.evidence_status"
        )
        if conclusion in FAILED_JOB_CONCLUSIONS:
            if job_log is not None:
                if job_status != "ok":
                    raise BenchmarkError(
                        f"{job_label} has a log but evidence_status={job_status!r}"
                    )
            elif job_status not in _INCOMPLETE_STATUSES:
                raise BenchmarkError(
                    f"{job_label} has no log and evidence_status {job_status!r} must "
                    f"be one of {sorted(_INCOMPLETE_STATUSES)}"
                )
        else:
            if job_log is not None:
                raise BenchmarkError(
                    f"{job_label}: non-failed jobs cannot carry a log"
                )
            if job_status != "ok":
                raise BenchmarkError(
                    f"{job_label}: non-failed jobs cannot carry an evidence_status"
                )
        additional_jobs.append(
            BenchmarkJob(
                name=additional_name,
                conclusion=conclusion,
                log=job_log,
                evidence_status=job_status,
            )
        )
    if incomplete and additional_jobs:
        raise BenchmarkError(
            f"{label}: incomplete-evidence cases cannot carry additional jobs"
        )

    return BenchmarkCase(
        id=case_id,
        category=category,
        title=title,
        log=log,
        evidence_status=evidence_status,
        incomplete_evidence=incomplete,
        ground_truth=ground_truth,
        planted_change=planted,
        distractor_changes=distractors,
        job_name=job_name,
        additional_jobs=tuple(additional_jobs),
    )


def parse_dataset(data: object, *, path: Path | None = None) -> BenchmarkDataset:
    """Validate a dataset object and return typed cases."""
    if not isinstance(data, dict):
        raise BenchmarkError("benchmark dataset must be a JSON object")
    raw_cases = data.get("cases")
    if not isinstance(raw_cases, list) or not raw_cases:
        raise BenchmarkError("benchmark dataset must contain a non-empty 'cases' list")
    cases: list[BenchmarkCase] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_cases):
        case = _parse_case(raw, index)
        if case.id in seen:
            raise BenchmarkError(f"duplicate case id: {case.id}")
        seen.add(case.id)
        cases.append(case)
    name = data.get("name") if isinstance(data.get("name"), str) else "unnamed"
    description = data.get("description") if isinstance(data.get("description"), str) else ""
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return BenchmarkDataset(
        name=name,
        description=description,
        cases=tuple(cases),
        digest=digest,
        path=path,
    )


def load_dataset(path: Path | str | None = None) -> BenchmarkDataset:
    """Load and validate a benchmark dataset JSON file."""
    resolved = Path(path).expanduser() if path is not None else default_dataset_path()
    try:
        raw_text = resolved.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise BenchmarkError(f"benchmark dataset not found: {resolved}") from exc
    except OSError as exc:
        raise BenchmarkError(f"cannot read benchmark dataset {resolved}: {exc}") from exc
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise BenchmarkError(f"benchmark dataset is not valid JSON ({resolved}): {exc}") from exc
    return parse_dataset(data, path=resolved)


# --------------------------------------------------------------------------- #
# Synthetic collection through the real GitHub collector (no network)
# --------------------------------------------------------------------------- #


def _case_digest(case: BenchmarkCase) -> str:
    return hashlib.sha256(f"cairn-benchmark:{case.id}".encode()).hexdigest()


def case_identity(case: BenchmarkCase) -> dict[str, Any]:
    """Deterministic ids derived from a case id (stable across runs)."""
    digest = _case_digest(case)
    return {
        "run_id": 1_000_000 + int(digest[:6], 16) % 9_000_000,
        "job_id": 10_000_000 + int(digest[6:12], 16) % 90_000_000,
        "commit_sha": digest[:40],
    }


class _SyntheticTransport:
    """In-memory GitHub transport: exact (method, url) route lookup."""

    def __init__(self, routes: dict[tuple[str, str], tuple[int, dict[str, str], Any]]) -> None:
        self._routes = routes

    def __call__(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        timeout_s: float,
        max_bytes: int,
    ) -> tuple[int, dict[str, str], bytes]:
        route = self._routes.get((method, url))
        if route is None:
            return 404, {}, json.dumps({"message": "Not Found"}).encode("utf-8")
        status, response_headers, body = route
        if isinstance(body, (dict, list)):
            payload = json.dumps(body).encode("utf-8")
        elif isinstance(body, str):
            payload = body.encode("utf-8")
        else:
            payload = bytes(body)
        return status, response_headers, payload


def _additional_job_ids(case: BenchmarkCase) -> list[int]:
    ids: list[int] = []
    for index in range(1, len(case.additional_jobs) + 1):
        digest = hashlib.sha256(
            f"cairn-benchmark:{case.id}:job:{index}".encode()
        ).hexdigest()
        ids.append(10_000_000 + int(digest[:12], 16) % 90_000_000)
    return ids


def _case_routes(
    case: BenchmarkCase, identity: dict[str, Any]
) -> dict[tuple[str, str], tuple[int, dict[str, str], Any]]:
    base = "https://api.github.com"
    repo = BENCHMARK_REPOSITORY
    run_id = identity["run_id"]
    job_id = identity["job_id"]
    sha = identity["commit_sha"]
    commit_url = f"{base}/repos/{repo}/commits/{sha}"
    routes: dict[tuple[str, str], tuple[int, dict[str, str], Any]] = {}

    routes[("GET", f"{base}/repos/{repo}/actions/runs/{run_id}")] = (
        200,
        {},
        {
            "id": run_id,
            "name": f"benchmark-{case.category}",
            "workflow_id": 1,
            "run_attempt": 1,
            "event": "push",
            "status": "completed",
            "conclusion": "failure",
            "head_branch": "main",
            "head_sha": sha,
            "created_at": "2026-10-17T02:10:00Z",
            "updated_at": _FAKE_FAILURE_TIME,
            "html_url": f"https://github.com/{repo}/actions/runs/{run_id}",
        },
    )
    jobs_payload: list[dict[str, Any]] = [
        {
            "id": job_id,
            "name": case.job_name,
            "status": "completed",
            "conclusion": "failure",
            "started_at": _FAKE_JOB_STARTED,
            "completed_at": _FAKE_FAILURE_TIME,
        }
    ]
    log_targets: list[tuple[int, str | None, str]] = [
        (job_id, case.log, case.evidence_status)
    ]
    for extra_id, extra in zip(
        _additional_job_ids(case), case.additional_jobs, strict=True
    ):
        jobs_payload.append(
            {
                "id": extra_id,
                "name": extra.name,
                "status": "completed",
                "conclusion": extra.conclusion,
                "started_at": _FAKE_JOB_STARTED,
                "completed_at": _FAKE_FAILURE_TIME,
            }
        )
        if extra.conclusion in FAILED_JOB_CONCLUSIONS:
            log_targets.append((extra_id, extra.log, extra.evidence_status))
    routes[
        (
            "GET",
            f"{base}/repos/{repo}/actions/runs/{run_id}/jobs?per_page=100&filter=latest",
        )
    ] = (
        200,
        {},
        {"total_count": len(jobs_payload), "jobs": jobs_payload},
    )
    routes[
        (
            "GET",
            f"{base}/repos/{repo}/actions/runs/{run_id}/artifacts?per_page=100",
        )
    ] = (200, {}, {"total_count": 0, "artifacts": []})
    for target_job_id, job_log, status in log_targets:
        logs_url = f"{base}/repos/{repo}/actions/jobs/{target_job_id}/logs"
        if job_log is not None:
            routes[("GET", logs_url)] = (200, {}, job_log)
            continue
        status_code, message = {
            "expired": (410, "Gone"),
            "missing": (404, "Not Found"),
            "permission_denied": (403, "Resource not accessible by integration"),
            "rate_limited": (429, "API rate limit exceeded"),
            "error": (500, "Internal Server Error"),
        }.get(status, (404, "Not Found"))
        headers = {"Retry-After": "60"} if status_code == 429 else {}
        routes[("GET", logs_url)] = (status_code, headers, {"message": message})

    files: list[dict[str, Any]] = []
    if case.planted_change is not None:
        files.append(
            {
                "filename": case.planted_change.file_path,
                "status": "modified",
                "additions": 1,
                "deletions": 1,
                "patch": case.planted_change.patch,
            }
        )
    for distractor in case.distractor_changes:
        files.append(
            {
                "filename": distractor.file_path,
                "status": "modified",
                "additions": 1,
                "deletions": 1,
                "patch": distractor.patch,
            }
        )
    routes[("GET", commit_url)] = (
        200,
        {},
        {
            "sha": sha,
            "commit": {
                "message": f"change for {case.id}",
                "author": {"name": "Benchmark", "date": _FAKE_CHANGE_TIME},
                "committer": {"name": "Benchmark", "date": _FAKE_CHANGE_TIME},
            },
            "files": files,
        },
    )
    routes[("GET", f"{commit_url}/pulls")] = (200, {}, [])
    routes[("GET", f"{base}/repos/{repo}/commits?per_page=10&sha={sha}")] = (
        200,
        {},
        [
            {
                "sha": sha,
                "commit": {
                    "message": f"change for {case.id}",
                    "author": {"date": _FAKE_CHANGE_TIME},
                },
            }
        ],
    )
    return routes


def collect_case(case: BenchmarkCase) -> CollectionResult:
    """Collect one case through the real GitHub collector via an in-memory API."""
    identity = case_identity(case)
    transport = _SyntheticTransport(_case_routes(case, identity))
    client = GitHubClient("", transport=transport)
    return collect_github_actions(BENCHMARK_REPOSITORY, identity["run_id"], client=client)


# --------------------------------------------------------------------------- #
# Per-case scoring and aggregation
# --------------------------------------------------------------------------- #


@dataclass
class CaseOutcome:
    case_id: str
    category: str
    title: str
    expected_category: str
    predicted_category: str
    classification_correct: bool
    incomplete_evidence: bool
    root_cause_correct: bool
    root_cause_abstention_case: bool
    commit_localized: bool | None
    expected_change: bool
    change_attributed: bool
    evidence_relevant: int
    evidence_total: int
    report_status: str
    result_status: str
    terminal_reason: str
    total_claims: int
    verified_claims: int
    partially_supported_claims: int
    unsupported_claims: int
    inconclusive_claims: int
    causal_claims: int
    latency_ms: float
    cost_usd: float
    tool_errors: int
    transcript_mode: str
    model_called: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _matches_terms(text: str, terms: tuple[tuple[str, ...], ...]) -> bool:
    lowered = text.lower()
    return bool(terms) and all(
        any(term.lower() in lowered for term in group) for group in terms
    )


def _supported_hypotheses(report: InvestigationReport) -> list[Any]:
    return [
        hypothesis
        for hypothesis in report.hypotheses
        if hypothesis.status in ("supported_by_evidence", "supported_by_correlation_only")
    ]


def _score_root_cause(case: BenchmarkCase, report: InvestigationReport) -> tuple[bool, bool]:
    """Return (root_cause_correct, is_abstention_case).

    Usable-evidence cases are correct when a supported hypothesis matches all
    ground-truth term groups. Incomplete-evidence cases are correct when the
    report abstains: inconclusive and no supported root-cause hypothesis.
    """
    supported = _supported_hypotheses(report)
    if case.incomplete_evidence:
        abstained = report.investigation_status == "inconclusive" and not supported
        return abstained, True
    for hypothesis in supported:
        text = f"{hypothesis.statement}\n{hypothesis.explanation}"
        if _matches_terms(text, case.ground_truth.root_cause_terms):
            return True, False
    return False, False


def _score_commit_localization(
    case: BenchmarkCase, report: InvestigationReport
) -> bool | None:
    planted = case.planted_change
    if planted is None:
        return None
    for item in report.relevant_code_changes:
        if (
            item.file_path == planted.file_path
            and item.collection_status in ("ok", "truncated")
        ):
            return True
    return False


def _change_attributed(report: InvestigationReport) -> bool:
    """True when a supported root-cause hypothesis blames code-change evidence.

    Used for no-change cases: a supported hypothesis that cites a changed file
    or a causal claim has attributed the failure to a recent change even when
    the ground truth says no change was responsible. Deterministic baseline
    reports produce no hypotheses, so this is structurally False there.
    """
    change_ids = {item.evidence_id for item in report.relevant_code_changes}
    if not change_ids:
        return False
    claims = {claim.claim_id: claim for claim in report.verification.claims}
    for hypothesis in _supported_hypotheses(report):
        if hypothesis.kind != "root_cause":
            continue
        if any(eid in change_ids for eid in hypothesis.evidence_ids):
            return True
        if any(
            claims[cid].claim_type == "causal"
            for cid in hypothesis.claim_ids
            if cid in claims
        ):
            return True
    return False


def _score_evidence(case: BenchmarkCase, report: InvestigationReport) -> tuple[int, int]:
    """Return (relevant, total) evidence records listed in the report.

    Run, job, commit, history and the planted diff are relevant context. Diff
    records for files declared as unrelated distractors are not relevant.
    """
    distractors = {change.file_path for change in case.distractor_changes}
    relevant = 0
    for item in report.supporting_evidence:
        if item.source_type == "github_diff" and item.file_path in distractors:
            continue
        relevant += 1
    return relevant, len(report.supporting_evidence)


def score_case(
    case: BenchmarkCase,
    result: InvestigationResult,
    *,
    latency_ms: float,
) -> CaseOutcome:
    report = result.report
    expected = case.ground_truth.failure_category
    predicted = report.failure_classification.category
    root_cause_correct, abstention_case = _score_root_cause(case, report)
    relevant, total = _score_evidence(case, report)
    summary = report.verification.summary
    total_claims = report.verification.total_claims
    execution = report.execution
    return CaseOutcome(
        case_id=case.id,
        category=case.category,
        title=case.title,
        expected_category=expected,
        predicted_category=predicted,
        classification_correct=predicted == expected,
        incomplete_evidence=case.incomplete_evidence,
        root_cause_correct=root_cause_correct,
        root_cause_abstention_case=abstention_case,
        commit_localized=_score_commit_localization(case, report),
        expected_change=case.planted_change is not None,
        change_attributed=_change_attributed(report),
        evidence_relevant=relevant,
        evidence_total=total,
        report_status=report.investigation_status,
        result_status=result.status,
        terminal_reason=execution.terminal_reason,
        total_claims=total_claims,
        verified_claims=int(summary.get("verified", 0)),
        partially_supported_claims=int(summary.get("partially_supported", 0)),
        unsupported_claims=int(summary.get("unsupported", 0)),
        inconclusive_claims=int(summary.get("inconclusive", 0)),
        causal_claims=report.verification.causal_claims,
        latency_ms=round(latency_ms, 1),
        cost_usd=round(float(execution.cost_usd or 0.0), 6),
        tool_errors=int(execution.tool_errors or 0),
        transcript_mode=execution.transcript_mode,
        model_called=bool(execution.model_called),
    )


def run_benchmark(
    dataset: BenchmarkDataset,
    *,
    live: bool = False,
    provider: Any = None,
    settings: Settings | None = None,
    budget: Budget | None = None,
    progress: Callable[[str], None] | None = None,
    case_ids: Sequence[str] | None = None,
    categories: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Run the benchmark and return a machine-readable result payload."""
    if categories:
        unknown = [c for c in categories if c not in BENCHMARK_CATEGORIES]
        if unknown:
            raise BenchmarkError(
                f"unknown category filter(s) {unknown}; valid categories: "
                f"{list(BENCHMARK_CATEGORIES)}"
            )
    selected = list(dataset.cases)
    if categories:
        wanted = set(categories)
        selected = [case for case in selected if case.category in wanted]
    if case_ids:
        wanted_ids = set(case_ids)
        known_ids = {case.id for case in dataset.cases}
        missing_ids = sorted(wanted_ids - known_ids)
        if missing_ids:
            raise BenchmarkError(f"unknown case id(s): {missing_ids}")
        selected = [case for case in selected if case.id in wanted_ids]
    if not selected:
        raise BenchmarkError("no benchmark cases selected")

    resolved_settings = settings or load_settings()
    mode: BenchmarkMode = "live_model" if live else "deterministic_baseline"
    live_model = False
    provider_name: str | None = None
    model_name: str | None = None
    if live:
        if provider is None:
            raise BenchmarkError(
                "live benchmark evaluation requires a configured model provider; "
                "run without --live for the deterministic baseline"
            )
        detected_mode, is_live, provider_name, model_name = provider_metadata(
            provider, resolved_settings, None
        )
        if not is_live or detected_mode != "live_model":
            raise BenchmarkError(
                "live benchmark evaluation refuses mock/replay providers so scripted "
                "output is never reported as live accuracy"
            )
        live_model = True
    else:
        provider_name = "deterministic"
        model_name = None
        provider = None

    budget_template = budget or Budget(
        max_steps=resolved_settings.max_steps,
        max_cost_usd=resolved_settings.max_cost_usd,
    )
    outcomes: list[CaseOutcome] = []
    for index, case in enumerate(selected, start=1):
        if progress is not None:
            progress(f"[{index}/{len(selected)}] {case.id} ({case.category}): {case.title}")
        start = time.perf_counter()
        collection = collect_case(case)
        if live:
            result = investigate_collected(
                collection,
                provider=provider,
                settings=resolved_settings,
                budget=replace(
                    budget_template,
                    steps_used=0,
                    tokens_used=0,
                    cost_usd=0.0,
                    output_retries_used=0,
                ),
            )
        else:
            result = run_deterministic_investigation(collection, settings=resolved_settings)
        latency_ms = (time.perf_counter() - start) * 1000.0
        outcomes.append(score_case(case, result, latency_ms=latency_ms))

    return summarise(
        outcomes,
        dataset=dataset,
        mode=mode,
        live_model=live_model,
        provider=provider_name,
        model=model_name,
    )


def _rate(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator / denominator, 4)


def _subset_summary(outcomes: Sequence[CaseOutcome]) -> dict[str, Any]:
    count = len(outcomes)
    usable = [o for o in outcomes if not o.incomplete_evidence]
    inconclusive = sum(1 for o in outcomes if o.report_status == "inconclusive")
    classified = sum(1 for o in outcomes if o.classification_correct)
    root = sum(1 for o in usable if o.root_cause_correct)
    return {
        "cases": count,
        "classification_accuracy": _rate(classified, count),
        "root_cause_accuracy": _rate(root, len(usable)),
        "root_cause_cases": len(usable),
        "inconclusive_rate": _rate(inconclusive, count),
    }


def _metrics(outcomes: Sequence[CaseOutcome]) -> dict[str, Any]:
    count = len(outcomes)
    classification_correct = sum(1 for o in outcomes if o.classification_correct)
    usable = [o for o in outcomes if not o.incomplete_evidence]
    root_cause_correct = sum(1 for o in usable if o.root_cause_correct)
    localized = [o for o in outcomes if o.commit_localized is not None]
    localized_correct = sum(1 for o in localized if o.commit_localized)
    no_change = [
        o for o in outcomes if not o.incomplete_evidence and not o.expected_change
    ]
    no_change_attributed = sum(1 for o in no_change if o.change_attributed)
    evidence_relevant = sum(o.evidence_relevant for o in outcomes)
    evidence_total = sum(o.evidence_total for o in outcomes)
    total_claims = sum(o.total_claims for o in outcomes)
    unsupported_claims = sum(o.unsupported_claims for o in outcomes)
    verified_claims = sum(o.verified_claims for o in outcomes)
    partially_supported = sum(o.partially_supported_claims for o in outcomes)
    inconclusive_claims = sum(o.inconclusive_claims for o in outcomes)
    causal_claims = sum(o.causal_claims for o in outcomes)
    inconclusive_reports = sum(1 for o in outcomes if o.report_status == "inconclusive")
    abstention = [o for o in outcomes if o.root_cause_abstention_case]
    abstention_correct = sum(1 for o in abstention if o.root_cause_correct)
    tool_error_cases = sum(1 for o in outcomes if o.tool_errors > 0)
    tool_errors = sum(o.tool_errors for o in outcomes)
    total_cost = sum(o.cost_usd for o in outcomes)
    latencies = [o.latency_ms for o in outcomes]
    return {
        "cases": count,
        "classification_accuracy": _rate(classification_correct, count),
        "root_cause_accuracy": _rate(root_cause_correct, len(usable)),
        "root_cause_cases": len(usable),
        "commit_localization_accuracy": _rate(localized_correct, len(localized)),
        "commit_localization_cases": len(localized),
        "no_change_cases": len(no_change),
        "no_change_false_attribution_rate": _rate(
            no_change_attributed, len(no_change)
        ),
        "evidence_precision": _rate(evidence_relevant, evidence_total),
        "evidence_items_relevant": evidence_relevant,
        "evidence_items_total": evidence_total,
        "unsupported_claim_rate": _rate(unsupported_claims, total_claims),
        "claim_counts": {
            "total": total_claims,
            "verified": verified_claims,
            "partially_supported": partially_supported,
            "unsupported": unsupported_claims,
            "inconclusive": inconclusive_claims,
            "causal": causal_claims,
        },
        "inconclusive_rate": _rate(inconclusive_reports, count),
        "abstention_accuracy": _rate(abstention_correct, len(abstention)),
        "abstention_cases": len(abstention),
        "median_latency_ms": round(statistics.median(latencies), 1) if latencies else None,
        "cost_per_investigation_usd": round(total_cost / count, 6) if count else None,
        "total_cost_usd": round(total_cost, 6),
        "tool_execution_failures": tool_errors,
        "cases_with_tool_errors": tool_error_cases,
    }


def summarise(
    outcomes: Sequence[CaseOutcome],
    *,
    dataset: BenchmarkDataset,
    mode: BenchmarkMode,
    live_model: bool,
    provider: str | None,
    model: str | None,
) -> dict[str, Any]:
    """Aggregate case outcomes into the stable machine-readable payload."""
    if not outcomes:
        raise BenchmarkError("no benchmark outcomes to summarise")
    if mode == "deterministic_baseline":
        note = (
            "Synthetic labeled fixtures evaluated with deterministic_baseline: no "
            "model was invoked. Measures evidence collection, deterministic failure "
            "classification, evidence relevance, planted-change localization, "
            "abstention on incomplete evidence and no-change false attribution "
            "(structurally 0.0 here because no hypotheses are produced). Root-cause "
            "accuracy, claim verification and unsupported-claim rate require "
            "live-model evaluation and must not be read as live-model accuracy."
        )
    else:
        note = (
            "Synthetic labeled fixtures evaluated with an opt-in live model provider. "
            "Results are non-deterministic, cost tokens, and are not evidence of "
            "accuracy on real repositories."
        )
    by_category: dict[str, Any] = {}
    for category in sorted({outcome.category for outcome in outcomes}):
        subset = [o for o in outcomes if o.category == category]
        by_category[category] = _subset_summary(subset)
    usable = [o for o in outcomes if not o.incomplete_evidence]
    incomplete = [o for o in outcomes if o.incomplete_evidence]
    no_change = [o for o in usable if not o.expected_change]
    return {
        "schema_version": BENCHMARK_SCHEMA_VERSION,
        "mode": mode,
        "live_model": live_model,
        "provider": provider,
        "model": model,
        "note": note,
        "dataset": {
            "name": dataset.name,
            "description": dataset.description,
            "digest": dataset.digest,
            "cases_total": len(dataset.cases),
            "cases_evaluated": len(outcomes),
            "categories": dataset.category_counts(),
            "synthetic": True,
        },
        "metrics": _metrics(outcomes),
        "by_category": by_category,
        "by_subset": {
            "usable_evidence": _subset_summary(usable),
            "incomplete_evidence": _subset_summary(incomplete),
            "no_change": _subset_summary(no_change),
        },
        "outcomes": [outcome.to_dict() for outcome in outcomes],
    }


def format_benchmark_text(results: dict[str, Any]) -> str:
    """Render a human-readable summary of a benchmark payload."""
    metrics = results["metrics"]
    dataset = results["dataset"]
    lines: list[str] = []
    lines.append(f"Cairn benchmark ({results['mode']})")
    lines.append(f"Dataset: {dataset['name']} | cases evaluated: {dataset['cases_evaluated']}"
                 f" / {dataset['cases_total']} | synthetic labeled fixtures")
    if results["mode"] == "deterministic_baseline":
        lines.append(
            "Mode: deterministic_baseline (no model invoked; root-cause accuracy and "
            "claim metrics require --live)"
        )
    else:
        lines.append(
            f"Mode: live_model (provider={results.get('provider')} "
            f"model={results.get('model')}); opt-in and non-deterministic"
        )
    lines.append("")
    lines.append("Metrics")
    lines.append(f"  Failure classification accuracy : {_fmt(metrics['classification_accuracy'])}")
    lines.append(
        f"  Root-cause accuracy             : {_fmt(metrics['root_cause_accuracy'])} "
        f"({metrics['root_cause_cases']} usable-evidence cases)"
    )
    lines.append(
        f"  Commit localization             : {_fmt(metrics['commit_localization_accuracy'])} "
        f"({metrics['commit_localization_cases']} cases with planted changes)"
    )
    lines.append(
        f"  No-change false attribution    : "
        f"{_fmt(metrics['no_change_false_attribution_rate'])} "
        f"({metrics['no_change_cases']} usable cases without a planted change)"
    )
    lines.append(
        f"  Evidence precision              : {_fmt(metrics['evidence_precision'])} "
        f"({metrics['evidence_items_relevant']}/{metrics['evidence_items_total']} listed "
        "evidence items relevant)"
    )
    lines.append(
        f"  Unsupported claim rate          : {_fmt(metrics['unsupported_claim_rate'])} "
        f"({metrics['claim_counts']['unsupported']}/{metrics['claim_counts']['total']} claims)"
    )
    lines.append(
        f"  Inconclusive rate               : {_fmt(metrics['inconclusive_rate'])}"
    )
    lines.append(
        f"  Abstention (incomplete evidence): {_fmt(metrics['abstention_accuracy'])} "
        f"({metrics['abstention_cases']} cases)"
    )
    lines.append(f"  Median latency                  : {metrics['median_latency_ms']} ms")
    lines.append(
        f"  Cost per investigation          : ${metrics['cost_per_investigation_usd']} "
        f"(total ${metrics['total_cost_usd']})"
    )
    lines.append(
        f"  Tool execution failures         : {metrics['tool_execution_failures']} "
        f"(in {metrics['cases_with_tool_errors']} cases)"
    )
    lines.append("")
    lines.append("By category")
    for category, summary in results["by_category"].items():
        lines.append(
            f"  {category:<20} cases={summary['cases']:<3} "
            f"classification={_fmt(summary['classification_accuracy'])} "
            f"root_cause={_fmt(summary['root_cause_accuracy'])} "
            f"inconclusive={_fmt(summary['inconclusive_rate'])}"
        )
    lines.append("")
    lines.append("Note: " + results["note"])
    return "\n".join(lines) + "\n"


def _fmt(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:.3f}"


# --------------------------------------------------------------------------- #
# CLI command
# --------------------------------------------------------------------------- #


def run_benchmark_command(args: Any) -> int:
    """Execute ``cairn benchmark run`` from parsed CLI arguments."""
    from cairn.loop import build_provider
    from cairn.providers import ProviderError

    try:
        dataset = load_dataset(args.dataset if args.dataset else None)
    except BenchmarkError as exc:
        print(f"cairn: error: {exc}", file=sys.stderr)
        return 2

    live = bool(getattr(args, "live", False))
    settings: Settings | None = None
    provider: Any = None
    budget: Budget | None = None
    if live:
        settings = load_settings()
        try:
            provider = build_provider(settings)
        except ProviderError as exc:
            print(f"cairn: error: {exc}", file=sys.stderr)
            return 2
        budget = Budget(
            max_steps=settings.max_steps,
            max_cost_usd=settings.max_cost_usd,
        )

    def progress(message: str) -> None:
        if not getattr(args, "quiet", False):
            print(f"cairn: {message}", file=sys.stderr)

    try:
        results = run_benchmark(
            dataset,
            live=live,
            provider=provider,
            settings=settings,
            budget=budget,
            progress=progress,
            case_ids=getattr(args, "case_ids", None),
            categories=getattr(args, "category", None),
        )
    except BenchmarkError as exc:
        print(f"cairn: error: {exc}", file=sys.stderr)
        return 2

    if getattr(args, "output", None):
        output_path = Path(args.output).expanduser()
        try:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(
                json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
        except OSError as exc:
            print(f"cairn: error: cannot write {output_path}: {exc}", file=sys.stderr)
            return 2
        if not getattr(args, "quiet", False):
            print(f"cairn: wrote {output_path}", file=sys.stderr)

    if getattr(args, "format", "text") == "json":
        print(json.dumps(results, indent=2, ensure_ascii=False))
    else:
        sys.stdout.write(format_benchmark_text(results))
    return 0


__all__ = [
    "BENCHMARK_CATEGORIES",
    "BENCHMARK_SCHEMA_VERSION",
    "BenchmarkCase",
    "BenchmarkDataset",
    "BenchmarkError",
    "CaseOutcome",
    "FileChange",
    "GroundTruth",
    "case_identity",
    "collect_case",
    "default_dataset_path",
    "format_benchmark_text",
    "load_dataset",
    "parse_dataset",
    "run_benchmark",
    "run_benchmark_command",
    "score_case",
    "summarise",
]
