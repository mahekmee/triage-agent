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
  │         (pass repo_root for structural git checks)          │
  │         grounding error ──► retry with errors (max 2)       │
  │         ok ──► AgentResult(status="ok", report=...,         │
  │                       task=, tool_outputs=, known_memories=) │
  └──────────────────────────────────────────────────────────────┘
```

Every terminal path returns an `AgentResult` with a status; model, tool or provider failures do not raise out of `run()`. `AgentResult` also carries the task, the successful-only `tool_outputs` map and supplied `known_memories` so `cairn triage --save-report/--save-transcript` can persist exactly what the verifier saw.

The loop is bounded on steps, tokens and dollars (`Budget`). Provider retries use exponential backoff with jitter and do not consume a step. Context compaction preserves the head and recent tail and inserts a notice telling the model that earlier tool output was summarized, so it does not silently repeat work.

## Structured investigation path (0.3.0)

The structured path sits alongside the legacy agent loop; it does not change `cairn triage`, its cassettes or the browser verifier.

```text
local failure log ──┐
JUnit XML report ───┤
build-tool log ─────┤
container build log ┤
SARIF report ───────┤
GitHub REST API ────┤  (collection.py, local_inputs.py, build_inputs.py, sarif_inputs.py, github_actions.py)
                    ▼
        deterministic collection + scrubbing
                    ▼
     immutable EvidenceCatalog (evidence.py)
        ev_<12 hex>, sha256, status, provenance
                    ▼
 deterministic failure classification (classification.py)
                    ▼
   [optional] model proposes DraftReport
        claims / hypotheses / next steps using catalog IDs only
                    ▼
 deterministic claim + hypothesis verification (claims.py, reporting.py)
        statuses, causal cap, unknown IDs rejected
                    ▼
      InvestigationReport schema 1.0 (JSON / Markdown)
        established_root_cause = null
```

- **Collection is deterministic.** `scrubbing.py` replaces GitHub/provider tokens, private keys, authorization headers, secret-like assignments and URL credentials with placeholders before storage, reporting or prompts. `collection.py` reads bounded local failure logs and JUnit XML reports through `local_inputs.py` (stdlib ElementTree only; DTD/entity declarations rejected; bytes, test-case counts, retained failing cases and stack-trace text bounded; missing/malformed/oversized inputs recorded as non-`ok` evidence plus collection issues) and build-tool / container build logs through `build_inputs.py` (scrubbed before parsing; bytes, line length, retained diagnostics and failed-step length bounded; Maven, Gradle, Cargo, npm, yarn, MSBuild, Go, Make, CMake, pip, Python and webpack tool detection for build logs; BuildKit, Docker and Podman detection, failed step and matched errors for container logs; fallback tail when no error line is recognized; missing/non-file/unreadable/oversized inputs recorded as non-`ok` evidence plus collection issues) and SARIF static-analysis reports through `sarif_inputs.py` (stdlib JSON only; SARIF 2.0.0/2.1.0 accepted; bytes, runs, retained findings, rules and tool/rule/message/location lengths bounded; `NaN`/`Infinity` and malformed structures rejected; rendered text scrubbed; missing/non-file/invalid-path/unreadable/oversized/malformed reports recorded as non-`ok` evidence plus collection issues); `github_actions.py` is the only module that knows GitHub REST shapes. It records every failure (expired/missing logs, permission denied, rate limits, oversize, invalid workflow path, network/server errors) as evidence with a non-`ok` status plus a `collection_issues` entry instead of hiding it, and bounds requests, response sizes, redirects, jobs, logs, step logs (256 KiB each, up to 2 failed steps per job and 5 per run), log annotations (20 per failed job, bounded fields), artifact metadata (at most 100 artifacts; archives never downloaded), workflow definitions (256 KiB raw YAML, validated relative path), diffs, PRs and history. The GitHub token comes from `GITHUB_TOKEN`/`GH_TOKEN`, is sent only as a bearer header to the API origin, is stripped on cross-host redirects, and is scrubbed from all text.
- **Evidence is immutable.** `evidence.py` defines frozen `EvidenceRecord`s with deterministic content-derived IDs and read-only provenance, deduplicating identical records. `EvidenceCatalog` serializes to JSON and rejects tampered content, IDs or extra fields on load (`from_dict`). Optional `BlobStore` is content-addressed and symlink-safe; without one the CLI keeps bounded inline previews marked `truncated`.
- **Classification is a transparent rule table.** `classification.py` scores signatures for `dependency`, `test`, `type_check`, `build`, `docker_environment`, `deployment_config`, `static_analysis`, `flaky_network`, `permissions`, `cache` and `resource_limit` (new categories are appended so existing tie-breaks keep their order); requires at least two matched signals for a non-unknown category, breaks ties in fixed category order and returns `unknown` when nothing matches. Every result carries matched signals and basis evidence IDs.
- **Investigation is LLM-assisted, verification deterministic.** `investigate.py` builds an evidence prompt from catalog snippets inside `<untrusted_evidence>` blocks with an instruction to treat them as data. A model can only return a `DraftReport` (`reporting.py`) proposing claims and hypotheses with evidence IDs; `ClaimDraft` forbids status fields. `claims.py` computes evidence validity, source reliability, temporal correlation, causal support, status and confidence. Unknown evidence IDs are rejected; unquoted causal claims never become verified; causal claims are capped at `partially_supported` / `correlated_only` / confidence `<= 0.55`; a cited change after the failure contradicts the claim. `run_deterministic_investigation` makes no model call and always produces an `inconclusive` report.
- **Reporting is a pure function.** `reporting.py` builds a fixed-order `InvestigationReport` (`schema_version: "1.0"`) with twelve sections: incident summary, workflow information, failure classification, relevant logs, relevant code changes, hypotheses, supporting evidence, verification results, alternative explanations, missing information, next investigation steps and execution metadata. Hypotheses never have `is_established=true`; `summary.established_root_cause` is always `null`. Markdown is rendered only from the JSON model.
- **Modes and status.** `ExecutionMetadata.transcript_mode` distinguishes `live_model`, `replay`, `deterministic_baseline`, `partial` and `none`. `investigation_status` is `investigated` only with usable failure evidence, an accepted draft, at least one supported claim and terminal reason `ok`; otherwise `inconclusive`. Model, tool, provider and parse failures never raise out of the orchestration; they end in a typed result with an inconclusive report.
- **Transport and provider separation.** `GitHubClient` accepts an injected transport (used by tests and the benchmark's in-memory `_SyntheticTransport`); provider access stays behind `providers.py`. Neither is coupled to reporting or CLI code. Extension points such as Slack, Datadog, Grafana, OpenTelemetry or runner vendors are not implemented.

## Grounding, in two stages

1. **Schema validation** (`output.py`): extracts a JSON object from prose or fences and validates it as `IncidentReport`.
2. **Transcript verification** (`verify.py`): checks every report claim against what tools actually returned in this run:
   - each `evidence[].source` was called successfully;
   - each `evidence[].quote` is a verbatim substring of that source's recorded output;
   - `causal_change.commit` is a 7–40 character hex SHA, is backed by at least one code-tool evidence item, and appears with its path (and symbol, when given) in code-tool output from this run;
   - commit SHAs cited in `root_cause` agree with `causal_change.commit`, if one is set;
   - when a repository is supplied (`repo=...`), the causal commit exists, the path is in the paths that commit changed (`changed_paths`), and the file at that commit contains the symbol at token boundaries (`has_symbol`);
   - `past_context` names an incident note that was supplied for this run;
   - `evidence[].ref`, when supplied, appears in that source's recorded output (the CI sample's `read_file` evidence therefore has no `ref`, because the tool output carries no filename or line number).

`IncidentReport.uncertainties` is an optional, schema-validated list (up to 10 short items, 3–400 characters each, default `[]`). It is a place for open questions the report chooses to state rather than guess; it is rendered under `**Uncertainties**` before `**Proposed Action**` and is not proof of completeness.

Failures become a feedback message and trigger at most two output retries. Exhausted schema retries end in `invalid_output`; exhausted grounding retries end in `ungrounded`. Neither returns an unverified report.

## Standalone verification and transcripts

`cairn triage --save-report PATH --save-transcript PATH` writes the final grounded report and a versioned transcript:

```json
{"version": 1, "task": "...", "tool_outputs": {"query_logs": ["..."]}, "known_memories": ["incident-...md"]}
```

Only successful tool outputs are recorded. `verify.build_transcript` / `parse_transcript` produce and validate the format (version, types, lists of strings, size bounds at the CLI). `cairn verify --report FILE --transcript FILE [--repo PATH] [--format text|json]` re-runs `verify_report` with no model or network. Without `--repo` it performs transcript grounding; with `--repo` it adds the git structural checks. One input may be `-` for stdin, not both. Exit codes are `0` pass, `1` rejected, `2` malformed/unsupported input or usage error.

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
- Code tools (`src/cairn/codeintel.py`) call git with an argv list, a scrubbed environment (literal pathspecs, no prompt, global/system config disabled, host `GIT_*` knobs dropped), a wall-clock timeout and bounded output/commit reads. They reject absolute/leading-slash/backslash/`..`/drive/UNC/NUL paths (`normalize_relpath`), validate commit SHAs and search patterns, expose `changed_paths` and token-boundary `has_symbol`, and omit author identity.
- Tool failures are returned to the model as observations, never raised into the loop.
- Telemetry, memory notes, provider URLs/responses, cassettes and CLI inputs are size/time bounded and schema-validated; symlinked or oversized memory/index targets are refused. See `SECURITY.md` and `docs/AUDIT.md`.

GitHub Actions workflows are SHA-pinned; `.github/workflows/codeql.yml`, `.github/workflows/pages.yml` (static `ui/` deploy on `main`) and `.github/dependabot.yml` are configured under `.github/`.

## Telemetry fixtures

Telemetry (`logs`, `deploys`, `metrics`) comes from a `TelemetrySource`: either a JSON fixture (`--fixture`) or the zero-dependency `files` connector (`--source-dir`), a directory of `logs.txt`/`*.log`, `deploys.json|jsonl` and `metrics.json` or `metrics/<name>.json|csv`. Telemetry is intentionally kept **outside** the repository sandbox: the model reads it only through `query_logs`, `list_deploys` and `get_metric`, never through `read_file`. A missing or malformed source yields clear empty results instead of crashing.

## Incident memory

- Notes are Markdown with optional `---` frontmatter (`id`, `date`, `severity`, `approved_by`, `approved_at`, `report_sha256`, `signature`, causal commit/path/symbol). A derived `index.jsonl` mirrors signatures and metadata; Markdown stays canonical.
- The signature is extracted deterministically at write time from the report: metric names, failure class, service, causal path and symbol.
- Retrieval tokenizes the alert, note filename, non-signature frontmatter and body, adds signature overlap and mild date-based recency decay; requires a minimum score so one generic word cannot inject unrelated history; and injects only the top matches. `cairn memory --why` prints the score, matched terms and signature.
- Writes happen only through `cairn remember` / `memory.write_incident`, require a non-blank approver, require evidence, record the approval timestamp and canonical report SHA-256, embed the canonical approved report (`report_json`) in frontmatter, and use exclusive create (`open("x")`) for `INC-NNN.md` so an existing note is never overwritten. `cairn forget INC-NNN` removes a note and refreshes the index.
- A blameless-language filter rejects explicit blame and identifying-person patterns; ordinary system phrases such as "caused by log rotation" pass.
- Stored causal changes are revalidated against the git repository on write and by `cairn memory --verify`: commit existence, path in the commit's changed paths, readability at that commit, and symbol presence at token boundaries. For notes with an embedded report, revalidation also recomputes the canonical report hash, confirms `causal_commit`/`causal_path`/`causal_symbol` match the embedded report, and requires the derived `index.jsonl` row for that note to carry the same `report_sha256`. Legacy notes without these fields remain readable; notes are size-capped at `MAX_NOTE_BYTES` (1 MiB).

## Record / replay

`RecordingProvider` wraps a live provider and records only successful responses. Each response is bound to a SHA-256 request hash covering messages (including tool outputs) and tool specs. `MockProvider.from_cassette(..., verify=True)` recomputes the hash at replay time and raises `CassetteMismatch`, which the loop maps to `cassette_stale` rather than retrying as a transient error. This catches stale prompt, memory, schema or telemetry state.

`--record` requires a live provider and immediately replays the saved cassette to verify the same status and step count. `--replay` uses the cassette offline. The committed eval cassettes are clearly marked scripted benchmarks; they are generated against the real demo-repo tools, not recorded from a live model.

## CI-failure demo (`cairn demo`)

`src/cairn/demo.py` turns the bundled failed-workflow sample into a one-command offline run. It:

1. builds the deterministic demo repository in a temporary directory (or `--repo PATH`, refusing a non-empty directory);
2. loads the synthetic failed `ci / test (3.12)` job-log excerpt `fixtures/ci/failed-workflow/logs.txt` through the read-only `files` connector (`source_dir`);
3. replays the scripted `evals/cassettes/ci_test_failure.json` cassette with `MockProvider.from_cassette` and the real read-only tools (`query_logs`, `recent_changes`, `show_change`, `read_file`);
4. runs `run()` (schema validation + `verify_report`, including structural git checks);
5. prints the trace and verified Markdown/JSON report, optionally saving `--save-report`/`--save-transcript`.

`scripts/demo.py` is a thin wrapper for checkouts. The wheel force-includes the demo assets under `cairn/_demo/` (repo builder, log source, memory fixture, cassette) via `[tool.hatch.build.targets.wheel.force-include]`, so an installed package runs `cairn demo` with no checkout. The CI demo retrieves no prior memory (`past_context` is `null`) and states two uncertainties about what the normalised excerpt did not include. `scripts/build_demo_media.py` drives `run_demo` plus a fresh `verify_report` pass and renders the 16-scene, 63.5-second `ui/assets/cairn-demo.gif` deterministically with Pillow.

## Static UI and data regeneration

`scripts/build_ui_data.py` is a deterministic generator (no wall-clock timestamps or temp paths) that builds the demo repo, runs the showcase case `ci_test_failure` (four cases total in the benchmark scorecard), runs `verify_report` over one grounded and four tampered presets, writes/revalidates an approved memory note in a temporary directory (passing its name and directory for index binding), runs the benchmark scorecard, reads the successful `AgentResult.tool_outputs`, and derives the `landscape.proof` counts from those runs before emitting `ui/data.js`; `--check` verifies freshness in tests, CI and `scripts/verify.py`.

`ui/` is a static, self-contained set of pages with a strict CSP meta, no inline scripts/styles/handlers, no external requests and no runtime CDN. `ui/app.js` renders with `textContent` only. The hero includes three five-second answers (`what`, `who`, `why different`); `#journey` shows the four-step CI journey and the local GIF `ui/assets/cairn-demo.gif`; `#home-benchmark` carries four proof cards, a duplicated-and-`aria-hidden` proof reel, six peer pills, a gap line, disclosure and reviewed date from `data.landscape`; `#landscape` renders the competitive matrix and six-capability comparison chart; `#stack` is the two-row marquee (`STACK_ROWS` duplicated once with `aria-hidden`); `#showcase` tab views (`verify`/`replay`/`memory`) are built from generated report, cassette and approval data (`setupHeroTerminal` renders the hero terminal for `cairn demo`; `setupShowcase` wires the showcase tabs); `ui/verifier.js` mirrors `src/cairn/verify.py` and is checked against the Python verifier on every preset by `tests/test_ui.py`. Python remains the enforcement point. `ui/privacy.html` plus `ui/privacy.js` (reveal-only) document privacy and security under the same CSP with no storage or network use. `.github/workflows/pages.yml` deploys `ui/` from `main`; `docs/AUDIT.md` records the UI design, competitive sources, browser checks and verification log.

### UI motion, connectors and accessibility

- **FAQ accordion**: button toggles (`aria-expanded`/`aria-controls`) control `role="region"` panels with `aria-hidden` and `inert` managed in JS; the CSS grid-row fold animates open/closed, while no-JS keeps panels open and `html.js` enables the collapsed state. Only one item starts open; clicking it again closes all.
- **Flow connectors**: `#flow-connectors` is a static inline `<svg>` in `.flow-wrap`; JS creates `path` elements with `document.createElementNS(svg.namespaceURI, "path")` (no `xmlns` URL literal), `pathLength=1`, routed center-to-center on a row or orthogonally through the row gap, and redrawn on `ResizeObserver`, window resize, font load and load. The CSS stroke-dash animation runs when the wrapper intersects.
- **Motion**: `.js [data-reveal]` reveals and chip/pill pops trigger via `IntersectionObserver`; `[data-shimmer]` runs a slow monochrome sweep with stagger; the proof reel and `#stack` marquee scroll only while in view, and each marquee track group spans at least the viewport so its duplicate loop group (`aria-hidden`) stays off-screen rather than showing repeated items beside the first; benchmark bar segments grow in sequence; showcase code lines reveal one by one behind a blinking caret; closing contours drift slowly; numeric `.stat strong, .total-card strong` count up when visible; toast announcements slide in from verifier actions. All motion is pure CSS/vanilla JS with no dependencies.
- **Reduced motion**: `prefers-reduced-motion: reduce` stops the proof reel, stack marquee and contour drift, hides duplicate reel/marquee groups and the caret, makes every segment/code line/reveal fully visible with no transform or animation, and `app.js`/`privacy.js` skip observers where motion is reduced.
- **Reduced motion**: `prefers-reduced-motion: reduce` disables animations/transitions, forces reveals, chips and connectors to their final visible state, hides the duplicate reel group and wraps the remaining facts statically, and hides the shimmer. `app.js` also skips observers/count-ups when reduced motion is requested.
- **Security posture**: all dynamic strings are set with `textContent`; no `innerHTML`, `eval`, inline handlers or external URLs/assets; tests assert CSP/self-containment and absence of third-party references.

## Demo repository and evals

`fixtures/demo_repo/build.py` creates a deterministic multi-file git repository with fixed content, author/committer dates and LF bytes; it returns the SHAs of three planted regressions (`bad_deploy`, `slow_query`, `disk_full`). Telemetry fixtures in `fixtures/telemetry/` correspond to those regressions, `fixtures/ci/failed-workflow/logs.txt` is the synthetic failed-workflow sample (with human-only `run.json` metadata), and `fixtures/memory/` holds the isolated incident note used during evals.

`evals/runner.py` builds the repository once per run, executes each cassette in isolation, and scores required keywords, exact planted commit/path/symbol, and code-tool evidence. The dataset has four cases: `bad_deploy`, `slow_query`, `disk_full` and `ci_test_failure` (the last uses `Case.source_dir` with the `files` connector). Any failure or stale cassette fails the gate, and the scorecard includes per-case tokens, cost, wall time, step p50/p95 and the memory-precision dimension.

### Structured benchmark

`benchmarks/dataset.json` (112 synthetic labeled cases: 106 usable across all eleven categories, including 6 multi-job/matrix cases and 15 no-change cases, plus 6 incomplete-evidence cases; generated by `scripts/build_benchmark_dataset.py`) is evaluated by `src/cairn/benchmark.py` through the real collector using an in-memory synthetic GitHub transport. Failed jobs (optionally several per run) have their logs fetched and parsed; skipped/successful jobs are recorded as job evidence without log requests. `deterministic_baseline` (default) calls no model; `live_model` (`--live`) is opt-in and refuses mock/replay providers. The dataset is force-included in the wheel as `cairn/_benchmarks/dataset.json`; `default_dataset_path()` resolves `CAIRN_BENCHMARK_DATASET`, then the checkout path, then the packaged copy, then the working directory. `scripts/verify.py` runs the deterministic baseline offline; see [`EVALUATION.md`](EVALUATION.md).

## Invariants worth preserving

1. `run()` returns; it does not raise for model, tool or provider problems.
2. A tool call cannot exceed its timeout.
3. Total spend is bounded by `Budget.max_cost_usd`; steps and tokens are bounded separately.
4. A retried provider call does not consume a step.
5. Model output that is acted upon is schema-validated and grounding-verified.
6. The model is told when context was compacted.
7. Deny-by-default: absence from `allowed_tools` means a tool cannot run.
8. No claim without a quote, no memory without a grounded report, no causal claim without a change.
9. A saved report re-verifies against its transcript without a model; with a repository, structural causal facts (commit, changed path, token-boundary symbol) are proven against git and a remembered report's hash and index binding must match.
10. In the structured path an evidence item is immutable after collection, every claim references only catalog evidence IDs, and claim status is set by deterministic code, never by the model.
11. A causal claim is never `verified`; `established_root_cause` is always null and `root_cause_established` always false. Missing or unusable evidence leads to `inconclusive`, not a guess.

Each invariant has tests under `tests/`. If you change one, change its test and explain why in the commit body.

## Extending

- **New tool**: add a `ToolSpec` and handler in `tools.py`, include it in `ALL_SPECS`, add it to `DEFAULT_TOOLS` if safe, and test success and failure paths.
- **New provider**: implement `complete()` in `providers.py`, keep vendor imports lazy, and wire it into `build_provider`.
- **New incident scenario**: plant a commit in `fixtures/demo_repo/build.py`, add telemetry in `fixtures/telemetry/`, regenerate cassettes with `scripts/build_cassettes.py`, and add a case to `DATASET` in `evals/runner.py`.
- **New terminal status**: add it to `Status` in `loop.py`, handle it in `cli.py`, and add a test.
- **New evidence source**: add normalized collection in a provider-specific module that records failures as non-`ok` evidence with `collection_issues`; keep model access out of collection and add replay/tamper tests.

## Deliberate non-goals

- **No remediation.** The agent suggests an action; a human decides.
- **No agent framework.** The whole harness is readable in one sitting.
- **No database or vector store.** State is files on disk.
- **No streaming.** It adds surface area without changing the core safety and grounding lessons.
