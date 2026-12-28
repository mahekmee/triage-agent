# Quick start

This page takes an unfamiliar engineer from a clean machine to a verified CI-failure report without contacting the maintainers. Everything in the bundled demo runs offline; only installing the package needs network access.

## Requirements

- **Python 3.11+**
- **git** on `PATH`
- A POSIX shell (macOS, Linux, WSL, Git Bash) or Windows PowerShell
- [`pipx`](https://pipx.pypa.io/) (recommended) or `pip` for the install step

No model, API key, GitHub account or hosted service is needed for the demo.

## 1. Install

With `pipx` (recommended):

```bash
pipx install "git+https://github.com/mahekmee/triage-agent.git"
```

Or with `pip`:

```bash
python -m pip install --user "git+https://github.com/mahekmee/triage-agent.git"
```

Both install the `cairn` console command. The package is not yet published on PyPI, so install from the repository URL. The only runtime dependency is `pydantic`.

Verify the install:

```bash
cairn --help
```

## 2. Investigate the sample failed workflow

```bash
cairn demo
```

`cairn demo` does, in order:

1. Builds the deterministic demo repository (`fixtures/demo_repo/build.py`) in a temporary directory. You can keep it with `--repo .demo-repo`.
2. Loads the synthetic failed GitHub Actions job log `fixtures/ci/failed-workflow/logs.txt` through the read-only `files` connector (`--source-dir`). The log is a normalised excerpt of a failed `ci / test (3.12)` job at step `Run pytest -q`.
3. Replays the scripted `evals/cassettes/ci_test_failure.json` cassette through the real agent loop and read-only tools (`query_logs`, `recent_changes`, `show_change`, `read_file`).
4. Runs the grounding verifier over the produced report.
5. Prints the verified report.

By default you see the demo header, a trace, `RESULT: ok`, `GROUNDING: verified`, and the Markdown report (shown verbatim in the [README](../README.md#example-investigation)).

### Useful flags

```bash
# Keep the generated repository so you can inspect it
cairn demo --repo .demo-repo

# Print only the report (Markdown by default, pure JSON with --format json)
cairn demo --quiet
cairn demo --quiet --format json

# Save both sides of verification
cairn demo --quiet --save-report report.json --save-transcript transcript.json

# Print the report while building the repo elsewhere
cairn demo --repo .demo-repo --save-report report.json --save-transcript transcript.json
```

If `--repo` points at a directory that already contains files, `cairn demo` refuses with exit code `2` and leaves your files untouched.

Prefer Python? From a clone, run the same demo with `python scripts/demo.py` (it accepts the same flags).

### Structured investigation from local inputs (failure log, JUnit XML, build/container logs and SARIF)

The 0.3.0 path emits a stable `InvestigationReport` (schema `1.0`) and works from a plain failure log, JUnit XML test reports, build-tool logs, container build logs and SARIF static-analysis reports with no model or network:

```bash
cairn investigate --repo . --failure fixtures/ci/failed-workflow/logs.txt --deterministic
cairn investigate --repo . --junit fixtures/ci/failed-workflow/junit.xml --deterministic
cairn investigate --repo . --failure fixtures/ci/failed-workflow/logs.txt \
  --junit fixtures/ci/failed-workflow/junit.xml --deterministic
cairn investigate --repo . --build-log fixtures/ci/build-inputs/build.log --deterministic
cairn investigate --repo . --container-log fixtures/ci/build-inputs/container.log --deterministic
cairn investigate --repo . --build-log fixtures/ci/build-inputs/build.log \
  --container-log fixtures/ci/build-inputs/container.log --deterministic
cairn investigate --repo . --sarif fixtures/ci/sarif-report/report.sarif --deterministic
cairn investigate --repo . --junit fixtures/ci/failed-workflow/junit.xml \
  --sarif fixtures/ci/sarif-report/report.sarif --deterministic
cairn investigate --repo . --failure ./failure.log --deterministic --format json --save-report report.json --quiet
cairn report report.json --format markdown
cairn benchmark run
```

`--junit`, `--build-log`, `--container-log` and `--sarif` are repeatable and may be used with or without `--failure` and with each other; at least one of the five inputs is required. JUnit reports are parsed with the standard library only: bytes, test-case counts and retained failing details are bounded, DTD/entity declarations are rejected, missing/malformed/oversized reports become non-`ok` `junit_report` evidence plus collection issues, and contents are scrubbed before storage or prompting. Build-tool logs (`--build-log`: Maven, Gradle, Cargo, npm, yarn, MSBuild, Go, Make, CMake, pip, Python, webpack) and container build logs (`--container-log`: BuildKit, Docker, Podman) are scrubbed before parsing and capped in bytes (2 MiB), line length, retained diagnostics and failed-step length; each becomes one deterministic `build_log` or `container_build_log` summary naming the detected tool, matched error lines and (for containers) the failed build step, with a bounded tail fallback when no error line is recognized and explicit non-`ok` evidence plus collection issues for missing, non-file, unreadable or oversized inputs. SARIF reports (`--sarif`) are parsed as untrusted JSON with the standard library only: versions 2.0.0/2.1.0 are accepted, bytes (2 MiB), runs (10), retained findings (20), rules (200), tool/rule/message/location lengths and timestamps are bounded, `NaN`/`Infinity` are rejected, every rendered string is scrubbed, and the summary names tool, version, result counts and findings (level, rule, message, file/line/column); `sarif_report` evidence is a high-reliability failure source for `static_analysis` and `type_check` classification, and missing, non-file, invalid-path, unreadable, oversized, malformed or unsupported reports become non-`ok` evidence plus collection issues. `--deterministic` collects evidence and runs the deterministic rule-table classification; no model is called, so the report is `inconclusive` by design and says so. Without `--deterministic` (or `--replay CASSETTE`), a configured provider proposes claims and hypotheses from catalog evidence IDs and deterministic verification decides their status. `cairn benchmark run` evaluates the bundled 112-case synthetic dataset offline; see [EVALUATION.md](EVALUATION.md).

## 3. Re-verify the saved report offline

```bash
cairn demo --repo .demo-repo --quiet \
  --save-report report.json --save-transcript transcript.json

cairn verify --report report.json --transcript transcript.json --repo .demo-repo
```

Expected:

```text
PASS: report is grounded in the transcript
```

`--repo .demo-repo` adds structural git checks: the causal commit exists, it changed the named path, and the symbol occurs in that file at that commit. Without `--repo`, the transcript checks still run.

Exit codes are `0` pass, `1` rejected (for example a tampered quote), `2` invalid input. Full rules and a tamper walkthrough are in [EVIDENCE.md](EVIDENCE.md).

## 4. Try a live investigation

The demo is a scripted replay. To investigate a real failure with a model, configure a provider and point Cairn at a repository and a directory of telemetry.

Anthropic:

```bash
export CAIRN_PROVIDER=anthropic
export CAIRN_MODEL=claude-sonnet-4-5
export ANTHROPIC_API_KEY=sk-ant-...
```

Any OpenAI-compatible `POST /v1/chat/completions` endpoint (for example a local Ollama or vLLM server):

```bash
export CAIRN_PROVIDER=openai-compatible
export CAIRN_BASE_URL=http://127.0.0.1:11434/v1
export CAIRN_MODEL=your-model
export CAIRN_API_KEY=            # blank for local Ollama
```

Then run:

```bash
cairn triage --quiet --format markdown \
  --repo /path/to/your/repo \
  --memory-dir incidents \
  --source-dir /path/outside/the/repo/ci-logs \
  --save-report report.json --save-transcript transcript.json \
  "GitHub Actions workflow \`ci\` failed in job \`test (3.12)\` at step \`Run pytest -q\`. Investigate the likely cause and correlate it with recent changes."

cairn verify --report report.json --transcript transcript.json --repo /path/to/your/repo
```

What goes in `--source-dir` (the zero-dependency `files` connector):

| File | Contents |
|---|---|
| `logs.txt` or any `*.log` files | Plain-text logs; exposed to the agent only through `query_logs` |
| `deploys.json` or `deploys.jsonl` | Optional deploy events; exposed through `list_deploys` |
| `metrics.json` or `metrics/<name>.json`, `metrics/<name>.csv` | Optional metric series; exposed through `get_metric` |

Keep the telemetry directory outside the repository checkout so `read_file` cannot read it directly. In GitHub Actions, `${{ runner.temp }}/cairn-telemetry` is a good location.

Provider details, URL rules and cost controls are in [PROVIDERS.md](PROVIDERS.md).

## 5. Use it in GitHub Actions

There are two examples and two integration paths; details are in [GITHUB_ACTIONS.md](GITHUB_ACTIONS.md).

**REST integration (recommended, 0.3.0).** Copy [`examples/github-actions/investigate-failed-run.yml`](../examples/github-actions/investigate-failed-run.yml) into `.github/workflows/`. It is a separate `workflow_run` workflow with only `actions: read` and `contents: read`; it checks out the default branch (never untrusted PR head code), passes `GITHUB_TOKEN: ${{ github.token }}` to `cairn github investigate --event-path "$GITHUB_EVENT_PATH" --repo .`, writes the structured Markdown report to the job summary, uploads an artifact and propagates a non-zero status. Add one model secret (for example `ANTHROPIC_API_KEY`) or use `--deterministic` for collection and classification only. Manual equivalent:

```bash
export GITHUB_TOKEN=...
cairn github investigate --repository owner/repo --run-id RUN_ID --repo . --deterministic
cairn github investigate --repository owner/repo --run-id RUN_ID --repo . --save-report report.json
```

The REST collector also extracts structured `::error`/`##[error]` log annotations (bounded, scrubbed, file/line details) from failed job logs, collects bounded failed-step logs and run artifact metadata (names, sizes and timestamps only; archives are never downloaded) under the same `actions: read` permission, and fetches the workflow definition YAML at the head commit through the same `contents: read` permission; invalid workflow paths and oversized or failed fetches become explicit non-`ok` evidence or collection issues. Check-run annotations are not collected because that would require `checks: read`.

**Legacy CLI staging (0.2.0).** [`examples/github-actions/failed-workflow-triage.yml`](../examples/github-actions/failed-workflow-triage.yml) stages the failed job log with `gh run view <run-id> --log-failed` into `${{ runner.temp }}/cairn-telemetry`; `cairn triage --source-dir` then investigates the checked-out repository and `cairn verify` checks the saved report/transcript. Read its comments about checkout depth, dirty-workflow safety and fork pull requests.

Neither example is a GitHub App. Cairn performs GitHub API calls only in the REST path, using a token you provide; the legacy example relies on `gh` for log staging.

## 6. Optional: work from a clone

```bash
git clone https://github.com/mahekmee/triage-agent.git
cd triage-agent
python -m venv .venv
# macOS/Linux: source .venv/bin/activate
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python scripts/verify.py
```

`python scripts/verify.py` runs, offline: `ruff check .`, the full pytest suite with plugin autoload disabled, `python scripts/build_ui_data.py --check`, the legacy eval gate (`python evals/runner.py`, expected `PASSED 4/4 (100%)`) and the structured benchmark baseline (`cairn benchmark run`).

## Troubleshooting

| Symptom | Fix |
|---|---|
| `cairn: command not found` | Ensure your `pipx` or user `bin`/`Scripts` directory is on `PATH`, or run `python -m cairn.cli` from a clone. |
| `cairn demo` says the repository directory is not empty | Pass a new path to `--repo`, or omit `--repo` to use a temporary directory. |
| A live `cairn triage` run exits with a provider/configuration error | Set both `CAIRN_PROVIDER` and `CAIRN_MODEL`, and the matching key (`ANTHROPIC_API_KEY` or `CAIRN_API_KEY`). See [PROVIDERS.md](PROVIDERS.md). |
| `cairn verify` says a quote is not a verbatim substring | The report was edited or produced by something other than the transcript. Re-run the investigation; do not hand-edit evidence quotes. |
| `cairn github investigate` says no token or returns `missing`/`permission_denied`/`rate_limited` evidence | Export `GITHUB_TOKEN` (or `GH_TOKEN`) with `actions: read` and `contents: read`; check log retention (expired logs become `expired` evidence) and rate limits. The report lists these under missing information and collection issues. |
| `cairn benchmark run --live` refuses your provider | Live mode requires a configured live provider; the test-only mock and replay providers are refused so scripted output is never reported as live accuracy. Remove `--live` for the offline deterministic baseline. |
| Demo/evals fail in a CI-like environment | Set `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1` so ambient pytest plugins do not alter collection, or run `python scripts/verify.py` which does it for you. |

For the data-flow and privacy model, see [DATA.md](DATA.md). For the 60–90 second product demo script, see [DEMO.md](DEMO.md).
