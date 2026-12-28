"""GitHub Actions ingestion over the supported GitHub REST API.

This module is the only place that knows GitHub's REST shapes. Everything it
collects is normalized into the immutable evidence catalog; no model sees the
access token, and every failure mode (expired or missing logs, permission and
rate-limit errors, oversized or malformed responses, unsafe redirects) is
recorded as collection evidence and an issue rather than being hidden.

Auth: a token from ``GITHUB_TOKEN`` or ``GH_TOKEN`` is sent only as an
``Authorization: Bearer`` header to the configured HTTPS API origin. Redirects
are followed at most three times, only to HTTPS (or loopback HTTP for local
tests), and the Authorization header is stripped whenever the host changes.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from cairn.collection import CollectionResult, safe_add_missing
from cairn.evidence import BlobStore, EvidenceCatalog
from cairn.scrubbing import scrub_text

GITHUB_API_DEFAULT = "https://api.github.com"
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
REQUEST_TIMEOUT_S = 10.0
MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_LOG_BYTES = 2 * 1024 * 1024
MAX_REQUESTS = 30
MAX_REDIRECTS = 3
MAX_JOBS = 100
MAX_FAILED_JOBS = 5
MAX_DIFF_FILES = 25
MAX_PATCH_CHARS = 4000
MAX_COMMIT_MESSAGE_CHARS = 2000
MAX_RECENT_COMMITS = 10
MAX_PULLS = 5
MAX_PR_FILES = 50
MAX_WORKFLOW_BYTES = 256 * 1024
MAX_WORKFLOW_PATH_CHARS = 300
MAX_LOG_ANNOTATIONS = 20
MAX_ANNOTATION_MESSAGE_CHARS = 500
MAX_ANNOTATION_TITLE_CHARS = 120
MAX_ANNOTATION_FILE_CHARS = 300
MAX_STEP_LOG_BYTES = 256 * 1024
MAX_FAILED_STEP_LOGS = 5
MAX_FAILED_STEPS_PER_JOB = 2
MAX_ARTIFACTS = 100

FAILED_CONCLUSIONS = frozenset({"failure", "timed_out", "startup_failure"})
FAILED_JOB_CONCLUSIONS = frozenset({"failure", "timed_out", "startup_failure"})
FAILED_STEP_CONCLUSIONS = frozenset({"failure", "timed_out", "cancelled"})

_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
_API_PATH_RE = re.compile(r"^(/[A-Za-z0-9._-]+)*$")
_WORKFLOW_PATH_RE = re.compile(r"^\.github/workflows/[A-Za-z0-9._-]+\.ya?ml$")
_LEADING_TIMESTAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T[0-9:.+\-Z]+\s+")
_COMMAND_ANNOTATION_RE = re.compile(r"^::(error|warning)(?: ([^:]*))?::(.*)$")
_HASH_ANNOTATION_RE = re.compile(r"^##\[(error|warning)\]\s*(.*)$")
_COMMAND_ESCAPE_RE = re.compile(r"%([0-9A-Fa-f]{2})")
_COMMAND_ESCAPES = {"25": "%", "0D": "\r", "0A": "\n", "3A": ":", "2C": ","}

# (method, url, headers, timeout_s, max_bytes) -> (status, headers, body)
Transport = Callable[
    [str, str, dict[str, str], float, int], tuple[int, Mapping[str, str], bytes]
]


class GitHubAPIError(RuntimeError):
    """Typed, already-scrubbed GitHub API or configuration failure."""

    def __init__(
        self,
        kind: str,
        status: int | None = None,
        detail: str = "",
        retry_after_s: float | None = None,
    ) -> None:
        self.kind = kind
        self.status = status
        self.detail = detail[:300]
        self.retry_after_s = retry_after_s
        label = kind + (f" (HTTP {status})" if status is not None else "")
        message = f"GitHub API {label}" + (f": {detail}" if detail else "")
        super().__init__(message)


class GitHubEventError(ValueError):
    """Malformed or unsupported webhook event payload."""


def github_token_from_env(env: Mapping[str, str] | None = None) -> str:
    """Return the first configured token, or '' for unauthenticated access."""
    source = os.environ if env is None else env
    for name in ("GITHUB_TOKEN", "GH_TOKEN"):
        value = source.get(name, "")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def validate_repository(repository: object) -> str:
    if not isinstance(repository, str):
        raise GitHubAPIError("configuration", None, "repository must be 'owner/name'")
    candidate = repository.strip()
    if (
        len(candidate) > 150
        or not _REPO_RE.match(candidate)
        or any(part in (".", "..") for part in candidate.split("/"))
    ):
        raise GitHubAPIError(
            "configuration", None, "repository must look like 'owner/name' (letters, digits, . _ -)"
        )
    return candidate


def parse_positive_int(value: object, label: str, *, max_value: int = 10**15) -> int:
    if isinstance(value, bool):
        raise GitHubAPIError("configuration", None, f"{label} must be a positive integer")
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and value.isdigit() and len(value) <= 18:
        number = int(value)
    else:
        raise GitHubAPIError("configuration", None, f"{label} must be a positive integer")
    if number < 1 or number > max_value:
        raise GitHubAPIError("configuration", None, f"{label} is out of range")
    return number


def validate_commit_sha(value: str, label: str = "commit SHA") -> str:
    if not isinstance(value, str) or not _SHA_RE.match(value.strip()):
        raise GitHubAPIError("configuration", None, f"{label} must be 7-40 hex characters")
    return value.strip()


def validate_workflow_path(value: object) -> str:
    """Validate a repository-relative ``.github/workflows/*.yml|yaml`` path."""
    if not isinstance(value, str):
        raise GitHubAPIError(
            "configuration", None, "workflow path must be a .github/workflows YAML file"
        )
    path = value.strip()
    if (
        not path
        or len(path) > MAX_WORKFLOW_PATH_CHARS
        or any(ch in path for ch in "\r\n\t\x00\\")
        or not _WORKFLOW_PATH_RE.match(path)
        or any(part in (".", "..") for part in path.split("/"))
    ):
        raise GitHubAPIError(
            "configuration",
            None,
            "workflow path must be a relative .github/workflows/*.yml or *.yaml file",
        )
    return path


def validate_api_url(base: object) -> str:
    """Validate the GitHub API origin (HTTPS only; loopback HTTP for tests)."""
    if not isinstance(base, str):
        raise GitHubAPIError("configuration", None, "GitHub API URL must be a string")
    candidate = base.strip()
    if (
        not candidate
        or len(candidate) > 300
        or any(ch in candidate for ch in "\r\n\t\x00 ")
    ):
        raise GitHubAPIError("configuration", None, "invalid GitHub API URL")
    parts = urlsplit(candidate)
    scheme = parts.scheme.lower()
    if scheme not in ("https", "http"):
        raise GitHubAPIError("configuration", None, "GitHub API URL must use https")
    if parts.username is not None or parts.password is not None:
        raise GitHubAPIError("configuration", None, "GitHub API URL must not embed credentials")
    if parts.query or parts.fragment:
        raise GitHubAPIError(
            "configuration", None, "GitHub API URL must not contain query/fragment"
        )
    host = parts.hostname
    if not host:
        raise GitHubAPIError("configuration", None, "GitHub API URL needs a host")
    if scheme == "http" and host not in LOOPBACK_HOSTS:
        raise GitHubAPIError("configuration", None, "GitHub API URL must use https")
    path = parts.path.rstrip("/")
    if path and (not _API_PATH_RE.match(path) or ".." in path.split("/")):
        raise GitHubAPIError("configuration", None, "invalid GitHub API URL path")
    return f"{scheme}://{parts.netloc}{path}"


def _validate_redirect_target(current_url: str, location: str) -> str:
    if not isinstance(location, str) or not location or len(location) > 4000:
        raise GitHubAPIError("redirect", None, "invalid redirect target")
    if any(ch in location for ch in "\r\n\t\x00"):
        raise GitHubAPIError("redirect", None, "invalid redirect target")
    target = urljoin(current_url, location)
    parts = urlsplit(target)
    scheme = parts.scheme.lower()
    host = parts.hostname
    if scheme not in ("https", "http") or not host:
        raise GitHubAPIError("redirect", None, "redirect target must be an absolute HTTP(S) URL")
    if parts.username is not None or parts.password is not None:
        raise GitHubAPIError("redirect", None, "redirect target must not embed credentials")
    if scheme == "http" and host not in LOOPBACK_HOSTS:
        raise GitHubAPIError("redirect", None, "refusing redirect to plain HTTP")
    if parts.fragment:
        raise GitHubAPIError("redirect", None, "redirect target must not contain a fragment")
    return target


def _error_detail(body: bytes, token: str = "") -> str:
    text = body.decode("utf-8", errors="replace")[:4000]
    message = text
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        data = None
    if isinstance(data, dict):
        parts: list[str] = []
        if isinstance(data.get("message"), str):
            parts.append(data["message"])
        if isinstance(data.get("documentation_url"), str):
            parts.append(data["documentation_url"])
        if parts:
            message = " | ".join(parts)
    cleaned, _ = scrub_text(" ".join(message.split()), [token])
    return cleaned[:280]


def _parse_retry_after(headers: Mapping[str, str]) -> float | None:
    try:
        value = float(headers.get("retry-after", ""))
    except (TypeError, ValueError):
        return None
    return value if 0 <= value <= 86_400 else None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def _urllib_transport(
    method: str, url: str, headers: dict[str, str], timeout_s: float, max_bytes: int
) -> tuple[int, dict[str, str], bytes]:
    """Default transport: stdlib urllib, no automatic redirects, bounded read."""
    opener = urllib.request.build_opener(_NoRedirect())
    request = urllib.request.Request(url, method=method, headers=headers)
    try:
        with opener.open(request, timeout=timeout_s) as response:
            status = int(getattr(response, "status", response.getcode()))
            response_headers = {str(k).lower(): str(v) for k, v in response.headers.items()}
            body = response.read(max_bytes + 1)
            return status, response_headers, body
    except urllib.error.HTTPError as exc:
        response_headers = {str(k).lower(): str(v) for k, v in (exc.headers or {}).items()}
        try:
            body = exc.read(max_bytes + 1)
        except OSError:
            body = b""
        return int(exc.code), response_headers, body


class GitHubClient:
    """Minimal read-only GitHub REST client with bounded requests and responses."""

    def __init__(
        self,
        token: str = "",
        *,
        api_url: str | None = None,
        transport: Transport | None = None,
        timeout_s: float = REQUEST_TIMEOUT_S,
        max_json_bytes: int = MAX_JSON_BYTES,
        max_log_bytes: int = MAX_LOG_BYTES,
        max_step_log_bytes: int = MAX_STEP_LOG_BYTES,
        max_workflow_bytes: int = MAX_WORKFLOW_BYTES,
        max_requests: int = MAX_REQUESTS,
    ) -> None:
        self._token = token.strip() if isinstance(token, str) else ""
        base = api_url if api_url is not None else (
            os.environ.get("GITHUB_API_URL", "") or GITHUB_API_DEFAULT
        )
        self.api_url = validate_api_url(base)
        self._transport = transport or _urllib_transport
        self.timeout_s = float(timeout_s)
        self.max_json_bytes = int(max_json_bytes)
        self.max_log_bytes = int(max_log_bytes)
        self.max_step_log_bytes = int(max_step_log_bytes)
        self.max_workflow_bytes = int(max_workflow_bytes)
        self.max_requests = int(max_requests)
        self.request_count = 0

    @property
    def configured(self) -> bool:
        return bool(self._token)

    def scrub(self, text: str) -> str:
        """Scrub the active token and known secret patterns from text."""
        return self.scrub_with_count(text)[0]

    def scrub_with_count(self, text: str) -> tuple[str, int]:
        return scrub_text(text, [self._token] if self._token else [])

    def _error_from_response(
        self, status: int, headers: Mapping[str, str], body: bytes
    ) -> GitHubAPIError:
        detail = _error_detail(body, self._token)
        lower = detail.lower()
        if status == 401:
            return GitHubAPIError("auth", status, detail)
        if status == 403:
            rate_limited = (
                headers.get("x-ratelimit-remaining") == "0"
                or "rate limit" in lower
                or "secondary rate" in lower
            )
            kind = "rate_limited" if rate_limited else "forbidden"
            return GitHubAPIError(kind, status, detail, _parse_retry_after(headers))
        if status == 404:
            return GitHubAPIError("not_found", status, detail)
        if status == 410:
            return GitHubAPIError("gone", status, detail)
        if status == 429:
            return GitHubAPIError("rate_limited", status, detail, _parse_retry_after(headers))
        if 300 <= status < 400:
            return GitHubAPIError("redirect", status, "redirect missing a usable Location header")
        if status >= 500:
            return GitHubAPIError("server", status, detail)
        return GitHubAPIError("http_error", status, detail)

    def _request(
        self,
        method: str,
        path: str,
        *,
        accept: str = "application/vnd.github+json",
        max_bytes: int | None = None,
        allow_truncate: bool = False,
    ) -> tuple[int, Mapping[str, str], bytes, bool]:
        if self.request_count >= self.max_requests:
            raise GitHubAPIError(
                "request_limit", None, f"request budget of {self.max_requests} exceeded"
            )
        self.request_count += 1
        limit = self.max_json_bytes if max_bytes is None else max_bytes
        url = f"{self.api_url}{path}"
        headers: dict[str, str] = {
            "Accept": accept,
            "User-Agent": "cairn-agent",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        current_host = urlsplit(url).hostname

        for hop in range(MAX_REDIRECTS + 1):
            try:
                status, response_headers, body = self._transport(
                    method, url, dict(headers), self.timeout_s, limit
                )
            except GitHubAPIError:
                raise
            except TimeoutError as exc:
                raise GitHubAPIError("timeout", None, "request timed out") from exc
            except urllib.error.URLError as exc:
                raise GitHubAPIError("network", None, self.scrub(str(exc.reason))) from exc
            except OSError as exc:
                raise GitHubAPIError("network", None, self.scrub(str(exc))) from exc
            if not isinstance(status, int) or not isinstance(body, (bytes, bytearray)):
                raise GitHubAPIError("invalid_response", None, "transport returned a bad response")
            lower_headers = {
                str(k).lower(): str(v) for k, v in (response_headers or {}).items()
            }
            if 300 <= status < 400:
                location = lower_headers.get("location")
                if not location:
                    raise GitHubAPIError(
                        "redirect", status, "redirect missing a Location header"
                    )
                if hop == MAX_REDIRECTS:
                    raise GitHubAPIError("redirect", status, "too many redirects")
                target = _validate_redirect_target(url, location)
                target_host = urlsplit(target).hostname
                if target_host != current_host:
                    headers.pop("Authorization", None)
                    current_host = target_host
                url = target
                continue
            if status >= 400:
                raise self._error_from_response(status, lower_headers, bytes(body))
            if status < 200 or status >= 300:
                raise GitHubAPIError("invalid_response", status, "unexpected HTTP status")
            if len(body) > limit:
                if not allow_truncate:
                    raise GitHubAPIError(
                        "too_large", status, f"response exceeded {limit} bytes"
                    )
                return status, lower_headers, bytes(body[:limit]), True
            return status, lower_headers, bytes(body), False
        raise GitHubAPIError("redirect", None, "too many redirects")

    def _get_json(self, path: str, label: str) -> Any:
        _, _, body, _ = self._request(
            "GET", path, accept="application/vnd.github+json", max_bytes=self.max_json_bytes
        )
        try:
            return json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
            raise GitHubAPIError(
                "invalid_response", None, f"{label} response was not valid JSON"
            ) from exc

    def get_workflow_run(self, repository: str, run_id: int | str) -> dict[str, Any]:
        repo = validate_repository(repository)
        rid = parse_positive_int(run_id, "run id")
        data = self._get_json(f"/repos/{repo}/actions/runs/{rid}", "workflow run")
        if not isinstance(data, dict):
            raise GitHubAPIError("invalid_response", None, "workflow run is not an object")
        return data

    def list_run_jobs(self, repository: str, run_id: int | str) -> list[dict[str, Any]]:
        repo = validate_repository(repository)
        rid = parse_positive_int(run_id, "run id")
        data = self._get_json(
            f"/repos/{repo}/actions/runs/{rid}/jobs?per_page=100&filter=latest",
            "workflow jobs",
        )
        if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
            raise GitHubAPIError("invalid_response", None, "workflow jobs missing a jobs list")
        jobs = [item for item in data["jobs"] if isinstance(item, dict)]
        return jobs[:MAX_JOBS]

    def download_job_logs(self, repository: str, job_id: int | str) -> tuple[str, bool]:
        repo = validate_repository(repository)
        jid = parse_positive_int(job_id, "job id")
        _, _, body, truncated = self._request(
            "GET",
            f"/repos/{repo}/actions/jobs/{jid}/logs",
            accept="application/vnd.github+json",
            max_bytes=self.max_log_bytes,
            allow_truncate=True,
        )
        return body.decode("utf-8", errors="replace"), truncated

    def download_step_logs(
        self, repository: str, job_id: int | str, step_number: int | str
    ) -> tuple[str, bool]:
        """Download one failed step's log (plain text after a redirect)."""
        repo = validate_repository(repository)
        jid = parse_positive_int(job_id, "job id")
        step = parse_positive_int(step_number, "step number", max_value=10_000)
        _, _, body, truncated = self._request(
            "GET",
            f"/repos/{repo}/actions/jobs/{jid}/steps/{step}/logs",
            accept="application/vnd.github+json",
            max_bytes=self.max_step_log_bytes,
            allow_truncate=True,
        )
        return body.decode("utf-8", errors="replace"), truncated

    def list_run_artifacts(
        self, repository: str, run_id: int | str
    ) -> tuple[list[dict[str, Any]], int]:
        """List artifact metadata for a workflow run (archives are never downloaded)."""
        repo = validate_repository(repository)
        rid = parse_positive_int(run_id, "run id")
        data = self._get_json(
            f"/repos/{repo}/actions/runs/{rid}/artifacts?per_page=100",
            "workflow run artifacts",
        )
        if not isinstance(data, dict) or not isinstance(data.get("artifacts"), list):
            raise GitHubAPIError(
                "invalid_response", None, "workflow run artifacts missing an artifacts list"
            )
        artifacts = [item for item in data["artifacts"] if isinstance(item, dict)]
        raw_total = data.get("total_count")
        if isinstance(raw_total, int) and not isinstance(raw_total, bool) and raw_total >= 0:
            total_count = raw_total
        else:
            total_count = len(artifacts)
        return artifacts[:MAX_ARTIFACTS], total_count

    def get_workflow_definition(
        self, repository: str, workflow_path: str, ref: str
    ) -> tuple[str, bool]:
        """Read a workflow YAML file at ``ref`` with the raw contents media type."""
        repo = validate_repository(repository)
        path = validate_workflow_path(workflow_path)
        commit = validate_commit_sha(ref, "workflow ref")
        _, _, body, truncated = self._request(
            "GET",
            f"/repos/{repo}/contents/{path}?ref={commit}",
            accept="application/vnd.github.raw+json",
            max_bytes=self.max_workflow_bytes,
            allow_truncate=True,
        )
        return body.decode("utf-8", errors="replace"), truncated

    def get_commit(self, repository: str, sha: str) -> dict[str, Any]:
        repo = validate_repository(repository)
        commit = validate_commit_sha(sha)
        data = self._get_json(f"/repos/{repo}/commits/{commit}", "commit")
        if not isinstance(data, dict):
            raise GitHubAPIError("invalid_response", None, "commit is not an object")
        return data

    def list_pulls_for_commit(self, repository: str, sha: str) -> list[dict[str, Any]]:
        repo = validate_repository(repository)
        commit = validate_commit_sha(sha)
        data = self._get_json(f"/repos/{repo}/commits/{commit}/pulls", "pull requests")
        if not isinstance(data, list):
            raise GitHubAPIError("invalid_response", None, "pull requests is not a list")
        return [item for item in data if isinstance(item, dict)][:MAX_PULLS]

    def list_pull_files(self, repository: str, number: int | str) -> list[dict[str, Any]]:
        repo = validate_repository(repository)
        pull_number = parse_positive_int(number, "pull request number")
        data = self._get_json(
            f"/repos/{repo}/pulls/{pull_number}/files?per_page=100", "pull request files"
        )
        if not isinstance(data, list):
            raise GitHubAPIError("invalid_response", None, "pull request files is not a list")
        return [item for item in data if isinstance(item, dict)][:MAX_PR_FILES]

    def list_commits(
        self, repository: str, sha: str | None = None, *, per_page: int = 10
    ) -> list[dict[str, Any]]:
        repo = validate_repository(repository)
        count = max(1, min(MAX_RECENT_COMMITS, int(per_page)))
        query = f"per_page={count}"
        if sha:
            query += f"&sha={validate_commit_sha(sha)}"
        data = self._get_json(f"/repos/{repo}/commits?{query}", "commit history")
        if not isinstance(data, list):
            raise GitHubAPIError("invalid_response", None, "commit history is not a list")
        return [item for item in data if isinstance(item, dict)][:count]


# --------------------------------------------------------------------------- #
# Webhook / workflow_run event parsing
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class WorkflowRunEvent:
    action: str
    repository: str
    run_id: int
    run_attempt: int | None
    workflow_id: int | None
    workflow_name: str | None
    head_branch: str | None
    head_sha: str | None
    event: str | None
    status: str | None
    conclusion: str | None
    html_url: str | None
    pull_requests: tuple[int, ...]
    should_investigate: bool
    skip_reason: str | None


def _optional_str(data: Mapping[str, Any], key: str, limit: int = 300) -> str | None:
    value = data.get(key)
    if isinstance(value, str) and value.strip():
        return scrub_text(value.strip())[0][:limit]
    return None


def _optional_positive_int(data: Mapping[str, Any], key: str) -> int | None:
    value = data.get(key)
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return value
    return None


def parse_workflow_run_event(
    payload: object, *, event_name: str = "workflow_run"
) -> WorkflowRunEvent:
    """Parse and validate a ``workflow_run`` webhook payload.

    Raises ``GitHubEventError`` for unsupported events or malformed payloads;
    non-failure completions return ``should_investigate=False`` with a reason.
    """
    if not isinstance(event_name, str) or event_name.strip().lower() != "workflow_run":
        raise GitHubEventError(
            f"unsupported event {event_name!r}; this command expects a workflow_run event"
        )
    if not isinstance(payload, dict):
        raise GitHubEventError("malformed workflow_run event: payload must be an object")
    action = payload.get("action")
    if not isinstance(action, str) or not action.strip():
        raise GitHubEventError("malformed workflow_run event: missing action")
    action = action.strip().lower()
    repo_obj = payload.get("repository")
    if not isinstance(repo_obj, dict):
        raise GitHubEventError("malformed workflow_run event: missing repository")
    try:
        repository = validate_repository(repo_obj.get("full_name"))
    except GitHubAPIError as exc:
        raise GitHubEventError(
            f"malformed workflow_run event: {exc.detail or exc}"
        ) from exc
    run = payload.get("workflow_run")
    if not isinstance(run, dict):
        raise GitHubEventError("malformed workflow_run event: missing workflow_run object")
    try:
        run_id = parse_positive_int(run.get("id"), "workflow_run.id")
    except GitHubAPIError as exc:
        raise GitHubEventError(f"malformed workflow_run event: {exc.detail or exc}") from exc

    conclusion = _optional_str(run, "conclusion", 64)
    conclusion = conclusion.lower() if conclusion else None
    status = _optional_str(run, "status", 64)
    status = status.lower() if status else None
    head_sha = _optional_str(run, "head_sha", 64)
    if head_sha is not None and not _SHA_RE.match(head_sha):
        head_sha = None

    pull_numbers: list[int] = []
    raw_pulls = run.get("pull_requests")
    if isinstance(raw_pulls, list):
        for item in raw_pulls:
            if not isinstance(item, dict):
                continue
            number = item.get("number")
            if not isinstance(number, int) or isinstance(number, bool):
                continue
            if number > 0 and number not in pull_numbers:
                pull_numbers.append(number)
                if len(pull_numbers) >= 10:
                    break

    should = action == "completed" and conclusion in FAILED_CONCLUSIONS
    skip_reason: str | None = None
    if action != "completed":
        skip_reason = f"action {action!r} is not 'completed'"
    elif conclusion is None:
        skip_reason = "workflow_run has no conclusion"
    elif conclusion not in FAILED_CONCLUSIONS:
        skip_reason = f"conclusion {conclusion!r} is not a failure"

    return WorkflowRunEvent(
        action=action,
        repository=repository,
        run_id=run_id,
        run_attempt=_optional_positive_int(run, "run_attempt"),
        workflow_id=_optional_positive_int(run, "workflow_id"),
        workflow_name=_optional_str(run, "name", 200),
        head_branch=_optional_str(run, "head_branch", 200),
        head_sha=head_sha,
        event=_optional_str(run, "event", 64),
        status=status,
        conclusion=conclusion,
        html_url=_optional_str(run, "html_url", 500),
        pull_requests=tuple(pull_numbers),
        should_investigate=should,
        skip_reason=skip_reason,
    )


def load_event_file(path: Path | str, *, max_bytes: int = 1_048_576) -> dict[str, Any]:
    """Read a bounded JSON event payload from ``GITHUB_EVENT_PATH``."""
    target = Path(path).expanduser()
    if target.is_symlink():
        raise GitHubEventError("refusing to read an event payload through a symlink")
    if not target.exists() or not target.is_file():
        raise GitHubEventError(f"event payload not found: {target.name}")
    if target.stat().st_size > max_bytes:
        raise GitHubEventError(f"event payload is larger than {max_bytes} bytes")
    try:
        with target.open("rb") as handle:
            raw = handle.read(max_bytes + 1)
    except OSError as exc:
        raise GitHubEventError(f"cannot read event payload: {exc}") from exc
    if len(raw) > max_bytes:
        raise GitHubEventError(f"event payload is larger than {max_bytes} bytes")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise GitHubEventError(f"event payload is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise GitHubEventError("event payload must be a JSON object")
    return data


# --------------------------------------------------------------------------- #
# Evidence collection
# --------------------------------------------------------------------------- #


def _api_status(exc: GitHubAPIError) -> str:
    return {
        "gone": "expired",
        "not_found": "missing",
        "auth": "permission_denied",
        "forbidden": "permission_denied",
        "rate_limited": "rate_limited",
        "too_large": "truncated",
    }.get(exc.kind, "error")


def _clip(text: str, limit: int, marker: str = "truncated") -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    marker_text = f"\n... [{len(text) - limit} chars omitted; {marker}] ...\n"
    head = max(0, (limit - len(marker_text)) // 2)
    tail = max(0, limit - len(marker_text) - head)
    return text[:head] + marker_text + (text[-tail:] if tail else ""), True


def _clean(value: Any, scrub: Callable[[str], str], *, limit: int = 2000) -> Any:
    if isinstance(value, str):
        return scrub(value)[:limit]
    if value is None or isinstance(value, (int, float, bool)):
        return value
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= 60:
                break
            cleaned[scrub(str(key))[:64]] = _clean(item, scrub, limit=limit)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [_clean(item, scrub, limit=limit) for item in value[:100]]
    return scrub(str(value))[:limit]


def _json(data: Any) -> str:
    return json.dumps(data, sort_keys=True, indent=2)


def github_task(repository: str, run_id: int, run: Mapping[str, Any] | None = None) -> str:
    if run:
        name = str(run.get("name") or "workflow")[:120]
        conclusion = str(run.get("conclusion") or "unknown")[:40]
        branch = str(run.get("head_branch") or "-")[:120]
        sha = str(run.get("head_sha") or "")[:12] or "-"
        text = (
            f"GitHub Actions workflow `{name}` run {run_id} concluded `{conclusion}` "
            f"for {repository} on branch `{branch}` at commit `{sha}`. Investigate the "
            "failure, cite normalized evidence IDs, and correlate it with code changes "
            "only where the evidence supports that."
        )
    else:
        text = (
            f"GitHub Actions run {run_id} for {repository} could not be fully retrieved. "
            "Determine from the collected evidence what can and cannot be concluded."
        )
    return scrub_text(text)[0][:2000]


def _select_job(scrub: Callable[[str], str], job: Mapping[str, Any]) -> dict[str, Any]:
    steps = job.get("steps")
    selected_steps = []
    if isinstance(steps, list):
        for step in steps[:60]:
            if not isinstance(step, dict):
                continue
            selected_steps.append(
                {
                    "number": step.get("number"),
                    "name": _clean(step.get("name"), scrub, limit=200),
                    "status": _clean(step.get("status"), scrub, limit=40),
                    "conclusion": _clean(step.get("conclusion"), scrub, limit=40),
                    "started_at": _clean(step.get("started_at"), scrub, limit=40),
                    "completed_at": _clean(step.get("completed_at"), scrub, limit=40),
                }
            )
    return {
        "id": job.get("id"),
        "name": _clean(job.get("name"), scrub, limit=200),
        "status": _clean(job.get("status"), scrub, limit=40),
        "conclusion": _clean(job.get("conclusion"), scrub, limit=40),
        "started_at": _clean(job.get("started_at"), scrub, limit=40),
        "completed_at": _clean(job.get("completed_at"), scrub, limit=40),
        "runner_name": _clean(job.get("runner_name"), scrub, limit=200),
        "labels": _clean(job.get("labels"), scrub, limit=100),
        "steps": selected_steps,
    }


def _select_commit(scrub: Callable[[str], str], data: Mapping[str, Any]) -> dict[str, Any]:
    commit = data.get("commit") if isinstance(data.get("commit"), dict) else {}
    author = commit.get("author") if isinstance(commit.get("author"), dict) else {}
    committer = commit.get("committer") if isinstance(commit.get("committer"), dict) else {}
    files = data.get("files") if isinstance(data.get("files"), list) else []
    file_meta: list[dict[str, Any]] = []
    for item in files[:100]:
        if isinstance(item, dict):
            file_meta.append(
                {
                    "filename": _clean(item.get("filename"), scrub, limit=300),
                    "status": _clean(item.get("status"), scrub, limit=40),
                    "additions": item.get("additions"),
                    "deletions": item.get("deletions"),
                    "changes": item.get("changes"),
                }
            )
    message, _ = _clip(str(commit.get("message") or ""), MAX_COMMIT_MESSAGE_CHARS)
    stats = data.get("stats") if isinstance(data.get("stats"), dict) else {}
    parents = data.get("parents") if isinstance(data.get("parents"), list) else []
    return {
        "sha": data.get("sha"),
        "message": scrub(message),
        "author_date": author.get("date") or committer.get("date"),
        "committer_date": committer.get("date"),
        "stats": {
            key: stats.get(key) for key in ("additions", "deletions", "total") if key in stats
        },
        "parents": [
            p.get("sha") for p in parents[:10] if isinstance(p, dict) and p.get("sha")
        ],
        "files": file_meta,
        "files_total": len(files),
    }


def _unescape_command(text: str) -> str:
    """Decode the workflow-command escape sequences (single pass, no double decode)."""
    return _COMMAND_ESCAPE_RE.sub(
        lambda match: _COMMAND_ESCAPES.get(match.group(1).upper(), match.group(0)), text
    )


def _annotation_text(text: str, limit: int) -> str:
    cleaned = " ".join(str(text).replace("\x00", "").split())
    return cleaned[:limit]


def _annotation_position(value: object) -> int | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text.isdigit():
        return None
    number = int(text)
    return number if 1 <= number <= 10_000_000 else None


def _extract_log_annotations(text: str) -> tuple[list[dict[str, Any]], bool]:
    """Extract bounded, deduplicated error/warning annotations from a job log.

    Supports both workflow commands (``::error file=a.py,line=3::message``) and
    runner-rendered lines (``##[error]message``), optionally prefixed with an
    ISO timestamp. The returned fields are unescaped but not yet scrubbed.
    """
    annotations: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    capped = False
    for raw_line in text.splitlines():
        line = raw_line.rstrip("\r")
        if "::" not in line and "##[" not in line:
            continue
        line = _LEADING_TIMESTAMP_RE.sub("", line, count=1)
        properties: dict[str, str] = {}
        match = _COMMAND_ANNOTATION_RE.match(line)
        if match:
            level = match.group(1).lower()
            raw_props = match.group(2) or ""
            raw_message = match.group(3)
            for part in raw_props.split(","):
                if "=" not in part:
                    continue
                key, value = part.split("=", 1)
                name = key.strip().lower()
                if name in ("file", "line", "col", "title"):
                    properties[name] = _unescape_command(value.strip())
        else:
            match = _HASH_ANNOTATION_RE.match(line)
            if not match:
                continue
            level = match.group(1).lower()
            raw_message = match.group(2)
        message = _annotation_text(
            _unescape_command(raw_message), MAX_ANNOTATION_MESSAGE_CHARS
        )
        if not message:
            continue
        file_value = _annotation_text(
            _unescape_command(properties.get("file", "")), MAX_ANNOTATION_FILE_CHARS
        )
        title = _annotation_text(
            _unescape_command(properties.get("title", "")), MAX_ANNOTATION_TITLE_CHARS
        )
        line_no = _annotation_position(properties.get("line"))
        col_no = _annotation_position(properties.get("col"))
        key = (level, file_value, line_no, col_no, title, message)
        if key in seen:
            continue
        if len(annotations) >= MAX_LOG_ANNOTATIONS:
            capped = True
            break
        seen.add(key)
        annotations.append(
            {
                "level": level,
                "file": file_value or None,
                "line": line_no,
                "col": col_no,
                "title": title or None,
                "message": message,
            }
        )
    return annotations, capped


def _render_annotation(annotation: Mapping[str, Any]) -> str:
    parts = [f"[{annotation['level']}]"]
    file_value = annotation.get("file")
    line_no = annotation.get("line")
    col_no = annotation.get("col")
    if file_value:
        location = str(file_value)
        if line_no is not None:
            location += f":{line_no}"
            if col_no is not None:
                location += f":{col_no}"
        parts.append(location)
    if annotation.get("title"):
        parts.append(f"({annotation['title']})")
    if len(parts) > 1:
        return f"{' '.join(parts)}: {annotation['message']}"
    return f"{parts[0]} {annotation['message']}"


def collect_github_actions(
    repository: str,
    run_id: int | str,
    *,
    client: GitHubClient,
    catalog: EvidenceCatalog | None = None,
    blob_store: BlobStore | None = None,
) -> CollectionResult:
    """Collect a run, failed job/step logs, annotations, artifacts, workflow and git context."""
    repo = validate_repository(repository)
    rid = parse_positive_int(run_id, "run id")
    if catalog is None:
        catalog = EvidenceCatalog(blob_store=blob_store)
    issues: list[str] = []
    refs: dict[str, Any] = {
        "run_evidence_id": None,
        "job_evidence_ids": [],
        "log_evidence_ids": [],
        "step_log_evidence_ids": [],
        "annotation_evidence_ids": [],
        "artifacts_evidence_id": None,
        "workflow_evidence_id": None,
        "commit_evidence_id": None,
        "diff_evidence_ids": [],
        "pull_request_evidence_ids": [],
        "history_evidence_id": None,
        "failed_job_ids": [],
    }
    scrub = client.scrub

    # 1. Workflow run metadata.
    try:
        run = client.get_workflow_run(repo, rid)
    except GitHubAPIError as exc:
        record = safe_add_missing(
            catalog,
            source_type="github_run",
            source_id=f"{repo}/run/{rid}",
            collection_status=_api_status(exc),
            reason=f"{exc.kind}: {exc.detail}",
            repository=repo,
            provenance={"endpoint": f"/repos/{repo}/actions/runs/{rid}", "error_kind": exc.kind},
        )
        refs["run_evidence_id"] = record.evidence_id if record else None
        issues.append(f"workflow run {rid} could not be retrieved: {exc.kind} ({exc.detail})")
        return CollectionResult(
            catalog=catalog,
            source="github_actions",
            task=github_task(repo, rid),
            repository=repo,
            collection_issues=tuple(issues),
            workflow={
                "provider": "github_actions",
                "repository": repo,
                "run_id": rid,
                "conclusion": None,
                "head_sha": None,
                "failed_jobs": [],
                "associated_pull_requests": [],
            },
            refs=refs,
        )

    raw_sha = run.get("head_sha")
    head_sha = raw_sha if isinstance(raw_sha, str) and _SHA_RE.match(raw_sha) else None
    run_time = run.get("updated_at") or run.get("created_at")
    if not isinstance(run_time, str) or len(run_time) > 64:
        run_time = None
    run_name = _clean(run.get("name"), scrub, limit=200)
    selected_run = {
        "id": run.get("id", rid),
        "name": run_name,
        "workflow_id": run.get("workflow_id"),
        "run_attempt": run.get("run_attempt"),
        "event": _clean(run.get("event"), scrub, limit=64),
        "status": _clean(run.get("status"), scrub, limit=40),
        "conclusion": _clean(run.get("conclusion"), scrub, limit=40),
        "head_branch": _clean(run.get("head_branch"), scrub, limit=200),
        "head_sha": head_sha,
        "created_at": _clean(run.get("created_at"), scrub, limit=40),
        "updated_at": _clean(run.get("updated_at"), scrub, limit=40),
        "html_url": _clean(run.get("html_url"), scrub, limit=500),
    }
    run_record = catalog.add(
        source_type="github_run",
        source_id=f"{repo}/run/{rid}",
        content=_json(selected_run),
        timestamp=run_time,
        repository=repo,
        commit_sha=head_sha,
        provenance={
            "collector": "github_api",
            "endpoint": f"/repos/{repo}/actions/runs/{rid}",
        },
    )
    refs["run_evidence_id"] = run_record.evidence_id

    description = (
        f"workflow `{selected_run['name'] or 'workflow'}` in `{repo}`, run {rid}, "
        f"conclusion `{selected_run['conclusion'] or 'unknown'}`"
    )
    task = scrub_text(
        f"{description}. Investigate the failure, cite normalized evidence IDs, and "
        "correlate it with code changes only where the evidence supports that."
    )[0][:2000]

    # 2. Jobs and their metadata.
    failed_jobs: list[dict[str, Any]] = []
    failed_steps_by_job: dict[int, list[dict[str, Any]]] = {}
    try:
        jobs = client.list_run_jobs(repo, rid)
    except GitHubAPIError as exc:
        issues.append(f"jobs for run {rid} could not be listed: {exc.kind} ({exc.detail})")
        jobs = []
    for job in jobs:
        job_id = job.get("id")
        if not isinstance(job_id, int) or job_id < 1:
            issues.append("a job entry had no usable id and was skipped")
            continue
        selected_job = _select_job(scrub, job)
        job_record = catalog.add(
            source_type="github_job",
            source_id=f"{repo}/run/{rid}/job/{job_id}",
            content=_json(selected_job),
            timestamp=selected_job.get("completed_at") or selected_job.get("started_at"),
            repository=repo,
            commit_sha=head_sha,
            provenance={
                "collector": "github_api",
                "endpoint": f"/repos/{repo}/actions/runs/{rid}/jobs",
                "job_id": str(job_id),
            },
        )
        refs["job_evidence_ids"].append(job_record.evidence_id)
        conclusion = str(job.get("conclusion") or "").lower()
        if conclusion in FAILED_JOB_CONCLUSIONS:
            failed_jobs.append(
                {
                    "id": job_id,
                    "name": selected_job.get("name"),
                    "conclusion": conclusion,
                    "completed_at": selected_job.get("completed_at"),
                }
            )
            raw_steps = job.get("steps") if isinstance(job.get("steps"), list) else []
            failed_steps: list[dict[str, Any]] = []
            for step in raw_steps:
                if not isinstance(step, dict):
                    continue
                step_conclusion = str(step.get("conclusion") or "").lower()
                if step_conclusion not in FAILED_STEP_CONCLUSIONS:
                    continue
                step_number = step.get("number")
                if (
                    isinstance(step_number, bool)
                    or not isinstance(step_number, int)
                    or step_number < 1
                ):
                    issues.append(
                        f"job {job_id} had a failed step without a usable number; "
                        "its step log was not collected"
                    )
                    continue
                failed_steps.append(
                    {
                        "number": step_number,
                        "name": scrub(str(step.get("name") or ""))[:200],
                        "conclusion": step_conclusion,
                    }
                )
            if failed_steps:
                failed_steps_by_job[job_id] = failed_steps
    if not jobs:
        issues.append("no jobs were returned for this workflow run")
    elif not failed_jobs:
        issues.append("no failed job was identified in the returned jobs")

    # 3. Failed job logs (bounded, scrubbed; missing/expired recorded as evidence).
    step_log_cap_reported = False
    for failed in failed_jobs[:MAX_FAILED_JOBS]:
        job_id = failed["id"]
        refs["failed_job_ids"].append(job_id)
        base_source = f"{repo}/run/{rid}/job/{job_id}"
        try:
            raw_log, truncated = client.download_job_logs(repo, job_id)
        except GitHubAPIError as exc:
            status = _api_status(exc)
            missing_record = safe_add_missing(
                catalog,
                source_type="github_log",
                source_id=base_source,
                collection_status=status,
                reason=f"{exc.kind}: {exc.detail}",
                repository=repo,
                commit_sha=head_sha,
                timestamp=failed.get("completed_at"),
                provenance={
                    "job": str(failed.get("name") or ""),
                    "job_id": str(job_id),
                    "error_kind": exc.kind,
                },
            )
            if missing_record:
                refs["log_evidence_ids"].append(missing_record.evidence_id)
            issues.append(
                f"logs for job {job_id} unavailable ({status}): {exc.kind} {exc.detail}".strip()
            )
            continue
        scrubbed_log, redactions = client.scrub_with_count(raw_log)
        provenance: dict[str, Any] = {
            "collector": "github_api",
            "endpoint": f"/repos/{repo}/actions/jobs/{job_id}/logs",
            "job": str(failed.get("name") or ""),
            "job_id": str(job_id),
            "redactions": str(redactions),
        }
        if not scrubbed_log.strip():
            empty_record = safe_add_missing(
                catalog,
                source_type="github_log",
                source_id=base_source,
                collection_status="missing",
                reason="log response was empty",
                repository=repo,
                commit_sha=head_sha,
                timestamp=failed.get("completed_at"),
                provenance={"job": provenance["job"], "job_id": str(job_id)},
            )
            if empty_record:
                refs["log_evidence_ids"].append(empty_record.evidence_id)
            issues.append(f"logs for job {job_id} were empty")
            continue
        log_record = catalog.add(
            source_type="github_log",
            source_id=base_source,
            content=scrubbed_log,
            collection_status="truncated" if truncated else "ok",
            timestamp=failed.get("completed_at"),
            repository=repo,
            commit_sha=head_sha,
            provenance=provenance,
        )
        refs["log_evidence_ids"].append(log_record.evidence_id)
        if truncated:
            issues.append(
                f"logs for job {job_id} exceeded {client.max_log_bytes} bytes and were truncated"
            )
        # Structured error/warning annotations embedded in the job log. Fields
        # are unescaped first and scrubbed again before storage (percent-encoded
        # secrets would otherwise bypass scrubbing on the raw log line).
        annotations, annotations_capped = _extract_log_annotations(raw_log)
        for ordinal, annotation in enumerate(annotations, start=1):
            rendered_annotation, annotation_redactions = client.scrub_with_count(
                _render_annotation(annotation)
            )
            if not rendered_annotation.strip():
                continue
            safe_file = (
                scrub(annotation["file"])[:MAX_ANNOTATION_FILE_CHARS]
                if annotation["file"]
                else None
            )
            safe_title = (
                scrub(annotation["title"])[:MAX_ANNOTATION_TITLE_CHARS]
                if annotation["title"]
                else None
            )
            annotation_provenance: dict[str, Any] = {
                "collector": "github_api",
                "job": str(failed.get("name") or ""),
                "job_id": str(job_id),
                "level": annotation["level"],
                "log_evidence_id": log_record.evidence_id,
                "redactions": str(annotation_redactions),
            }
            if safe_file:
                annotation_provenance["file"] = safe_file
            if annotation["line"] is not None:
                annotation_provenance["line"] = str(annotation["line"])
            if annotation["col"] is not None:
                annotation_provenance["col"] = str(annotation["col"])
            if safe_title:
                annotation_provenance["title"] = safe_title
            annotation_record = catalog.add(
                source_type="github_annotation",
                source_id=f"{repo}/run/{rid}/job/{job_id}/annotation/{ordinal}",
                content=rendered_annotation,
                timestamp=failed.get("completed_at"),
                repository=repo,
                commit_sha=head_sha,
                file_path=safe_file,
                provenance=annotation_provenance,
            )
            refs["annotation_evidence_ids"].append(annotation_record.evidence_id)
        if annotations_capped:
            issues.append(
                f"job {job_id} log had more than {MAX_LOG_ANNOTATIONS} annotations; "
                f"retained the first {MAX_LOG_ANNOTATIONS}"
            )

        # 3b. Step-level logs for failed steps in this job (same Actions read
        # permission). Only fetched when the parent job log was retrieved, so
        # an expired/denied job log does not multiply missing-log noise.
        failed_steps = failed_steps_by_job.get(job_id, [])
        if len(failed_steps) > MAX_FAILED_STEPS_PER_JOB:
            issues.append(
                f"job {job_id} had {len(failed_steps)} failed steps; collected step logs "
                f"for the first {MAX_FAILED_STEPS_PER_JOB}"
            )
        for step in failed_steps[:MAX_FAILED_STEPS_PER_JOB]:
            if len(refs["step_log_evidence_ids"]) >= MAX_FAILED_STEP_LOGS:
                if not step_log_cap_reported:
                    issues.append(
                        f"failed step log limit of {MAX_FAILED_STEP_LOGS} reached; "
                        "remaining failed step logs were not collected"
                    )
                    step_log_cap_reported = True
                break
            step_number = step["number"]
            step_name = step["name"]
            step_source = f"{base_source}/step/{step_number}"
            step_endpoint = (
                f"/repos/{repo}/actions/jobs/{job_id}/steps/{step_number}/logs"
            )
            step_provenance: dict[str, Any] = {
                "job": str(failed.get("name") or ""),
                "job_id": str(job_id),
                "step": step_name,
                "step_number": str(step_number),
                "step_conclusion": step["conclusion"],
                "log_evidence_id": log_record.evidence_id,
                "endpoint": step_endpoint,
            }
            try:
                raw_step_log, step_truncated = client.download_step_logs(
                    repo, job_id, step_number
                )
            except GitHubAPIError as exc:
                status = _api_status(exc)
                missing_step = safe_add_missing(
                    catalog,
                    source_type="github_step_log",
                    source_id=step_source,
                    collection_status=status,
                    reason=f"{exc.kind}: {exc.detail}",
                    repository=repo,
                    commit_sha=head_sha,
                    timestamp=failed.get("completed_at"),
                    provenance={**step_provenance, "error_kind": exc.kind},
                )
                if missing_step:
                    refs["step_log_evidence_ids"].append(missing_step.evidence_id)
                issues.append(
                    f"step logs for job {job_id} step {step_number} unavailable "
                    f"({status}): {exc.kind} {exc.detail}".strip()
                )
                continue
            scrubbed_step_log, step_redactions = client.scrub_with_count(raw_step_log)
            if not scrubbed_step_log.strip():
                empty_step = safe_add_missing(
                    catalog,
                    source_type="github_step_log",
                    source_id=step_source,
                    collection_status="missing",
                    reason="step log response was empty",
                    repository=repo,
                    commit_sha=head_sha,
                    timestamp=failed.get("completed_at"),
                    provenance=step_provenance,
                )
                if empty_step:
                    refs["step_log_evidence_ids"].append(empty_step.evidence_id)
                issues.append(f"step logs for job {job_id} step {step_number} were empty")
                continue
            step_record_provenance: dict[str, Any] = {
                **step_provenance,
                "collector": "github_api",
                "redactions": str(step_redactions),
            }
            if step_truncated:
                step_record_provenance["truncated_at_bytes"] = str(
                    client.max_step_log_bytes
                )
            step_record = catalog.add(
                source_type="github_step_log",
                source_id=step_source,
                content=scrubbed_step_log,
                collection_status="truncated" if step_truncated else "ok",
                timestamp=failed.get("completed_at"),
                repository=repo,
                commit_sha=head_sha,
                provenance=step_record_provenance,
            )
            refs["step_log_evidence_ids"].append(step_record.evidence_id)
            if step_truncated:
                issues.append(
                    f"step logs for job {job_id} step {step_number} exceeded "
                    f"{client.max_step_log_bytes} bytes and were truncated"
                )
    if len(failed_jobs) > MAX_FAILED_JOBS:
        issues.append(
            f"{len(failed_jobs)} failed jobs found; collected logs for the first "
            f"{MAX_FAILED_JOBS}"
        )

    # 4. Run artifact metadata (names/sizes only; archives are never downloaded).
    artifacts_endpoint = f"/repos/{repo}/actions/runs/{rid}/artifacts?per_page=100"
    artifacts_source = f"{repo}/run/{rid}/artifacts"
    try:
        raw_artifacts, artifacts_total = client.list_run_artifacts(repo, rid)
    except GitHubAPIError as exc:
        status = _api_status(exc)
        missing_artifacts = safe_add_missing(
            catalog,
            source_type="github_artifacts",
            source_id=artifacts_source,
            collection_status=status,
            reason=f"{exc.kind}: {exc.detail}",
            repository=repo,
            commit_sha=head_sha,
            timestamp=run_time,
            provenance={
                "collector": "github_api",
                "endpoint": artifacts_endpoint,
                "error_kind": exc.kind,
            },
        )
        if missing_artifacts:
            refs["artifacts_evidence_id"] = missing_artifacts.evidence_id
        issues.append(
            f"run artifacts for {rid} unavailable ({status}): "
            f"{exc.kind} {exc.detail}".strip()
        )
    else:
        # Skip adding a record when the run has no artifacts at all.
        if raw_artifacts or artifacts_total:
            selected_artifacts: list[dict[str, Any]] = []
            artifacts_redactions = 0
            for item in raw_artifacts[:MAX_ARTIFACTS]:
                safe_name: str | None = None
                name_value = item.get("name")
                if isinstance(name_value, str):
                    safe_name, count = client.scrub_with_count(name_value)
                    artifacts_redactions += count
                    safe_name = safe_name[:300]
                timestamps: dict[str, str | None] = {}
                for field_name in ("created_at", "expires_at", "updated_at"):
                    raw_value = item.get(field_name)
                    if isinstance(raw_value, str):
                        cleaned_value, count = client.scrub_with_count(raw_value)
                        artifacts_redactions += count
                        timestamps[field_name] = cleaned_value[:40]
                    else:
                        timestamps[field_name] = None
                artifact_id = item.get("id")
                size_bytes = item.get("size_in_bytes")
                expired = item.get("expired")
                selected_artifacts.append(
                    {
                        "id": artifact_id
                        if isinstance(artifact_id, int) and not isinstance(artifact_id, bool)
                        else None,
                        "name": safe_name,
                        "size_in_bytes": size_bytes
                        if isinstance(size_bytes, int) and not isinstance(size_bytes, bool)
                        else None,
                        "expired": expired if isinstance(expired, bool) else None,
                        "created_at": timestamps["created_at"],
                        "expires_at": timestamps["expires_at"],
                        "updated_at": timestamps["updated_at"],
                    }
                )
            artifacts_truncated = artifacts_total > len(selected_artifacts)
            artifacts_provenance: dict[str, Any] = {
                "collector": "github_api",
                "endpoint": artifacts_endpoint,
                "redactions": str(artifacts_redactions),
            }
            if artifacts_truncated:
                artifacts_provenance["total_count"] = str(artifacts_total)
            artifacts_record = catalog.add(
                source_type="github_artifacts",
                source_id=artifacts_source,
                content=_json(
                    {"total_count": artifacts_total, "artifacts": selected_artifacts}
                ),
                collection_status="truncated" if artifacts_truncated else "ok",
                timestamp=run_time,
                repository=repo,
                commit_sha=head_sha,
                provenance=artifacts_provenance,
            )
            refs["artifacts_evidence_id"] = artifacts_record.evidence_id
            if artifacts_truncated:
                issues.append(
                    f"run {rid} reported {artifacts_total} artifacts; collected metadata "
                    f"for the first {len(selected_artifacts)}"
                )

    # 5. Commit metadata and per-file diffs.
    pr_numbers: list[int] = []
    commit_time: str | None = None
    if head_sha:
        try:
            commit_data = client.get_commit(repo, head_sha)
        except GitHubAPIError as exc:
            issues.append(
                f"commit {head_sha[:7]} could not be retrieved: "
                f"{exc.kind} ({exc.detail})"
            )
        else:
            selected_commit = _select_commit(scrub, commit_data)
            commit_time = selected_commit.get("committer_date") or selected_commit.get(
                "author_date"
            )
            if not isinstance(commit_time, str) or len(commit_time) > 64:
                commit_time = None
            commit_record = catalog.add(
                source_type="github_commit",
                source_id=f"{repo}/commit/{head_sha}",
                content=_json(selected_commit),
                timestamp=commit_time,
                repository=repo,
                commit_sha=head_sha,
                provenance={
                    "collector": "github_api",
                    "endpoint": f"/repos/{repo}/commits/{head_sha}",
                },
            )
            refs["commit_evidence_id"] = commit_record.evidence_id
            files = commit_data.get("files") if isinstance(commit_data.get("files"), list) else []
            text_files = [item for item in files if isinstance(item, dict)]
            if len(text_files) > MAX_DIFF_FILES:
                issues.append(
                    f"commit {head_sha[:7]} changed {len(text_files)} files; collected "
                    f"diffs for the first {MAX_DIFF_FILES}"
                )
            for index, item in enumerate(text_files[:MAX_DIFF_FILES]):
                path_value = item.get("filename")
                if not isinstance(path_value, str) or not path_value or len(path_value) > 400:
                    continue
                patch = item.get("patch")
                if not isinstance(patch, str):
                    continue
                scrubbed_patch, patch_redactions = client.scrub_with_count(patch)
                content = f"diff --git a/{path_value} b/{path_value}\n{scrubbed_patch}"
                content, clipped = _clip(content, MAX_PATCH_CHARS, "diff truncated")
                diff_record = catalog.add(
                    source_type="github_diff",
                    source_id=f"{repo}/commit/{head_sha[:12]}/file/{index}",
                    content=content,
                    collection_status="truncated" if clipped else "ok",
                    timestamp=commit_time,
                    repository=repo,
                    commit_sha=head_sha,
                    file_path=scrub_text(path_value)[0][:500],
                    provenance={
                        "collector": "github_api",
                        "commit": head_sha,
                        "file": scrub_text(path_value)[0][:300],
                        "status": str(item.get("status") or ""),
                        "additions": str(item.get("additions", "")),
                        "deletions": str(item.get("deletions", "")),
                        "redactions": str(patch_redactions),
                    },
                )
                refs["diff_evidence_ids"].append(diff_record.evidence_id)
            missing_patch = [
                item for item in text_files[:MAX_DIFF_FILES]
                if not isinstance(item.get("patch"), str)
            ]
            if missing_patch:
                issues.append(
                    f"{len(missing_patch)} changed file(s) had no text patch (binary or too large)"
                )

        # 6. Associated pull requests (best effort, fork-safe: read-only metadata).
        try:
            pulls = client.list_pulls_for_commit(repo, head_sha)
        except GitHubAPIError as exc:
            pulls = []
            issues.append(f"associated pull requests unavailable: {exc.kind} ({exc.detail})")
        for pull in pulls[:MAX_PULLS]:
            number = pull.get("number")
            if not isinstance(number, int) or number < 1:
                continue
            selected_pull: dict[str, Any] = {
                "number": number,
                "title": _clean(pull.get("title"), scrub, limit=300),
                "state": _clean(pull.get("state"), scrub, limit=40),
                "merged": pull.get("merged") if isinstance(pull.get("merged"), bool) else None,
                "html_url": _clean(pull.get("html_url"), scrub, limit=500),
                "created_at": _clean(pull.get("created_at"), scrub, limit=40),
                "updated_at": _clean(pull.get("updated_at"), scrub, limit=40),
                "base": _clean(
                    {k: (pull.get("base") or {}).get(k) for k in ("ref", "sha")}
                    if isinstance(pull.get("base"), dict) else None,
                    scrub,
                    limit=200,
                ),
                "head": _clean(
                    {k: (pull.get("head") or {}).get(k) for k in ("ref", "sha", "repo")}
                    if isinstance(pull.get("head"), dict) else None,
                    scrub,
                    limit=200,
                ),
                "files": [],
            }
            try:
                raw_files = client.list_pull_files(repo, number)
            except GitHubAPIError as exc:
                issues.append(f"files for PR #{number} unavailable: {exc.kind} ({exc.detail})")
            else:
                selected_pull["files"] = [
                    {
                        "filename": _clean(item.get("filename"), scrub, limit=300),
                        "status": _clean(item.get("status"), scrub, limit=40),
                        "additions": item.get("additions"),
                        "deletions": item.get("deletions"),
                    }
                    for item in raw_files
                ]
            pr_record = catalog.add(
                source_type="github_pr",
                source_id=f"{repo}/pull/{number}",
                content=_json(selected_pull),
                timestamp=selected_pull.get("updated_at"),
                repository=repo,
                commit_sha=head_sha,
                provenance={
                    "collector": "github_api",
                    "endpoint": f"/repos/{repo}/pulls/{number}/files",
                    "pull_request": str(number),
                },
            )
            refs["pull_request_evidence_ids"].append(pr_record.evidence_id)
            if number not in pr_numbers:
                pr_numbers.append(number)

        # 7. Recent commit history at the failed commit.
        try:
            history = client.list_commits(repo, sha=head_sha, per_page=MAX_RECENT_COMMITS)
        except GitHubAPIError as exc:
            issues.append(f"commit history unavailable: {exc.kind} ({exc.detail})")
        else:
            selected_history = []
            for item in history:
                commit_obj = item.get("commit") if isinstance(item.get("commit"), dict) else {}
                message, _ = _clip(str(commit_obj.get("message") or ""), 600)
                author_obj = (
                    commit_obj.get("author") if isinstance(commit_obj.get("author"), dict) else {}
                )
                selected_history.append(
                    {
                        "sha": item.get("sha"),
                        "date": author_obj.get("date"),
                        "message": scrub(message),
                    }
                )
            history_record = catalog.add(
                source_type="github_history",
                source_id=f"{repo}/run/{rid}/history",
                content=_json(selected_history),
                timestamp=commit_time if head_sha else None,
                repository=repo,
                commit_sha=head_sha,
                provenance={
                    "collector": "github_api",
                    "endpoint": f"/repos/{repo}/commits?sha={head_sha}",
                },
            )
            refs["history_evidence_id"] = history_record.evidence_id

        # 8. Workflow definition YAML at the failed commit (contents: read).
        raw_workflow_path = run.get("path")
        if isinstance(raw_workflow_path, str) and raw_workflow_path.strip():
            workflow_source_base = f"{repo}/run/{rid}/workflow"
            try:
                workflow_path = validate_workflow_path(raw_workflow_path)
            except GitHubAPIError as exc:
                unsafe = scrub(raw_workflow_path.strip())[:MAX_WORKFLOW_PATH_CHARS]
                missing_record = safe_add_missing(
                    catalog,
                    source_type="github_workflow",
                    source_id=workflow_source_base,
                    collection_status="error",
                    reason=f"{exc.kind}: {exc.detail}",
                    repository=repo,
                    commit_sha=head_sha,
                    timestamp=commit_time,
                    provenance={
                        "collector": "github_api",
                        "workflow_path": unsafe,
                        "error_kind": exc.kind,
                    },
                )
                if missing_record:
                    refs["workflow_evidence_id"] = missing_record.evidence_id
                issues.append(
                    f"workflow definition path {unsafe!r} is not a usable relative "
                    ".github/workflows YAML path; definition not collected"
                )
            else:
                workflow_source = f"{workflow_source_base}/{workflow_path}"
                workflow_endpoint = (
                    f"/repos/{repo}/contents/{workflow_path}?ref={head_sha}"
                )
                try:
                    raw_workflow, workflow_truncated = client.get_workflow_definition(
                        repo, workflow_path, head_sha
                    )
                except GitHubAPIError as exc:
                    status = _api_status(exc)
                    missing_record = safe_add_missing(
                        catalog,
                        source_type="github_workflow",
                        source_id=workflow_source,
                        collection_status=status,
                        reason=f"{exc.kind}: {exc.detail}",
                        repository=repo,
                        commit_sha=head_sha,
                        timestamp=commit_time,
                        provenance={
                            "collector": "github_api",
                            "endpoint": workflow_endpoint,
                            "workflow_path": workflow_path,
                            "error_kind": exc.kind,
                        },
                    )
                    if missing_record:
                        refs["workflow_evidence_id"] = missing_record.evidence_id
                    issues.append(
                        f"workflow definition {workflow_path} could not be retrieved: "
                        f"{exc.kind} ({exc.detail})"
                    )
                else:
                    scrubbed_workflow, workflow_redactions = client.scrub_with_count(
                        raw_workflow
                    )
                    if not scrubbed_workflow.strip():
                        missing_record = safe_add_missing(
                            catalog,
                            source_type="github_workflow",
                            source_id=workflow_source,
                            collection_status="missing",
                            reason="workflow definition was empty",
                            repository=repo,
                            commit_sha=head_sha,
                            timestamp=commit_time,
                            provenance={
                                "collector": "github_api",
                                "endpoint": workflow_endpoint,
                                "workflow_path": workflow_path,
                            },
                        )
                        if missing_record:
                            refs["workflow_evidence_id"] = missing_record.evidence_id
                        issues.append(
                            f"workflow definition {workflow_path} was empty"
                        )
                    else:
                        workflow_provenance: dict[str, Any] = {
                            "collector": "github_api",
                            "endpoint": workflow_endpoint,
                            "workflow_path": workflow_path,
                            "ref": head_sha,
                            "redactions": str(workflow_redactions),
                        }
                        if workflow_truncated:
                            workflow_provenance["truncated_at_bytes"] = str(
                                client.max_workflow_bytes
                            )
                        workflow_record = catalog.add(
                            source_type="github_workflow",
                            source_id=workflow_source,
                            content=scrubbed_workflow,
                            collection_status="truncated" if workflow_truncated else "ok",
                            timestamp=commit_time,
                            repository=repo,
                            commit_sha=head_sha,
                            file_path=workflow_path,
                            provenance=workflow_provenance,
                        )
                        refs["workflow_evidence_id"] = workflow_record.evidence_id
                        if workflow_truncated:
                            issues.append(
                                f"workflow definition {workflow_path} exceeded "
                                f"{client.max_workflow_bytes} bytes and was truncated"
                            )
    else:
        issues.append("workflow run has no usable head_sha; commit context was not collected")

    workflow = {
        "provider": "github_actions",
        "repository": repo,
        "run_id": rid,
        "run_attempt": selected_run.get("run_attempt"),
        "workflow_id": selected_run.get("workflow_id"),
        "workflow_name": selected_run.get("name"),
        "event": selected_run.get("event"),
        "head_branch": selected_run.get("head_branch"),
        "head_sha": head_sha,
        "status": selected_run.get("status"),
        "conclusion": selected_run.get("conclusion"),
        "html_url": selected_run.get("html_url"),
        "failed_jobs": failed_jobs,
        "associated_pull_requests": pr_numbers,
    }

    return CollectionResult(
        catalog=catalog,
        source="github_actions",
        task=task,
        repository=repo,
        commit_sha=head_sha,
        incident_time=run_time,
        collection_issues=tuple(issues),
        workflow=workflow,
        refs=refs,
    )


__all__ = [
    "GitHubAPIError",
    "GitHubClient",
    "GitHubEventError",
    "WorkflowRunEvent",
    "collect_github_actions",
    "github_task",
    "github_token_from_env",
    "load_event_file",
    "parse_positive_int",
    "parse_workflow_run_event",
    "validate_api_url",
    "validate_commit_sha",
    "validate_repository",
    "validate_workflow_path",
]
