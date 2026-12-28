# Roadmap

Cairn is an AI-powered CI failure investigator for developers and platform engineers using GitHub Actions. Its difference is that it verifies the evidence behind its conclusions. This roadmap describes where help is most useful; it is a direction, not a promise or a schedule.

## Now (available today, 0.3.0)

- **GitHub Actions REST investigation** — `cairn github investigate` collects a failed run, failed jobs and logs (plus structured error/warning annotations extracted from the logs), bounded failed-step logs, run artifact metadata (names, sizes and timestamps only; archives are never downloaded), the workflow definition YAML at the failed commit, the head commit diff, associated pull requests and recent history through documented REST endpoints using a read-only `GITHUB_TOKEN`/`GH_TOKEN` (`actions: read` and `contents: read`). Collection failures (expired/missing logs, unsafe workflow paths, unreadable workflow definitions, permissions, rate limits, API errors) become explicit non-`ok` evidence and collection issues. A copy-paste separate `workflow_run` workflow is provided in `examples/github-actions/investigate-failed-run.yml`.
- **Structured local investigation** — `cairn investigate --failure PATH` collects a bounded local log; `--junit PATH` (repeatable) parses bounded, scrubbed JUnit XML test reports into `junit_report` evidence; `--build-log PATH` (repeatable) turns Maven, Gradle, npm, yarn, Cargo, MSBuild, Go, Make, CMake, pip, Python and webpack output into `build_log` evidence with detected tool, matched error lines and a bounded fallback tail; `--container-log PATH` (repeatable) turns Docker/BuildKit and Podman logs into `container_build_log` evidence with detected tool, failed step and matched errors; `--sarif PATH` (repeatable) parses SARIF 2.0.0/2.1.0 JSON with the standard library only into bounded, scrubbed `sarif_report` evidence with tool/version, schema version, result counts and up to 20 findings with rule, message and file/line/column. Missing, non-file, invalid-path, unreadable, malformed, unsupported, oversized or unrecognized inputs become non-`ok` evidence plus collection issues; with optional telemetry and repository tools it classifies deterministically and emits a stable `InvestigationReport` (schema `1.0`) as JSON or Markdown; `cairn report` re-renders saved JSON.
- **Normalized immutable evidence** — content-hashed `ev_…` records with source type/ID, timestamp, repository, commit SHA, file path, content or `blob://` reference, object content hash, collection status and provenance; lossless JSON replay; tamper-rejecting catalog load; optional content-addressed blob store.
- **Deterministic claim verification** — claims reference only catalog evidence IDs; unknown IDs are rejected; evidence validity, source reliability, temporal correlation, causal support and confidence are computed by Cairn. Causal claims are never `verified` (capped at `partially_supported`/`correlated_only`, confidence `<= 0.55`); postdating changes contradict; `established_root_cause` is always null; insufficient evidence yields `inconclusive`.
- **Structured reports** — twelve fixed sections separating verified observations, hypotheses, alternative explanations, missing information and next steps, with execution metadata and transcript mode (`live_model`, `replay`, `deterministic_baseline`, `partial`, `none`). `--deterministic` makes no model call.
- **Deterministic classification across more CI failure patterns** — the rule table now covers eleven categories: dependency, test, type-checking, build, Docker/environment, deployment/configuration, static analysis, flaky/network, permission/authentication, cache and resource/concurrency limits. New categories are appended to preserve existing tie-break order, and every result still lists matched signals and basis evidence IDs.
- **112-case synthetic benchmark** — `cairn benchmark run` covers all eleven categories, multi-job and matrix runs (skipped, successful and timed-out jobs alongside failed ones), 15 usable no-change cases with distractor diffs, and 6 incomplete-evidence abstention cases through the real collector with an in-memory transport. Deterministic baseline by default; opt-in `--live` refuses mock/replay providers; JSON output includes per-category breakdowns and no-change false-attribution metrics.
- **Offline first run (legacy path)** — `cairn demo` investigates a synthetic failed GitHub Actions workflow sample with no model, API key or network.
- **Grounded triage (legacy path)** — `cairn triage` with telemetry from `--source-dir` / `--fixture`, read-only git tools, transcript grounding verification (`cairn verify --repo`), bounded schema-validated `uncertainties`.
- **Approval-gated incident memory** — `cairn remember` writes approved notes with embedded report hash; `cairn memory --verify/--why`; `cairn forget`.
- **Legacy GitHub Actions usage example** — plain read-only CLI steps triggered by `workflow_run`, staged with `gh run view --log-failed` (`examples/github-actions/failed-workflow-triage.yml`).
- **Model providers** — Anthropic, OpenAI-compatible endpoints (local or hosted), deterministic baseline, record/replay.
- **Security posture** — token/secret scrubbing before storage/reporting/prompting, untrusted-evidence prompt wrapping, bounded requests/responses/timeouts/logs, read-only allowlisted tools, strict-CSP static demo site.

## Next (most useful contributions)

In rough order of value:

1. **Real-world validation and opt-in live evaluation.** Run `cairn github investigate` and `cairn benchmark run --live` against real repositories/runs you own, collect failures where collection or classification is wrong, and add synthetic or safely redacted regression cases. Do not report live accuracy from the synthetic dataset.
2. **Check runs and deeper GitHub evidence without broadening permissions.** Step-level logs and artifact metadata are now collected under the existing `actions: read`/`contents: read` token. Check-run annotations (`GET /commits/{sha}/check-runs`) would require adding `checks: read`, so they remain deferred unless a design keeps the current minimal permissions. Any further GitHub evidence must stay bounded, scrubbed and explicit about gaps.
3. **More local inputs and log formats.** Extend the same deterministic collection contracts beyond failure logs, JUnit XML test reports, build-tool logs, container build logs and SARIF static-analysis reports — for example test-runner JSON, other linter/analyzer output formats and runner-specific logs — while keeping every input bounded, scrubbed and explicit about what could not be read.
4. **Better report presentation.** Grouped evidence with file/line highlights, optional PR-comment or SARIF renderers that keep verification status visible; never as an autonomous fix.
5. **Replay and benchmark tooling.** Saved-catalog replay for structured investigations, richer per-case diagnostics, and clearer comparison across categories and subsets.
6. **Windows and cross-platform polish.** More tests on Windows path handling and console output.

## Considering (needs design and discussion)

- **Extension point interfaces** for external systems (Slack, Datadog, Grafana, OpenTelemetry, team memory or hosted services) — read-only evidence adapters only, never mandatory cloud dependencies, with collection failures still recorded as evidence. None of these are implemented today.
- **Optional auto-comment on a failed run / PR** — only as an explicit workflow step with minimal read permissions and no write access from untrusted code.
- **Multi-run comparison** — correlating the same failure across several recent runs while keeping evidence IDs and verification stable.
- **Richer structural change checks** — e.g. checking whether a cited symbol is on a changed line, without making verification slow on large repositories.
- **Standard Actions runner compatibility checks** — documentation and tests for GitHub-hosted and compatible runners (Blacksmith, WarpBuild) only through standard Actions compatibility, with no vendor-specific API.

## Not planned

- **Applying fixes, pushing commits or opening pull requests.** Cairn proposes; a human decides.
- **A hosted Cairn service, account system or telemetry upload.**
- **A GitHub App, webhook server or broad GitHub write API integration.** Cairn only reads through minimal-permission REST endpoints you pass a token for.
- **Vendor-specific runner integrations** for Blacksmith, WarpBuild or others beyond standard GitHub Actions compatibility.
- **Autonomous remediation or a shell tool enabled by default.**
- **Claiming accuracy from a tiny scripted dataset, the synthetic benchmark or unverified live-model runs.**

## How to help

- Pick an item from **Next**, open an issue or draft PR describing the case, and follow [`CONTRIBUTING.md`](CONTRIBUTING.md).
- The highest-value PRs add a deterministic test or benchmark case that exposes a real failure mode, or a docs fix that makes the first run work on an environment we missed.
- Found a bug? Use the bug report issue template (`.github/ISSUE_TEMPLATE/bug_report.yml`). Found a vulnerability? Report it privately per [`SECURITY.md`](SECURITY.md).
