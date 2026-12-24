# Changelog

All notable changes are documented here.
Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
versioning: [SemVer](https://semver.org/).

## [Unreleased]

### Added

- **`files` telemetry connector** (`--source-dir` / `CAIRN_SOURCE_DIR`) — zero-dependency directory source for `logs.txt`/`*.log`, `deploys.json|jsonl` and `metrics.json` or `metrics/<name>.json|csv`, behind the same `TelemetrySource` protocol as the JSON fixture. Tool names and schemas are unchanged.
- **Memory signatures and explainable retrieval** — `cairn remember` extracts a deterministic signature (metrics, failure class, service, path, symbol) into frontmatter, writes a derived `index.jsonl`, applies mild recency decay, and `cairn memory --why` prints score, matched terms and signature.
- **Approval record** — remembered notes now include `approved_at` (UTC timestamp) and `report_sha256` (canonical hash of the approved report) alongside `approved_by`.
- **`cairn forget <id>`** — removes a wrong incident note safely (validated `INC-NNN` id, no path traversal) and refreshes `index.jsonl`.
- **Benchmark scorecard** — eval output now reports per-case tokens, cost and wall time, plus totals, step p50/p95 and a memory-precision dimension (expected citation vs distractor must be `null`).
- **Reproducible checks** — `scripts/verify.py` (`make verify`, `make verify-venv`), CI matrix on Python 3.11/3.12, and offline tests that block socket connections while running the eval gate and replay path.
- **Distribution docs** — root `llms.txt`, `SKILL.md` for coding agents, and `examples/github-actions/incident-triage.yml` showing triage on `incident`-labelled issues with a grounded comment.
- **Static UI** - self-contained page in `ui/` with a live browser mirror of the verifier over real replay outputs, an evidence-highlight strip, benchmark scorecard, a sourced competitive benchmark (hosted AI SRE platforms vs the open-source HolmesGPT agent, with Cairn's limits stated and proof counts derived from the generated runs), approved/stale memory ledger, a why/flow section, and an original local monochrome landscape backdrop with a frosted-glass dark editorial layout; `scripts/build_ui_data.py` deterministically generates `ui/data.js` (`--check` in tests, CI and `scripts/verify.py`), with strict CSP and no external requests. `docs/AUDIT.md` documents the release audit, competitive sources, hardening and verification log.
- **Supply-chain workflows** — CI actions pinned to commit SHAs, `.github/workflows/codeql.yml`, `.github/workflows/pages.yml` and `.github/dependabot.yml`; `tests/test_ui.py` checks data freshness, CSP/self-containment, verifier parity with Node and script syntax.

### Security

- **Defense hardening** — git helpers run with a scrubbed environment and literal pathspecs; git, `read_file`, `run_cmd`, telemetry, memory and provider responses are size/time bounded; symlinks and path escapes are refused for repo reads, telemetry, memory notes and derived index writes; provider URLs require HTTPS off-loopback (or explicit `CAIRN_ALLOW_INSECURE_HTTP=1`), refuse redirects and validate cassettes; verifier checks quote meaning, `ref` presence, commit/symbol token boundaries and full-SHA root-cause agreement; CLI/memory inputs are capped. Covered by `tests/test_security.py`.

## [0.2.0] - 2026-12-21

### Added

- **Git-native code intelligence** — read-only `search_code`, `recent_changes`, `show_change`, `pickaxe` and `blame` tools over a local repository. Calls use argv lists, literal pathspecs, timeout and bounded output, reject escaping paths and invalid SHAs, and omit author identity.
- **Grounding verifier** (`verify.py`) — proves every evidence source was actually called successfully, every quote is a verbatim substring of that tool's output, causal commit/path/symbol come from code-tool output with code-tool evidence, root-cause commit references agree, and `past_context` cites a supplied memory note. Invalid or ungrounded reports are retried with feedback and end as `invalid_output` or `ungrounded`.
- **Approved incident memory** — `cairn remember` writes `INC-NNN.md` notes only with explicit `--approved-by`, evidence, exclusive creation (no overwrites) and a blameless-language filter; stored causal changes are revalidated against git.
- **Retrieval-ranked memory** — notes are ranked by token overlap with the alert (minimum score threshold), replacing the old "three newest files" heuristic.
- **`cairn memory` and `cairn bench` verbs** — list/search notes, revalidate stored changes with `--verify`, and run the benchmark gate.
- **Deterministic demo repository** (`fixtures/demo_repo/build.py`) with three planted regressions (`bad_deploy`, `slow_query`, `disk_full`) and fixed timestamps/bytes so commit SHAs are stable.
- **Exact-localization eval scoring** — checks status `ok`, required keywords, exact planted commit/path/symbol, and code-tool evidence; fails on stale cassettes.
- **Record/replay request hashes** — recorded responses carry a SHA-256 hash of the conversation and tool schemas; mismatched replay ends as `cassette_stale`.
- **OpenAI-compatible provider** — stdlib `urllib` adapter for any `POST /v1/chat/completions` endpoint (Ollama, vLLM, LM Studio, OmniRoute, OpenRouter, …), plus the optional Anthropic SDK adapter.
- **Live `--record` verification** — records only live-provider runs (refuses the test-only mock), then replays the saved cassette to confirm identical status and step count.
- **CLI presentation** — Markdown report rendering with `--format markdown`, `--quiet` report-only stdout, optional `Past Context` and `Causal Change` sections.

### Changed

- **Renamed to Cairn** — package `cairn-agent`, module `cairn`, console script `cairn`, verbs `cairn triage`, `cairn remember`, `cairn memory`, `cairn bench`. Settings use the `CAIRN_*` prefix.
- **No implicit mock or canned report** — `cairn triage` requires a live provider or `--replay`; `cairn "<alert>"` is a convenience alias for `cairn triage`.
- **Report schema** — `evidence` items now carry `source`, `detail`, verbatim `quote` and optional `ref`; `causal_change` is a structured commit/path/symbol/summary object; `suspected_deploy` was removed.
- **Telemetry fixtures moved outside the repository sandbox** (`fixtures/telemetry/`) so `read_file` cannot read an incident's answer key.
- **Eval cassettes are honest scripted benchmarks** — metadata identifies them as deterministic scripted runs against real tools, not live-model recordings; request hashes still catch prompt/tool/telemetry/memory drift.
- **Blameless filter refinement** — case-sensitive capitalization matters for person-name patterns, so ordinary system phrasing such as "caused by log rotation" is accepted.

### Removed

- Demo-only scaffolding from the earlier harness: `victim/` service, `switch/` room template, `dashboard/room.html`, `scribe.py`, old wrapper scripts, and their tests.

### Fixed

- `run_cmd` remains disabled by default and gated by a flag plus argv allowlist; `read_file` confinement uses resolved path containment.
- `--record` no longer writes a cassette by replaying another cassette.
- Stale cassettes are reported loudly instead of replaying a transcript built from different inputs.

## [0.1.0] - 2026-10-19

First working harness: one alert in, one schema-validated incident report out.

### Added

- Bounded agent loop with step/token/dollar budgets, graceful `budget_exhausted`, provider retries with backoff, and context compaction with an in-band notice.
- Tool schemas and guarded dispatch with deny-by-default allowlists, path sandboxing, per-tool timeouts, and head+tail result truncation; failures return to the model as observations.
- Structured `IncidentReport` validation with bounded retry on schema errors.
- Trace events with tokens, latency, cost and JSON dump.
- Scripted mock provider, record/replay cassettes, and an Anthropic adapter.
- Initial eval harness and CI gate.

[0.2.0]: https://github.com/mahekmee/triage-agent/releases/tag/v0.2.0
[0.1.0]: https://github.com/mahekmee/triage-agent/releases/tag/v0.1.0
