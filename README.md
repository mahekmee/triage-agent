# Cairn

> **Cairn is an AI-powered CI failure investigator for developers and platform engineers using GitHub Actions.** When a workflow fails, Cairn collects job logs, bounded failed-step logs, structured error/warning annotations, run artifact metadata, failed-run metadata, the workflow definition, commit diffs and recent history through the GitHub REST API (or local failure logs, JUnit XML reports, build-tool logs, container build logs and SARIF static-analysis reports), normalizes them into immutable evidence, classifies the failure deterministically, and uses an optional model to propose claims and hypotheses that are then verified deterministically against the evidence. It reports what failed, what is verified, what is only a hypothesis, and what remains unknown.

[![CI](https://github.com/mahekmee/triage-agent/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/mahekmee/triage-agent/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![License](https://img.shields.io/badge/license-MIT-green)
![Tests](https://img.shields.io/badge/tests-474-brightgreen)
![Evals](https://img.shields.io/badge/evals-4%2F4-success)

> **Core invariant:** no claim without evidence, no memory without a grounded report, no causal claim without a change. A valid quote or a real commit is never treated as proof of causation.

Cairn is a small, dependency-light, read-only harness (runtime dependency: `pydantic`) that runs locally or as a workflow step. It never edits files, opens pull requests, commits or runs remediation; it proposes next steps for a human. Every collected evidence item is content-hashed, given a deterministic `ev_…` ID and treated as untrusted text. The structured report separates verified observations from hypotheses and never establishes a root cause automatically.

## What is Cairn?

Cairn is a read-only CLI for investigating failed GitHub Actions workflow runs (or local CI inputs: failure logs, JUnit XML reports, build-tool logs, container build logs and SARIF static-analysis reports) with evidence you can audit.

| Question | Answer |
|---|---|
| **What is it?** | An AI-powered CI failure investigator. |
| **Who is it for?** | Developers and platform engineers using GitHub Actions. |
| **Why is it different?** | It verifies the evidence behind its conclusions, deterministically separates observations from hypotheses, and abstains when evidence is missing. |

There are two paths through the codebase, and both remain supported:

- **Structured investigation (new in 0.3.0):** `cairn github investigate` pulls a failed run from the GitHub Actions REST API, including its workflow definition, structured error/warning log annotations, bounded failed-step logs and run artifact metadata, and `cairn investigate` works from local inputs: a failure log (`--failure`), one or more JUnit XML test reports (`--junit`), build-tool logs (`--build-log`: Maven, Gradle, npm, yarn, Cargo, MSBuild, Go, Make, CMake, pip, Python, webpack), container build logs (`--container-log`: Docker/BuildKit, Podman) and SARIF static-analysis reports (`--sarif`: SARIF 2.0.0/2.1.0 JSON with tool, rule, file/line and bounded findings). Both collect immutable evidence, classify the failure with a deterministic rule table, optionally run a model for claims and hypotheses, verify those claims deterministically, and emit a stable JSON/Markdown `InvestigationReport` (schema `1.0`).
- **Grounded triage (0.2.0):** `cairn triage` / `cairn demo` / `cairn verify` / `cairn remember` keep the original agent loop, transcript grounding verifier and approval-gated incident memory.

Cairn is not a GitHub App, hosted service, database or auto-fixer. It needs no account or backend.

## What problem does it solve?

A failed GitHub Actions run is spread across a job log, step timings, the commit diff, associated pull requests and recent history. A plausible-looking explanation is easy to generate and hard to trust: an LLM can invent a log line, blame a real commit that merely happens to be nearby, or give a confident answer when the logs have expired.

Cairn addresses that directly:

1. **Deterministic collection.** `github_actions.py` fetches the run, failed jobs, failed job logs and the error/warning annotations embedded in them, bounded logs for failed steps, run artifact metadata (names, sizes and timestamps only; archives are never downloaded), the workflow definition YAML, the head commit diff, associated pull requests and recent history through documented read-only REST endpoints (`actions: read` and `contents: read`; check runs requiring `checks: read` are not requested). Local failure logs and JUnit XML reports (`local_inputs.py`), build-tool and container build logs (`build_inputs.py`), and SARIF static-analysis reports (`sarif_inputs.py`) are bounded, scrubbed and read through the same normalizer into `local_log`, `junit_report`, `build_log`, `container_build_log` and `sarif_report` evidence. Missing or expired logs, permission and rate-limit errors, unsafe workflow paths, oversized responses, malformed JUnit XML, rejected DTD/entity declarations, unrecognized build output, oversized build logs, malformed or unsupported SARIF JSON, non-finite numbers and oversized SARIF reports are recorded as evidence with a non-`ok` collection status and as collection issues instead of being hidden.
2. **Normalized, immutable evidence.** Every item has a unique `ev_<12 hex>` ID derived from its source and content hash, source type and identifier, timestamp, repository, commit SHA, file path, content or `blob://<sha256>` reference, content hash, collection status and provenance. Records freeze after collection. When a content-addressed `BlobStore` is configured through the Python API, large payloads are stored once and referenced by hash; otherwise the CLI keeps a bounded inline preview and marks it `truncated`.
3. **Deterministic classification.** A transparent rule table labels the failure as `dependency`, `test`, `type_check`, `build`, `docker_environment`, `deployment_config`, `static_analysis`, `flaky_network`, `permissions`, `cache`, `resource_limit` or `unknown`, listing matched signals and basis evidence IDs. `unknown` is a first-class answer.
4. **LLM-assisted, deterministic verification.** With a configured model, the model proposes claims, hypotheses, alternatives and next steps using only catalog evidence IDs. A model cannot supply a verification status. Deterministic code then checks evidence validity, source reliability, temporal ordering and causal support. Causal claims are never `verified`; at best they are `partially_supported` with `correlated_only` support and confidence capped at `0.55`. A cited change timestamped after the failure contradicts the claim.
5. **Honest report.** The report always sets `summary.established_root_cause` to `null` and `root_cause_established` to `false`, keeps hypotheses labelled as hypotheses, lists missing information and separates verified observations from speculation. If no usable failure log or no supported claim exists, the status is `inconclusive`.

## Example investigation

The real command below runs offline against the bundled synthetic failed-workflow log; `--deterministic` calls no model, so the report is intentionally `inconclusive` and says so:

```bash
cairn investigate --repo . --failure fixtures/ci/failed-workflow/logs.txt --deterministic
```

The same path accepts one or more JUnit XML test reports with `--junit` (with or without `--failure`); failing and errored test cases, suite counts and bounded stack traces become `junit_report` evidence:

```bash
cairn investigate --repo . --junit fixtures/ci/failed-workflow/junit.xml --deterministic
cairn investigate --repo . --failure fixtures/ci/failed-workflow/logs.txt --junit fixtures/ci/failed-workflow/junit.xml --deterministic
```

Build-tool logs (`--build-log`) and container build logs (`--container-log`) are repeatable and may be combined with the other inputs. Each becomes one bounded, scrubbed summary record naming the detected tool, matched error lines and (for containers) the failed build step; the synthetic `fixtures/ci/build-inputs` logs classify as `build` and `docker_environment`:

```bash
cairn investigate --repo . --build-log fixtures/ci/build-inputs/build.log --deterministic
cairn investigate --repo . --container-log fixtures/ci/build-inputs/container.log --deterministic
cairn investigate --repo . --build-log fixtures/ci/build-inputs/build.log --container-log fixtures/ci/build-inputs/container.log --deterministic
```

SARIF static-analysis reports (`--sarif`) are repeatable and may be combined with the other inputs. The parser accepts SARIF JSON versions 2.0.0 and 2.1.0, extracts the tool, schema version, run/results counts and up to 20 bounded findings (level, rule, message, file/line/column), scrubs every rendered string before storage, and records caps, malformed JSON or unsupported structures as explicit issues. The synthetic Ruff fixture classifies as `static_analysis`:

```bash
cairn investigate --repo . --sarif fixtures/ci/sarif-report/report.sarif --deterministic
cairn investigate --repo . --junit fixtures/ci/failed-workflow/junit.xml --sarif fixtures/ci/sarif-report/report.sarif --deterministic
```

```markdown
# Cairn CI failure investigation report

**Status:** inconclusive
**Established root cause:** not established (hypotheses are never promoted to root cause by this report)
**Failure category:** Test failure (`test`)
**Confidence:** 0.00
**Repository:** triage-agent
**Commit:** —
**Report schema:** 1.0 · **Mode:** deterministic_baseline (no live model used)

## 1. Incident summary

**Test failure in triage-agent**

Deterministic analysis classified the failure as test failure; no model-verified claim was produced.
Investigation status is inconclusive (deterministic_baseline).

## 3. Failure classification

Classification is a deterministic rule-table result computed from collected log evidence, not model output.

- **Category:** `test` — Test failure
- **Secondary candidates:** `docker_environment`
- **Rule confidence:** 0.80
- **Matched signals:** test: pytest failed test lines; test: pytest runner
- **Basis evidence:** `ev_823b7619e13b`

## 5. Relevant code changes

_No code-change evidence was collected or referenced._

## 6. Hypotheses (not established root cause)

_No verified or proposed hypotheses are available._

## 10. Missing information

- [workflow] Deterministic baseline mode: no model was invoked, so there are no model-proposed
  claims or hypotheses.
...
```

The full report has twelve sections in a fixed order: incident summary, workflow information, failure classification, relevant logs, relevant code changes, hypotheses, supporting evidence, claim verification results, alternative explanations, missing information, next investigation steps and execution metadata. The same report is available as stable JSON with `--format json`, or re-rendered later with `cairn report report.json --format markdown`. When a model is configured (without `--deterministic`), `investigation_status` becomes `investigated` only when there is usable failure evidence, an accepted draft, at least one supported claim and a clean terminal reason; otherwise it stays `inconclusive`.

### Legacy grounded report (`cairn demo`)

`cairn demo` remains the offline 0.2.0 path: it builds the deterministic demo repository, replays the scripted `ci_test_failure` cassette through the real read-only tools and runs the transcript grounding verifier. This is its real Markdown output:

```markdown
🚨 **INCIDENT REPORT**
**Severity:** SEV2
**Confidence:** 88.0%

**Summary**
The `test (3.12)` job failed in `test_write_segment` because the runner ran out of disk space while writing a segment.

**Root Cause**
Commit 4fd97a5 (Move ingest logs under the data volume) moved LOG_DIR to /data/ingest/logs without updating ops/logrotate.conf, so old ingest logs stayed on /data while logrotate only covered /var/log/ingest; the volume filled and the test segment write failed with ENOSPC.

**Causal Change**
- Commit: `4fd97a5d6db7508393d68da8b9da757e7249acf5`
- File: `src/ingest/config.py`
- Symbol: `LOG_DIR`
- What changed: LOG_DIR moved under /data without updating ops/logrotate.conf.

**Evidence**
- the failing test ended with OSError ENOSPC (source: query_logs)
  > FAILED tests/test_ingest.py::test_write_segment - OSError: [Errno 28] No space left on device
- segment write failed with no space left on device (source: query_logs)
  > 2026-10-17T02:16:05Z ERROR failed to write /data/segments/000123.seg: no space left on device
- LOG_DIR moved from /var/log/ingest to /data/ingest/logs (source: show_change, ref: src/ingest/config.py:6)
  > +LOG_DIR = "/data/ingest/logs"
- ops/logrotate.conf still only rotates logs under the old path (source: read_file)
  > /var/log/ingest/*.log {

**Uncertainties**
- Only the failed `test (3.12)` job log was provided; other jobs and runners in the workflow were not checked.
- The fixture is a normalised job-log excerpt, so earlier build steps and raw runner disk metrics were not available.

**Proposed Action**
Update ops/logrotate.conf to cover /data/ingest/logs (or roll back commit 4fd97a5), clear the stale archives from the runner, and rerun the `ci` workflow.

*Waiting for human review and approval before executing.*
```

This legacy report is a scripted replay of a synthetic sample; it is not a live-model recording or a real Actions run. Its quotes are verified against the recorded transcript by `cairn verify`. See [`docs/EVIDENCE.md`](docs/EVIDENCE.md) for the legacy schema, verifier rules and tamper walkthrough.

## Product demo (60–90 seconds)

![Cairn product demo: a failed GitHub Actions test job is investigated offline, producing a report with verified quotes, causal change correlation and stated uncertainties.](ui/assets/cairn-demo.gif)

This 64-second demo is a **scripted deterministic offline replay of a synthetic failed-workflow sample** (`fixtures/ci/failed-workflow`), not a live-model recording and not a real GitHub Actions run. Every quote, commit, path, symbol and uncertainty shown is read from an actual `cairn demo` execution and a fresh `verify_report` pass. Reproduce it with `cairn demo` or `python scripts/demo.py`; read the scene-by-scene script, truthfulness notes and regeneration command in [`docs/DEMO.md`](docs/DEMO.md).

## Quick start

Requirements: **Python 3.11+**, **git** on `PATH`, and a POSIX or Windows shell. Installing needs network access; the bundled demo, deterministic investigation and benchmark run offline with no model, API key or network.

```bash
pipx install "git+https://github.com/mahekmee/triage-agent.git"
cairn demo                                                  # offline grounded triage demo
cairn investigate --repo . --failure ./failure.log --deterministic
cairn investigate --repo . --junit fixtures/ci/failed-workflow/junit.xml --deterministic
cairn investigate --repo . --build-log fixtures/ci/build-inputs/build.log --deterministic
cairn investigate --repo . --container-log fixtures/ci/build-inputs/container.log --deterministic
cairn investigate --repo . --sarif fixtures/ci/sarif-report/report.sarif --deterministic
cairn benchmark run                                         # 112-case synthetic baseline
```

No `pipx`? Use `python -m pip install --user "git+https://github.com/mahekmee/triage-agent.git"` or `pip install "git+https://github.com/mahekmee/triage-agent.git"`. The package is not yet published on PyPI.

For a real GitHub Actions failure with credentials configured:

```bash
export GITHUB_TOKEN=...          # actions: read, contents: read
export CAIRN_PROVIDER=anthropic
export CAIRN_MODEL=claude-sonnet-4-5
export ANTHROPIC_API_KEY=...
cairn github investigate --repository owner/repo --run-id 123456789 \
  --repo /path/to/checkout --save-report report.json
```

### Install from a clone (for development)

```bash
git clone https://github.com/mahekmee/triage-agent.git
cd triage-agent
python -m venv .venv
# macOS/Linux: source .venv/bin/activate
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python scripts/verify.py   # lint, tests, UI-data check, eval gate and benchmark smoke (offline)
```

More detail: [`docs/QUICKSTART.md`](docs/QUICKSTART.md) for the first run, [`docs/PROVIDERS.md`](docs/PROVIDERS.md) for live model configuration and [`docs/DATA.md`](docs/DATA.md) for the data-flow and privacy model.

## Installation

- **Python 3.11+** (CI runs 3.11 and 3.12; the Actions examples use 3.12).
- **git** on `PATH` for read-only repository tools and `cairn demo`.
- Runtime dependency: `pydantic` only. The optional Anthropic adapter needs `pip install "cairn-agent[anthropic]"` (from a checkout: `pip install -e ".[anthropic]"`).
- Install from the repository URL with `pipx` or `pip`; the console command is `cairn`. From a clone, `pip install -e ".[dev]"` installs test and lint tools.
- The wheel bundles the offline demo assets and the synthetic benchmark dataset (`cairn/_demo/` and `cairn/_benchmarks/dataset.json`), so `cairn demo` and `cairn benchmark run` work from an installed package.

## GitHub Actions integration

Cairn supports two examples. The new one uses Cairn's own GitHub Actions REST integration; the older one stages logs with the GitHub CLI.

### 1. REST integration (recommended): `examples/github-actions/investigate-failed-run.yml`

The complete copy-paste workflow is [`examples/github-actions/investigate-failed-run.yml`](examples/github-actions/investigate-failed-run.yml). It is a **separate** workflow triggered by `workflow_run` for your `CI` workflow:

```yaml
on:
  workflow_run:
    workflows: ["CI"]   # must match the name of your CI workflow
    types: [completed]

permissions:
  actions: read         # run metadata, job/step logs, artifact metadata
  contents: read        # workflow definition, commit, diff, history, PRs via commit-pulls

jobs:
  investigate:
    if: >-
      github.event.workflow_run.conclusion != 'success' &&
      github.event.workflow_run.conclusion != 'skipped' &&
      github.event.workflow_run.conclusion != 'cancelled'
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          ref: ${{ github.event.repository.default_branch }}
          fetch-depth: 0
          persist-credentials: false
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: pip install "git+https://github.com/mahekmee/triage-agent.git"
      - env:
          GITHUB_TOKEN: ${{ github.token }}
          CAIRN_PROVIDER: anthropic
          CAIRN_MODEL: claude-sonnet-4-5
          ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
        run: |
          cairn github investigate --event-path "$GITHUB_EVENT_PATH" \
            --repo . --format markdown \
            --save-report cairn-out/investigation-report.json \
            > cairn-out/investigation-report.md
```

The real example adds a step summary, artifact upload (`if: always()`, 7-day retention) and status propagation so an investigation failure is visible. It does not mask or alter the original failed run.

**Separate workflow vs. in-original-workflow.** Keep this as a separate `workflow_run` workflow. Investigating inside your CI workflow would either be skipped when the job fails or force you to ignore the failed conclusion, and it would run potentially untrusted pull-request code with model secrets. The separate workflow runs its definition from the default branch, checks out the default branch (not PR head code), and only reads the failed run.

**Permissions and token handling.** The workflow requests only `actions: read` and `contents: read`. Associated pull requests are read from the commit-pulls endpoint using `contents: read`. `GITHUB_TOKEN` is passed only to Cairn's collector; Cairn sends it as a bearer header only to the configured HTTPS API origin, strips it on cross-host redirects, never puts it in the model prompt, and scrubs it (plus common secret patterns) from logs and evidence before storage or reporting. Requests and response sizes are bounded, redirects are capped at three, and missing/expired logs, permission errors, rate limits and API failures become non-`ok` evidence plus collection issues rather than silent gaps. The token is never written to reports, logs or artifacts.

**What the collector fetches:** the workflow run, latest jobs, failed job logs, bounded failed-step logs (only for failed steps of failed jobs whose main log was retrieved; up to 2 steps per job and 5 per run, 256 KiB each), structured `::error`/`##[error]` annotations extracted from those logs (up to 20 per failed job with file/line/column/title), run artifact metadata (at most 100 artifacts; `id`, `name`, `size_in_bytes`, `expired`, timestamps only; no archive downloads), the workflow definition YAML at the head commit (when `contents: read` allows and the run reports a usable `.github/workflows/*.yml|yaml` path), the head commit's diff, associated pull requests (and their file lists) and recent commit history. Each becomes normalized evidence (`github_run`, `github_job`, `github_log`, `github_step_log`, `github_annotation`, `github_artifacts`, `github_workflow`, `github_commit`, `github_diff`, `github_pr`, `github_history`). Check-run annotations are not collected because that would require `checks: read`, which Cairn does not request. See [`docs/GITHUB_ACTIONS.md`](docs/GITHUB_ACTIONS.md) for the endpoints, limits and failure mapping.

**Manual equivalent:**

```bash
export GITHUB_TOKEN=...
cairn github investigate --repository owner/repo --run-id RUN_ID --repo . --save-report report.json
# offline classification only, no model call:
cairn github investigate --repository owner/repo --run-id RUN_ID --deterministic
```

When `--event-path` is given (or `GITHUB_EVENT_NAME=workflow_run` with `GITHUB_EVENT_PATH`), only failed completions are investigated; other event types or non-failed conclusions are skipped with exit code `0`. `--repository`/`--run-id` must match the event if both are supplied.

### 2. Legacy CLI staging: `examples/github-actions/failed-workflow-triage.yml`

The 0.2.0 example remains available in [`examples/github-actions/failed-workflow-triage.yml`](examples/github-actions/failed-workflow-triage.yml). It stages the failed job log with `gh run view <run-id> --log-failed > "$RUNNER_TEMP/cairn-telemetry/logs.txt"` and runs `cairn triage --quiet --format markdown --repo . --source-dir "$RUNNER_TEMP/cairn-telemetry" --save-report report.json --save-transcript transcript.json "$TASK"`, then `cairn verify --report report.json --transcript transcript.json --repo .`. Use it if you want the legacy `IncidentReport` schema and transcript verification. Its header explains that it differs from the REST example.

### Runner compatibility

Blacksmith, WarpBuild and other GitHub Actions-compatible runners work only through standard Actions compatibility: the examples use ordinary `runs-on`, checkout, Python setup and artifact steps. There is no vendor-specific integration, API or credential. Cairn is not a GitHub App and does not need a webhook server.

## CLI usage

```text
cairn investigate [--failure PATH] [--junit PATH ...]
                  [--build-log PATH ...] [--container-log PATH ...] [--sarif PATH ...]
                  [--repo PATH]
                  [--fixture PATH | --source-dir PATH]
                  [--format markdown|json] [--save-report PATH] [--quiet]
                  [--deterministic | --replay PATH]
cairn github investigate [--repository OWNER/REPO] [--run-id RUN_ID]
                         [--event-path PATH] [--repo PATH] [--fixture PATH | --source-dir PATH]
                         [--format markdown|json] [--save-report PATH] [--quiet]
                         [--deterministic | --replay PATH]
cairn report [JSON_PATH|-] [--format markdown|json] [--output PATH] [--quiet]
cairn benchmark run [--format text|json] [--output PATH] [--dataset PATH]
                    [--category CATEGORY] [--case CASE_ID] [--live] [--quiet]
cairn demo [--repo PATH] [--format json|markdown] [--quiet]
           [--save-report PATH] [--save-transcript PATH]
cairn triage <task...> [--repo PATH] [--fixture PATH | --source-dir PATH]
                       [--memory-dir PATH] [--format json|markdown] [--quiet]
                       [--replay PATH | --record PATH]
                       [--save-report PATH] [--save-transcript PATH]
cairn verify --report FILE --transcript FILE [--repo PATH] [--format text|json]
cairn remember --report FILE --approved-by NAME [--resolution TEXT]
               [--repo PATH] [--memory-dir PATH]
cairn memory [query...] [--verify] [--why] [--repo PATH] [--memory-dir PATH]
cairn forget <INC-NNN> [--memory-dir PATH]
cairn bench
```

- **`cairn investigate`** reads local CI inputs — a bounded failure log (`--failure`), one or more JUnit XML reports (`--junit`), build-tool logs (`--build-log`), container build logs (`--container-log`) and SARIF static-analysis reports (`--sarif`), each repeatable and any combination accepted with at least one required — optionally adds telemetry (`--fixture`/`--source-dir`) and read-only repository tools (`--repo`), collects immutable evidence, classifies it, and emits the structured report. Missing, unreadable, oversized or malformed JUnit reports become non-`ok` `junit_report` evidence plus collection issues; DTD and entity declarations are rejected and the XML is parsed with the standard library only. Build-tool and container logs are scrubbed before parsing, bounded in bytes, line length, diagnostic count and failed-step length, and become `build_log`/`container_build_log` evidence naming the detected tool (Maven, Gradle, Cargo, npm, yarn, MSBuild, Go, Make, CMake, pip, Python, webpack; BuildKit, Docker, Podman) plus matched error lines, or a bounded tail with `fallback=tail` when no error line is recognized; missing, non-file, unreadable or oversized logs become non-`ok` evidence plus collection issues. SARIF reports are parsed as untrusted JSON with the standard library only: versions 2.0.0/2.1.0 are accepted, bytes (2 MiB), runs (10), retained findings (20), rules (200), tool/rule/message/location/text lengths and timestamps are bounded, `NaN`/`Infinity` are rejected, and every rendered string is scrubbed; results become `sarif_report` evidence with tool, schema version and finding locations, classifiable as `static_analysis` or `type_check`, while missing, non-file, unreadable, oversized, malformed or unsupported reports become non-`ok` evidence plus collection issues. Without `--deterministic` or `--replay`, it uses the configured model provider.
- **`cairn github investigate`** collects from the GitHub Actions REST API (run, jobs, failed job logs, failed step logs, error/warning log annotations, run artifact metadata, the workflow definition at the head commit, diff, PRs and history), then runs the same structured path. `github_step_log` and `github_annotation` records are high-reliability failure evidence; `github_artifacts` and `github_workflow` are bounded read-only context evidence (artifact metadata is never downloaded or inspected). Invalid workflow paths, fetch failures, oversized definitions or step logs (256 KiB caps), capped annotation lists (20 per failed job), capped step logs (2 per failed job, 5 per run) and capped artifact metadata (100 per run) become explicit non-`ok` evidence or collection issues. It requires a token from `GITHUB_TOKEN`/`GH_TOKEN` with only `actions: read` and `contents: read` (unauthenticated use is announced on stderr and is subject to GitHub's low anonymous limits).
- **`cairn report`** renders a saved `InvestigationReport` JSON as Markdown or canonical JSON without re-investigating; input may be `-` for stdin.
- **`cairn benchmark run`** runs the 112-case synthetic benchmark. `--format json --output results.json` writes machine-readable metrics; `--category` and `--case` filter; `--live` opts into live-model evaluation (needs a configured provider and costs tokens).
- **`cairn demo`**, **`cairn triage`**, **`cairn verify`**, **`cairn remember`**, **`cairn memory`**, **`cairn forget`** and **`cairn bench`** are the 0.2.0 verbs and keep their behavior. `cairn "<task>"` is a convenience alias for `cairn triage`.
- `--quiet` suppresses progress on stderr. `--save-report` writes JSON (structured `InvestigationReport` for the new verbs, `IncidentReport` for `triage`/`demo`).
- **Exit codes:** `0` success (including a valid `inconclusive` structured report and a skipped non-failure event), `1` terminal failure (provider/configuration failure during investigation, invalid/ungrounded output, budget exhausted, stale cassette, or rejected verification), `2` usage, invalid input or missing configuration. `benchmark run` returns `0` when the run completes, including a baseline; live mode refuses mock/replay providers.
- **Replay:** `--replay CASSETTE` runs without a live model; it is for recorded replies, not for presenting scripted output as live accuracy.

## Configuration

All settings are environment variables. `.env` is never auto-loaded; `.env.example` is a reference only.

| Variable | Purpose |
|---|---|
| `CAIRN_PROVIDER` | Live provider: `anthropic` or `openai-compatible`. Empty means none configured. `mock` is test-only. |
| `CAIRN_MODEL` | Model name for the configured provider. |
| `CAIRN_BASE_URL` | Base URL for an OpenAI-compatible endpoint (loopback HTTP allowed; HTTPS elsewhere). |
| `CAIRN_API_KEY` | API key for an OpenAI-compatible endpoint (may be blank for local Ollama). |
| `ANTHROPIC_API_KEY` | API key for the Anthropic provider. |
| `CAIRN_ALLOW_INSECURE_HTTP` | Set to `1` to explicitly allow plain HTTP to a trusted non-loopback endpoint. |
| `CAIRN_REPO` | Default repository root (`--repo` overrides; default `.`). |
| `CAIRN_FIXTURE` / `CAIRN_SOURCE_DIR` | Default telemetry fixture or directory (`--fixture`/`--source-dir` override). |
| `CAIRN_MEMORY_DIR` | Incident memory directory (default `incidents`). |
| `CAIRN_ALLOWED_TOOLS` | Comma-separated allowlist of read-only tools; tools absent from it are never advertised or dispatchable. |
| `CAIRN_ALLOW_RUN_CMD` | Set to `1` to enable the disabled-by-default `run_cmd` tool (argv allowlist, no shell). Treat as a risk decision. |
| `CAIRN_MAX_STEPS`, `CAIRN_MAX_COST_USD`, `CAIRN_TOOL_TIMEOUT_S` | Budget and timeout bounds. |
| `CAIRN_PRICE_INPUT_PER_M`, `CAIRN_PRICE_OUTPUT_PER_M` | Optional token pricing for cost reporting. |
| `CAIRN_BENCHMARK_DATASET` | Override path to a benchmark dataset JSON. |
| `GITHUB_TOKEN` / `GH_TOKEN` | Read token for the GitHub REST collector (only `GITHUB_TOKEN` is used by the Actions example). |
| `GITHUB_API_URL` | GitHub REST API origin (default `https://api.github.com`). |
| `GITHUB_EVENT_PATH`, `GITHUB_EVENT_NAME`, `GITHUB_REPOSITORY` | Standard Actions context used by `--event-path`/auto-detection. |

## Supported providers

- **Anthropic** (`CAIRN_PROVIDER=anthropic`), optional `anthropic` SDK extra.
- **OpenAI-compatible** (`CAIRN_PROVIDER=openai-compatible`): any `POST /v1/chat/completions` endpoint, local (Ollama, vLLM, LM Studio) or hosted.
- **Deterministic baseline** (`--deterministic`): no model is called; the structured report contains collected evidence and deterministic classification only.
- **Replay** (`--replay CASSETTE`): deterministic transcript reply, offline.
- **Record** (`--record CASSETTE` on `cairn triage`): wraps a live provider and verifies the saved cassette replays identically.
- **Mock** is test-only and refused by live benchmark mode and record.

Model providers are separate from evidence sources. GitHub Actions REST ingestion is implemented in `src/cairn/github_actions.py`; no other CI provider is built in. Future extension points (Slack, Datadog, Grafana, OpenTelemetry, Blacksmith/WarpBuild integrations, team memory, hosted services) are not implemented; see [`ROADMAP.md`](ROADMAP.md). See [`docs/PROVIDERS.md`](docs/PROVIDERS.md) for URL rules, timeouts, retries and budgets.

## Evidence verification

Cairn verifies in two different ways, and neither proves causation on its own.

**1. Structured path (`evidence.py`, `claims.py`, `reporting.py`)**

- Every evidence item has a deterministic ID, source type, source identifier, timestamp, repository, commit SHA, file path, content or safe `blob://` reference, content hash, collection status and provenance. IDs are content-derived; tampering with content or IDs is rejected when loading a catalog, and the model receives only catalog IDs.
- Claim drafts cannot set status fields; status is computed by Cairn. Unknown evidence IDs make a claim `unsupported` (they are counted and never silently ignored). Evidence with collection status other than `ok`/`truncated` is unusable. Supplied quotes are checked verbatim against stored evidence.
- Claim statuses are `verified`, `partially_supported`, `unsupported` and `inconclusive`. A model-proposed status is rejected.
- **Causal claims are never verified.** With usable failure evidence and usable change evidence they are capped at `partially_supported`, causal support `correlated_only`, confidence at most `0.55`. A change timestamped after the failure makes the claim `unsupported`/`contradicted`. Log-only causal claims are `inconclusive`.
- Hypotheses are derived from claims and are never marked established; `is_established` is always false and `established_root_cause` is always `null`. Missing information and alternative explanations are explicit report sections.
- A structured report is `investigated` only with usable failure evidence, an accepted draft, at least one supported claim and terminal reason `ok`; otherwise it is `inconclusive`. `--deterministic` always produces an `inconclusive` report.
- Reports are pure functions of (collection, classification, claims, draft): fixed field order, stable content, canonical JSON with `cairn report` and Markdown rendered only from the JSON model.

**2. Legacy grounding path (`verify.py`)**

`cairn demo` / `cairn triage` validate the `IncidentReport` schema and then check every claim against the transcript of successful read-only tool outputs: sources must be tools that actually ran, quotes must be verbatim substrings, causal commits/paths/symbols must come from code-tool output and (with `--repo`) be re-checked against git, and memory citations must reference supplied notes. `cairn verify --report report.json --transcript transcript.json [--repo PATH] [--format json]` re-runs this offline (`0` pass, `1` rejected, `2` invalid input). Tampering a quote fails verification; see [`docs/EVIDENCE.md`](docs/EVIDENCE.md).

## Security and privacy

- **Local-first, no hosted service.** Cairn has no account, backend, database, vector store, telemetry endpoint or update check. `cairn demo`, `--deterministic`, `--replay`, tests, the static UI data check and the benchmark baseline make no network calls.
- **Network only when you ask.** `cairn github investigate` talks only to the configured GitHub REST origin (`https://api.github.com` by default). A live model run sends the task, fixed instructions, bounded scrubbed evidence snippets and tool results to the endpoint you configure. If data must not leave your network, use a local OpenAI-compatible endpoint. See [`docs/DATA.md`](docs/DATA.md) for exactly what leaves the machine.
- **Untrusted input and prompt injection.** Logs, diffs, repository files and PR metadata are attacker-controllable. Evidence is included in explicit `<untrusted_evidence>` blocks with an instruction never to follow instructions found inside it; values are scrubbed and bounded. The model cannot run arbitrary commands: tools are read-only, deny-by-default allowlisted and `run_cmd` is off unless explicitly enabled. Incident memory writes require approval. These controls reduce blast radius, not eliminate prompt-injection risk; keep a human review step.
- **Secrets.** API keys and tokens are read from environment variables only. `GITHUB_TOKEN`/`GH_TOKEN` goes only in an `Authorization` header to the GitHub API origin; redirects are limited to three, must be HTTPS (or loopback HTTP for tests), and drop `Authorization` on host change. GitHub tokens, cloud keys, private keys, bearer headers, password/token assignments and URL credentials are scrubbed from logs and evidence before storage, reporting or model context. Tokens are never logged or written to reports or artifacts. Cowork artifact retention is kept short in the example (7 days).
- **Bounds and path safety.** JSON/log responses, JUnit XML bytes, test-case counts and retained failing details, build/container log bytes (2 MiB), line length (400 chars), retained diagnostics (20) and failed-step length (300 chars), SARIF report bytes (2 MiB), runs (10), retained findings (20), rules (200), tool/rule/message/location lengths and timestamps, workflow definitions (256 KiB, bounded path), log annotations (20 per failed job, bounded message/file/title lengths), failed step logs (2 per failed job, 5 per run, 256 KiB each), artifact metadata (100 per run, metadata fields only, no archive downloads), evidence sizes, catalog size, number of jobs/logs/files/commits/PRs and API requests are capped; timeouts apply; local paths reject `..`, absolute escapes, NUL and symlinks; git helpers run with a scrubbed environment and literal pathspecs.
- **Fork and PR safety.** The REST example runs from the default branch on `workflow_run`, checks out the default branch with `persist-credentials: false`, requests read-only permissions and never checks out PR head code. Fork pull requests do not receive repository secrets by default.
- **Scrubbed reports may still be sensitive.** Logs, diffs and evidence excerpts can contain internal paths or data even after secret scrubbing. Review artifacts before sharing. Report vulnerabilities privately per [`SECURITY.md`](SECURITY.md).

## Limitations

- **Live paths are not validated in this repository's CI.** Tests use mocked and synthetic GitHub transports and scripted cassettes for speed and determinism. No live GitHub credential or live model is used in the test suite. Validate against your own runs before relying on it operationally. Live GitHub API behavior and live-model quality are unmeasured.
- **No established root cause.** The structured path deliberately never marks a root cause as established. Causal claims cap at `partially_supported`/`correlated_only`; a real commit that merely correlates with a failure is not proven to have caused it. `--deterministic` always reports `inconclusive` with no hypotheses.
- **Evidence gaps stay visible.** Expired or missing Actions logs, insufficient permissions, rate limits or API errors produce non-`ok` evidence and `inconclusive`/abstention results rather than guesses. GitHub log retention, private-repository log access and org policies can remove evidence before Cairn runs.
- **Classification is a rule table.** It covers dependency, test, type-check, build, Docker/environment, deployment/configuration, static-analysis, flaky/network, permission/authentication, cache and resource/concurrency-limit signatures; other failures become `unknown`. Rule confidence is not a probability of root cause. SARIF input accepts JSON versions 2.0.0 and 2.1.0 only and summarizes bounded findings; it is not a full SARIF viewer. Log annotations are extracted heuristically from workflow-command and runner-rendered lines in failed job logs (not the Checks annotations API, which would require `checks: read`), artifacts are metadata only (no archive download or inspection), and the workflow definition is raw YAML context, not a runner-evaluated semantics model.
- **Model quality varies.** AI-assisted claims and hypotheses depend on the configured model; nothing here guarantees that a model will propose the right hypothesis or any hypothesis.
- **Synthetic benchmark, not accuracy proof.** The 112 cases are generated synthetic fixtures served through an in-memory transport, not real repositories. Baseline numbers measure collection, classification, relevance, localization, no-change false attribution and abstention only; live-mode accuracy is not reported unless you run `--live` yourself.
- **Read-only and single-run.** No remediation, patches, PRs, comments, auto-reruns, multi-run correlation or cross-service evidence. `run_cmd` is disabled by default. No hosted service, Slack/Datadog/Grafana/OpenTelemetry integration, or team memory beyond local Markdown notes.
- **Legacy path is separate.** The 0.2.0 `IncidentReport` and the new `InvestigationReport` are distinct schemas; `cairn verify` verifies the legacy transcript path, not the structured report.
- **Engine-specific note:** Blacksmith/WarpBuild work only as Actions-compatible runners; nothing vendor-specific is tested.

## Evaluation methodology

Cairn keeps deterministic checks separate from opt-in live-model evaluation and never presents scripted output as live accuracy.

- **Legacy eval gate (`python evals/runner.py`):** four scripted deterministic cases (`bad_deploy`, `slow_query`, `disk_full`, `ci_test_failure`) against the real read-only tools, with request-hash-locked cassettes. The gate requires `PASSED 4/4 (100%)` and is offline.
- **Benchmark (`cairn benchmark run`, `src/cairn/benchmark.py`):** `benchmarks/dataset.json` has 112 synthetic labeled cases: 106 usable-log cases across all eleven deterministic categories (usable by category: dependency 11, test 12, type_check 10, build 12, docker_environment 10, deployment_config 10, static_analysis 8, flaky_network 9, permissions 8, cache 8, resource_limit 8), including 6 multi-job/matrix cases, with a planted change in 91 cases and no-change ground truth in 15 cases (all with distractor diffs); 89 distractor changes are spread across 69 usable cases, plus 6 incomplete-evidence cases (2 expired, 2 missing, 2 permission-denied logs; ground-truth category `unknown`) that test abstention. Each case is served through an in-memory GitHub transport into the real collector and investigation path; non-failed jobs are listed but never fetch logs, and multiple failed jobs each contribute bounded logs. No network is used. Generate the dataset with `python scripts/build_benchmark_dataset.py`; override with `--dataset` or `CAIRN_BENCHMARK_DATASET`.
- **Modes:** `deterministic_baseline` (default, no model) and `live_model` (opt-in `--live`, uses your configured provider, costs tokens, non-deterministic, and refuses mock/replay providers). Output is JSON with `--format json` and/or `--output PATH`.
- **Metrics:** failure classification accuracy; root-cause accuracy (only over cases with usable evidence; `n/a` if none); commit localization over cases with planted changes; no-change false attribution over usable cases without a planted change (supported root-cause hypotheses or citations that blame code-change evidence); evidence precision (listed evidence items relevant); unsupported claim rate (claims marked `unsupported`); inconclusive rate; abstention accuracy on incomplete-evidence cases; median latency; cost per investigation; tool execution failures.
- **Bundled baseline snapshot (synthetic, deterministic, host-dependent latency):** classification accuracy `1.000`; root-cause accuracy `0.000` on 106 usable cases (no model was called); commit localization `1.000` on 91 cases; no-change false attribution `0.000` on 15 cases (structurally zero in baseline because no hypotheses are produced); evidence precision `0.881` (660/749); unsupported claim rate `n/a` (0 claims); inconclusive rate `1.000`; abstention `1.000` on 6 cases; cost `$0`; tool execution failures `0`; median latency around 3 ms on the development machine. These numbers describe the synthetic baseline only — they are not accuracy on real repositories and not live-model results. Run `cairn benchmark run --format json --output results.json` yourself; see [`docs/EVALUATION.md`](docs/EVALUATION.md).

## Contributing guide

Development setup is above. Before opening a PR, run:

```bash
ruff check .
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -q
python scripts/build_ui_data.py --check
python evals/runner.py          # must report PASSED 4/4
cairn benchmark run --quiet     # synthetic deterministic baseline
python scripts/verify.py        # runs the offline checks above
```

- Keep the evidence contract intact: do not bypass deterministic verification, the legacy grounding verifier, the workspace sandbox or approval-gated memory writes.
- Keep code tools read-only and sandboxed; keep the public claims truthful (no unsupported accuracy, live-model, production or customer claims).
- Regenerate `ui/data.js` with `python scripts/build_ui_data.py` after changing demo data, fixtures, prompts or the version. Regenerate `ui/assets/cairn-demo.gif` with `python scripts/build_demo_media.py` (needs Pillow and a local TrueType font) after changing the demo or its report.
- Tests, replay, evals and the benchmark baseline stay offline. Never commit secrets, tokens or raw logs.

See [`CONTRIBUTING.md`](CONTRIBUTING.md) for change rules, [`ROADMAP.md`](ROADMAP.md) for where help is most useful, [`docs/EVALUATION.md`](docs/EVALUATION.md) for the benchmark protocol, [`docs/GITHUB_ACTIONS.md`](docs/GITHUB_ACTIONS.md) for the REST integration, [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md), [`docs/AUDIT.md`](docs/AUDIT.md) for the 0.2 audit and [`CHANGELOG.md`](CHANGELOG.md) for history. Report vulnerabilities privately per [`SECURITY.md`](SECURITY.md), never in a public issue.

## Roadmap

- **Now:** structured GitHub Actions REST investigation (including workflow definitions, structured log annotations, bounded failed-step logs and artifact metadata), normalized immutable evidence (including JUnit XML test reports, build-tool logs, container build logs and SARIF static-analysis reports), deterministic classification across eleven failure categories and claim verification, stable JSON/Markdown reports, 112-case synthetic benchmark, GitHub Actions examples, legacy grounded triage/demo/memory.
- **Next:** see [`ROADMAP.md`](ROADMAP.md) — more real-world evaluation, deeper read-only GitHub evidence, more local inputs, report presentation and cross-platform polish.
- **Not planned:** applying fixes, hosted service, telemetry upload, autonomous remediation, or claiming accuracy from tiny scripted datasets or unverified live runs.

## License

MIT — see [LICENSE](LICENSE).
