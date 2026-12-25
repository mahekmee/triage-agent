---
name: cairn
description: AI-powered CI failure investigator for developers and platform engineers using GitHub Actions. Use when investigating a failed CI workflow or job, naming the commit/file/symbol behind a failure, verifying the evidence behind a report, or recording an approved incident note.
---

# Cairn

Cairn is an AI-powered CI failure investigator for developers and platform engineers using GitHub Actions. It investigates one failed workflow (or alert) with read-only logs, recent commits, changed files, test output and git tools, then emits a schema-validated report whose evidence quotes are verified as exact substrings of tool output. It never edits files, opens pull requests or runs remediation. It is not a GitHub App and makes no GitHub API calls.

Invariant: **no claim without a quote, no memory without a grounded report, no causal claim without a change.**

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

Use `--quiet` to print only the report. Add `--save-report report.json --save-transcript transcript.json` to keep both sides of verification, then re-check them offline later or in CI with `cairn verify --report report.json --transcript transcript.json --repo .demo-repo` (`--format json` for machine output; exit `0` pass, `1` rejected, `2` bad input). `--repo` adds structural git checks: commit exists, path changed by it, symbol present at that commit. Verify the checkout with `python scripts/verify.py` (or `make verify`), which runs lint, tests, the generated-UI-data freshness check and the eval gate offline. Node.js is optional locally for the browser-verifier parity test in `tests/test_ui.py`; CI runs it.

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

In GitHub Actions, stage the failed job log with `gh run view <run-id> --log-failed > "$RUNNER_TEMP/cairn-telemetry/logs.txt"` and pass `--source-dir "$RUNNER_TEMP/cairn-telemetry"`; see `examples/github-actions/failed-workflow-triage.yml` and `docs/QUICKSTART.md`. Cairn is not a GitHub App and uses no GitHub API from inside the CLI.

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

- Tools are read-only. `run_cmd` is disabled unless `CAIRN_ALLOW_RUN_CMD=1` and uses an argv allowlist.
- Reports require exact quotes from tools that ran in this session; ungrounded reports fail with status `ungrounded`.
- Reports may state structured `uncertainties` (optional, up to 10 short items); they are rendered before the proposed action and are not proof of completeness.
- Memory writes require explicit approval and reject blameful or identifying language.
- Do not bypass `verify.py` or the memory write path when automating Cairn.

## Reference

- `README.md`: full CLI, configuration and security notes, plus the CI quick start and example report
- `docs/QUICKSTART.md`: install, offline sample, live investigation, GitHub Actions
- `docs/DEMO.md`: 60–90 second demo script and truthfulness notes
- `docs/EVIDENCE.md`: verifier rules and limits
- `docs/PROVIDERS.md`: live providers, URL rules and budgets
- `docs/DATA.md`: what is read, sent and stored
- `docs/ARCHITECTURE.md`: run flow and seams
- `docs/AUDIT.md`: release audit, security hardening table and verification log
- `ui/index.html`: static demo with the generation journey, demo GIF, verifier workbench, scorecard and showcase (no network)
- `ui/privacy.html`: standalone privacy and security page (no cookies, storage or network)
- `evals/runner.py`: deterministic benchmark scorecard and eval gate
