---
name: cairn
description: Grounded incident investigation with read-only telemetry and git tools. Use when investigating an alert, naming the commit/file/symbol behind a regression, or recording an approved incident note.
---

# Cairn

Cairn investigates one alert using read-only telemetry and git tools, then emits a schema-validated report whose evidence quotes are verified as exact substrings of tool output. It never runs remediation.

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

No model or API key is needed to replay the deterministic disk-full demo:

```bash
python -c "from pathlib import Path; from fixtures.demo_repo.build import build_demo_repo; build_demo_repo(Path('.demo-repo'))"
cairn triage --replay evals/cassettes/disk_full.json \
  --repo .demo-repo \
  --fixture fixtures/telemetry/disk_full.json \
  --memory-dir fixtures/memory \
  --format markdown \
  "Alert: ingest halted with write failures at 02:16. Investigate."
```

Use `--quiet` to print only the report. Add `--save-report report.json --save-transcript transcript.json` to keep both sides of verification, then re-check them offline later or in CI with `cairn verify --report report.json --transcript transcript.json --repo .demo-repo` (`--format json` for machine output; exit `0` pass, `1` rejected, `2` bad input). `--repo` adds structural git checks: commit exists, path changed by it, symbol present at that commit. Verify the checkout with `python scripts/verify.py` (or `make verify`), which runs lint, tests, the generated-UI-data freshness check and the eval gate offline. Node.js is optional locally for the browser-verifier parity test in `tests/test_ui.py`; CI runs it.

## Static UI and security

`ui/index.html` is a static demo built from the real replay: a home-screen competitive benchmark strip (proof cards, proof reel, peer systems, stated gaps), a two-row stack marquee with a pause control, a live browser mirror of the grounding verifier (grounded plus four tampered presets, editable fields), highlighted evidence excerpts, the benchmark scorecard, a sourced competitive matrix with a six-capability bar chart, an approved/stale memory ledger, an interactive verify/replay/memory showcase card and a full-bleed closing CTA. `ui/privacy.html` is a standalone privacy and security page linked from the nav, security section and footer. Regenerate with `python scripts/build_ui_data.py` and check with `--check`. Both pages make no external requests, set no cookies or storage and ship a strict CSP.

- `git` subprocesses use a scrubbed environment, literal pathspecs, a timeout and bounded output; `read_file`, telemetry, memory and provider responses are size-bounded; path, symlink, NUL and drive/UNC escapes are refused.
- Non-loopback provider endpoints must use HTTPS (or explicitly `CAIRN_ALLOW_INSECURE_HTTP=1`); redirects are refused; cassettes are schema-validated and size-capped.
- See `SECURITY.md` for the full threat model and `docs/AUDIT.md` for the release audit, hardening table and plan matrix.

## Use on a real alert

Set a provider, point at a git repository and a telemetry source, then run triage:

```bash
export CAIRN_PROVIDER=openai-compatible   # or anthropic
export CAIRN_BASE_URL=http://127.0.0.1:11434/v1
export CAIRN_MODEL=your-model
export CAIRN_API_KEY=                     # blank for local Ollama

cairn triage --repo . --fixture /outside/repo/alert.json \
  --memory-dir incidents "Alert: checkout error rate spiked to 35% at 14:05."
```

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
- Memory writes require explicit approval and reject blameful or identifying language.
- Do not bypass `verify.py` or the memory write path when automating Cairn.

## Reference

- `README.md`: full CLI, configuration and security notes
- `docs/ARCHITECTURE.md`: run flow and seams
- `docs/AUDIT.md`: release audit, security hardening table and verification log
- `ui/index.html`: static demo workbench, scorecard, showcase and closing CTA (no network)
- `ui/privacy.html`: standalone privacy and security page (no cookies, storage or network)
- `evals/runner.py`: deterministic benchmark scorecard and eval gate
