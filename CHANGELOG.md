# Changelog

All notable changes are documented here.
Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
versioning: [SemVer](https://semver.org/).

## [Unreleased]

### Added

- **Build-tool and container build log local inputs (`--build-log`, `--container-log`)** — `cairn investigate` accepts repeatable `--build-log PATH` and `--container-log PATH` alongside `--failure`/`--junit` (any combination, at least one input required; the no-input error keeps the `requires --failure and/or --junit` prefix) and turns each into one deterministic, scrubbed summary record: `build_log` evidence (`local-build/<file>`, collector `local-build`) detects Maven, Gradle, Cargo, npm, yarn, MSBuild, Go, Make, CMake, pip, Python or webpack output and lists bounded matched compiler/tool error lines, and `container_build_log` evidence (`local-container/<file>`, collector `local-container`) detects BuildKit, Docker or Podman logs, the failed build step (`[2/3] RUN npm ci`) and matched error lines. Logs with no recognized error line fall back to a bounded tail (`fallback=tail`); missing, non-file, unreadable or invalid paths and byte-oversized logs become non-`ok` evidence plus collection issues instead of being dropped; line length (400 chars), retained diagnostics (20), failed-step length (300 chars) and bytes (2 MiB) are capped, with `truncated_at_bytes`/`original_size_bytes`/`capped` provenance when limits are hit. Both source types are high-reliability failure sources for claim verification and the report's relevant logs, with new deterministic `build` and `docker_environment` rules (and expanded Docker/Maven/Gradle signatures); collection is deterministic, deduplicated and lossless across catalog JSON. Synthetic fixtures are bundled at `fixtures/ci/build-inputs/` (kept separate from the offline demo fixture so the scripted replay stays byte-identical); tests are in `tests/test_build_inputs.py`.
- **JUnit XML local input (`--junit`)** — `cairn investigate --junit PATH` accepts one or more JUnit XML test reports, alone or alongside `--failure`, and turns each report into deterministic, scrubbed `junit_report` evidence (`local_inputs.py`, `collection.py`). The summary line reports suite/test/failure/error/skip counts and retained failed/errored test cases with class, file, message and bounded stack trace; `junit_report` is classified by a new deterministic test-failure rule and is a first-class failure source for claim verification and the report's relevant logs. Parsing uses the standard library only, rejects DTD/ENTITY declarations, bounds input bytes (2 MiB), test cases (5000), retained failing cases (15), attribute lengths and stack-trace text, and scrubs secrets before storage. Missing, unreadable, oversized, malformed or non-file inputs are recorded as non-`ok` evidence plus collection issues (never silently dropped), and JUnit-only or mixed collections are deterministic and lossless across catalog JSON. A synthetic fixture is bundled at `fixtures/ci/failed-workflow/junit.xml`; tests are in `tests/test_local_inputs.py`.

## [0.3.0] - 2026-12-26

### Added

- **Structured GitHub Actions REST investigation** — `cairn github investigate` collects a completed failed workflow run, failed job logs, the head commit diff, associated pull requests and recent history from the GitHub REST API using a read-only token (`GITHUB_TOKEN`/`GH_TOKEN`, `actions: read` + `contents: read`). Redirects are bounded and strip `Authorization` on host change; responses, logs, diffs and request counts are capped; expired/missing logs, permission errors, rate limits and API failures become non-`ok` evidence plus collection issues instead of hidden gaps. A copy-paste separate `workflow_run` example is in `examples/github-actions/investigate-failed-run.yml` (the legacy `gh`-staged example remains in `failed-workflow-triage.yml` with a header distinguishing the two).
- **Normalized immutable evidence catalog** (`evidence.py`, `collection.py`, `scrubbing.py`) — deterministic content-derived `ev_<12 hex>` IDs, frozen `EvidenceRecord`s with source type/ID, timestamp, repository, commit SHA, file path, content or `blob://<sha256>` reference, content hash, collection status and read-only provenance; content-addressed symlink-safe blob store; lossless JSON serialization that rejects tampered content/IDs/extra keys; deterministic secret scrubbing before storage, reporting or model context.
- **Deterministic failure classification** (`classification.py`) — transparent rule table for dependency, test, type-checking, build, Docker/environment and deployment/configuration failures with matched signals and basis evidence IDs; `unknown` when no signature matches; fixed tie-break order.
- **Claim and hypothesis verification** (`claims.py`, `reporting.py`) — model drafts only propose claims/hypotheses using catalog evidence IDs and cannot supply status; Cairn computes evidence validity, source reliability, temporal correlation, causal support, status (`verified`, `partially_supported`, `unsupported`, `inconclusive`) and confidence. Unknown evidence IDs are rejected and counted; causal claims are never `verified` (capped at `partially_supported`/`correlated_only`, confidence `<= 0.55`); a cited change timestamped after the failure contradicts the claim; hypotheses are never established and `established_root_cause` is always null.
- **Stable structured reports** — `InvestigationReport` schema `1.0` in fixed section order (incident summary, workflow info, failure classification, relevant logs, relevant code changes, hypotheses, supporting evidence, verification results, alternative explanations, missing information, next investigation steps, execution metadata) rendered deterministically as JSON or Markdown; `cairn report` re-renders saved JSON; `transcript_mode` separates `live_model`, `replay`, `deterministic_baseline`, `partial` and `none`; `--deterministic` makes no model call and reports `inconclusive`.
- **New CLI verbs** — `cairn investigate --failure PATH` (local structured investigation, `--deterministic`/`--replay`, `--repo`, telemetry, `--save-report`, `--format json|markdown`, `--quiet`), `cairn github investigate` (`--repository`/`--run-id` or `--event-path`; skips non-failure `workflow_run` events), `cairn report`, and `cairn benchmark run`.
- **66-case synthetic benchmark** (`benchmark.py`, `benchmarks/dataset.json`, `scripts/build_benchmark_dataset.py`) — 60 usable-log cases across six failure categories with planted changes and distractor diffs, plus 6 incomplete-evidence abstention cases, evaluated through the real collector via an in-memory transport. Default `deterministic_baseline` makes no model calls; opt-in `--live` uses a configured live provider and refuses mock/replay providers. Metrics include classification accuracy, root-cause accuracy (usable-evidence subset only), commit localization, evidence precision, unsupported claim rate, inconclusive rate, abstention, median latency, cost and tool failures; JSON output via `--format json`/`--output`.
- **Evaluation and integration docs** — `docs/EVALUATION.md` (dataset, modes, metrics, interpretation limits), `docs/GITHUB_ACTIONS.md` (REST endpoints, permissions, failure mapping, separate vs in-original workflow, legacy example, runner compatibility), and updated README with all required sections.
- **Security regression suite** (`tests/test_security_investigation.py`) — token leakage, secret scrubbing, steerable redirects, oversized/expired logs, path traversal/symlink defenses, prompt-injection framing and hostile evidence content, plus deterministic benchmark tests (`tests/test_benchmark.py`), structured investigation tests and CLI tests.
- **Packaging** — version `0.3.0`; benchmark dataset force-included in the wheel as `cairn/_benchmarks/dataset.json` (and `/benchmarks` in the sdist) with `default_dataset_path()` package fallback; `scripts/verify.py` now also runs the deterministic benchmark baseline and sets `PYTHONPATH=src` offline.

### Security

- **Structured-path hardening** — GitHub tokens and secret patterns are scrubbed from all collected text before storage/reporting/prompting; tokens are never placed in model context, logs or artifacts; requests/redirects/responses/logs/jobs/diffs/commits/PRs are bounded with timeouts; untrusted evidence is wrapped in explicit `<untrusted_evidence>` blocks; only read-only allowlisted tools are exposed; catalog tampering and unknown evidence IDs are rejected. The Actions example uses minimal read-only permissions, checks out the default branch with `persist-credentials: false`, and relies on GitHub withholding repository secrets from fork PRs.

- **CI-failure investigator positioning** — Cairn is now described as an AI-powered CI failure investigator for developers and platform engineers using GitHub Actions, differentiated by verifying the evidence behind its conclusions. The homepage answers what it is, who it is for and why it differs above the fold; the README, `llms.txt`, `SKILL.md`, package metadata and docs were rewritten around failed workflows.
- **`cairn demo` offline CI sample** — builds the deterministic demo repository locally, reads the synthetic failed `ci / test (3.12)` job log (`fixtures/ci/failed-workflow/logs.txt`) through the `files` connector, replays the scripted `ci_test_failure` cassette against the real read-only tools, runs the grounding verifier and prints the report (`--repo`, `--format json|markdown`, `--quiet`, `--save-report`, `--save-transcript`). Runs with no model, API key or network; `python scripts/demo.py` wraps it from a checkout, and the wheel bundles the demo assets (`_demo/`).
- **`ci_test_failure` eval case and cassette** — a fourth scripted benchmark case over the synthetic failed-workflow sample; the gate now requires `PASSED 4/4 (100%)`, and `Case.source_dir` lets a case use the `files` connector instead of a JSON fixture.
- **Structured `uncertainties` in reports** — optional list of up to 10 short items (3–400 chars) validated by the `IncidentReport` schema, requested by the prompt, and rendered under `**Uncertainties**` before `**Proposed Action**`; the CI sample states two open questions instead of guessing past gaps in the log excerpt.
- **Four-step CI journey on the homepage** — `#journey` explains the process from failed workflow to evidence-verified report, with the 64-second product demo GIF (960×600, 16 scenes, under 2 MB) generated deterministically from the real offline demo by `scripts/build_demo_media.py` and labeled as a scripted offline replay of a synthetic sample.
- **CI-focused docs and templates** — `docs/QUICKSTART.md`, `docs/PROVIDERS.md`, `docs/DATA.md`, `docs/EVIDENCE.md`, `docs/DEMO.md`, `ROADMAP.md`, `examples/github-actions/failed-workflow-triage.yml` (`workflow_run` + `gh run view --log-failed` + `--source-dir`) and `.github/ISSUE_TEMPLATE/bug_report.yml`.
- **`files` telemetry connector** (`--source-dir` / `CAIRN_SOURCE_DIR`) — zero-dependency directory source for `logs.txt`/`*.log`, `deploys.json|jsonl` and `metrics.json` or `metrics/<name>.json|csv`, behind the same `TelemetrySource` protocol as the JSON fixture. Tool names and schemas are unchanged.
- **Memory signatures and explainable retrieval** — `cairn remember` extracts a deterministic signature (metrics, failure class, service, path, symbol) into frontmatter, writes a derived `index.jsonl`, applies mild recency decay, and `cairn memory --why` prints score, matched terms and signature.
- **Approval record** — remembered notes now include `approved_at` (UTC timestamp) and `report_sha256` (canonical hash of the approved report) alongside `approved_by`.
- **`cairn forget <id>`** — removes a wrong incident note safely (validated `INC-NNN` id, no path traversal) and refreshes `index.jsonl`.
- **Benchmark scorecard** — eval output now reports per-case tokens, cost and wall time, plus totals, step p50/p95 and a memory-precision dimension (expected citation vs distractor must be `null`).
- **Reproducible checks** — `scripts/verify.py` (`make verify`, `make verify-venv`), CI matrix on Python 3.11/3.12, and offline tests that block socket connections while running the eval gate and replay path.
- **Distribution docs** — root `llms.txt`, `SKILL.md` for coding agents, and `examples/github-actions/incident-triage.yml` showing triage on `incident`-labelled issues with a grounded comment.
- **Standalone transcript verification (`cairn verify`)** — `cairn triage --save-report PATH --save-transcript PATH` preserves the grounded `IncidentReport` and a versioned transcript (`version`, `task`, successful `tool_outputs`, supplied `known_memories`); `cairn verify --report FILE --transcript FILE [--repo PATH] [--format text|json]` re-runs grounding verification offline with exit codes `0` pass, `1` rejected, `2` bad input. Failed or denied tool calls are never saved.
- **Structural git checks in the verifier** — `verify_report(..., repo=PATH)` and `cairn verify --repo` prove the causal commit exists, actually changed the named path, and contains the symbol at token boundaries in the file at that commit. Code intelligence adds `normalize_relpath`, `changed_paths` and token-boundary `has_symbol`, and hardens path validation.
- **Embedded report and index binding in memory** — approved notes now embed the canonical approved report (`report_json`) alongside `report_sha256`; `cairn memory --verify` recomputes the hash, checks causal metadata matches the embedded report, verifies commit/path/symbol against git, and matches the derived `index.jsonl` row. Legacy notes without these fields remain readable.
- **Home-screen benchmark and motion** — `#home-benchmark` beneath the hero surfaces the four proof counts, a proof reel, six peer systems, the capabilities Cairn deliberately leaves open, the review date/disclosure and a link to the full `#landscape` matrix, all derived from generated `ui/data.js`. Added accessible button/region FAQ accordion with CSS grid folding, SVG flow connectors, scroll reveals, chip pops, pause-on-hover/focus proof reel, slow card shimmer, count-up stats and a status toast — all flattened or hidden under `prefers-reduced-motion`.
- **UI stack marquee, comparison chart, showcase and privacy page** - added the honest two-row `#stack` marquee (stack pieces, telemetry formats and model paths, no pause button, viewport-wide loop groups so copies never show side by side, static wrap under `prefers-reduced-motion`), a six-capability monochrome bar comparison inside `#landscape` with per-peer readouts, capability key and category-read footnote derived from `ui/data.js`, an interactive `#showcase` card with `verify`/`replay`/`memory` code-panel tabs and line-reveal/caret motion, a full-bleed topographic closing CTA at `#adopt`, and a standalone `ui/privacy.html` (+ reveal-only `ui/privacy.js`) linked from the nav, security section and footer covering this site, data flow, security model, limits and vulnerability disclosure. All pages remain self-contained with strict CSP, no cookies, analytics or external requests; `tests/test_ui.py` now runs 17 tests including privacy-page lockdown/content and new-section motion/order checks.
- **Static UI** - self-contained page in `ui/` with a live browser mirror of the verifier over real replay outputs, an evidence-highlight strip, benchmark scorecard, a sourced competitive benchmark (hosted AI SRE platforms vs the open-source HolmesGPT agent, with Cairn's limits stated and proof counts derived from the generated runs), approved/stale memory ledger, a why/flow section, and an original local monochrome landscape backdrop with a frosted-glass dark editorial layout; `scripts/build_ui_data.py` deterministically generates `ui/data.js` (`--check` in tests, CI and `scripts/verify.py`), with strict CSP and no external requests. `docs/AUDIT.md` documents the release audit, competitive sources, hardening and verification log.
- **Supply-chain workflows** — CI actions pinned to commit SHAs, `.github/workflows/codeql.yml`, `.github/workflows/pages.yml` and `.github/dependabot.yml`; `tests/test_ui.py` checks data freshness, CSP/self-containment, verifier parity with Node and script syntax.

### Security

- **Defense hardening** — git helpers run with a scrubbed environment and literal pathspecs; git, `read_file`, `run_cmd`, telemetry, memory and provider responses are size/time bounded; symlinks and path escapes are refused for repo reads, telemetry, memory notes and derived index writes; provider URLs require HTTPS off-loopback (or explicit `CAIRN_ALLOW_INSECURE_HTTP=1`), refuse redirects and validate cassettes; verifier checks quote meaning, `ref` presence, commit/symbol token boundaries and full-SHA root-cause agreement; CLI/memory inputs are capped. Covered by `tests/test_security.py`.

### Changed

- **README and docs rewritten for the structured investigator** — required README sections (what it is, problem, example investigation, product demo, quick start, installation, GitHub Actions integration, CLI usage, configuration, supported providers, evidence verification, security and privacy, limitations, evaluation methodology, contributing, roadmap). Old docs no longer claim "no GitHub API integration" and now distinguish the REST example from the legacy `gh`-staged example. `ui/data.js` regenerated for version `0.3.0`.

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

[0.3.0]: https://github.com/mahekmee/triage-agent/releases/tag/v0.3.0
[0.2.0]: https://github.com/mahekmee/triage-agent/releases/tag/v0.2.0
[0.1.0]: https://github.com/mahekmee/triage-agent/releases/tag/v0.1.0
