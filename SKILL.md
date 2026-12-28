---
name: cairn
description: AI-powered CI failure investigator for developers and platform engineers using GitHub Actions. Use when investigating a failed CI workflow or job, naming the commit/file/symbol behind a failure, verifying the evidence behind a report, or recording an approved incident note.
---

# Cairn

Cairn is an AI-powered CI failure investigator for developers and platform engineers using GitHub Actions. It investigates one failed workflow run (or local failure logs, JUnit XML test reports, build-tool logs, container build logs and SARIF static-analysis reports) with read-only logs, bounded failed-step logs, structured log annotations, run artifact metadata, the workflow definition, recent commits, changed files, test output and git tools, then emits a report whose evidence is verified deterministically. The structured path (`cairn investigate`, `cairn github investigate`, `cairn report`, `cairn benchmark run`) collects immutable normalized evidence, classifies failures with a deterministic rule table, optionally uses a model for claims and hypotheses, and verifies those claims deterministically: claims are `verified`, `partially_supported`, `unsupported` or `inconclusive`, causal claims are never `verified` (capped at `partially_supported`/`correlated_only`, confidence <= 0.55), unknown evidence IDs are rejected, and `established_root_cause` is always null. The legacy path (`cairn demo`, `cairn triage`, `cairn verify`, `cairn remember`) verifies that every evidence quote is an exact substring of read-only tool output. Cairn never edits files, opens pull requests or runs remediation. It is not a GitHub App or a hosted service; its GitHub Actions REST integration (`cairn github investigate`) makes read-only API calls only with a token you provide.

Invariant: **no claim without evidence, no memory without a grounded report, no causal claim without a change.**

## Install

Requires Python 3.11+ and `git` on `PATH`. Runtime dependency: `pydantic` only.

```bash
git clone https://github.com/mahekmee/triage-agent.git
cd triage-agent
python -m venv .venv
# macOS/Linux: source .venv/bin/activate
# Windows: .\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
```

## Use offline first

No model, API key or network is needed for the bundled failed-workflow demo:

```bash
pipx install "git+https://github.com/mahekmee/triage-agent.git"
cairn demo
```

From a clone, use `python scripts/demo.py` instead. `cairn demo` builds the deterministic demo repository locally, reads the synthetic failed `ci / test (3.12)` job log (`fixtures/ci/failed-workflow/logs.txt`) through the read-only `files` connector, replays the scripted `ci_test_failure` cassette, runs the grounding verifier and prints the report. It is a deterministic offline replay of a synthetic sample, not a live-model recording and not a real GitHub Actions run. Add `--repo .demo-repo` to keep the generated repository. Older `disk_full` replay still works:

```bash
python -c "from pathlib import Path; from fixtures.demo_repo.build import build_demo_repo; build_demo_repo(Path('.demo-repo'))"
cairn triage --replay evals/cassettes/disk_full.json --repo .demo-repo --fixture fixtures/telemetry/disk_full.json --memory-dir fixtures/memory --format markdown "Alert: ingest halted with write failures at 02:16. Investigate."
```

Use `--quiet` to print only the report. Add `--save-report report.json --save-transcript transcript.json` to keep both sides of verification, then re-check them offline later or in CI with `cairn verify --report report.json --transcript transcript.json --repo .demo-repo` (`--format json` for machine output; exit `0` pass, `1` rejected, `2` bad input). `--repo` adds structural git checks: commit exists, path changed by it, symbol present at that commit. Verify the checkout with `python scripts/verify.py` (or `make verify`), which runs lint, tests, the generated-UI-data freshness check, the legacy eval gate and the structured benchmark baseline offline. Node.js is optional locally for the browser-verifier parity test in `tests/test_ui.py`; CI runs it.

## Structured investigation and GitHub Actions REST

The 0.3.0 path needs no model when `--deterministic` is given:

```bash
cairn investigate --repo . --failure fixtures/ci/failed-workflow/logs.txt --deterministic
cairn investigate --repo . --junit fixtures/ci/failed-workflow/junit.xml --deterministic
cairn investigate --repo . --failure fixtures/ci/failed-workflow/logs.txt --junit fixtures/ci/failed-workflow/junit.xml --deterministic
cairn investigate --repo . --build-log fixtures/ci/build-inputs/build.log --deterministic
cairn investigate --repo . --container-log fixtures/ci/build-inputs/container.log --deterministic
cairn investigate --repo . --sarif fixtures/ci/sarif-report/report.sarif --deterministic
cairn investigate --repo . --failure ./failure.log --deterministic --format json --save-report report.json --quiet
cairn report report.json --format markdown
cairn benchmark run
cairn benchmark run --format json --output results.json --quiet
```

`--junit`, `--build-log`, `--container-log` and `--sarif` are repeatable and work with or without `--failure` and with each other (at least one input is required). JUnit XML is parsed with the standard library only, bounded, scrubbed, rejects DTD/entity declarations and records missing/malformed/oversized reports as non-`ok` `junit_report` evidence plus collection issues. Build-tool logs (`--build-log`: Maven, Gradle, Cargo, npm, yarn, MSBuild, Go, Make, CMake, pip, Python, webpack) and container build logs (`--container-log`: BuildKit, Docker, Podman) are scrubbed before parsing and bounded in bytes, line length, retained diagnostics and failed-step length; each becomes one deterministic `build_log` or `container_build_log` summary with detected tool, matched error lines (or a bounded tail fallback) and, for containers, the failed build step; missing, non-file, unreadable or oversized logs become non-`ok` evidence plus collection issues. SARIF reports (`--sarif`) are parsed as untrusted JSON with the standard library only: versions 2.0.0/2.1.0 are accepted, bytes (2 MiB), runs (10), retained findings (20), rules (200), tool/rule/message/location lengths and timestamps are bounded, `NaN`/`Infinity` are rejected, every rendered string is scrubbed, and each report becomes one deterministic `sarif_report` summary with tool/version, schema version, result counts and bounded findings (level, rule, message, file/line/column); missing, non-file, invalid-path, unreadable, oversized, malformed or unsupported reports become non-`ok` evidence plus collection issues; SARIF error/warning findings classify as `static_analysis` and type-checker SARIF reports as `type_check`. `--deterministic` collects and classifies evidence only; the report is `inconclusive` by design (no model call). Without it, a configured provider proposes claims/hypotheses using catalog `ev_…` IDs and deterministic verification decides their status. The report schema is `InvestigationReport` 1.0 with 12 fixed sections; hypotheses are never established root cause. See `docs/EVIDENCE.md` and `docs/EVALUATION.md`.

For a real GitHub Actions run (read-only token with `actions: read`, `contents: read`):

```bash
export GITHUB_TOKEN=...
cairn github investigate --repository owner/repo --run-id RUN_ID --repo . --save-report report.json
cairn github investigate --repository owner/repo --run-id RUN_ID --deterministic
cairn github investigate --event-path "$GITHUB_EVENT_PATH" --repo .   # in a workflow_run workflow
```

The copy-paste separate `workflow_run` workflow is `examples/github-actions/investigate-failed-run.yml`: minimal read-only permissions, default-branch checkout with `persist-credentials: false`, `GITHUB_TOKEN` passed only to the collector, model secrets only for the investigation step, report in the job summary, short-retention artifact, unchanged original failure conclusion. Do not add it to the failing CI workflow itself; see `docs/GITHUB_ACTIONS.md`. The collector also extracts bounded, scrubbed `::error`/`##[error]` log annotations with file/line details into high-reliability `github_annotation` failure evidence, collects bounded failed-step logs (`github_step_log`: at most 2 failed steps per job and 5 per run, 256 KiB each, only for failed jobs whose main log was retrieved) and run artifact metadata (`github_artifacts`: at most 100 artifacts, names/sizes/timestamps only, archives never downloaded) under the same `actions: read` permission, and fetches the scrubbed workflow definition YAML at the failed commit into `github_workflow` context evidence (validated `.github/workflows/*.yml|yaml` path, 256 KiB cap, explicit non-`ok` evidence for invalid paths or fetch failures). `checks: read` is not requested, so check-run annotations are not collected. Missing/expired logs, permission errors, rate limits and API failures become non-`ok` evidence and collection issues rather than guesses. The token is never placed in model context, logs, reports or artifacts, and collected text is scrubbed before storage/reporting.

## Static UI and security

`ui/index.html` is a static demo built from the real replay. The hero answers what Cairn is, who it is for and why it differs; `#journey` shows the four-step CI journey and the 64-second product demo GIF (`ui/assets/cairn-demo.gif`, a scripted deterministic offline replay of the synthetic failed-workflow sample, not a live-model recording). It also carries a home-screen competitive benchmark strip (proof cards, proof reel, peer systems, stated gaps), a two-row stack marquee (no pause button), a live browser mirror of the grounding verifier (grounded plus four tampered presets, editable fields), highlighted evidence excerpts, the benchmark scorecard, a sourced competitive matrix with a six-capability bar chart, an approved/stale memory ledger, an interactive verify/replay/memory showcase card and a full-bleed closing CTA. `ui/privacy.html` is a standalone privacy and security page linked from the nav, security section and footer. Regenerate with `python scripts/build_ui_data.py` and check with `--check`; regenerate the GIF with `python scripts/build_demo_media.py`. Both pages make no external requests, set no cookies or storage and ship a strict CSP.

- `git` subprocesses use a scrubbed environment, literal pathspecs, a timeout and bounded output; `read_file`, telemetry, memory and provider responses are size-bounded; path, symlink, NUL and drive/UNC escapes are refused.
- Non-loopback provider endpoints must use HTTPS (or explicitly `CAIRN_ALLOW_INSECURE_HTTP=1`); redirects are refused; cassettes are schema-validated and size-capped.
- See `SECURITY.md` for the full threat model and `docs/AUDIT.md` for the release audit, hardening table and plan matrix.

## Use on a real failed workflow or alert

Set a provider, point at a git repository and a telemetry source, then run triage:

```bash
export CAIRN_PROVIDER=openai-compatible   # or anthropic
export CAIRN_BASE_URL=http://127.0.0.1:11434/v1
export CAIRN_MODEL=your-model
export CAIRN_API_KEY=                     # blank for local Ollama

cairn triage --repo . --fixture /outside/repo/alert.json \
  --memory-dir incidents "Alert: checkout error rate spiked to 35% at 14:05."
```

For the legacy path (`cairn triage`), in GitHub Actions stage the failed job log with `gh run view <run-id> --log-failed > "$RUNNER_TEMP/cairn-telemetry/logs.txt"` and pass `--source-dir "$RUNNER_TEMP/cairn-telemetry"`; see `examples/github-actions/failed-workflow-triage.yml` and `docs/QUICKSTART.md`. For the REST path use `cairn github investigate` and `examples/github-actions/investigate-failed-run.yml`. Cairn is not a GitHub App; its only GitHub API calls are the read-only REST requests made by `cairn github investigate` with the token you provide.

Telemetry stays outside the repository sandbox so `read_file` cannot read the answer key. Instead of a JSON fixture you can use a directory of plain files with `--source-dir <dir>` (`logs.txt`/`*.log`, `deploys.json` or `deploys.jsonl`, `metrics.json` or `metrics/<name>.json|.csv`), or set `CAIRN_SOURCE_DIR`.

Record a live run and verify its replay with `--record /tmp/alert.cassette.json`; replay with `--replay`.

## Remember and correct

Only remember an approved, grounded report:

```bash
cairn remember --report report.json --approved-by alice --repo .
cairn memory --verify --repo .
cairn memory disk logrotate --why
cairn forget INC-001
```

Records are Markdown (`INC-NNN.md`) with frontmatter: approver, approval timestamp, report SHA-256, the canonical embedded approved report, deterministic retrieval signature, and causal commit/path/symbol. `memory --verify` revalidates stored changes against git and checks the embedded report hash/metadata and derived `index.jsonl` row; `memory --why` explains retrieval matches; `forget` removes a wrong note.

## Guardrails

- **Structured path:** evidence is immutable and content-hashed; claim status is computed deterministically (causal claims never `verified`; unknown evidence IDs rejected; `established_root_cause` always null). Evidence is wrapped as untrusted data, scrubbed of secrets and bounded; GitHub tokens never enter model context, logs or artifacts.
- **Report shortfalls honestly:** `--deterministic` reports are `inconclusive`; missing/expired/permission-denied logs produce non-`ok` evidence and missing-information entries. The 112-case benchmark is synthetic; baseline output is not live-model or real-world accuracy.
- **Legacy guardrails:** tools are read-only. `run_cmd` is disabled unless `CAIRN_ALLOW_RUN_CMD=1` and uses an argv allowlist.
- Reports require exact quotes from tools that ran in this session; ungrounded reports fail with status `ungrounded`.
- Reports may state structured `uncertainties` (optional, up to 10 short items); they are rendered before the proposed action and are not proof of completeness.
- Memory writes require explicit approval and reject blameful or identifying language.
- Do not bypass `claims.py`/`reporting.py`, `verify.py` or the memory write path when automating Cairn.

## Reference

- `README.md`: full CLI, configuration and security notes, plus the CI quick start and example report
- `docs/QUICKSTART.md`: install, offline sample, live investigation, GitHub Actions
- `docs/GITHUB_ACTIONS.md`: REST collector endpoints, permissions, failure mapping, separate vs in-original workflow, legacy example, runner compatibility
- `docs/EVALUATION.md`: 112-case synthetic benchmark, deterministic baseline vs opt-in live mode, metrics, limits
- `docs/DEMO.md`: 60–90 second demo script and truthfulness notes
- `docs/EVIDENCE.md`: structured evidence/claim verification contract, legacy verifier rules and limits
- `examples/github-actions/investigate-failed-run.yml`: copy-paste REST investigation workflow
- `benchmarks/dataset.json`: synthetic labeled benchmark dataset (generated by `scripts/build_benchmark_dataset.py`)
- `docs/PROVIDERS.md`: live providers, URL rules and budgets
- `docs/DATA.md`: what is read, sent and stored
- `docs/ARCHITECTURE.md`: run flow and seams
- `docs/AUDIT.md`: release audit, security hardening table and verification log
- `ui/index.html`: static demo with the generation journey, demo GIF, verifier workbench, scorecard and showcase (no network)
- `ui/privacy.html`: standalone privacy and security page (no cookies, storage or network)
- `evals/runner.py`: deterministic benchmark scorecard and eval gate
