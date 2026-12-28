# GitHub Actions integration

Cairn has two ways to investigate a failed GitHub Actions run:

1. **REST integration (0.3.0):** `cairn github investigate` fetches the failed run directly through the supported GitHub Actions REST API and produces a structured `InvestigationReport`.
2. **Legacy CLI staging:** stage logs with `gh run view --log-failed` and run `cairn triage --source-dir`, producing the legacy `IncidentReport` verifiable with `cairn verify`.

Neither is a GitHub App, webhook server or hosted service. There is nothing to install on GitHub beyond a workflow file.

## Copy-paste workflow (REST)

Use [`examples/github-actions/investigate-failed-run.yml`](../examples/github-actions/investigate-failed-run.yml). It:

- triggers on `workflow_run` `completed` for your `CI` workflow (`workflows: ["CI"]` must match the workflow's `name:`);
- runs only for failed completions (`conclusion` not `success`, `skipped` or `cancelled`);
- requests only `actions: read` and `contents: read`;
- checks out the repository **default branch** with `fetch-depth: 0` and `persist-credentials: false` (never untrusted PR head code);
- installs Cairn on Python 3.12;
- passes `GITHUB_TOKEN: ${{ github.token }}` and the model secrets only to the investigation step;
- runs `cairn github investigate --event-path "$GITHUB_EVENT_PATH" --repo . --format markdown --save-report ...`, writes the report to the job summary, uploads an artifact with 7-day retention `if: always()`, and propagates a non-zero Cairn exit status in a separate final step.

### Separate workflow vs. in-original-workflow

Keep the investigation in a **separate** `workflow_run` workflow:

- A `workflow_run` workflow runs its definition from the default branch, so a pull request cannot edit the investigation steps before they run.
- It can only read the failed run. It does not change, re-run or mask the original workflow's failure conclusion.
- Adding investigation to the CI workflow that produced the failure is not supported by this example: steps after a failed job are skipped unless conditioned on failure, and running untrusted PR code with model secrets is unsafe. The original run would also stop accurately reflecting CI's own state.

If you need the investigation to be visible as a check, keep it as its own workflow/job; its status is separate from the CI run it investigates.

### Permissions and API usage

| Token permission | Why |
|---|---|
| `actions: read` | Read the workflow run, its jobs, failed job logs, failed step logs, run artifact metadata and the workflow path recorded on the run (`GET /repos/{owner}/{repo}/actions/runs/{run_id}`, `/jobs`, `/jobs/{job_id}/logs`, `/jobs/{job_id}/steps/{step_number}/logs`, `/runs/{run_id}/artifacts`). |
| `contents: read` | Read the workflow definition YAML at the head commit, the head commit, its changed files/diff, recent history and associated pull requests (`/contents/{path}?ref={sha}`, `/commits/{sha}`, `/commits/{sha}/pulls`, `/commits?sha=...`). |
| `pull-requests: read` | Not required by the example; associated PR numbers come from the commit-pulls endpoint under `contents: read`. |
| `checks: read` | **Not requested.** Check-run annotations (`/commits/{sha}/check-runs`) would need this permission; Cairn keeps the token to `actions: read` + `contents: read` and extracts annotations from logs instead. |

The collector uses these documented REST endpoints:

- `GET /repos/{repo}/actions/runs/{run_id}` — workflow run metadata;
- `GET /repos/{repo}/actions/runs/{run_id}/jobs?per_page=100&filter=latest` — latest jobs; at most 100 jobs, up to 5 failed jobs have logs fetched;
- `GET /repos/{repo}/actions/jobs/{job_id}/logs` — failed job logs; up to 2 MiB each, truncated with a marker if larger. Structured error/warning annotations are extracted from these logs: workflow commands (`::error`/`::warning` with optional `file`, `line`, `col`, `title` properties) and runner-rendered `##[error]`/`##[warning]` lines, optionally timestamp-prefixed, with workflow-command escapes decoded once and fields capped at 20 annotations per job, 500 message chars, 300 file chars and 120 title chars. Each unique annotation becomes `github_annotation` failure evidence linking back to its log evidence;
- `GET /repos/{repo}/actions/jobs/{job_id}/steps/{step_number}/logs` — failed step logs, fetched only for failed jobs (`failure`, `timed_out`, `startup_failure`) whose main job log was retrieved and whose failed steps (`failure`, `timed_out`, `cancelled`) have a usable step number. Each is capped at 256 KiB (`truncated` with `truncated_at_bytes` and an issue), scrubbed, and stored as `github_step_log` high-reliability failure evidence with provenance `job`, `job_id`, `step`, `step_number`, `step_conclusion` and `log_evidence_id`. At most 2 failed steps per job and 5 failed step logs per run are collected; caps and unusable step numbers are disclosed as collection issues;
- `GET /repos/{repo}/actions/runs/{run_id}/artifacts?per_page=100` — run artifact **metadata only** (archives are never downloaded): at most 100 artifacts, with only `id`, `name`, `size_in_bytes`, `expired`, `created_at`, `expires_at` and `updated_at` kept (other fields such as download URLs are dropped). Names and timestamps are scrubbed. Stored as scrubbed `github_artifacts` context evidence (high reliability, not a failure or change source) with the reported total count; a run with zero artifacts adds no record, and more than 100 artifacts marks the record `truncated` with an issue;
- `GET /repos/{repo}/contents/{workflow_path}?ref={head_sha}` — workflow definition YAML at the failed commit, fetched with `Accept: application/vnd.github.raw+json` only when the run metadata reports a path. The path must be a single relative `.github/workflows/<name>.yml|yaml` file (no traversal, backslashes or control characters); up to 256 KiB, truncated with `truncated_at_bytes` provenance if larger. Stored scrubbed as `github_workflow` context evidence;
- `GET /repos/{repo}/commits/{head_sha}` — head commit and up to 25 text-file diffs (patches clipped to 4000 chars, commit message to 2000 chars);
- `GET /repos/{repo}/commits/{head_sha}/pulls` and `GET /repos/{repo}/pulls/{number}/files` — up to 5 associated PRs, up to 50 files each;
- `GET /repos/{repo}/commits?sha={head_sha}` — up to 10 recent commits.

Requests are capped at 30 per investigation, JSON responses at 2 MiB, each request has a timeout, and redirects are capped at 3. Workflow-definition fetches are capped at 256 KiB (the raw YAML, not the JSON contents envelope). `GITHUB_API_URL` can point at a GitHub Enterprise Server API origin; it must be HTTPS (or loopback HTTP in tests) with no credentials, query string or fragment. `GITHUB_TOKEN` is preferred over `GH_TOKEN`; an unauthenticated run prints a warning and is subject to GitHub's low anonymous limits.

### Failure handling

Collection never hides a gap. Failures become evidence records with a non-`ok` collection status plus an entry in `collection_issues`:

| Condition | Evidence collection status |
|---|---|
| Log expired / `410 Gone` | `expired` |
| `404` / missing log or object | `missing` |
| `401` / `403` / insufficient permission | `permission_denied` |
| `403`/`429` rate limit or secondary limit | `rate_limited` |
| Response over the size limit (logs are truncated instead) | `truncated` (job/step logs, workflow definition, artifact list over cap) / `error` |
| Empty workflow definition | `missing` |
| Workflow path missing from the run metadata | Workflow definition is skipped (no evidence record, no request) |
| Workflow path fails validation (not a relative `.github/workflows` `.yml` or `.yaml` file) | `error` with `error_kind=configuration` (no contents request is made) |
| Network, timeout, 5xx, request budget, bad redirect, malformed JSON | `error` |
| Step log expired / missing / denied / rate-limited / failed | Same status mapping as job logs, on the `github_step_log` record, plus a collection issue (only if the parent job log was retrieved) |
| Step log cap reached (2 failed steps per job, 5 failed step logs per run) or failed step with no usable number | Remaining step logs are skipped with a collection issue |
| Run artifact metadata failed / expired / denied / rate-limited | Non-`ok` `github_artifacts` evidence plus a collection issue |
| Run has more than 100 artifacts | `github_artifacts` record is `truncated`, with `total_count` provenance and an issue |
| Run has zero artifacts | No `github_artifacts` record and no issue |

The investigation still runs on whatever evidence was collected and will be `inconclusive` if usable failure evidence or supported claims are missing. A run metadata fetch failure still returns a collection result with missing `github_run` evidence, so the report explains what could not be retrieved.

### Token and log handling

- The token is read from `GITHUB_TOKEN` or `GH_TOKEN`, sent only as `Authorization: Bearer` to the API origin, and dropped on cross-host redirects. It is never placed in the model prompt, report, stdout/stderr logs or artifacts.
- All collected text (logs, step logs, log annotations, workflow definitions, artifact names/timestamps, run names, commit messages, diffs, PR titles/files) is scrubbed before storage: the active token plus known token/key/private-key/header/assignment/URL-credential patterns become `[REDACTED]` placeholders. Annotation fields are unescaped first and then scrubbed, so percent-encoded tokens cannot bypass scrubbing.
- More than 20 unique annotations in one failed job keeps the first 20 and adds a collection issue; an oversized workflow definition, oversized step log or over-100 artifact list is stored `truncated` with an issue.
- Logs, step logs, annotations, artifact metadata, workflow YAML and diffs are untrusted input. They are bounded, stored as evidence, and included in model prompts only inside `<untrusted_evidence>` blocks with an instruction not to follow instructions inside them.
- The uploaded artifact contains the scrubbed report and log; review it before widening retention.

### Manual CLI

```bash
export GITHUB_TOKEN=...
cairn github investigate --repository owner/repo --run-id RUN_ID --repo . \
  --save-report report.json --format markdown
cairn report report.json --format markdown | less

# no model call; deterministic collection + classification only:
cairn github investigate --repository owner/repo --run-id RUN_ID --deterministic

# from an Actions event payload:
cairn github investigate --event-path "$GITHUB_EVENT_PATH" --repo .
```

Exit codes: `0` success (including a valid inconclusive report and a skipped non-failure event), `1` terminal investigation failure, `2` usage/configuration/input error. `--event-path` requires a `workflow_run` event; non-failed conclusions and other actions are skipped with exit code `0`. If both the event and `--repository`/`--run-id` are supplied, they must match.

## Legacy CLI staging example

[`examples/github-actions/failed-workflow-triage.yml`](../examples/github-actions/failed-workflow-triage.yml) is the 0.2.0 path. It does not use Cairn's GitHub API code; it stages the failed job log with `gh run view "${{ github.event.workflow_run.id }}" --log-failed > "$RUNNER_TEMP/cairn-telemetry/logs.txt"` and runs `cairn triage --source-dir "$RUNNER_TEMP/cairn-telemetry" --repo . --save-report report.json --save-transcript transcript.json "$TASK"`, then `cairn verify --report report.json --transcript transcript.json --repo .`. Use it if you need the `IncidentReport` schema and transcript verification. Do not enable write permissions or secrets for untrusted PR code; fork PRs do not receive repository secrets by default.

## Runner compatibility

The examples use standard GitHub-hosted runner features (`runs-on`, `actions/checkout`, `actions/setup-python`, `actions/upload-artifact`, `GITHUB_STEP_SUMMARY`). GitHub Actions-compatible runners such as Blacksmith or WarpBuild work only to the extent they implement those standard Actions features. Cairn has no vendor-specific integration, API or credential, and compatibility with any particular third-party runner has not been tested in this repository.

## What is not tested here

The test suite exercises the client, redirects, auth headers, retry/redirect limits, event parsing, scrubbing, annotation parsing, workflow-definition collection, step-log collection and artifact-metadata collection against a mocked/synthetic HTTP transport. No workflow in this repository was run against the live GitHub API as part of the test suite, and the example workflow is documentation that is not executed by CI. Annotation extraction is heuristic (log workflow commands and runner lines, not the Checks annotations API — check runs would require `checks: read`, which Cairn does not request), workflow definitions are collected as raw scrubbed YAML with no runner evaluation, and artifacts are metadata only (no archive download or inspection). Validate the permissions and workflow on a test repository before relying on it.
