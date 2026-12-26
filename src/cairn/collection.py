"""Deterministic evidence collection shared by local and GitHub investigation.

Collection never calls a model. It reads bounded local inputs, scrubs secrets
before anything is stored, and records missing or failed inputs as evidence
with a non-ok collection status instead of silently dropping them.
"""

from __future__ import annotations

import contextlib
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from cairn import codeintel
from cairn.build_inputs import (
    MAX_BUILD_LOG_BYTES,
    collect_build_tool_logs,
    collect_container_build_logs,
)
from cairn.codeintel import GitError
from cairn.evidence import BlobStore, EvidenceCatalog
from cairn.local_inputs import MAX_JUNIT_BYTES, collect_junit_reports
from cairn.sarif_inputs import MAX_SARIF_BYTES, collect_sarif_reports
from cairn.scrubbing import scrub_text

MAX_LOCAL_LOG_BYTES = 2 * 1024 * 1024
MAX_HISTORY_CHARS = 16_000


class CollectionError(ValueError):
    """A caller-supplied input for collection is invalid (not an API failure)."""


@dataclass
class CollectionResult:
    """Everything deterministic collection produced, ready for investigation."""

    catalog: EvidenceCatalog
    source: Literal["github_actions", "local"]
    task: str
    repository: str | None = None
    commit_sha: str | None = None
    incident_time: str | None = None
    collection_issues: tuple[str, ...] = ()
    workflow: dict[str, Any] = field(default_factory=dict)
    refs: dict[str, Any] = field(default_factory=dict)

    def workflow_info(self) -> dict[str, Any]:
        """Stable workflow section for reports (never contains secrets)."""
        if self.workflow:
            return {
                "provider": self.workflow.get("provider", self.source),
                "repository": self.workflow.get("repository", self.repository),
                "run_id": self.workflow.get("run_id"),
                "run_attempt": self.workflow.get("run_attempt"),
                "workflow_id": self.workflow.get("workflow_id"),
                "workflow_name": self.workflow.get("workflow_name"),
                "event": self.workflow.get("event"),
                "head_branch": self.workflow.get("head_branch"),
                "head_sha": self.workflow.get("head_sha", self.commit_sha),
                "status": self.workflow.get("status"),
                "conclusion": self.workflow.get("conclusion"),
                "html_url": self.workflow.get("html_url"),
                "failed_jobs": list(self.workflow.get("failed_jobs", [])),
                "associated_pull_requests": list(
                    self.workflow.get("associated_pull_requests", [])
                ),
            }
        return {
            "provider": "local",
            "repository": self.repository,
            "run_id": None,
            "run_attempt": None,
            "workflow_id": None,
            "workflow_name": None,
            "event": None,
            "head_branch": None,
            "head_sha": self.commit_sha,
            "status": None,
            "conclusion": None,
            "html_url": None,
            "failed_jobs": [],
            "associated_pull_requests": [],
        }


def local_task(
    repo_root: Path,
    failure_name: str | None,
    junit_names: Sequence[str] = (),
    build_names: Sequence[str] = (),
    container_names: Sequence[str] = (),
    sarif_names: Sequence[str] = (),
) -> str:
    parts: list[str] = []
    if failure_name is not None:
        parts.append(f"CI failure log `{failure_name}`")
    if junit_names:
        rendered = ", ".join(f"`{name}`" for name in junit_names)
        parts.append(f"JUnit XML report(s) {rendered}")
    if build_names:
        rendered = ", ".join(f"`{name}`" for name in build_names)
        parts.append(f"build tool log(s) {rendered}")
    if container_names:
        rendered = ", ".join(f"`{name}`" for name in container_names)
        parts.append(f"container build log(s) {rendered}")
    if sarif_names:
        rendered = ", ".join(f"`{name}`" for name in sarif_names)
        parts.append(f"SARIF report(s) {rendered}")
    subject = parts[0] if len(parts) <= 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
    if not subject:
        subject = "Local CI inputs"
    return (
        f"{subject} in repository `{repo_root.name}`. "
        "Investigate the failure, cite normalized evidence IDs, and correlate it "
        "with code changes only where the evidence supports that."
    )


def collect_local_failure(
    repo_root: Path | str,
    failure_path: Path | str | None = None,
    *,
    junit_paths: Sequence[Path | str] = (),
    build_log_paths: Sequence[Path | str] = (),
    container_log_paths: Sequence[Path | str] = (),
    sarif_paths: Sequence[Path | str] = (),
    catalog: EvidenceCatalog | None = None,
    blob_store: BlobStore | None = None,
    max_log_bytes: int = MAX_LOCAL_LOG_BYTES,
    max_junit_bytes: int = MAX_JUNIT_BYTES,
    max_build_bytes: int = MAX_BUILD_LOG_BYTES,
    max_sarif_bytes: int = MAX_SARIF_BYTES,
) -> CollectionResult:
    """Collect local CI inputs (logs, JUnit, build/container logs, SARIF) and git."""
    root = Path(repo_root).expanduser()
    if not root.exists() or not root.is_dir():
        raise CollectionError(f"repository path is not a directory: {root}")
    root = root.resolve()
    junit_list = list(junit_paths)
    build_list = list(build_log_paths)
    container_list = list(container_log_paths)
    sarif_list = list(sarif_paths)
    if failure_path is None and not (
        junit_list or build_list or container_list or sarif_list
    ):
        raise CollectionError(
            "at least one local input is required: a failure log, JUnit XML report, "
            "build log, container build log, or SARIF report"
        )
    failure: Path | None = None
    if failure_path is not None:
        failure = Path(failure_path).expanduser()
        if not failure.exists():
            raise CollectionError(f"failure log does not exist: {failure}")
        if not failure.is_file():
            raise CollectionError(f"failure log is not a regular file: {failure}")
        failure = failure.resolve()

    if catalog is None:
        catalog = EvidenceCatalog(blob_store=blob_store)
    issues: list[str] = []

    log_record = None
    if failure is not None:
        raw = failure.read_bytes() if failure.stat().st_size <= max_log_bytes + 1 else (
            failure.open("rb").read(max_log_bytes + 1)
        )
        truncated = len(raw) > max_log_bytes
        if truncated:
            raw = raw[:max_log_bytes]
        text = raw.decode("utf-8", errors="replace")
        scrubbed, redactions = scrub_text(text)
        provenance: dict[str, str] = {
            "collector": "local",
            "file": failure.name,
            "redactions": str(redactions),
        }
        if truncated:
            provenance["truncated_at_bytes"] = str(max_log_bytes)
        log_record = catalog.add(
            source_type="local_log",
            source_id=f"local-log/{failure.name}",
            content=scrubbed,
            collection_status="truncated" if truncated else "ok",
            repository=root.name,
            provenance=provenance,
        )
        if truncated:
            issues.append(f"failure log exceeded {max_log_bytes} bytes and was truncated")

    junit_records, junit_issues = collect_junit_reports(
        catalog,
        junit_list,
        repository=root.name,
        max_bytes=max_junit_bytes,
    )
    issues.extend(junit_issues)

    build_records, build_issues = collect_build_tool_logs(
        catalog,
        build_list,
        repository=root.name,
        max_bytes=max_build_bytes,
    )
    issues.extend(build_issues)

    container_records, container_issues = collect_container_build_logs(
        catalog,
        container_list,
        repository=root.name,
        max_bytes=max_build_bytes,
    )
    issues.extend(container_issues)

    sarif_records, sarif_issues = collect_sarif_reports(
        catalog,
        sarif_list,
        repository=root.name,
        max_bytes=max_sarif_bytes,
    )
    issues.extend(sarif_issues)

    # Recent git history is collected deterministically if the directory is a repo.
    try:
        history = codeintel.recent_changes(root, limit=10)
    except GitError as exc:
        issues.append(f"git history unavailable: {scrub_text(str(exc))[0]}")
    else:
        scrubbed_history, history_redactions = scrub_text(history)
        catalog.add(
            source_type="git_history",
            source_id="local/git-history",
            content=scrubbed_history[:MAX_HISTORY_CHARS],
            repository=root.name,
            provenance={
                "collector": "local-git",
                "redactions": str(history_redactions),
            },
        )

    junit_names = [
        Path(raw).name for raw in junit_list if isinstance(raw, (str, Path)) and str(raw)
    ]
    build_names = [
        Path(raw).name for raw in build_list if isinstance(raw, (str, Path)) and str(raw)
    ]
    container_names = [
        Path(raw).name for raw in container_list if isinstance(raw, (str, Path)) and str(raw)
    ]
    sarif_names = [
        Path(raw).name for raw in sarif_list if isinstance(raw, (str, Path)) and str(raw)
    ]
    refs: dict[str, Any] = {
        "junit_evidence_ids": [r.evidence_id for r in junit_records],
        "build_evidence_ids": [r.evidence_id for r in build_records],
        "container_evidence_ids": [r.evidence_id for r in container_records],
        "sarif_evidence_ids": [r.evidence_id for r in sarif_records],
    }
    if log_record is not None:
        refs["failure_evidence_id"] = log_record.evidence_id
    return CollectionResult(
        catalog=catalog,
        source="local",
        task=local_task(
            root,
            failure.name if failure is not None else None,
            junit_names,
            build_names,
            container_names,
            sarif_names,
        ),
        repository=root.name,
        collection_issues=tuple(issues),
        refs=refs,
    )


def safe_add_missing(
    catalog: EvidenceCatalog,
    *,
    source_type: str,
    source_id: str,
    collection_status: str,
    reason: str,
    repository: str | None = None,
    commit_sha: str | None = None,
    timestamp: str | None = None,
    provenance: dict[str, Any] | None = None,
):
    """Record a failed collection attempt as evidence instead of dropping it."""
    prov: dict[str, Any] = {"collector": "cairn", "reason": reason[:500]}
    prov.update(provenance or {})
    with contextlib.suppress(ValueError):
        return catalog.add(
            source_type=source_type,
            source_id=source_id,
            content=None,
            collection_status=collection_status,  # type: ignore[arg-type]
            timestamp=timestamp,
            repository=repository,
            commit_sha=commit_sha,
            provenance=prov,
        )
    return None
