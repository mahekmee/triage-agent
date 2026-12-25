# Cairn

> **Cairn is an AI-powered CI failure investigator for developers and platform engineers using GitHub Actions.** When a workflow fails, Cairn collects the job logs, recent commits, changed files and relevant test output, correlates the failure with code changes, checks alternatives, validates the evidence and reports what failed, why it may have failed, which changes are relevant, the supporting evidence and what remains uncertain.

[![CI](https://github.com/mahekmee/triage-agent/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/mahekmee/triage-agent/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![License](https://img.shields.io/badge/license-MIT-green)
![Tests](https://img.shields.io/badge/tests-198-brightgreen)
![Evals](https://img.shields.io/badge/evals-4%2F4-success)

> **Core invariant:** no claim without a quote, no memory without a grounded report, no causal claim without a change.

Cairn is a small, dependency-light, read-only harness (runtime dependency: `pydantic`) that you run locally or as a step in GitHub Actions. It does not apply fixes. Every evidence item in its report must quote an exact substring of output from a read-only tool that actually ran, and every causal claim must name a commit, file and symbol that the grounding verifier re-checks against the transcript and (when a repository is supplied) against git.

## 5-second answers

| Question | Answer |
|---|---|
| **What is it?** | An AI-powered CI failure investigator. |
| **Who is it for?** | Developers and platform engineers using GitHub Actions. |
| **Why is it different?** | It verifies the evidence behind its conclusions. |

Cairn is not a GitHub App and has no hosted service or native GitHub API integration. It integrates with GitHub Actions as a read-only CLI step: stage the failed job log from the run, pass the repository with `--repo` and the staged log directory with `--source-dir`, and receive a grounded report plus a verifiable report/transcript pair.

## Product demo (60–90 seconds)

![Cairn product demo: a failed GitHub Actions test job is investigated offline, producing a report with verified quotes, causal change correlation and stated uncertainties.](ui/assets/cairn-demo.gif)

This 64-second demo is a **scripted deterministic offline replay of a synthetic failed-workflow sample** (`fixtures/ci/failed-workflow`), not a live-model recording and not a real GitHub Actions run. Every quote, commit, path, symbol and uncertainty shown is read from an actual `cairn demo` execution and a fresh `verify_report` pass. Reproduce it with `cairn demo` or `python scripts/demo.py`; read the scene-by-scene script, truthfulness notes and regeneration command in [`docs/DEMO.md`](docs/DEMO.md).

## Quick start

Requirements: **Python 3.11+**, **git** on `PATH`, and a POSIX or Windows shell. The install step needs network access; the bundled demo runs completely offline and needs no model, API key or network.

```bash
pipx install "git+https://github.com/mahekmee/triage-agent.git"
cairn demo
```

No `pipx`? Use `python -m pip install --user "git+https://github.com/mahekmee/triage-agent.git"` instead. Both install the `cairn` command; the editable clone workflow below is for development.

`cairn demo` builds the deterministic demo repository locally, reads the synthetic failed `ci / test (3.12)` job log through the read-only `files` connector, replays the scripted `ci_test_failure` cassette, runs the grounding verifier and prints the report. Add `--repo .demo-repo` to keep the generated repository, or `--format json`, `--quiet`, `--save-report report.json` and `--save-transcript transcript.json` to script it. Use `python scripts/demo.py` from a clone for the same run.

The [example report](#example-report) below is the exact Markdown output of `cairn demo --quiet --format markdown`. The example has four verified evidence quotes, names a causal change and states two uncertainties instead of guessing past gaps in the sample data.

### Install from a clone (for development)

```bash
git clone https://github.com/mahekmee/triage-agent.git
cd triage-agent
python -m venv .venv
# macOS/Linux: source .venv/bin/activate
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python scripts/verify.py   # lint, tests, generated UI data check, eval gate (all offline)
```

Expected eval gate shape (deterministic counts; wall time varies):

```text
case            status             pass  steps tok in/out  cost     wall_ms  missing
------------------------------------------------------------------------------------------
bad_deploy      ok                 True  6     700/180     $0.0000  541.0    -
slow_query      ok                 True  6     700/180     $0.0000  576.2    -
disk_full       ok                 True  6     700/180     $0.0000  534.7    -
ci_test_failure ok                 True  6     700/180     $0.0000  527.9    -
------------------------------------------------------------------------------------------
steps p50=6 p95=6  tokens=2800/720  cost=$0.0000  memory=4/4
PASSED 4/4  (100%)
```

More detail: [`docs/QUICKSTART.md`](docs/QUICKSTART.md) for the first run, [`docs/PROVIDERS.md`](docs/PROVIDERS.md) for live model configuration and [`docs/DATA.md`](docs/DATA.md) for the data-flow and privacy model.

## Use it in GitHub Actions

The recommended integration is plain CLI steps in a workflow triggered by `workflow_run` after your CI workflow fails. There is no Cairn GitHub App, webhook service or API integration to install. The complete copy-paste example is [`examples/github-actions/failed-workflow-triage.yml`](examples/github-actions/failed-workflow-triage.yml); its essential steps are:

```yaml
permissions:
  actions: read      # read the failed run's logs with gh
  contents: read
  pull-requests: write  # only if you also post the report as a comment

steps:
  - uses: actions/checkout@v4
    with:
      ref: ${{ github.event.workflow_run.head_sha }}
      fetch-depth: 0   # recent_changes / show_change / pickaxe need history

  - name: Stage the failed job log
    env:
      GH_TOKEN: ${{ github.token }}
    run: |
      mkdir -p "$RUNNER_TEMP/cairn-telemetry"
      gh run view "${{ github.event.workflow_run.id }}" --log-failed \
        > "$RUNNER_TEMP/cairn-telemetry/logs.txt"
      test -s "$RUNNER_TEMP/cairn-telemetry/logs.txt"

  - name: Investigate with Cairn
    env:
      CAIRN_PROVIDER: anthropic
      CAIRN_MODEL: claude-sonnet-4-5
      ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
      TASK: >-
        GitHub Actions workflow `${{ github.event.workflow_run.name }}` failed
        on branch `${{ github.event.workflow_run.head_branch }}`. Investigate
        the likely cause and correlate it with recent changes.
    run: |
      cairn triage --quiet --format markdown --repo . --memory-dir incidents \
        --source-dir "$RUNNER_TEMP/cairn-telemetry" \
        --save-report report.json --save-transcript transcript.json "$TASK" > report.md
      cairn verify --report report.json --transcript transcript.json --repo .
```

Important details about this example:

- **Logs come from the GitHub CLI.** `gh run view <id> --log-failed` writes the failed job log to a directory outside the repository checkout (`$RUNNER_TEMP/cairn-telemetry`), which Cairn reads through the read-only `files` connector. The example does not use any private GitHub API from Cairn itself.
- **The repository is checked out at the failed commit** with full history so git tools and the structural verifier can see the code and commits.
- **A live investigation needs a model secret**, for example `ANTHROPIC_API_KEY` or `CAIRN_API_KEY` plus `CAIRN_BASE_URL` and `CAIRN_MODEL` for an OpenAI-compatible endpoint. Fork pull requests do not receive repository secrets by default; run the example from a trusted `workflow_run` context and do not add write permissions or secrets to untrusted code. See [`docs/PROVIDERS.md`](docs/PROVIDERS.md).
- **The failed log is untrusted input.** Prompt-injection risk remains in scope; Cairn is read-only and bounds/truncates output, but keep a human review step before acting on a report.
- **Pin GitHub Actions and the package source** to commit SHAs or a tag you trust in production workflows. The example uses version tags for readability.
- `--memory-dir incidents` is optional; incident memory only gets written by a separate, explicitly approved `cairn remember` step.

Short version of the four-step journey:

1. A GitHub Actions workflow fails.
2. Cairn collects context: job logs, recent commits, changed files and relevant test output.
3. Cairn investigates: identifies the likely cause, correlates code changes, checks alternatives and validates the evidence.
4. The engineer receives a report: what failed, why it may have failed, the relevant changes, supporting evidence and what remains uncertain — marked evidence-verified.

## Example report

This is the real output of `cairn demo --quiet --format markdown`. It comes from the synthetic failed-workflow sample (`fixtures/ci/failed-workflow/logs.txt`) and the deterministic demo repository; see the honesty note under [Benchmark and evals](#benchmark-and-evals).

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

The `read_file` evidence item has no `ref` because the recorded tool output contains only file contents, with no filename or line number; the verifier would reject an invented `path:line` ref. The report says what remains uncertain — jobs and runner metrics that were not in the synthetic log excerpt — instead of inventing certainty. `--save-report` and `--save-transcript` keep both sides of verification so the report can be re-checked later.

## How evidence verification works

Cairn validates twice: the `IncidentReport` Pydantic schema proves the report is well-formed, then `src/cairn/verify.py` proves it is faithful to the transcript. A run only reaches status `ok` after the verifier passes; schema or grounding errors are fed back to the model for a bounded retry (at most twice), otherwise the run ends with a first-class failure status instead of returning an unproven report.

The verifier checks:

1. **Sources are real.** Every `evidence[].source` is the exact name of a tool that was called successfully in this run. Failed or denied tool calls never count.
2. **Quotes are verbatim.** Every `evidence[].quote` is a meaningful (minimum length) exact substring of that tool's recorded result — case and whitespace preserved, no paraphrase. If `ref` is supplied, it must also appear in that tool's output.
3. **Causal claims are anchored.** If `causal_change` is set, the commit must be a 7–40 hex SHA returned by a code tool; at least one evidence item must come from a code tool; path and symbol must appear in that output; any commit SHA cited in `root_cause` must match `causal_change.commit`; and with `--repo`, git proves the commit exists, changed the named path and contains the symbol at token boundaries.
4. **Memory citations are real.** If `past_context` is set, it must name an incident note that was supplied to the model for this run.
5. **Uncertainties are structured.** The optional `uncertainties` list (up to 10 short items) is validated by the schema and rendered before the proposed action; it is not proof of truth, so report limitations stay visible to the reviewer.

Re-verify a saved report at any time, offline:

```bash
cairn demo --repo .demo-repo \
  --save-report report.json --save-transcript transcript.json --quiet

cairn verify --report report.json --transcript transcript.json --repo .demo-repo
# PASS: report is grounded in the transcript

cairn verify --report report.json --transcript transcript.json \
  --repo .demo-repo --format json
# {"ok": true, "errors": []}
```

`cairn demo` uses the bundled sample; `cairn triage --save-report ... --save-transcript ...` records the same pair for any investigation. Editing a quote so it is no longer a verbatim substring makes `cairn verify` exit `1` and print the failing grounding error. Exit codes are `0` pass, `1` rejected, `2` invalid input. The full rules, tamper walkthrough and limits are in [`docs/EVIDENCE.md`](docs/EVIDENCE.md).

## Privacy and security

- **Local by default.** Alerts, telemetry, reports, transcripts, cassettes and incident memory stay wherever you point Cairn on disk. `cairn demo`, tests, evals and `--replay` make no network calls. There is no hosted account, server or vector database.
- **Network only when you configure it.** A live `triage` run sends the task, retrieved memory, tool schemas and bounded tool results to the model endpoint you choose: Anthropic or an HTTPS OpenAI-compatible endpoint (loopback HTTP is allowed for local models). API keys are read from environment variables only; `.env` is never auto-loaded.
- **Read-only and bounded by construction.** Cairn proposes `suggested_fix`; it does not edit files, open PRs or execute remediation. `run_cmd` is off by default and requires `CAIRN_ALLOW_RUN_CMD=1` plus an argv allowlist. Git helpers use a scrubbed environment, literal pathspecs, timeouts and output caps; reads, telemetry, memory, provider responses and CLI inputs are size-bounded.
- **Prompt injection remains in scope.** Logs, diffs and repository files are untrusted data. Grounding verification, bounded outputs and the absence of remediation tools limit blast radius, but a human should review reports before acting.
- **Static site.** The optional demo in [`ui/`](ui/) ships a strict Content-Security-Policy (`default-src 'none'; connect-src 'none'`), no inline scripts/styles/handlers, no cookies, analytics or external requests, and renders generated content with `textContent`.

Read [`docs/DATA.md`](docs/DATA.md) for the complete data-flow table and telemetry inputs, [`docs/PROVIDERS.md`](docs/PROVIDERS.md) for provider setup, [`SECURITY.md`](SECURITY.md) for the threat model and `ui/privacy.html` for the static site's privacy page. Report vulnerabilities privately via the repository's Security Advisories tab, not a public issue.

## Architecture

```text
task (CI failure description)
      │
      ▼
load Settings ──► Policy + ToolRegistry + Trace + approved memory retrieval
      │
      ▼
┌─ bounded agent loop ────────────────────────────────────────────────────┐
│ budget check → compact if over budget → provider.complete                │
│   ├─ tool_use → read-only tool dispatch (timeout, truncation, sandbox)   │
│   ├─ end_turn → schema validation → grounding verifier (verify.py)       │
│   └─ failure  → feedback retry (bounded), then terminal status           │
└──────────────────────────────────────────────────────────────────────────┘
      │
      ▼
grounded IncidentReport (JSON/Markdown) + optional transcript
      │
      ▼ (separate, explicit human approval)
incidents/INC-NNN.md ── revalidated against git and the derived index
```

| Module | Responsibility |
|---|---|
| `src/cairn/cli.py` | Verbs: `triage`, `verify`, `remember`, `memory`, `forget`, `bench`, `demo` |
| `src/cairn/loop.py` | Bounded agent loop, retries, validation/verification integration |
| `src/cairn/output.py` | `IncidentReport` schema including `analysis`, `evidence`, `causal_change`, `past_context` and `uncertainties` |
| `src/cairn/verify.py` | Transcript grounding verifier, transcript serialization, structural git checks |
| `src/cairn/tools.py`, `src/cairn/codeintel.py` | Tool schemas, deny-by-default dispatch, read-only git helpers |
| `src/cairn/telemetry.py` | JSON fixture and zero-dependency `files` connector (`--source-dir`) |
| `src/cairn/memory.py` | Signature retrieval, approval-gated writes, index, revalidation, `forget` |
| `src/cairn/config.py`, `guardrails.py` | Environment settings, sandbox policy, budgets |
| `src/cairn/providers.py` | Mock/replay/record, Anthropic and OpenAI-compatible adapters |
| `src/cairn/demo.py`, `scripts/demo.py` | Offline CI-failure sample driven through the real loop and tools |
| `src/cairn/context.py`, `tracing.py`, `formatters.py` | Deterministic compaction, trace events, Markdown rendering |
| `scripts/` | Cassette, UI-data and demo-media generators; reproducible `verify.py` |
| `fixtures/` | Deterministic demo repo, telemetry fixtures, memory fixture and `ci/failed-workflow` sample |
| `evals/` | Four scripted benchmark cases, scorer, scorecard and gate |
| `ui/` | Static demo with browser verifier mirror, generated `data.js`, demo GIF and privacy page |

Read-only tools: `query_logs`, `list_deploys`, `get_metric` (telemetry); `read_file`, `search_code`, `recent_changes`, `show_change`, `pickaxe`, `blame` (repository). `run_cmd` is disabled by default and flagged/allowlisted when enabled.

### CLI reference

```text
cairn triage <task...> [--repo PATH] [--fixture PATH | --source-dir PATH]
                       [--memory-dir PATH] [--format json|markdown] [--quiet]
                       [--replay PATH | --record PATH]
                       [--save-report PATH] [--save-transcript PATH]
cairn verify --report FILE --transcript FILE [--repo PATH] [--format text|json]
cairn demo [--repo PATH] [--format json|markdown] [--quiet]
           [--save-report PATH] [--save-transcript PATH]
cairn remember --report FILE --approved-by NAME [--resolution TEXT]
               [--repo PATH] [--memory-dir PATH]
cairn memory [query...] [--verify] [--why] [--repo PATH] [--memory-dir PATH]
cairn forget <INC-NNN> [--memory-dir PATH]
cairn bench
```

`cairn "<task>"` is a convenience alias for `cairn triage "<task>"`. `--quiet` prints only the report on stdout (Markdown by default; pure JSON with `--format json`) and sends diagnostics to stderr. `--fixture` loads one JSON telemetry file; `--source-dir` loads a directory with `logs.txt`/`*.log`, `deploys.json|jsonl`, and `metrics.json` or `metrics/<name>.json|csv`. `cairn remember` requires an explicit non-blank approver, refuses overwrites and blameful/identifying language, embeds the canonical report and report SHA-256, and revalidates the causal change against git; `cairn memory --verify` re-checks stored notes, embedded reports and `index.jsonl`; `cairn forget INC-NNN` deletes one note and refreshes the index.

### Configuration

All settings are environment variables; `.env.example` documents them and `.env` is not auto-loaded. Common ones: `CAIRN_PROVIDER` (`anthropic` or `openai-compatible`), `CAIRN_MODEL`, `CAIRN_BASE_URL`, `CAIRN_API_KEY`, `ANTHROPIC_API_KEY`, `CAIRN_REPO`, `CAIRN_FIXTURE`, `CAIRN_SOURCE_DIR`, `CAIRN_MEMORY_DIR`, `CAIRN_ALLOWED_TOOLS`, `CAIRN_MAX_STEPS`, `CAIRN_MAX_COST_USD`, `CAIRN_TOOL_TIMEOUT_S`, `CAIRN_PRICE_INPUT_PER_M`, `CAIRN_PRICE_OUTPUT_PER_M`. There is no implicit mock or canned report: a live run needs a configured provider or `--replay`. The `mock` provider is test-only.

### Benchmark and evals

The bundled eval has **four** cases: three planted regressions in the deterministic demo repository (`bad_deploy`, `slow_query`, `disk_full`) plus the synthetic failed-workflow sample (`ci_test_failure`). Each asserts status `ok`, required keywords, exact planted commit/path/symbol, code-tool evidence and the expected memory decision (only `disk_full` cites its supplied prior note). The gate requires 4/4.

**Honesty note:** the committed cassettes in `evals/cassettes/` are **deterministic scripted benchmarks against real read-only tools, not live-model recordings**. `scripts/build_cassettes.py` drives scripted tool calls, asserts quotes exist and records request hashes so prompt, schema, telemetry or memory drift surfaces as `cassette_stale`. The dataset is intentionally small (four cases); use `--record` and add cases before making broad accuracy claims. `cairn demo` and the static UI use the same scripted replay and label it as such. Regenerate cassettes with `python scripts/build_cassettes.py` after changing prompts, tools, telemetry or memory inputs.

## Contributing

Development setup is above. Before opening a PR, run the same checks the repo uses:

```bash
ruff check .
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -q
python scripts/build_ui_data.py --check
python evals/runner.py          # must report PASSED 4/4
python scripts/verify.py        # all four checks offline
```

- Keep the grounding contract intact: do not bypass `verify.py`, the workspace sandbox or the approval-gated memory write path.
- Regenerate `ui/data.js` with `python scripts/build_ui_data.py` after changing demo data, fixtures or prompts. Regenerate `ui/assets/cairn-demo.gif` with `python scripts/build_demo_media.py` (needs Pillow and a local TrueType font) after changing the demo or its report.
- Tests, replay and evals must stay offline; live-provider tests are not part of the default suite.
- Use [`ROADMAP.md`](ROADMAP.md) for where help is most useful, [`CONTRIBUTING.md`](CONTRIBUTING.md) for change rules, [`docs/AUDIT.md`](docs/AUDIT.md) for the release audit, [`CHANGELOG.md`](CHANGELOG.md) for history, and the bug-report issue template (`.github/ISSUE_TEMPLATE/bug_report.yml`) for non-security bugs. Never paste secrets, API keys or unredacted logs into an issue.

## License

MIT — see [LICENSE](LICENSE).
