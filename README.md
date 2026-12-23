# Cairn

> **Grounded incident investigation for git-backed services.** Cairn reads one alert, investigates with read-only telemetry and git tools, and reports the incident with verbatim evidence — including the commit, file and symbol that caused it when a code change is implicated.

[![CI](https://github.com/mahekmee/triage-agent/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/mahekmee/triage-agent/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![License](https://img.shields.io/badge/license-MIT-green)
![Tests](https://img.shields.io/badge/tests-140%20passing-brightgreen)
![Evals](https://img.shields.io/badge/evals-3%2F3-success)

> **Core invariant:** no claim without a quote, no memory without a grounded report, no causal claim without a change.

Cairn is a small, dependency-light harness for a 20–30 person engineering team that wants an agent it can audit. Every evidence item must quote an exact substring from a tool that actually ran. Every `causal_change` must name a real commit/path/symbol returned by a code tool and be backed by code-tool evidence. Every remembered incident must come from a grounded report, carry an explicit human approver, and be revalidated against the repository.

The package is `cairn-agent` (module `cairn`, console script `cairn`). The repository is still hosted at [github.com/mahekmee/triage-agent](https://github.com/mahekmee/triage-agent); rename the project URL when the repository itself is renamed.

---

## What it does

Given an alert string, Cairn:

1. **Retrieves relevant incident memory** — ranks Markdown notes in the memory directory by token overlap plus a deterministic signature (metrics, failure class, service, path, symbol) with mild recency decay; only notes above the threshold are supplied.
2. **Investigates with read-only tools** — telemetry (`query_logs`, `list_deploys`, `get_metric`) from a JSON fixture or the zero-dependency `files` connector (`--source-dir`), and repository tools (`read_file`, `search_code`, `recent_changes`, `show_change`, `pickaxe`, `blame`).
3. **Runs under hard bounds** — step, token and dollar budgets; per-tool timeouts; truncated tool output; provider retries with backoff; context compaction with an in-band notice.
4. **Validates the report twice** — first against the `IncidentReport` schema, then against the transcript with the grounding verifier.
5. **Renders a reviewable report** — JSON for machines or Markdown for chat/review. It proposes an action and never executes remediation.
6. **Remembers only with approval** — `cairn remember --approved-by <person>` revalidates the stored causal change against git, refuses overwrites, rejects explicit blame language, and records the approver, UTC approval timestamp, SHA-256 of the exact report, and retrieval signature.

The grounding contract in one line:

```text
alert -> investigate -> schema-validated report -> transcript verifier -> human approval -> memory
```

---

## Quickstart

Requires **Python 3.11+**, **git** on `PATH`, and a POSIX or Windows shell. Runtime dependencies are only `pydantic` (plus `anthropic` if you choose the Anthropic adapter).

### Install from a clone

Windows (PowerShell):

```powershell
git clone https://github.com/mahekmee/triage-agent.git
cd triage-agent
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
```

macOS / Linux:

```bash
git clone https://github.com/mahekmee/triage-agent.git
cd triage-agent
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
```

Add the optional Anthropic SDK with `pip install -e ".[dev,anthropic]"`. The OpenAI-compatible adapter uses the standard library's `urllib`, so it needs no extra package.

### Verify the checkout

```bash
ruff check .
pytest -q
python evals/runner.py
python scripts/verify.py   # runs the same three checks offline
```

`python scripts/verify.py --venv` (or `make verify-venv`) runs the checks inside a temporary isolated virtualenv with an editable install (this needs access to a package index for build/dev dependencies); `make verify` runs them in the current environment. `verify.py` disables pytest plugin autoload and clears `CAIRN_*` variables so an ambient setup cannot change the result.

Expected shape of the eval gate (counts are deterministic; wall time varies):

```text
case         status             pass  steps tok in/out  cost     wall_ms  missing
----------------------------------------------------------------------------------------
bad_deploy   ok                 True  6     700/180     $0.0000  247.0    -
slow_query   ok                 True  6     700/180     $0.0000  247.6    -
disk_full    ok                 True  6     700/180     $0.0000  213.3    -
----------------------------------------------------------------------------------------
steps p50=6 p95=6  tokens=2100/540  cost=$0.0000  wall_ms=707.9  memory=3/3
PASSED 3/3  (100%)
```

The evals run deterministic **scripted benchmark** cassettes against a freshly built demo repository. They are not recordings of a live language model; see [Benchmark honesty](#benchmark-and-evals).

---

## Try an investigation offline

`--replay` needs no model, API key or network. Build the deterministic demo repository and replay the `disk_full` case:

```bash
python -c "from pathlib import Path; from fixtures.demo_repo.build import build_demo_repo; build_demo_repo(Path('.demo-repo'))"

cairn triage --replay evals/cassettes/disk_full.json \
  --repo .demo-repo \
  --fixture fixtures/telemetry/disk_full.json \
  --memory-dir fixtures/memory \
  --format markdown \
  "Alert: ingest halted with write failures at 02:16. Investigate."
```

(With `make`, `make demo` builds `.demo-repo` and runs the same replay.)

`--quiet --format markdown` prints only the report on stdout:

```markdown
🚨 **INCIDENT REPORT**
**Severity:** SEV2
**Confidence:** 90.0%

**Summary**
Ingest halted at 02:16 after /data reached 99.6% and segment writes failed.

**Root Cause**
Commit 4fd97a5 (Move ingest logs under the data volume) moved LOG_DIR to /data/ingest/logs without updating ops/logrotate.conf, so old logs accumulated on /data until disk_pct reached 99.6% and ingest writes failed.

**Causal Change**
- Commit: `4fd97a5d6db7508393d68da8b9da757e7249acf5`
- File: `src/ingest/config.py`
- Symbol: `LOG_DIR`
- What changed: LOG_DIR moved under /data without updating the logrotate path.

**Past Context**
incident-2026-11-03-disk_full.md: the prior disk-full was caused by log rotation not covering the service's log path.

**Evidence**
- ingest segment write failed with no space left on device (source: query_logs)
  > 2026-10-17T02:16:05Z ERROR failed to write /data/segments/000123.seg: no space left on device
- disk_pct climbed from 88.0 to 99.6 (source: get_metric)
  > 02:18  99.6
- LOG_DIR moved from /var/log/ingest to /data/ingest/logs (source: show_change, ref: src/ingest/config.py:6)
  > +LOG_DIR = "/data/ingest/logs"

**Proposed Action**
Roll back commit 4fd97a5 or update ops/logrotate.conf to cover /data/ingest/logs, then clear the accumulated archives.

*Waiting for human review and approval before executing.*
```

This output is validated by the grounding verifier before it is printed.

### Use a live model

There is no implicit mock or canned report. `cairn triage` needs either a configured live provider or `--replay`.

Anthropic:

```bash
export CAIRN_PROVIDER=anthropic
export CAIRN_MODEL=claude-sonnet-4-5
export ANTHROPIC_API_KEY=sk-ant-...
cairn triage --repo .demo-repo --fixture fixtures/telemetry/disk_full.json \
  --memory-dir fixtures/memory "Alert: ingest halted at 02:16. Investigate."
```

Any OpenAI-compatible `POST /v1/chat/completions` endpoint (Ollama, vLLM, LM Studio, OmniRoute, OpenRouter, …):

```bash
export CAIRN_PROVIDER=openai-compatible
export CAIRN_BASE_URL=http://127.0.0.1:11434/v1
export CAIRN_MODEL=your-model
export CAIRN_API_KEY=          # blank for local Ollama
cairn triage --repo .demo-repo --fixture fixtures/telemetry/disk_full.json \
  --memory-dir fixtures/memory "Alert: ingest halted at 02:16. Investigate."
```

Record a live run and immediately verify that the cassette replays with the same status and step count:

```bash
cairn triage --record /tmp/disk_full.json --repo .demo-repo \
  --fixture fixtures/telemetry/disk_full.json --memory-dir fixtures/memory \
  "Alert: ingest halted at 02:16. Investigate."
```

`--record` refuses to run under the test-only `mock` provider. It saves only successful model responses and binds every response to a SHA-256 hash of the exact request that produced it. `--replay` recomputes that hash and reports `cassette_stale` if the system prompt, memory retrieval, tool schemas or tool output changed.

---

## CLI reference

```text
cairn triage <alert...> [options]     investigate one alert
cairn remember --report FILE ...      write an approved incident note
cairn memory [query...] [--verify] [--why]  list, search or revalidate notes
cairn forget <INC-NNN>                delete one incident note
cairn bench                           run the benchmark / eval gate
```

`cairn "<alert>"` is a convenience alias for `cairn triage "<alert>"`.

### `cairn triage`

```text
cairn triage "Alert: ..." [--repo PATH] [--fixture PATH | --source-dir PATH]
                           [--memory-dir PATH] [--format json|markdown] [--quiet]
                           [--replay PATH | --record PATH]
```

- Default output is the trace, a summary and the report as JSON.
- `--format markdown` renders the report for chat or review.
- `--quiet` suppresses trace/banners; it defaults to Markdown, prints only the report on stdout, and sends diagnostics to stderr. Explicit `--format json` gives pure JSON.
- `--fixture PATH` loads one JSON telemetry fixture (`logs`, `deploys`, `metrics`).
- `--source-dir PATH` uses the `files` connector instead: a directory containing `logs.txt` and/or `*.log`, `deploys.json` (list or `{"deploys": [...]}`) or `deploys.jsonl`, and `metrics.json` or `metrics/<name>.json|.csv`. Missing or malformed files yield clear empty results rather than a crash.
- `--replay PATH` runs from a verifiable cassette (no model or network).
- `--record PATH` runs a live provider, saves a cassette, and verifies its replay.
- Exit code is `0` only when the run reaches status `ok` (and, for `--record`, verification succeeds).

### `cairn remember`

```text
cairn remember --report PATH|- --approved-by NAME [--resolution TEXT]
               [--repo PATH] [--memory-dir PATH]
```

- Requires a schema-valid `IncidentReport` JSON file (or `-` for stdin) and an explicit non-blank `--approved-by`.
- Rejects ungrounded reports (no evidence), reports with an unverifiable `causal_change`, blameful or identifying language, and never overwrites an existing `INC-NNN.md`.
- Writes a new `INC-NNN.md` into the memory directory (default `incidents/`) and prints its path.

### `cairn memory`

```text
cairn memory [query...] [--verify] [--why] [--repo PATH] [--memory-dir PATH]
cairn forget <INC-NNN> [--memory-dir PATH]
```

- With no query, lists every note in the memory directory. With a query, shows retrieval matches using the same scoring as triage.
- `--why` prints the retrieval score, matched terms and the stored signature (or just the signature when listing all notes).
- `--verify` checks each stored causal change against `--repo`: the commit must exist, the recorded path must exist at that commit, and the symbol must appear in that file. A stale record makes the command exit `1` and prints `verify: STALE`.
- `forget INC-001` deletes one note after validating the `INC-NNN` id (it accepts `INC-001` or `INC-001.md`) and refreshes the derived `index.jsonl`. Unknown ids exit `1`.

### `cairn bench`

Runs the repo-local benchmark in `evals/runner.py` and exits non-zero if any case regresses. It needs a source checkout (the benchmark fixtures and demo-repo builder are not packaged in the wheel). The scorecard prints per-case status, step count, input/output tokens, cost and wall time, plus step p50/p95, total tokens/cost and the memory-precision count.

---

## Code intelligence

Code tools are read-only helpers over a local git repository. They invoke git with an argv list (never a shell), literal pathspecs, a wall-clock timeout, bounded output and relative-path validation. Author names/emails are deliberately not returned, keeping records system-focused.

| Tool | Purpose |
|---|---|
| `query_logs` | Search telemetry log lines by level and/or substring, newest first |
| `list_deploys` | List recent deploys with timestamp, version and commit |
| `get_metric` | Fetch a named time series (`disk_pct`, `error_rate_pct`, `db_connections`, …) |
| `read_file` | Read a text file inside the repository sandbox |
| `search_code` | `git grep` tracked files at HEAD for a regex |
| `recent_changes` | Recent commits with hash, date, subject and changed files; filter by paths/date |
| `show_change` | One commit's metadata and unified diff (optionally one path) |
| `pickaxe` | `git log -S` to find commits that changed occurrences of a literal string |
| `blame` | Commit, date, summary and code for one line (no author identity) |
| `run_cmd` | Disabled by default; requires `CAIRN_ALLOW_RUN_CMD=1` plus an argv allowlist |

Telemetry is loaded by the telemetry tools only, from either a JSON fixture (`--fixture`) or the zero-dependency `files` directory connector (`--source-dir`). Production files live outside the repository sandbox so `read_file` cannot read an incident's answer key. Path resolution uses `Path.resolve()` and containment checks rather than string prefixes, blocking `..` traversal and symlink-style sibling escapes.

---

## The grounding contract

Schema validation proves a report is well-formed. The verifier in `src/cairn/verify.py` proves it is faithful to the transcript:

1. Every `evidence[].source` is the exact name of a tool that was called **successfully** during this run.
2. Every `evidence[].quote` is a verbatim substring of that tool's recorded result (case and whitespace preserved; no paraphrase).
3. If `causal_change` is set:
   - `commit` is a 7–40 character hex SHA;
   - at least one evidence item cites a code tool;
   - the commit (and path, when supplied) appears in a code-tool result actually returned this run;
   - the symbol, when supplied, appears in that output for the matching commit;
   - any commit SHA cited in `root_cause` must match `causal_change.commit`.
4. If `past_context` is set, it must name an incident note that was supplied to the model for this run.

Schema or grounding errors are fed back to the model as a retry message. The loop retries at most twice and then ends with a first-class terminal status rather than accepting a plausible-sounding but unproven report.

Terminal statuses: `ok`, `invalid_output`, `ungrounded`, `budget_exhausted`, `provider_error`, `cassette_stale`.

---

## Incident memory

Memory is plain Markdown with optional `---` frontmatter, so it is human-readable, diffable and git-friendly. There is no vector database or embedding service.

- **Retrieval** scores notes by shared tokens across filename, frontmatter and body, plus a deterministic signature extracted at write time (metrics, failure class, service, path, symbol), with mild recency decay when a date is present. A minimum threshold keeps a single generic word from pulling an unrelated incident into every prompt. Only the top few matches are injected; no match means no memory section. `cairn memory <query> --why` prints the score, matched terms and signature.
- **Writing** goes through `cairn remember` only. The note is created exclusively as `INC-NNN.md` (never overwriting an existing file), records the approver, UTC approval timestamp, canonical SHA-256 of the exact approved report, retrieval signature, causal commit/path/symbol and verbatim evidence quotes, and rejects blameful or identifying language. This filter is a guardrail, not a replacement for human review. A derived `index.jsonl` holds signatures/metadata; the Markdown notes remain the source of truth.
- **Correction** is `cairn forget INC-NNN`, which validates the id, deletes the note and refreshes the index.
- **Revalidation** checks stored commits against the repository during `remember` and again during `cairn memory --verify`. A note whose commit disappears or whose recorded symbol/path no longer matches is reported as stale.

The repository includes one example note in [`incidents/`](incidents/); the isolated fixture copy used by tests and evals lives in [`fixtures/memory/`](fixtures/memory/).

---

## Benchmark and evals

The bundled eval has three cases, each backed by a real deterministic git repository built by `fixtures/demo_repo/build.py` with fixed content, author/committer dates and LF bytes so commit SHAs are stable:

| Case | Planted change | Expected localization |
|---|---|---|
| `bad_deploy` | `RetryPolicy.should_retry` always returns `True` | `src/payments/client.py` / `should_retry` |
| `slow_query` | `pending_orders` switches to `SELECT *` + `fetchall()` | `src/orders/repository.py` / `pending_orders` |
| `disk_full` | `LOG_DIR` moves under `/data` without updating logrotate | `src/ingest/config.py` / `LOG_DIR` |

For each case the scorer checks status `ok`, required keywords in the explanation, exact planted commit/path/symbol, and at least one code-tool evidence item. It also records the memory decision: `disk_full` must cite its supplied prior note, while `bad_deploy` and `slow_query` must leave `past_context` null (memory precision). The scorecard totals steps p50/p95, input/output tokens, cost and wall time. The gate requires 3/3.

**Scope note:** this is a 3-case deterministic benchmark, not a 30+ case live-model evaluation. The scorecard fields and the memory-precision dimension are real, but the dataset is intentionally small; use `--record` and add cases to extend it before making broad accuracy claims.

**Honesty note:** the committed cassettes in `evals/cassettes/` are **deterministic scripted benchmarks, not live-model recordings**. `scripts/build_cassettes.py` generates them by driving scripted tool calls against the real demo-repo tools and asserting every quote exists before recording. Their metadata says so explicitly. They still carry request hashes, so prompt, tool-schema, telemetry or memory drift shows up as `cassette_stale` instead of silently passing. The Anthropic and OpenAI-compatible adapters are covered by unit tests for wire conversion and connection failures; CI makes no live model calls, and an offline test blocks socket connections while running the eval gate and replay path. Use `--record` to capture and verify live-model runs to extend the benchmark.

Regenerate the scripted cassettes after changing prompts, tool schemas, telemetry or memory inputs that affect requests:

```bash
python scripts/build_cassettes.py
```

---

## Configuration

All settings come from process environment variables. `.env.example` documents them, but Cairn does **not** auto-load a `.env` file; export variables in your shell.

| Variable | Default | Meaning |
|---|---|---|
| `CAIRN_PROVIDER` | unset | `anthropic` or `openai-compatible`; required for live `triage` |
| `CAIRN_MODEL` | unset (`claude-sonnet-4-5` for `anthropic`) | Model id; also drives pricing lookup |
| `CAIRN_BASE_URL` | `http://127.0.0.1:11434/v1` | Endpoint for `openai-compatible` |
| `CAIRN_API_KEY` | unset | Bearer key for `openai-compatible` (blank for local Ollama) |
| `ANTHROPIC_API_KEY` | unset | Required for `anthropic` |
| `CAIRN_REPO` | `.` | Git repository under investigation; sandbox root for `read_file` and code tools |
| `CAIRN_FIXTURE` | unset | Telemetry JSON fixture path for this incident (keep outside the repo sandbox) |
| `CAIRN_SOURCE_DIR` | unset | Files connector directory (`logs.txt`/`*.log`, `deploys.json\|jsonl`, `metrics.json`/`metrics/*`); takes precedence over `CAIRN_FIXTURE` |
| `CAIRN_MEMORY_DIR` | `incidents` | Incident memory directory |
| `CAIRN_ALLOWED_TOOLS` | all nine non-dangerous tools | Comma-separated tool allowlist |
| `CAIRN_ALLOW_RUN_CMD` | `0` | Enables the disabled-by-default `run_cmd` tool |
| `CAIRN_MAX_STEPS` | `25` | Hard model-call step ceiling |
| `CAIRN_MAX_COST_USD` | `1.0` | Hard spend ceiling |
| `CAIRN_TOOL_TIMEOUT_S` | `10.0` | Default per-tool wall clock (seconds) |
| `CAIRN_PRICE_INPUT_PER_M` | model pricing | Override USD per 1M input tokens for unlisted/self-hosted models |
| `CAIRN_PRICE_OUTPUT_PER_M` | model pricing | Override USD per 1M output tokens |

Unknown models are priced at zero unless overridden, so the step and token budgets still bound the run. The `mock` provider is test-only and never selected implicitly by the CLI.

---

## Agent and CI integration

Distribution files live at the repository root so agents and CI can adopt Cairn without a human reading the whole README:

- [`llms.txt`](llms.txt) — compact machine-readable index of the project, invariant, commands and docs.
- [`SKILL.md`](SKILL.md) — skill instructions for coding agents that want to install, replay or operate Cairn safely.
- [`examples/github-actions/incident-triage.yml`](examples/github-actions/incident-triage.yml) — example workflow that runs `cairn triage` when an issue is labelled `incident` and comments the grounded report (with `fetch-depth: 0` for git history and an explicit staging step for telemetry).

The example workflow is documentation, not exercised by CI; it needs a live provider secret, a telemetry source staged outside the checkout, and `issues: write` permission on your repository.

---

## Security and scope

- **Read-only by construction.** Cairn proposes `suggested_fix`; it does not execute remediation. `run_cmd` is off by default and gated by a feature flag plus argv allowlist.
- **Prompt injection remains in scope.** Logs, diffs and repository files are untrusted data. Output truncation, grounding verification and the absence of remediation limit blast radius, but a real-world deployment should still treat tool output as potentially adversarial.
- **Provider data flow.** A live run sends the alert, retrieved memory, tool schemas and tool results to your configured model provider. Local OpenAI-compatible endpoints keep that traffic local. Traces and cassettes can contain tool output; treat them as potentially sensitive and redact before sharing.
- **No live-model verification in this repository's CI.** The default checks are offline. See [SECURITY.md](SECURITY.md) for the security policy and [CONTRIBUTING.md](CONTRIBUTING.md) for development rules.

---

## Project layout

```text
src/cairn/
  cli.py           triage / remember / memory / forget / bench verbs
  loop.py          bounded agent loop, retries, verification integration
  verify.py        transcript grounding verifier
  output.py        IncidentReport schema + parsing
  tools.py         tool schemas, guarded dispatch, truncation
  codeintel.py     read-only git helpers (search, log, show, pickaxe, blame)
  guardrails.py    policy, sandboxing, budget accounting
  memory.py        signature retrieval, approved writes, approval record, forget, revalidation
  telemetry.py     fixture + files telemetry sources kept outside the repo sandbox
  providers.py     mock/replay/record, Anthropic, OpenAI-compatible adapters
  context.py       deterministic context compaction
  tracing.py       trace events, summary, JSON dump
fixtures/
  demo_repo/       deterministic git repository builder + planted regressions
  telemetry/       incident telemetry fixtures
  memory/          isolated memory fixture for evals
evals/             dataset, scorer, scorecard, gate, scripted cassettes
scripts/           cassette regeneration + verify.py reproducible checks
examples/          example GitHub Actions incident-triage workflow
llms.txt           machine-readable project index
SKILL.md           coding-agent skill instructions
tests/             unit, behavioral, CLI and offline tests
incidents/         default incident memory directory (one example note)
docs/              architecture deep-dive
```

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for run flow, seams and invariants, [`SECURITY.md`](SECURITY.md) for the threat model, [`CONTRIBUTING.md`](CONTRIBUTING.md) for the change workflow, and [`CHANGELOG.md`](CHANGELOG.md) for release history.

## License

MIT — see [LICENSE](LICENSE).
