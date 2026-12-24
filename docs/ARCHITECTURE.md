# Architecture

## Shape of a run

```text
                    task (alert text)
                           │
                           ▼
  load Settings ──► build Policy + ToolRegistry + Trace
                           │
                           ▼
      retrieve relevant incident notes (tokens + signature, recency decay)
                           │
                           ▼
  ┌──────────────────────────────────────────────────────────────┐
  │ loop                                                        │
  │   budget exhausted? ──yes──► budget_exhausted               │
  │   compact context if over budget (in-band notice)           │
  │   provider.complete(messages, visible tool specs)           │
  │      └─ CassetteMismatch ──► cassette_stale                 │
  │      └─ ProviderError (after retries) ──► provider_error    │
  │   tool_use ──► dispatch each call with timeout              │
  │      failures become ERROR/DENIED observations; loop again  │
  │   end_turn ──► parse IncidentReport schema                  │
  │      schema error ──► retry with validation feedback        │
  │      schema ok ──► verify_report against actual tool output │
  │         grounding error ──► retry with errors (max 2)       │
  │         ok ──► AgentResult(status="ok", report=...)         │
  └──────────────────────────────────────────────────────────────┘
```

Every terminal path returns an `AgentResult` with a status; model, tool or provider failures do not raise out of `run()`.

The loop is bounded on steps, tokens and dollars (`Budget`). Provider retries use exponential backoff with jitter and do not consume a step. Context compaction preserves the head and recent tail and inserts a notice telling the model that earlier tool output was summarized, so it does not silently repeat work.

## Grounding, in two stages

1. **Schema validation** (`output.py`): extracts a JSON object from prose or fences and validates it as `IncidentReport`.
2. **Transcript verification** (`verify.py`): checks every report claim against what tools actually returned in this run:
   - each `evidence[].source` was called successfully;
   - each `evidence[].quote` is a verbatim substring of that source's recorded output;
   - `causal_change.commit` is a 7–40 character hex SHA, is backed by at least one code-tool evidence item, and appears with its path (and symbol, when given) in code-tool output from this run;
   - commit SHAs cited in `root_cause` agree with `causal_change.commit`, if one is set;
   - `past_context` names an incident note that was supplied for this run.

Failures become a feedback message and trigger at most two output retries. Exhausted schema retries end in `invalid_output`; exhausted grounding retries end in `ungrounded`. Neither returns an unverified report.

## Why the seams are where they are

| Seam | Type | Why it matters |
|---|---|---|
| `Provider` | protocol | Swaps vendors without touching the loop; also enables deterministic scripted replay in tests and evals |
| `ToolSpec` | dataclass | The JSON schema and description the model sees; schema changes are prompt changes and are covered by cassette request hashes |
| `Policy` | dataclass | The only authority for tool allowlist, sandbox roots and command execution; it never reads model output |
| `IncidentReport` | pydantic model | The downstream contract; validated, not parsed loosely |
| `Trace` | append-only events | Records steps, token usage, latency, tool calls and cost for after-the-fact debugging |
| `memory` | Markdown files | Human-readable, diffable incident memory with explicit approval and revalidation |

## Tool dispatch and guardrails

```text
model requests ToolCall(name, arguments)
        │
        ▼
registry.dispatch_with_timeout
  ├─ unknown tool?             -> ERROR observation (ok=False)
  ├─ policy denies tool?       -> DENIED observation (ok=False)
  ├─ handler missing?          -> ERROR observation (ok=False)
  ├─ bad arguments (TypeError)?-> ERROR observation (ok=False)
  ├─ PermissionDenied?         -> DENIED observation (ok=False)
  ├─ other exception?          -> ERROR observation (ok=False)
  ├─ timeout?                  -> ERROR observation (ok=False)
  └─ success                   -> stringify -> head+tail truncate -> (ok=True)
```

- Tools are deny-by-default: only `Policy.allowed_tools` are advertised and dispatchable.
- `read_file` resolves paths with `Path.resolve()` and verifies containment in the configured repository root, blocking `..`, NUL and symlink escapes.
- `run_cmd` is disabled by default, requires `CAIRN_ALLOW_RUN_CMD=1`, validates argv length/types, uses an argv allowlist, runs without a shell, uses a scrubbed environment with `cwd` confined to the sandbox, bounds captured output and is not advertised when disabled.
- Code tools (`src/cairn/codeintel.py`) call git with an argv list, a scrubbed environment (literal pathspecs, no prompt, global/system config disabled, host `GIT_*` knobs dropped), a wall-clock timeout and bounded output/commit reads. They reject absolute/`..`/drive/UNC paths, validate commit SHAs and search patterns, and omit author identity.
- Tool failures are returned to the model as observations, never raised into the loop.
- Telemetry, memory notes, provider URLs/responses, cassettes and CLI inputs are size/time bounded and schema-validated; symlinked or oversized memory/index targets are refused. See `SECURITY.md` and `docs/AUDIT.md`.

GitHub Actions workflows are SHA-pinned; `.github/workflows/codeql.yml`, `.github/workflows/pages.yml` (static `ui/` deploy on `main`) and `.github/dependabot.yml` are configured under `.github/`.

## Telemetry fixtures

Telemetry (`logs`, `deploys`, `metrics`) comes from a `TelemetrySource`: either a JSON fixture (`--fixture`) or the zero-dependency `files` connector (`--source-dir`), a directory of `logs.txt`/`*.log`, `deploys.json|jsonl` and `metrics.json` or `metrics/<name>.json|csv`. Telemetry is intentionally kept **outside** the repository sandbox: the model reads it only through `query_logs`, `list_deploys` and `get_metric`, never through `read_file`. A missing or malformed source yields clear empty results instead of crashing.

## Incident memory

- Notes are Markdown with optional `---` frontmatter (`id`, `date`, `severity`, `approved_by`, `approved_at`, `report_sha256`, `signature`, causal commit/path/symbol). A derived `index.jsonl` mirrors signatures and metadata; Markdown stays canonical.
- The signature is extracted deterministically at write time from the report: metric names, failure class, service, causal path and symbol.
- Retrieval tokenizes the alert, note filename, non-signature frontmatter and body, adds signature overlap and mild date-based recency decay; requires a minimum score so one generic word cannot inject unrelated history; and injects only the top matches. `cairn memory --why` prints the score, matched terms and signature.
- Writes happen only through `cairn remember` / `memory.write_incident`, require a non-blank approver, require evidence, record the approval timestamp and canonical report SHA-256, and use exclusive create (`open("x")`) for `INC-NNN.md` so an existing note is never overwritten. `cairn forget INC-NNN` removes a note and refreshes the index.
- A blameless-language filter rejects explicit blame and identifying-person patterns; ordinary system phrases such as "caused by log rotation" pass.
- Stored causal changes are revalidated against the git repository on write and by `cairn memory --verify`. Commit existence, file readability at that commit, and symbol presence are checked.

## Record / replay

`RecordingProvider` wraps a live provider and records only successful responses. Each response is bound to a SHA-256 request hash covering messages (including tool outputs) and tool specs. `MockProvider.from_cassette(..., verify=True)` recomputes the hash at replay time and raises `CassetteMismatch`, which the loop maps to `cassette_stale` rather than retrying as a transient error. This catches stale prompt, memory, schema or telemetry state.

`--record` requires a live provider and immediately replays the saved cassette to verify the same status and step count. `--replay` uses the cassette offline. The committed eval cassettes are clearly marked scripted benchmarks; they are generated against the real demo-repo tools, not recorded from a live model.

## Static UI and data regeneration

`scripts/build_ui_data.py` is a deterministic generator (no wall-clock timestamps or temp paths) that builds the demo repo, replays `disk_full`, runs `verify_report` over one grounded and four tampered presets, writes/revalidates an approved memory note in a temporary directory, runs the benchmark scorecard and emits `ui/data.js`; `--check` verifies freshness in tests, CI and `scripts/verify.py`.

`ui/` is a static self-contained page with a strict CSP meta, no inline scripts/styles/handlers and no external requests. `ui/app.js` renders with `textContent`, including a generated competitive landscape benchmark compared with public AI SRE product claims; `ui/verifier.js` mirrors `src/cairn/verify.py` for the demo workbench and is checked against the Python verifier on every preset by `tests/test_ui.py`. Python remains the enforcement point. `.github/workflows/pages.yml` deploys `ui/` from `main`; `docs/AUDIT.md` records the UI design, competitive sources, browser checks and verification log.

## Demo repository and evals

`fixtures/demo_repo/build.py` creates a deterministic multi-file git repository with fixed content, author/committer dates and LF bytes; it returns the SHAs of three planted regressions (`bad_deploy`, `slow_query`, `disk_full`). Telemetry fixtures in `fixtures/telemetry/` correspond to those regressions, and `fixtures/memory/` holds the isolated incident note used during evals.

`evals/runner.py` builds the repository once per run, executes each cassette in isolation, and scores required keywords, exact planted commit/path/symbol, and code-tool evidence. Any failure or stale cassette fails the gate.

## Invariants worth preserving

1. `run()` returns; it does not raise for model, tool or provider problems.
2. A tool call cannot exceed its timeout.
3. Total spend is bounded by `Budget.max_cost_usd`; steps and tokens are bounded separately.
4. A retried provider call does not consume a step.
5. Model output that is acted upon is schema-validated and grounding-verified.
6. The model is told when context was compacted.
7. Deny-by-default: absence from `allowed_tools` means a tool cannot run.
8. No claim without a quote, no memory without a grounded report, no causal claim without a change.

Each invariant has tests under `tests/`. If you change one, change its test and explain why in the commit body.

## Extending

- **New tool**: add a `ToolSpec` and handler in `tools.py`, include it in `ALL_SPECS`, add it to `DEFAULT_TOOLS` if safe, and test success and failure paths.
- **New provider**: implement `complete()` in `providers.py`, keep vendor imports lazy, and wire it into `build_provider`.
- **New incident scenario**: plant a commit in `fixtures/demo_repo/build.py`, add telemetry in `fixtures/telemetry/`, regenerate cassettes with `scripts/build_cassettes.py`, and add a case to `DATASET` in `evals/runner.py`.
- **New terminal status**: add it to `Status` in `loop.py`, handle it in `cli.py`, and add a test.

## Deliberate non-goals

- **No remediation.** The agent suggests an action; a human decides.
- **No agent framework.** The whole harness is readable in one sitting.
- **No database or vector store.** State is files on disk.
- **No streaming.** It adds surface area without changing the core safety and grounding lessons.
