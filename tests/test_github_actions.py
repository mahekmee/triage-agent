"""GitHub Actions integration tests: auth, redirects, errors, events, collection."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from cairn.claims import is_change_evidence, is_failure_evidence, record_reliability
from cairn.classification import classify_from_catalog
from cairn.collection import CollectionError, collect_local_failure
from cairn.evidence import EvidenceCatalog
from cairn.github_actions import (
    MAX_ARTIFACTS,
    MAX_FAILED_STEP_LOGS,
    MAX_FAILED_STEPS_PER_JOB,
    MAX_LOG_ANNOTATIONS,
    GitHubAPIError,
    GitHubClient,
    GitHubEventError,
    collect_github_actions,
    github_token_from_env,
    load_event_file,
    parse_workflow_run_event,
    validate_api_url,
    validate_repository,
    validate_workflow_path,
)
from cairn.investigate import build_evidence_prompt
from cairn.reporting import (
    ExecutionMetadata,
    InvestigationReport,
    build_report,
    format_report_markdown,
)

SHA = "4fd97a5d6db7508393d68da8b9da757e7249acf5"
TOKEN = "s3cr3t-token-value-123456"
PAT = "ghp_" + "Z" * 36


class FakeTransport:
    """Scripted transport: maps (method, url) -> response or callable."""

    def __init__(self, routes: dict[tuple[str, str], Any]) -> None:
        self.routes = routes
        self.calls: list[dict[str, Any]] = []

    def __call__(self, method, url, headers, timeout_s, max_bytes):
        self.calls.append(
            {"method": method, "url": url, "headers": dict(headers), "max_bytes": max_bytes}
        )
        handler = self.routes.get((method, url))
        if handler is None:
            return 404, {}, json.dumps({"message": "Not Found"}).encode()
        if callable(handler):
            return handler(method, url, headers, timeout_s, max_bytes)
        status, resp_headers, body = handler
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        return status, resp_headers, body


def _json_response(data: Any, status: int = 200) -> tuple[int, dict, Any]:
    return status, {}, data


def _event_payload(**run_overrides: Any) -> dict[str, Any]:
    run = {
        "id": 123456,
        "name": "ci",
        "workflow_id": 99,
        "run_attempt": 1,
        "event": "pull_request",
        "status": "completed",
        "conclusion": "failure",
        "head_branch": "fix/payments",
        "head_sha": SHA,
        "html_url": "https://github.com/acme/app/actions/runs/123456",
        "pull_requests": [{"number": 42}],
    }
    run.update(run_overrides)
    return {
        "action": "completed",
        "repository": {"full_name": "acme/app"},
        "workflow_run": run,
    }


# --------------------------------------------------------------------------- #
# Validation / URL policy
# --------------------------------------------------------------------------- #


def test_repository_validation_rejects_traversal_and_malformed() -> None:
    assert validate_repository(" acme/app ") == "acme/app"
    for bad in (
        "",
        "acme",
        "acme/app/extra",
        "../etc",
        "acme/..",
        "acme/app?x=1",
        "acme/app\nX: y",
        "acme/app#frag",
        None,
        42,
    ):
        with pytest.raises(GitHubAPIError, match="configuration"):
            validate_repository(bad)


def test_api_url_validation(monkeypatch) -> None:
    assert validate_api_url("https://api.github.com") == "https://api.github.com"
    assert validate_api_url("https://ghe.example.com/api/v3/") == "https://ghe.example.com/api/v3"
    assert validate_api_url("http://127.0.0.1:8080") == "http://127.0.0.1:8080"
    for bad in (
        "",
        "http://api.github.com",
        "ftp://api.github.com",
        "https://user:pass@api.github.com",
        "https://api.github.com?x=1",
        "https://api.github.com#frag",
        "https://api.github.com/../../evil",
        "https://api.github.com/v1\nX: y",
        "not a url",
    ):
        with pytest.raises(GitHubAPIError, match="configuration"):
            validate_api_url(bad)


def test_token_lookup_order() -> None:
    assert github_token_from_env({"GH_TOKEN": "gh"}) == "gh"
    assert github_token_from_env({"GITHUB_TOKEN": "gt", "GH_TOKEN": "gh"}) == "gt"
    assert github_token_from_env({}) == ""


# --------------------------------------------------------------------------- #
# Client: headers, errors, redirects, bounds
# --------------------------------------------------------------------------- #


def test_client_sends_auth_only_to_api_and_scrubs_errors() -> None:
    transport = FakeTransport(
        {
            ("GET", "https://api.github.com/repos/acme/app/actions/runs/1"): (
                401,
                {},
                {"message": f"Bad credentials for {TOKEN}"},
            )
        }
    )
    client = GitHubClient(TOKEN, transport=transport)
    with pytest.raises(GitHubAPIError) as caught:
        client.get_workflow_run("acme/app", 1)
    assert caught.value.kind == "auth"
    assert TOKEN not in str(caught.value)
    assert "[REDACTED]" in str(caught.value)
    assert transport.calls[0]["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert "cairn-agent" in transport.calls[0]["headers"]["User-Agent"]


def test_client_maps_http_errors_to_typed_kinds() -> None:
    url_base = "https://api.github.com/repos/acme/app/actions/runs/1"
    cases = [
        (403, {}, {"message": "Resource not accessible"}, "forbidden"),
        (403, {"x-ratelimit-remaining": "0"}, {"message": "limit"}, "rate_limited"),
        (429, {"retry-after": "30"}, {"message": "slow down"}, "rate_limited"),
        (404, {}, {"message": "Not Found"}, "not_found"),
        (410, {}, {"message": "Gone"}, "gone"),
        (502, {}, {"message": "Bad gateway"}, "server"),
        (418, {}, "plain text error", "http_error"),
    ]
    for status, headers, body, kind in cases:
        transport = FakeTransport({("GET", url_base): (status, headers, body)})
        client = GitHubClient("", transport=transport)
        with pytest.raises(GitHubAPIError) as caught:
            client.get_workflow_run("acme/app", 1)
        assert caught.value.kind == kind
        assert caught.value.status == status
        if kind == "rate_limited" and headers.get("retry-after"):
            assert caught.value.retry_after_s == 30.0


def test_client_handles_network_timeout_and_invalid_json() -> None:
    def boom(*_args):
        raise TimeoutError("timed out")

    client = GitHubClient("", transport=boom)
    with pytest.raises(GitHubAPIError) as timeout:
        client.get_workflow_run("acme/app", 1)
    assert timeout.value.kind == "timeout"

    def offline(*_args):
        raise OSError("connection reset")

    client = GitHubClient("", transport=offline)
    with pytest.raises(GitHubAPIError) as network:
        client.get_workflow_run("acme/app", 1)
    assert network.value.kind == "network"

    transport = FakeTransport(
        {("GET", "https://api.github.com/repos/acme/app/commits/" + SHA): (200, {}, "not json")}
    )
    client = GitHubClient("", transport=transport)
    with pytest.raises(GitHubAPIError) as invalid:
        client.get_commit("acme/app", SHA)
    assert invalid.value.kind == "invalid_response"


def test_cross_host_redirect_strips_authorization() -> None:
    log_url = "https://api.github.com/repos/acme/app/actions/jobs/7/logs"
    blob_url = "https://pipelines.actions.githubusercontent.com/blob?sig=abc"
    transport = FakeTransport(
        {
            ("GET", log_url): (302, {"Location": blob_url}, b""),
            ("GET", blob_url): (200, {}, "log line\n"),
        }
    )
    client = GitHubClient(TOKEN, transport=transport)
    text, truncated = client.download_job_logs("acme/app", 7)
    assert text == "log line\n" and truncated is False
    assert transport.calls[0]["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert "Authorization" not in transport.calls[1]["headers"]


def test_same_host_redirect_keeps_authorization_but_unsafe_redirects_fail() -> None:
    api_url = "https://api.github.com/repos/acme/app/actions/runs/1"
    moved = "https://api.github.com/repositories/2/actions/runs/1"
    transport = FakeTransport(
        {
            ("GET", api_url): (301, {"Location": moved}, b""),
            ("GET", moved): (200, {}, {"id": 1}),
        }
    )
    client = GitHubClient(TOKEN, transport=transport)
    assert client.get_workflow_run("acme/app", 1)["id"] == 1
    assert transport.calls[1]["headers"]["Authorization"] == f"Bearer {TOKEN}"

    for location in (
        "http://evil.example/logs",
        "https://user:pass@evil.example/logs",
        "file:///etc/passwd",
    ):
        transport = FakeTransport({("GET", api_url): (302, {"Location": location}, b"")})
        client = GitHubClient(TOKEN, transport=transport)
        with pytest.raises(GitHubAPIError) as caught:
            client.get_workflow_run("acme/app", 1)
        assert caught.value.kind == "redirect"
        assert TOKEN not in str(caught.value)


def test_redirect_loop_is_bounded() -> None:
    url = "https://api.github.com/repos/acme/app/actions/runs/1"
    transport = FakeTransport({("GET", url): (302, {"Location": url}, b"")})
    client = GitHubClient(TOKEN, transport=transport)
    with pytest.raises(GitHubAPIError, match="redirects"):
        client.get_workflow_run("acme/app", 1)
    assert len(transport.calls) == 4


def test_response_and_request_bounds() -> None:
    url = "https://api.github.com/repos/acme/app/actions/runs/1"
    big = json.dumps({"id": 1, "padding": "x" * 500}).encode()
    transport = FakeTransport({("GET", url): (200, {}, big)})
    client = GitHubClient("", transport=transport, max_json_bytes=100)
    with pytest.raises(GitHubAPIError) as caught:
        client.get_workflow_run("acme/app", 1)
    assert caught.value.kind == "too_large"

    log_url = "https://api.github.com/repos/acme/app/actions/jobs/7/logs"
    transport = FakeTransport({("GET", log_url): (200, {}, "y" * 500)})
    client = GitHubClient("", transport=transport, max_log_bytes=100)
    text, truncated = client.download_job_logs("acme/app", 7)
    assert truncated is True and len(text) == 100

    transport = FakeTransport({("GET", url): (200, {}, {"id": 1})})
    client = GitHubClient("", transport=transport, max_requests=1)
    assert client.get_workflow_run("acme/app", 1)["id"] == 1
    with pytest.raises(GitHubAPIError) as limit:
        client.get_workflow_run("acme/app", 1)
    assert limit.value.kind == "request_limit"


def test_client_download_step_logs_validates_bounds_and_redirects() -> None:
    step_url = "https://api.github.com/repos/acme/app/actions/jobs/7/steps/2/logs"
    blob_url = "https://pipelines.actions.githubusercontent.com/signed/step?sig=1"
    transport = FakeTransport(
        {
            ("GET", step_url): (302, {"Location": blob_url}, b""),
            ("GET", blob_url): (200, {}, "step line\n"),
        }
    )
    client = GitHubClient(TOKEN, transport=transport)
    text, truncated = client.download_step_logs("acme/app", 7, 2)
    assert text == "step line\n" and truncated is False
    assert transport.calls[0]["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert "Authorization" not in transport.calls[1]["headers"]

    big_transport = FakeTransport({("GET", step_url): (200, {}, "z" * 500)})
    big_client = GitHubClient("", transport=big_transport, max_step_log_bytes=64)
    text, truncated = big_client.download_step_logs("acme/app", "7", "2")
    assert text == "z" * 64 and truncated is True

    for args in (
        ("../bad", 7, 2),
        ("acme/app", 0, 2),
        ("acme/app", 7, "0"),
        ("acme/app", 7, "two"),
        ("acme/app", 7, 10_001),
    ):
        with pytest.raises(GitHubAPIError, match="configuration"):
            client.download_step_logs(*args)


def test_client_list_run_artifacts_parses_bounds_and_rejects_malformed() -> None:
    url = "https://api.github.com/repos/acme/app/actions/runs/9/artifacts?per_page=100"
    artifacts = [{"id": index, "name": f"a{index}"} for index in range(MAX_ARTIFACTS + 5)]
    transport = FakeTransport(
        {
            ("GET", url): (
                200,
                {},
                {"total_count": len(artifacts), "artifacts": [*artifacts, "junk"]},
            )
        }
    )
    client = GitHubClient("", transport=transport)
    listed, total = client.list_run_artifacts("acme/app", 9)
    assert len(listed) == MAX_ARTIFACTS
    assert listed[0]["name"] == "a0"
    assert total == MAX_ARTIFACTS + 5

    transport = FakeTransport(
        {("GET", url): (200, {}, {"total_count": 2, "artifacts": [{"id": 1}, {"id": 2}]})}
    )
    listed, total = GitHubClient("", transport=transport).list_run_artifacts("acme/app", 9)
    assert len(listed) == 2 and total == 2

    transport = FakeTransport(
        {("GET", url): (200, {}, {"total_count": "nope", "artifacts": [{"id": 1}]})}
    )
    assert GitHubClient("", transport=transport).list_run_artifacts("acme/app", 9) == (
        [{"id": 1}],
        1,
    )

    for payload in ({"total_count": 0}, [], {"artifacts": "nope"}):
        transport = FakeTransport({("GET", url): (200, {}, payload)})
        with pytest.raises(GitHubAPIError) as caught:
            GitHubClient("", transport=transport).list_run_artifacts("acme/app", 9)
        assert caught.value.kind == "invalid_response"
    for bad in ("../bad", 0, True, "bad"):
        with pytest.raises(GitHubAPIError, match="configuration"):
            client.list_run_artifacts("acme/app", bad)


# --------------------------------------------------------------------------- #
# Event parsing
# --------------------------------------------------------------------------- #


def test_workflow_run_failure_event_is_selected() -> None:
    event = parse_workflow_run_event(_event_payload())
    assert event.should_investigate is True
    assert event.repository == "acme/app"
    assert event.run_id == 123456
    assert event.head_sha == SHA
    assert event.pull_requests == (42,)
    assert event.skip_reason is None


@pytest.mark.parametrize(
    ("action", "conclusion"),
    [("completed", "success"), ("completed", "cancelled"), ("in_progress", "failure"),
     ("requested", "failure"), ("completed", "skipped")],
)
def test_non_failure_completions_are_skipped_with_reason(action: str, conclusion: str) -> None:
    payload = _event_payload(conclusion=conclusion)
    payload["action"] = action
    event = parse_workflow_run_event(payload)
    assert event.should_investigate is False
    assert event.skip_reason


def test_timed_out_and_startup_failure_are_investigated() -> None:
    for conclusion in ("timed_out", "startup_failure"):
        assert parse_workflow_run_event(_event_payload(conclusion=conclusion)).should_investigate


def test_malformed_events_raise_clear_errors() -> None:
    bad_payloads = [
        None,
        [],
        {},
        {"action": "completed"},
        {"action": "completed", "repository": {"full_name": "acme/app"}},
        {"action": "completed", "repository": {"full_name": "bad"}, "workflow_run": {"id": 1}},
        {
            "action": "completed",
            "repository": {"full_name": "acme/app"},
            "workflow_run": {"id": "not-a-number"},
        },
        {
            "action": "completed",
            "repository": {"full_name": "acme/app"},
            "workflow_run": {"id": True},
        },
    ]
    for payload in bad_payloads:
        with pytest.raises(GitHubEventError):
            parse_workflow_run_event(payload)
    with pytest.raises(GitHubEventError, match="unsupported event"):
        parse_workflow_run_event(_event_payload(), event_name="push")


def test_event_file_loading_is_bounded(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "event.json"
    path.write_text(json.dumps(_event_payload()), encoding="utf-8")
    assert load_event_file(path)["action"] == "completed"

    path.write_text("not json", encoding="utf-8")
    with pytest.raises(GitHubEventError, match="not valid JSON"):
        load_event_file(path)
    with pytest.raises(GitHubEventError, match="larger than"):
        load_event_file(path, max_bytes=3)
    with pytest.raises(GitHubEventError, match="not found"):
        load_event_file(tmp_path / "missing.json")

    real = tmp_path / "real.json"
    real.write_text(json.dumps(_event_payload()), encoding="utf-8")
    link = tmp_path / "link.json"
    try:
        link.symlink_to(real)
    except (OSError, NotImplementedError) as exc:  # pragma: no cover - host policy
        pytest.skip(f"symlinks unavailable on this host: {exc}")
    with pytest.raises(GitHubEventError, match="symlink"):
        load_event_file(link)


# --------------------------------------------------------------------------- #
# Full collection
# --------------------------------------------------------------------------- #


def _full_routes(
    log_text: str = "", workflow_path: str | None = None
) -> dict[tuple[str, str], Any]:
    base = "https://api.github.com"
    log = log_text or (
        "2026-10-17T02:15:42Z Run pytest -q\n"
        f"DEBUG env GITHUB_TOKEN={TOKEN} ghp={PAT}\n"
        "2026-10-17T02:16:05Z ERROR failed to write /data/segments: no space left on device\n"
        "Authorization: Bearer abcdefghijklmnop12345\n"
    )
    run_data: dict[str, Any] = {
        "id": 123456,
        "name": "ci",
        "workflow_id": 99,
        "run_attempt": 2,
        "event": "pull_request",
        "status": "completed",
        "conclusion": "failure",
        "head_branch": "fix/payments",
        "head_sha": SHA,
        "created_at": "2026-10-17T02:10:00Z",
        "updated_at": "2026-10-17T02:20:00Z",
        "html_url": "https://github.com/acme/app/actions/runs/123456",
    }
    if workflow_path is not None:
        run_data["path"] = workflow_path
    return {
        ("GET", f"{base}/repos/acme/app/actions/runs/123456"): _json_response(run_data),
        ("GET", f"{base}/repos/acme/app/actions/runs/123456/jobs?per_page=100&filter=latest"): (
            _json_response(
                {
                    "total_count": 2,
                    "jobs": [
                        {
                            "id": 111,
                            "name": "test (3.12)",
                            "status": "completed",
                            "conclusion": "failure",
                            "started_at": "2026-10-17T02:11:00Z",
                            "completed_at": "2026-10-17T02:19:00Z",
                            "runner_name": "GitHub Actions 1",
                            "labels": ["ubuntu-latest"],
                            "steps": [
                                {"number": 1, "name": "Run pytest -q", "status": "completed",
                                 "conclusion": "failure"},
                                {"number": 2, "name": "Upload", "status": "completed",
                                 "conclusion": "skipped"},
                            ],
                        },
                        {
                            "id": 222,
                            "name": "lint",
                            "status": "completed",
                            "conclusion": "success",
                        },
                    ],
                }
            )
        ),
        ("GET", f"{base}/repos/acme/app/actions/jobs/111/logs"): (200, {}, log),
        (
            "GET",
            f"{base}/repos/acme/app/actions/jobs/111/steps/1/logs",
        ): (
            200,
            {},
            "2026-10-17T02:16:05Z Run pytest -q\n"
            "2026-10-17T02:16:05Z ERROR failed to write /data/segments: no space left on device\n",
        ),
        (
            "GET",
            f"{base}/repos/acme/app/actions/runs/123456/artifacts?per_page=100",
        ): _json_response({"total_count": 0, "artifacts": []}),
        ("GET", f"{base}/repos/acme/app/commits/{SHA}"): _json_response(
            {
                "sha": SHA,
                "commit": {
                    "message": f"Move LOG_DIR under /data\n\nCo-authored with {TOKEN}",
                    "author": {"date": "2026-10-16T12:00:00Z"},
                    "committer": {"date": "2026-10-16T12:05:00Z"},
                },
                "stats": {"additions": 4, "deletions": 1, "total": 5},
                "parents": [{"sha": "a" * 40}],
                "files": [
                    {
                        "filename": "src/ingest/config.py",
                        "status": "modified",
                        "additions": 4,
                        "deletions": 1,
                        "changes": 5,
                        "patch": (
                            "@@ -4,1 +4,1 @@\n-LOG_DIR = '/data/logs'\n"
                            "+LOG_DIR = '/data/ingest/logs'\n"
                        ),
                    },
                    {"filename": "assets/logo.png", "status": "modified", "changes": 0},
                ],
            }
        ),
        ("GET", f"{base}/repos/acme/app/commits/{SHA}/pulls"): _json_response(
            [
                {
                    "number": 42,
                    "title": "Move logs under /data",
                    "state": "open",
                    "merged": False,
                    "html_url": "https://github.com/acme/app/pull/42",
                    "created_at": "2026-10-16T12:10:00Z",
                    "updated_at": "2026-10-16T12:20:00Z",
                    "base": {"ref": "main", "sha": "b" * 40},
                    "head": {"ref": "fix/payments", "sha": SHA, "repo": None},
                }
            ]
        ),
        ("GET", f"{base}/repos/acme/app/pulls/42/files?per_page=100"): _json_response(
            [
                {"filename": "src/ingest/config.py", "status": "modified",
                 "additions": 4, "deletions": 1},
                {"filename": "assets/logo.png", "status": "modified", "additions": 0,
                 "deletions": 0},
            ]
        ),
        ("GET", f"{base}/repos/acme/app/commits?per_page=10&sha={SHA}"): _json_response(
            [
                {
                    "sha": SHA,
                    "commit": {
                        "message": "Move LOG_DIR under /data",
                        "author": {"date": "2026-10-16T12:00:00Z"},
                    },
                },
                {
                    "sha": "c" * 40,
                    "commit": {
                        "message": "Earlier change",
                        "author": {"date": "2026-10-15T10:00:00Z"},
                    },
                },
            ]
        ),
    }


def test_full_collection_normalizes_evidence_and_scrubs_secrets() -> None:
    transport = FakeTransport(_full_routes())
    client = GitHubClient(TOKEN, transport=transport)
    result = collect_github_actions("acme/app", 123456, client=client)

    catalog = result.catalog
    assert result.source == "github_actions"
    assert result.repository == "acme/app"
    assert result.commit_sha == SHA
    assert result.incident_time == "2026-10-17T02:20:00Z"
    types = [record.source_type for record in catalog.records]
    assert types.count("github_run") == 1
    assert types.count("github_job") == 2
    assert types.count("github_log") == 1
    assert types.count("github_step_log") == 1
    assert types.count("github_artifacts") == 0
    assert types.count("github_commit") == 1
    assert types.count("github_diff") == 1
    assert types.count("github_pr") == 1
    assert types.count("github_history") == 1
    # only the failed job's log is fetched
    log_calls = [c for c in transport.calls if c["url"].endswith("/jobs/111/logs")]
    assert len(log_calls) == 1
    assert not any("/jobs/222/logs" in c["url"] for c in transport.calls)
    # only the failed step's log is fetched; the skipped step is not requested
    step_calls = [c for c in transport.calls if "/steps/" in c["url"]]
    assert len(step_calls) == 1
    assert step_calls[0]["url"].endswith("/jobs/111/steps/1/logs")
    assert not any("/steps/2/logs" in c["url"] for c in transport.calls)
    assert result.refs["artifacts_evidence_id"] is None

    # The token and detected credentials are absent from every stored field.
    serialized = json.dumps(catalog.to_dict())
    assert TOKEN not in serialized
    assert PAT not in serialized
    assert "abcdefghijklmnop12345" not in serialized
    assert "[REDACTED]" in serialized

    log = next(r for r in catalog.records if r.source_type == "github_log")
    assert log.collection_status == "ok"
    assert log.timestamp == "2026-10-17T02:19:00Z"
    assert log.commit_sha == SHA
    assert "no space left on device" in (log.content or "")
    assert int(log.provenance["redactions"]) >= 3

    diff = next(r for r in catalog.records if r.source_type == "github_diff")
    assert diff.file_path == "src/ingest/config.py"
    assert "+LOG_DIR = '/data/ingest/logs'" in (diff.content or "")
    assert diff.commit_sha == SHA

    commit = next(r for r in catalog.records if r.source_type == "github_commit")
    commit_data = json.loads(commit.content or "{}")
    assert TOKEN not in commit_data["message"]
    assert len(commit_data["files"]) == 2
    assert "patch" not in commit_data["files"][0]

    # Workflow metadata is structured and the binary-file omission is disclosed.
    workflow = result.workflow_info()
    assert workflow["workflow_name"] == "ci"
    assert workflow["run_attempt"] == 2
    assert workflow["failed_jobs"][0]["name"] == "test (3.12)"
    assert workflow["associated_pull_requests"] == [42]
    assert any("no text patch" in issue for issue in result.collection_issues)
    assert result.refs["failed_job_ids"] == [111]
    assert len(result.refs["log_evidence_ids"]) == 1

    # Deterministic replay through serialization yields the same catalog.
    replayed = EvidenceCatalog.from_dict(catalog.to_dict())
    assert replayed.to_dict() == catalog.to_dict()


def test_workflow_path_validation() -> None:
    assert validate_workflow_path(" .github/workflows/ci.yml ") == ".github/workflows/ci.yml"
    assert (
        validate_workflow_path(".github/workflows/release.v2.yaml")
        == ".github/workflows/release.v2.yaml"
    )
    for bad in (
        "",
        "ci.yml",
        "/.github/workflows/ci.yml",
        ".github/workflows/../ci.yml",
        ".github/workflows/./ci.yml",
        ".github/workflows/sub/ci.yml",
        ".github/workflows/ci.txt",
        ".github/workflows/ci.yml/extra",
        ".github\\workflows\\ci.yml",
        ".github/workflows/ci.yml\nX: y",
        ".github/workflows/" + "a" * 300 + ".yml",
        None,
        42,
    ):
        with pytest.raises(GitHubAPIError, match="workflow path"):
            validate_workflow_path(bad)


def test_workflow_definition_is_collected_bounded_and_scrubbed() -> None:
    path = ".github/workflows/ci.yml"
    routes = _full_routes(workflow_path=path)
    contents_url = f"https://api.github.com/repos/acme/app/contents/{path}?ref={SHA}"
    raw_workflow = (
        "name: CI\n"
        "on: [push, pull_request]\n"
        "jobs:\n"
        "  test:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - run: echo token=" + TOKEN + " key=" + PAT + "\n"
        "      - run: pytest -q\n"
    )
    routes[("GET", contents_url)] = (200, {}, raw_workflow)
    transport = FakeTransport(routes)
    client = GitHubClient(TOKEN, transport=transport)
    result = collect_github_actions("acme/app", 123456, client=client)
    catalog = result.catalog

    records = [r for r in catalog.records if r.source_type == "github_workflow"]
    assert len(records) == 1
    record = records[0]
    assert record.collection_status == "ok"
    assert record.source_id == f"acme/app/run/123456/workflow/{path}"
    assert record.file_path == path
    assert record.commit_sha == SHA
    assert record.timestamp == "2026-10-16T12:05:00Z"
    assert record.content is not None
    assert "name: CI" in record.content
    assert "[REDACTED]" in record.content
    assert TOKEN not in record.content and PAT not in record.content
    assert record.provenance["workflow_path"] == path
    assert record.provenance["endpoint"] == f"/repos/acme/app/contents/{path}?ref={SHA}"
    assert record.provenance["ref"] == SHA
    assert int(record.provenance["redactions"]) >= 2
    assert result.refs["workflow_evidence_id"] == record.evidence_id
    assert not any("workflow definition" in issue for issue in result.collection_issues)

    content_calls = [c for c in transport.calls if "/contents/" in c["url"]]
    assert len(content_calls) == 1
    assert content_calls[0]["headers"]["Accept"] == "application/vnd.github.raw+json"
    assert content_calls[0]["headers"]["Authorization"] == f"Bearer {TOKEN}"

    # The workflow definition is context evidence, not failure or change evidence.
    assert record_reliability(record) == "high"
    assert not is_failure_evidence(record)
    assert not is_change_evidence(record)
    serialized = json.dumps(catalog.to_dict())
    assert TOKEN not in serialized and PAT not in serialized
    replayed = EvidenceCatalog.from_dict(catalog.to_dict())
    assert replayed.to_dict() == catalog.to_dict()


def test_workflow_definition_truncation_and_empty_content_are_explicit() -> None:
    path = ".github/workflows/ci.yml"
    contents_url = f"https://api.github.com/repos/acme/app/contents/{path}?ref={SHA}"
    routes = _full_routes(workflow_path=path)
    routes[("GET", contents_url)] = (200, {}, "W" * 500)
    transport = FakeTransport(routes)
    client = GitHubClient(TOKEN, transport=transport, max_workflow_bytes=32)
    result = collect_github_actions("acme/app", 123456, client=client)
    record = next(r for r in result.catalog.records if r.source_type == "github_workflow")
    assert record.collection_status == "truncated"
    assert record.content == "W" * 32
    assert record.provenance["truncated_at_bytes"] == "32"
    assert any(
        "workflow definition .github/workflows/ci.yml exceeded 32 bytes" in issue
        for issue in result.collection_issues
    )

    empty_routes = _full_routes(workflow_path=path)
    empty_routes[("GET", contents_url)] = (200, {}, "  \n")
    empty_result = collect_github_actions(
        "acme/app", 123456, client=GitHubClient(TOKEN, transport=FakeTransport(empty_routes))
    )
    empty = next(
        r for r in empty_result.catalog.records if r.source_type == "github_workflow"
    )
    assert empty.collection_status == "missing"
    assert empty.content is None
    assert empty_result.refs["workflow_evidence_id"] == empty.evidence_id
    assert any("was empty" in issue for issue in empty_result.collection_issues)


@pytest.mark.parametrize(
    ("status", "headers", "body", "expected"),
    [
        (404, {}, {"message": "Not Found"}, "missing"),
        (403, {}, {"message": "Resource not accessible"}, "permission_denied"),
        (410, {}, {"message": "Gone"}, "expired"),
        (500, {}, {"message": "boom"}, "error"),
    ],
)
def test_workflow_definition_fetch_failures_are_explicit_evidence(
    status: int, headers: dict, body: dict, expected: str
) -> None:
    path = ".github/workflows/ci.yml"
    routes = _full_routes(workflow_path=path)
    routes[("GET", f"https://api.github.com/repos/acme/app/contents/{path}?ref={SHA}")] = (
        status,
        headers,
        body,
    )
    client = GitHubClient(TOKEN, transport=FakeTransport(routes))
    result = collect_github_actions("acme/app", 123456, client=client)
    record = next(r for r in result.catalog.records if r.source_type == "github_workflow")
    assert record.collection_status == expected
    assert record.content is None
    assert record.provenance["error_kind"]
    assert result.refs["workflow_evidence_id"] == record.evidence_id
    assert any(
        "workflow definition .github/workflows/ci.yml could not be retrieved" in issue
        for issue in result.collection_issues
    )
    assert TOKEN not in json.dumps(result.catalog.to_dict())


def test_workflow_definition_rejects_unsafe_path_without_requesting_contents() -> None:
    unsafe_path = f".github/workflows/{TOKEN}/../ci.yml"
    routes = _full_routes(workflow_path=unsafe_path)
    transport = FakeTransport(routes)
    result = collect_github_actions(
        "acme/app", 123456, client=GitHubClient(TOKEN, transport=transport)
    )
    record = next(r for r in result.catalog.records if r.source_type == "github_workflow")
    assert record.collection_status == "error"
    assert record.content is None
    assert record.source_id == "acme/app/run/123456/workflow"
    assert record.provenance["error_kind"] == "configuration"
    assert result.refs["workflow_evidence_id"] == record.evidence_id
    assert any("not a usable relative" in issue for issue in result.collection_issues)
    assert not any("/contents/" in c["url"] for c in transport.calls)
    assert TOKEN not in json.dumps(result.catalog.to_dict())


def test_workflow_definition_skipped_when_run_has_no_path() -> None:
    transport = FakeTransport(_full_routes())
    result = collect_github_actions(
        "acme/app", 123456, client=GitHubClient(TOKEN, transport=transport)
    )
    assert not any(r.source_type == "github_workflow" for r in result.catalog.records)
    assert result.refs["workflow_evidence_id"] is None
    assert not any("/contents/" in c["url"] for c in transport.calls)


def test_log_annotations_are_extracted_scrubbed_and_linked() -> None:
    log_text = (
        "2026-10-17T02:16:05Z ##[error]Process completed with exit code 1.\n"
        "2026-10-17T02:16:05Z ##[error]Process completed with exit code 1.\n"
        "::error file=src/app.py,line=12,col=5,title=Type%3Abad::"
        + TOKEN
        + "%0Asecond line\n"
        "2026-10-17T02:16:06Z ::warning file=src/util.py,line=4::Slow path %25 done\n"
        "2026-10-17T02:16:06Z ##[warning]Plain warning\n"
        "prefix noise ::error not-an-annotation\n"
        "::error::\n"
    )
    routes = _full_routes(log_text=log_text)
    result = collect_github_actions(
        "acme/app", 123456, client=GitHubClient(TOKEN, transport=FakeTransport(routes))
    )
    annotations = [
        r for r in result.catalog.records if r.source_type == "github_annotation"
    ]
    assert len(annotations) == 4
    contents = [r.content for r in annotations]
    assert "[error] Process completed with exit code 1." in contents
    assert (
        "[error] src/app.py:12:5 (Type:bad): [REDACTED] second line" in contents
    )
    assert "[warning] src/util.py:4: Slow path % done" in contents
    assert "[warning] Plain warning" in contents

    assert result.refs["annotation_evidence_ids"] == [r.evidence_id for r in annotations]
    log_id = result.refs["log_evidence_ids"][0]
    for annotation in annotations:
        assert annotation.collection_status == "ok"
        assert annotation.provenance["log_evidence_id"] == log_id
        assert annotation.provenance["job"] == "test (3.12)"
        assert annotation.provenance["job_id"] == "111"
        assert annotation.commit_sha == SHA
        assert annotation.timestamp == "2026-10-17T02:19:00Z"
        assert record_reliability(annotation) == "high"
        assert is_failure_evidence(annotation)
        assert not is_change_evidence(annotation)

    app_annotation = next(
        r for r in annotations if r.provenance.get("file") == "src/app.py"
    )
    assert app_annotation.file_path == "src/app.py"
    assert app_annotation.provenance["line"] == "12"
    assert app_annotation.provenance["col"] == "5"
    assert app_annotation.provenance["title"] == "Type:bad"
    assert app_annotation.provenance["level"] == "error"
    assert int(app_annotation.provenance["redactions"]) >= 1
    serialized = json.dumps(result.catalog.to_dict())
    assert TOKEN not in serialized
    assert EvidenceCatalog.from_dict(result.catalog.to_dict()).to_dict() == (
        result.catalog.to_dict()
    )


def test_log_annotations_are_capped_with_issue() -> None:
    log_text = "\n".join(
        f"2026-10-17T02:16:05Z ::error file=src/f{i}.py,line={i}::problem {i}"
        for i in range(1, MAX_LOG_ANNOTATIONS + 6)
    )
    routes = _full_routes(log_text=log_text + "\n")
    result = collect_github_actions(
        "acme/app", 123456, client=GitHubClient(TOKEN, transport=FakeTransport(routes))
    )
    annotations = [
        r for r in result.catalog.records if r.source_type == "github_annotation"
    ]
    assert len(annotations) == MAX_LOG_ANNOTATIONS
    assert any(
        f"more than {MAX_LOG_ANNOTATIONS} annotations; retained the first "
        f"{MAX_LOG_ANNOTATIONS}" in issue
        for issue in result.collection_issues
    )


def test_annotations_and_workflow_definition_reach_report_and_prompt() -> None:
    path = ".github/workflows/ci.yml"
    log_text = (
        "2026-10-17T02:15:42Z Run pytest -q\n"
        "2026-10-17T02:16:05Z ::error file=src/ingest.py,line=12::"
        "OSError: No space left on device\n"
        "2026-10-17T02:16:05Z ##[error]Process completed with exit code 1.\n"
    )
    routes = _full_routes(log_text=log_text, workflow_path=path)
    routes[("GET", f"https://api.github.com/repos/acme/app/contents/{path}?ref={SHA}")] = (
        200,
        {},
        "name: CI\non: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n",
    )
    result = collect_github_actions(
        "acme/app", 123456, client=GitHubClient(TOKEN, transport=FakeTransport(routes))
    )
    classification = classify_from_catalog(result.catalog)
    report = build_report(
        collection=result,
        classification=classification,
        execution=ExecutionMetadata(cairn_version="test", transcript_mode="none"),
    )

    log_types = [log.source_type for log in report.relevant_logs]
    assert "github_log" in log_types
    assert log_types.count("github_annotation") == 2
    assert "github_workflow" not in log_types
    supporting = {item.source_type: item for item in report.supporting_evidence}
    assert supporting["github_workflow"].collection_status == "ok"
    annotated = [
        item
        for item in report.supporting_evidence
        if item.source_type == "github_annotation" and item.provenance.get("file")
    ]
    assert len(annotated) == 1
    assert annotated[0].provenance["line"] == "12"
    assert annotated[0].provenance["file"] == "src/ingest.py"
    assert report.failure_classification.evidence_ids
    annotation_ids = {
        record.evidence_id
        for record in result.catalog.records
        if record.source_type == "github_annotation"
    }
    assert annotation_ids <= set(classification.evidence_ids)
    markdown = format_report_markdown(report)
    assert "github_annotation" in markdown
    assert "[error] src/ingest.py:12: OSError: No space left on device" in markdown
    prompt = build_evidence_prompt(
        result.catalog, collection_issues=result.collection_issues
    )
    assert "github_annotation" in prompt
    assert "name: CI" in prompt
    assert TOKEN not in prompt
    assert InvestigationReport.model_validate_json(report.model_dump_json()) == report


def test_step_logs_are_collected_scrubbed_bounded_and_linked() -> None:
    routes = _full_routes()
    step_url = "https://api.github.com/repos/acme/app/actions/jobs/111/steps/1/logs"
    routes[("GET", step_url)] = (
        200,
        {},
        "Run pytest -q\n"
        f"DEBUG {TOKEN} {PAT}\n"
        "ERROR failed to write /data/segments: no space left on device\n",
    )
    transport = FakeTransport(routes)
    result = collect_github_actions(
        "acme/app", 123456, client=GitHubClient(TOKEN, transport=transport)
    )
    records = [r for r in result.catalog.records if r.source_type == "github_step_log"]
    assert len(records) == 1
    record = records[0]
    assert record.collection_status == "ok"
    assert record.source_id == "acme/app/run/123456/job/111/step/1"
    assert record.commit_sha == SHA
    assert record.timestamp == "2026-10-17T02:19:00Z"
    assert "no space left on device" in (record.content or "")
    assert TOKEN not in (record.content or "")
    assert PAT not in (record.content or "")
    assert "[REDACTED]" in (record.content or "")
    assert record.provenance["collector"] == "github_api"
    assert record.provenance["endpoint"] == "/repos/acme/app/actions/jobs/111/steps/1/logs"
    assert record.provenance["job"] == "test (3.12)"
    assert record.provenance["job_id"] == "111"
    assert record.provenance["step"] == "Run pytest -q"
    assert record.provenance["step_number"] == "1"
    assert record.provenance["step_conclusion"] == "failure"
    assert record.provenance["log_evidence_id"] == result.refs["log_evidence_ids"][0]
    assert int(record.provenance["redactions"]) >= 2
    assert result.refs["step_log_evidence_ids"] == [record.evidence_id]
    assert "truncated_at_bytes" not in record.provenance

    assert is_failure_evidence(record)
    assert not is_change_evidence(record)
    assert record_reliability(record) == "high"
    serialized = json.dumps(result.catalog.to_dict())
    assert TOKEN not in serialized and PAT not in serialized
    replayed = EvidenceCatalog.from_dict(result.catalog.to_dict())
    assert replayed.to_dict() == result.catalog.to_dict()


def test_step_log_truncation_is_explicit() -> None:
    routes = _full_routes()
    step_url = "https://api.github.com/repos/acme/app/actions/jobs/111/steps/1/logs"
    routes[("GET", step_url)] = (200, {}, "S" * 500)
    client = GitHubClient(TOKEN, transport=FakeTransport(routes), max_step_log_bytes=64)
    result = collect_github_actions("acme/app", 123456, client=client)
    record = next(r for r in result.catalog.records if r.source_type == "github_step_log")
    assert record.collection_status == "truncated"
    assert record.content == "S" * 64
    assert record.provenance["truncated_at_bytes"] == "64"
    assert any(
        "step logs for job 111 step 1 exceeded 64 bytes" in issue
        for issue in result.collection_issues
    )


@pytest.mark.parametrize(
    ("status", "headers", "body", "expected"),
    [
        (410, {}, {"message": "Gone"}, "expired"),
        (404, {}, {"message": "Not Found"}, "missing"),
        (403, {}, {"message": "Resource not accessible"}, "permission_denied"),
        (429, {"retry-after": "5"}, {"message": "rate limit"}, "rate_limited"),
        (500, {}, {"message": "boom"}, "error"),
    ],
)
def test_step_log_fetch_failures_are_evidence_and_issues(
    status: int, headers: dict, body: dict, expected: str
) -> None:
    routes = _full_routes()
    step_url = "https://api.github.com/repos/acme/app/actions/jobs/111/steps/1/logs"
    routes[("GET", step_url)] = (status, headers, body)
    result = collect_github_actions(
        "acme/app", 123456, client=GitHubClient(TOKEN, transport=FakeTransport(routes))
    )
    record = next(r for r in result.catalog.records if r.source_type == "github_step_log")
    assert record.collection_status == expected
    assert record.content is None
    assert record.provenance["job"] == "test (3.12)"
    assert record.provenance["step_number"] == "1"
    assert record.provenance["log_evidence_id"] == result.refs["log_evidence_ids"][0]
    assert record.provenance["endpoint"] == "/repos/acme/app/actions/jobs/111/steps/1/logs"
    assert record.provenance["error_kind"]
    assert result.refs["step_log_evidence_ids"] == [record.evidence_id]
    assert any(
        "step logs for job 111 step 1 unavailable" in issue and f"({expected})" in issue
        for issue in result.collection_issues
    )
    assert TOKEN not in json.dumps(result.catalog.to_dict())


def test_empty_step_log_is_recorded_as_missing() -> None:
    routes = _full_routes()
    step_url = "https://api.github.com/repos/acme/app/actions/jobs/111/steps/1/logs"
    routes[("GET", step_url)] = (200, {}, " \n\t")
    result = collect_github_actions(
        "acme/app", 123456, client=GitHubClient(TOKEN, transport=FakeTransport(routes))
    )
    record = next(r for r in result.catalog.records if r.source_type == "github_step_log")
    assert record.collection_status == "missing"
    assert record.content is None
    assert record.provenance["reason"] == "step log response was empty"
    assert result.refs["step_log_evidence_ids"] == [record.evidence_id]
    assert any(
        "step logs for job 111 step 1 were empty" in issue
        for issue in result.collection_issues
    )


def test_step_logs_not_fetched_for_unavailable_parent_or_successful_job() -> None:
    routes = _full_routes()
    log_url = "https://api.github.com/repos/acme/app/actions/jobs/111/logs"
    routes[("GET", log_url)] = (410, {}, {"message": "Gone"})
    transport = FakeTransport(routes)
    result = collect_github_actions(
        "acme/app", 123456, client=GitHubClient(TOKEN, transport=transport)
    )
    assert not any("/steps/" in c["url"] for c in transport.calls)
    assert not any(r.source_type == "github_step_log" for r in result.catalog.records)
    assert result.refs["step_log_evidence_ids"] == []

    jobs_routes = _full_routes()
    jobs_url = (
        "https://api.github.com/repos/acme/app/actions/runs/123456/jobs"
        "?per_page=100&filter=latest"
    )
    payload = jobs_routes[("GET", jobs_url)][2]
    payload["jobs"][1]["steps"] = [
        {
            "number": 3,
            "name": "Ignored step",
            "status": "completed",
            "conclusion": "failure",
        }
    ]
    transport = FakeTransport(jobs_routes)
    result = collect_github_actions(
        "acme/app", 123456, client=GitHubClient(TOKEN, transport=transport)
    )
    step_calls = [c["url"] for c in transport.calls if "/steps/" in c["url"]]
    assert step_calls == [
        "https://api.github.com/repos/acme/app/actions/jobs/111/steps/1/logs"
    ]


def test_failed_step_log_caps_are_enforced_with_issues() -> None:
    base = "https://api.github.com"
    jobs_url = f"{base}/repos/acme/app/actions/runs/123456/jobs?per_page=100&filter=latest"

    # Per-job cap.
    routes = _full_routes()
    payload = routes[("GET", jobs_url)][2]
    payload["jobs"][0]["steps"] = [
        {"number": n, "name": f"step {n}", "status": "completed", "conclusion": "failure"}
        for n in range(1, 5)
    ]
    for number in (1, 2):
        routes[("GET", f"{base}/repos/acme/app/actions/jobs/111/steps/{number}/logs")] = (
            200,
            {},
            f"step {number} error\n",
        )
    transport = FakeTransport(routes)
    result = collect_github_actions(
        "acme/app", 123456, client=GitHubClient(TOKEN, transport=transport)
    )
    assert len(result.refs["step_log_evidence_ids"]) == MAX_FAILED_STEPS_PER_JOB
    step_urls = [c["url"] for c in transport.calls if "/steps/" in c["url"]]
    assert step_urls == [
        f"{base}/repos/acme/app/actions/jobs/111/steps/1/logs",
        f"{base}/repos/acme/app/actions/jobs/111/steps/2/logs",
    ]
    assert any(
        f"job 111 had 4 failed steps; collected step logs for the first "
        f"{MAX_FAILED_STEPS_PER_JOB}" in issue
        for issue in result.collection_issues
    )

    # Global cap across failed jobs.
    routes = _full_routes()
    payload = routes[("GET", jobs_url)][2]
    payload["jobs"] = [
        {
            "id": job_id,
            "name": f"job {job_id}",
            "status": "completed",
            "conclusion": "failure",
            "started_at": "2026-10-17T02:11:00Z",
            "completed_at": "2026-10-17T02:19:00Z",
            "steps": [
                {
                    "number": number,
                    "name": f"step {number}",
                    "status": "completed",
                    "conclusion": "failure",
                }
                for number in (1, 2)
            ],
        }
        for job_id in (111, 333, 444)
    ]
    for job_id in (111, 333, 444):
        routes[("GET", f"{base}/repos/acme/app/actions/jobs/{job_id}/logs")] = (
            200,
            {},
            f"job {job_id} log\n",
        )
        for number in (1, 2):
            routes[
                ("GET", f"{base}/repos/acme/app/actions/jobs/{job_id}/steps/{number}/logs")
            ] = (200, {}, f"job {job_id} step {number} error\n")
    transport = FakeTransport(routes)
    result = collect_github_actions(
        "acme/app", 123456, client=GitHubClient(TOKEN, transport=transport)
    )
    assert len(result.refs["step_log_evidence_ids"]) == MAX_FAILED_STEP_LOGS
    gated = [c["url"] for c in transport.calls if "/steps/" in c["url"]]
    assert len(gated) == MAX_FAILED_STEP_LOGS
    assert not any("/jobs/444/steps/2/logs" in url for url in gated)
    cap_issues = [
        issue
        for issue in result.collection_issues
        if f"failed step log limit of {MAX_FAILED_STEP_LOGS} reached" in issue
    ]
    assert len(cap_issues) == 1


def test_failed_step_without_usable_number_is_disclosed() -> None:
    routes = _full_routes()
    jobs_url = (
        "https://api.github.com/repos/acme/app/actions/runs/123456/jobs"
        "?per_page=100&filter=latest"
    )
    payload = routes[("GET", jobs_url)][2]
    payload["jobs"][0]["steps"] = [
        {"number": 0, "name": "bad", "status": "completed", "conclusion": "failure"},
        {"number": None, "name": "bad2", "status": "completed", "conclusion": "failure"},
    ]
    transport = FakeTransport(routes)
    result = collect_github_actions(
        "acme/app", 123456, client=GitHubClient(TOKEN, transport=transport)
    )
    assert not any("/steps/" in c["url"] for c in transport.calls)
    assert not result.refs["step_log_evidence_ids"]
    assert sum(
        "failed step without a usable number" in issue
        for issue in result.collection_issues
    ) == 2


def test_artifact_metadata_is_collected_scrubbed_and_context_only() -> None:
    routes = _full_routes()
    artifacts_url = (
        "https://api.github.com/repos/acme/app/actions/runs/123456/artifacts?per_page=100"
    )
    routes[("GET", artifacts_url)] = (
        200,
        {},
        {
            "total_count": 2,
            "artifacts": [
                {
                    "id": 901,
                    "name": f"coverage-{TOKEN}",
                    "size_in_bytes": 2048,
                    "expired": False,
                    "created_at": "2026-10-17T02:18:00Z",
                    "expires_at": "2026-11-17T02:18:00Z",
                    "updated_at": "2026-10-17T02:20:00Z",
                    "archive_download_url": f"https://api.github.com/repos/acme/app/secret/{TOKEN}",
                    "url": "https://api.github.com/repos/acme/app/actions/artifacts/901",
                },
                {
                    "id": 902,
                    "name": f"logs-{PAT}",
                    "size_in_bytes": "big",
                    "expired": "no",
                    "created_at": 123,
                    "expires_at": None,
                    "updated_at": "2026-10-17T02:20:00Z",
                },
            ],
        },
    )
    transport = FakeTransport(routes)
    result = collect_github_actions(
        "acme/app", 123456, client=GitHubClient(TOKEN, transport=transport)
    )
    records = [r for r in result.catalog.records if r.source_type == "github_artifacts"]
    assert len(records) == 1
    record = records[0]
    assert record.collection_status == "ok"
    assert record.source_id == "acme/app/run/123456/artifacts"
    assert record.commit_sha == SHA
    assert record.timestamp == "2026-10-17T02:20:00Z"
    assert record.provenance["collector"] == "github_api"
    assert record.provenance["endpoint"] == (
        "/repos/acme/app/actions/runs/123456/artifacts?per_page=100"
    )
    assert int(record.provenance["redactions"]) >= 2
    assert result.refs["artifacts_evidence_id"] == record.evidence_id

    payload = json.loads(record.content or "{}")
    assert payload["total_count"] == 2
    assert len(payload["artifacts"]) == 2
    allowed_keys = {
        "id",
        "name",
        "size_in_bytes",
        "expired",
        "created_at",
        "expires_at",
        "updated_at",
    }
    assert all(set(item) == allowed_keys for item in payload["artifacts"])
    first, second = payload["artifacts"]
    assert first["id"] == 901
    assert first["name"] == "coverage-[REDACTED]"
    assert first["size_in_bytes"] == 2048
    assert first["expired"] is False
    assert first["expires_at"] == "2026-11-17T02:18:00Z"
    assert second["name"] == "logs-[REDACTED]"
    assert second["size_in_bytes"] is None
    assert second["expired"] is None
    assert second["created_at"] is None
    assert second["expires_at"] is None
    serialized = json.dumps(result.catalog.to_dict())
    assert TOKEN not in serialized and PAT not in serialized
    assert "archive_download_url" not in (record.content or "")

    # Only metadata is listed; no artifact archive/download endpoint is called.
    artifact_calls = [c["url"] for c in transport.calls if "artifact" in c["url"]]
    assert artifact_calls == [artifacts_url]

    assert record_reliability(record) == "high"
    assert not is_failure_evidence(record)
    assert not is_change_evidence(record)
    replayed = EvidenceCatalog.from_dict(result.catalog.to_dict())
    assert replayed.to_dict() == result.catalog.to_dict()


def test_run_without_artifacts_adds_no_evidence_record() -> None:
    result = collect_github_actions(
        "acme/app",
        123456,
        client=GitHubClient(TOKEN, transport=FakeTransport(_full_routes())),
    )
    assert not any(r.source_type == "github_artifacts" for r in result.catalog.records)
    assert result.refs["artifacts_evidence_id"] is None
    assert not any("artifact" in issue.lower() for issue in result.collection_issues)


@pytest.mark.parametrize(
    ("status", "headers", "body", "expected"),
    [
        (410, {}, {"message": "Gone"}, "expired"),
        (404, {}, {"message": "Not Found"}, "missing"),
        (403, {}, {"message": "Resource not accessible"}, "permission_denied"),
        (429, {"retry-after": "5"}, {"message": "rate limit"}, "rate_limited"),
        (500, {}, {"message": "boom"}, "error"),
    ],
)
def test_artifact_fetch_failures_are_non_ok_evidence(
    status: int, headers: dict, body: dict, expected: str
) -> None:
    routes = _full_routes()
    artifacts_url = (
        "https://api.github.com/repos/acme/app/actions/runs/123456/artifacts?per_page=100"
    )
    routes[("GET", artifacts_url)] = (status, headers, body)
    result = collect_github_actions(
        "acme/app", 123456, client=GitHubClient(TOKEN, transport=FakeTransport(routes))
    )
    record = next(r for r in result.catalog.records if r.source_type == "github_artifacts")
    assert record.collection_status == expected
    assert record.content is None
    assert record.provenance["endpoint"] == (
        "/repos/acme/app/actions/runs/123456/artifacts?per_page=100"
    )
    assert record.provenance["error_kind"]
    assert result.refs["artifacts_evidence_id"] == record.evidence_id
    assert any(
        f"run artifacts for 123456 unavailable ({expected})" in issue
        for issue in result.collection_issues
    )
    assert TOKEN not in json.dumps(result.catalog.to_dict())


def test_artifacts_above_cap_mark_record_truncated_and_issue() -> None:
    routes = _full_routes()
    artifacts_url = (
        "https://api.github.com/repos/acme/app/actions/runs/123456/artifacts?per_page=100"
    )
    total = MAX_ARTIFACTS + 2
    routes[("GET", artifacts_url)] = (
        200,
        {},
        {
            "total_count": total,
            "artifacts": [
                {
                    "id": index,
                    "name": f"artifact-{index}",
                    "size_in_bytes": index,
                    "expired": False,
                    "created_at": "2026-10-17T02:18:00Z",
                    "expires_at": "2026-11-17T02:18:00Z",
                    "updated_at": "2026-10-17T02:20:00Z",
                }
                for index in range(total)
            ],
        },
    )
    result = collect_github_actions(
        "acme/app", 123456, client=GitHubClient(TOKEN, transport=FakeTransport(routes))
    )
    record = next(r for r in result.catalog.records if r.source_type == "github_artifacts")
    assert record.collection_status == "truncated"
    assert record.provenance["total_count"] == str(total)
    payload = json.loads(record.content or "{}")
    assert payload["total_count"] == total
    assert len(payload["artifacts"]) == MAX_ARTIFACTS
    assert any(
        f"run 123456 reported {total} artifacts; collected metadata for the first "
        f"{MAX_ARTIFACTS}" in issue
        for issue in result.collection_issues
    )


def test_step_logs_and_artifacts_reach_report_and_prompt() -> None:
    routes = _full_routes()
    artifacts_url = (
        "https://api.github.com/repos/acme/app/actions/runs/123456/artifacts?per_page=100"
    )
    routes[("GET", artifacts_url)] = (
        200,
        {},
        {
            "total_count": 1,
            "artifacts": [
                {
                    "id": 901,
                    "name": "coverage-report",
                    "size_in_bytes": 2048,
                    "expired": False,
                    "created_at": "2026-10-17T02:18:00Z",
                    "expires_at": "2026-11-17T02:18:00Z",
                    "updated_at": "2026-10-17T02:20:00Z",
                }
            ],
        },
    )
    result = collect_github_actions(
        "acme/app", 123456, client=GitHubClient(TOKEN, transport=FakeTransport(routes))
    )
    classification = classify_from_catalog(result.catalog)
    report = build_report(
        collection=result,
        classification=classification,
        execution=ExecutionMetadata(cairn_version="test", transcript_mode="none"),
    )

    log_types = [log.source_type for log in report.relevant_logs]
    assert "github_step_log" in log_types
    assert "github_artifacts" not in log_types
    step_id = result.refs["step_log_evidence_ids"][0]
    assert any(log.evidence_id == step_id for log in report.relevant_logs)
    assert step_id in classification.evidence_ids
    supporting = {item.source_type: item for item in report.supporting_evidence}
    assert supporting["github_artifacts"].collection_status == "ok"
    assert "coverage-report" in (supporting["github_artifacts"].content or "")

    markdown = format_report_markdown(report)
    assert "github_step_log" in markdown
    assert "github_artifacts" in markdown
    prompt = build_evidence_prompt(
        result.catalog, collection_issues=result.collection_issues
    )
    assert "github_step_log" in prompt
    assert "github_artifacts" in prompt
    assert "step=Run pytest -q" in prompt
    assert "step_number=1" in prompt
    assert "coverage-report" in prompt
    assert TOKEN not in prompt
    assert InvestigationReport.model_validate_json(report.model_dump_json()) == report


def test_expired_logs_are_recorded_as_evidence_and_do_not_crash_collection() -> None:
    routes = _full_routes()
    log_url = "https://api.github.com/repos/acme/app/actions/jobs/111/logs"
    routes[("GET", log_url)] = (410, {}, {"message": "Gone: log expired"})
    client = GitHubClient(TOKEN, transport=FakeTransport(routes))
    result = collect_github_actions("acme/app", 123456, client=client)
    log = next(r for r in result.catalog.records if r.source_type == "github_log")
    assert log.collection_status == "expired"
    assert log.content is None
    assert log.provenance["error_kind"] == "gone"
    assert any("unavailable (expired)" in issue for issue in result.collection_issues)
    # Other evidence still collected.
    assert any(r.source_type == "github_diff" for r in result.catalog.records)
    assert TOKEN not in json.dumps(result.catalog.to_dict())


@pytest.mark.parametrize(
    ("status", "headers", "body", "expected"),
    [
        (403, {}, {"message": "Resource not accessible by integration"}, "permission_denied"),
        (429, {"retry-after": "10"}, {"message": "rate limit"}, "rate_limited"),
        (404, {}, {"message": "Not Found"}, "missing"),
        (500, {}, {"message": "boom"}, "error"),
    ],
)
def test_log_download_failures_are_classified(
    status: int, headers: dict, body: dict, expected: str
) -> None:
    routes = _full_routes()
    log_url = "https://api.github.com/repos/acme/app/actions/jobs/111/logs"
    routes[("GET", log_url)] = (status, headers, body)
    client = GitHubClient(TOKEN, transport=FakeTransport(routes))
    result = collect_github_actions("acme/app", 123456, client=client)
    log = next(r for r in result.catalog.records if r.source_type == "github_log")
    assert log.collection_status == expected


def test_run_fetch_failures_return_inconclusive_collection() -> None:
    for status, headers, expected in (
        (401, {}, "permission_denied"),
        (403, {}, "permission_denied"),
        (429, {"retry-after": "2"}, "rate_limited"),
        (404, {}, "missing"),
        (503, {}, "error"),
    ):
        transport = FakeTransport(
            {
                (
                    "GET",
                    "https://api.github.com/repos/acme/app/actions/runs/123456",
                ): (status, headers, {"message": "nope"})
            }
        )
        client = GitHubClient(TOKEN, transport=transport)
        result = collect_github_actions("acme/app", 123456, client=client)
        run = next(r for r in result.catalog.records if r.source_type == "github_run")
        assert run.collection_status == expected
        assert run.content is None
        assert result.collection_issues
        assert result.workflow["run_id"] == 123456
        assert result.workflow["conclusion"] is None
        assert TOKEN not in json.dumps(result.catalog.to_dict())


def test_oversized_log_is_truncated_not_silently_dropped() -> None:
    routes = _full_routes()
    log_url = "https://api.github.com/repos/acme/app/actions/jobs/111/logs"
    routes[("GET", log_url)] = (200, {}, "A" * 500)
    client = GitHubClient(TOKEN, transport=FakeTransport(routes), max_log_bytes=64)
    result = collect_github_actions("acme/app", 123456, client=client)
    log = next(r for r in result.catalog.records if r.source_type == "github_log")
    assert log.collection_status == "truncated"
    assert log.content == "A" * 64
    assert any("truncated" in issue for issue in result.collection_issues)


def test_log_redirect_across_hosts_never_forwards_token() -> None:
    routes = _full_routes()
    api_log_url = "https://api.github.com/repos/acme/app/actions/jobs/111/logs"
    blob_url = "https://pipelines.actions.githubusercontent.com/signed/log?sig=1"
    routes[("GET", api_log_url)] = (302, {"Location": blob_url}, b"")
    routes[("GET", blob_url)] = (200, {}, "ERROR no space left on device\n")
    transport = FakeTransport(routes)
    client = GitHubClient(TOKEN, transport=transport)
    result = collect_github_actions("acme/app", 123456, client=client)
    log = next(r for r in result.catalog.records if r.source_type == "github_log")
    assert log.collection_status == "ok"
    blob_calls = [c for c in transport.calls if c["url"] == blob_url]
    assert len(blob_calls) == 1
    assert "Authorization" not in blob_calls[0]["headers"]
    assert TOKEN not in json.dumps(result.catalog.to_dict())


def test_commit_and_pr_failures_degrade_gracefully() -> None:
    routes = _full_routes()
    base = "https://api.github.com"
    routes[("GET", f"{base}/repos/acme/app/commits/{SHA}")] = (
        500,
        {},
        {"message": "server error"},
    )
    routes[("GET", f"{base}/repos/acme/app/commits/{SHA}/pulls")] = (
        429,
        {},
        {"message": "rate limited"},
    )
    client = GitHubClient(TOKEN, transport=FakeTransport(routes))
    result = collect_github_actions("acme/app", 123456, client=client)
    types = [r.source_type for r in result.catalog.records]
    assert "github_log" in types and "github_commit" not in types
    assert any("commit" in issue for issue in result.collection_issues)
    assert any("pull requests" in issue for issue in result.collection_issues)


def test_collection_rejects_bad_inputs() -> None:
    client = GitHubClient("", transport=FakeTransport({}))
    with pytest.raises(GitHubAPIError, match="configuration"):
        collect_github_actions("../bad", 1, client=client)
    with pytest.raises(GitHubAPIError, match="configuration"):
        collect_github_actions("acme/app", "not-a-run", client=client)


# --------------------------------------------------------------------------- #
# Local collection
# --------------------------------------------------------------------------- #


def test_local_collection_records_log_and_git_history(tmp_path: Path, repo_root: Path) -> None:
    log = tmp_path / "failure.log"
    log.write_text(
        f"ERROR GITHUB_TOKEN={TOKEN} no space left on device\n", encoding="utf-8"
    )
    result = collect_local_failure(repo_root, log)
    types = [r.source_type for r in result.catalog.records]
    assert "local_log" in types and "git_history" in types
    record = next(r for r in result.catalog.records if r.source_type == "local_log")
    assert record.collection_status == "ok"
    assert record.content is not None
    assert "no space left on device" in record.content
    assert TOKEN not in record.content
    assert result.refs["failure_evidence_id"] == record.evidence_id
    assert result.workflow_info()["provider"] == "local"


def test_local_collection_truncates_oversized_log_and_scrubs(tmp_path: Path) -> None:
    log = tmp_path / "big.log"
    log.write_text("HEAD\n" + ("x" * 500) + "\nTAIL\n", encoding="utf-8")
    result = collect_local_failure(tmp_path, log, max_log_bytes=64)
    record = next(r for r in result.catalog.records if r.source_type == "local_log")
    assert record.collection_status == "truncated"
    assert record.content is not None and "HEAD" in record.content
    assert any("truncated" in issue for issue in result.collection_issues)
    # Non-git directory: history is unavailable and disclosed, not fatal.
    assert any("git history unavailable" in issue for issue in result.collection_issues)


def test_local_collection_validates_failure_path(tmp_path: Path) -> None:
    with pytest.raises(CollectionError, match="does not exist"):
        collect_local_failure(tmp_path, tmp_path / "missing.log")
    with pytest.raises(CollectionError, match="not a regular file"):
        collect_local_failure(tmp_path, tmp_path)
    with pytest.raises(CollectionError, match="not a directory"):
        collect_local_failure(tmp_path / "nope", tmp_path)
