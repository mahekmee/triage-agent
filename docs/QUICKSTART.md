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

By default you see the demo header, a trace, `RESULT: ok`, `GROUNDING: verified`, and the Markdown report (shown verbatim in the [README](../README.md#example-report)).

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

Cairn is not a GitHub App and has no native GitHub API integration. You wire it up as ordinary read-only CLI steps in a workflow triggered by `workflow_run`. The failed job log is staged with `gh run view <run-id> --log-failed`; Cairn then investigates the checked-out repository with `--source-dir`.

Copy [`examples/github-actions/failed-workflow-triage.yml`](../examples/github-actions/failed-workflow-triage.yml) into your repository, add the model secret, and read the comments about checkout depth, dirty-workflow safety and fork pull requests.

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

`python scripts/verify.py` runs, offline: `ruff check .`, the full pytest suite with plugin autoload disabled, `python scripts/build_ui_data.py --check`, and the eval gate (`python evals/runner.py`, expected `PASSED 4/4 (100%)`).

## Troubleshooting

| Symptom | Fix |
|---|---|
| `cairn: command not found` | Ensure your `pipx` or user `bin`/`Scripts` directory is on `PATH`, or run `python -m cairn.cli` from a clone. |
| `cairn demo` says the repository directory is not empty | Pass a new path to `--repo`, or omit `--repo` to use a temporary directory. |
| A live `cairn triage` run exits with a provider/configuration error | Set both `CAIRN_PROVIDER` and `CAIRN_MODEL`, and the matching key (`ANTHROPIC_API_KEY` or `CAIRN_API_KEY`). See [PROVIDERS.md](PROVIDERS.md). |
| `cairn verify` says a quote is not a verbatim substring | The report was edited or produced by something other than the transcript. Re-run the investigation; do not hand-edit evidence quotes. |
| Demo/evals fail in a CI-like environment | Set `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1` so ambient pytest plugins do not alter collection, or run `python scripts/verify.py` which does it for you. |

For the data-flow and privacy model, see [DATA.md](DATA.md). For the 60–90 second product demo script, see [DEMO.md](DEMO.md).
