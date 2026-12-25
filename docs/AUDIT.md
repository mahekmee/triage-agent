# Cairn v0.2 release audit

**Date:** 2026-12-24 (updated 2026-12-25 after the product-gap, home-benchmark and UI showcase/privacy passes)
**Scope:** `main` (`cairn-agent` 0.2.0 plus Unreleased) and `feat/ui-showcase-privacy`
for the stack marquee, comparison chart, showcase/closing sections and privacy
page; `src/cairn/` product additions and the static UI in `ui/`.
**Method:** source and test review, local offline runs, and headless Edge/CDP checks. This is an engineering
release audit, not a third-party penetration test.

There is no `docs/PLAN.md` in the repository. The plan of record is the
[CHANGELOG](../CHANGELOG.md) (Unreleased plus 0.2.0), so section 1 maps every
claimed feature to its implementation and verification.

---

## 1. Plan completeness

**Verdict: complete.** Every Unreleased and 0.2.0 item maps to code and passing
tests. Areas added during the audit and follow-up pass: the security hardening
regression suite (`tests/test_security.py`), the static UI (`ui/` +
`scripts/build_ui_data.py` + `tests/test_ui.py`), standalone transcript
verification with structural git checks (`cairn verify`), memory report/index
binding, the home-screen benchmark strip with accessible motion, and the
follow-up stack marquee, comparison bar chart, showcase/closing sections and
standalone privacy & security page.

### Unreleased items

| Claim | Implementation | Verification |
|---|---|---|
| `files` telemetry connector (`--source-dir` / `CAIRN_SOURCE_DIR`) | `src/cairn/telemetry.py` (`FilesSource`, `build_source`), `config.py`, `cli.py`, `tools.py` | `tests/test_telemetry.py` (6 tests), loop wiring test |
| Memory signatures, derived `index.jsonl`, recency decay, `memory --why` | `src/cairn/memory.py` (`extract_signature`, `retrieve`, `refresh_index`), `cli.py` | `tests/test_memory.py` (signature/decay/index/why cases), `tests/test_cli.py::test_memory_why_and_forget` |
| Approval record (`approved_at`, `report_sha256`) | `src/cairn/memory.py` (`write_incident`, `format_incident_document`) | `tests/test_memory.py::test_write_incident_records_approval_hash_signature_and_index` |
| `cairn forget <id>` | `src/cairn/memory.py::forget_incident`, `cli.py` | `tests/test_memory.py::test_forget_incident_deletes_note_and_refreshes_index`, CLI test |
| Standalone transcript verification (`cairn verify`, `--save-report`, `--save-transcript`) | `src/cairn/verify.py` (`build_transcript`, `parse_transcript`, `verify_report`), `loop.py::AgentResult`, `cli.py::_cmd_verify` | `tests/test_cli.py::test_triage_saves_report_and_transcript_for_standalone_verify`, `test_verify.py::test_transcript_roundtrip_and_validation`, `test_loop.py::test_agent_result_exposes_successful_transcript_for_saved_verify` |
| Structural git checks for causal claims | `src/cairn/verify.py::_structural_change_errors`, `codeintel.py` (`changed_paths`, `has_symbol`, `normalize_relpath`) | `tests/test_verify.py::test_verifier_structural_checks_are_optional_but_repo_grounded`, `tests/test_cli.py::test_verify_cli_structural_gate_and_bad_inputs`, `tests/test_codeintel.py` (12 tests) |
| Embedded memory report, hash and index binding | `src/cairn/memory.py` (`report_json`, `_check_report_binding`, `_check_index_row`, `revalidate`) | `tests/test_memory.py::test_embedded_report_hash_and_causal_metadata_are_revalidated`, legacy-call compatibility test |
| Home benchmark, stack marquee, comparison chart, showcase/closing, privacy page, motion and accessible FAQ | `ui/index.html`, `ui/privacy.html`, `ui/app.js`, `ui/privacy.js`, `ui/styles.css` | `tests/test_ui.py` (17 tests), headless Edge/CDP checks in section 3 |
| Benchmark scorecard (tokens, cost, wall time, p50/p95, memory precision) | `evals/runner.py`, `cli.py::_cmd_bench` | `tests/test_runner.py`, `tests/test_evals.py`, eval gate output |
| Reproducible checks (`verify.py`, CI matrix, offline tests) | `scripts/verify.py`, `.github/workflows/ci.yml`, `tests/test_offline.py` | Local verify run, offline socket-blocking tests |
| Distribution docs (`llms.txt`, `SKILL.md`, example workflow) | root files, `examples/github-actions/incident-triage.yml` | Present and cross-linked from README; workflow is documentation and is not executed in CI |

### 0.2.0 items

| Claim | Implementation | Verification |
|---|---|---|
| Git-native read-only code tools | `src/cairn/codeintel.py`, `tools.py` schemas | `tests/test_codeintel.py` (12 tests), `tests/test_tools.py` |
| Grounding verifier | `src/cairn/verify.py`, retry integration in `loop.py` | `tests/test_verify.py` (12 tests), `tests/test_security.py` verifier cases, loop retry tests |
| Approved incident memory | `src/cairn/memory.py`, `cli.py` | `tests/test_memory.py`, `tests/test_cli.py` |
| Retrieval-ranked memory | `src/cairn/memory.py::retrieve` | `tests/test_memory.py` retrieval/threshold/ranking cases |
| `cairn memory` and `cairn bench` verbs | `src/cairn/cli.py` | `tests/test_cli.py`, `tests/test_runner.py`, eval gate |
| Deterministic demo repository | `fixtures/demo_repo/build.py` | `fixtures/demo_repo` fixed SHAs, `scripts/build_cassettes.py`, evals |
| Exact-localization eval scoring | `evals/runner.py` | `tests/test_evals.py`, gate `4/4` |
| Record/replay request hashes | `src/cairn/providers.py` (`canonical_request_hash`, `RecordingProvider`, `MockProvider`) | `tests/test_recording.py` (10 tests), `cassette_stale` tests |
| OpenAI-compatible provider | `src/cairn/providers.py::OpenAICompatibleProvider` | `tests/test_providers.py`, security URL/redirect tests |
| Live `--record` verification | `src/cairn/cli.py`, `loop.py`, `RecordingProvider` | `tests/test_recording.py`, `tests/test_harness_output.py::test_record_requires_a_live_provider` |
| CLI presentation (`--format markdown`, `--quiet`, quiet JSON) | `src/cairn/formatters.py`, `cli.py` | `tests/test_formatters.py`, `tests/test_harness_output.py` |
| Renamed to Cairn (package/module/verbs/settings) | `pyproject.toml`, `src/cairn/`, `CAIRN_*` config | Import/CLI tests, README/SKILL quickstarts |
| No implicit mock or canned report | `cli.py` provider selection, `config.py` | CLI tests, recording refusal test |
| Schema with quote/ref and structured `causal_change` | `src/cairn/output.py` | `tests/test_output.py`, `tests/test_verify.py` |
| Telemetry fixtures outside repo sandbox | `fixtures/telemetry/`, `guardrails.py` | `tests/test_guardrails.py`, `tests/test_tools.py` |
| Honest scripted cassettes with request hashes | `evals/cassettes/`, `scripts/build_cassettes.py`, `evals/runner.py` | Cassette metadata + freshness/replay tests; README honesty note |
| Blameless filter refinement | `src/cairn/memory.py` (`_check_blameless`) | `tests/test_memory.py` blame and ordinary-phrase cases |
| Removed demo scaffolding | repository tree | No remaining references; tests pass |
| Fixed: off-by-default `run_cmd`, confined `read_file`, no replayed `--record`, loud stale cassettes | `guardrails.py`, `tools.py`, `cli.py`, `providers.py` | `tests/test_guardrails.py`, `tests/test_tools.py`, `tests/test_harness_output.py`, `tests/test_recording.py` |

### Added during this audit pass

- Security hardening across code intelligence, guardrails, tools, telemetry,
  memory, providers, verifier, output schema and CLI; 23 regression tests in
  `tests/test_security.py`.
- Self-contained static UI in `ui/` with a deterministic generator
  (`scripts/build_ui_data.py`) and seventeen UI tests in `tests/test_ui.py`,
  including the competitive benchmark, comparison bar chart, home-screen
  benchmark strip, stack marquee, showcase/closing sections, standalone privacy
  and security page, accessible FAQ structure, motion hooks and
  reduced-motion fallbacks.
- Product-gap closure: standalone `cairn verify` with saved transcripts and
  structural git checks, embedded report/hash/index binding in memory, and
  platform-safe path handling in code intelligence, covered by new tests in
  `tests/test_cli.py`, `tests/test_verify.py`, `tests/test_loop.py`,
  `tests/test_memory.py` and `tests/test_codeintel.py`.
- Supply-chain files: pinned CI actions, `.github/dependabot.yml`,
  `.github/workflows/codeql.yml`, `.github/workflows/pages.yml`.
- `docs/AUDIT.md` (this file) and updated README/CHANGELOG/SECURITY/ARCHITECTURE/
  SKILL/llms/.env.example docs.

---

## 2. Security hardening in this pass

Threat model: model output, telemetry, repository content and retrieved memory
are untrusted. The harness is read-only and proposes remediation; it never
executes it. The changes below close concrete gaps found while reviewing the v0.2
code and are covered by `tests/test_security.py` (23 tests).

| Area | Hardening | Evidence / tests |
|---|---|---|
| Git environment | Child git processes use a minimal environment: inherited `GIT_*` knobs and secrets dropped, `GIT_CONFIG_GLOBAL` set to the null device, `GIT_CONFIG_NOSYSTEM=1`, `GIT_TERMINAL_PROMPT=0`, `GIT_LITERAL_PATHSPECS=1`; optional `GIT_CONFIG_COUNT` overrides keep `safe.directory` scoped to one repo; no ext-diff/textconv | `codeintel._git_env`, `tests/test_security.py::test_git_env_is_scrubbed_of_inherited_knobs`, `test_git_commands_ignore_hostile_git_env` |
| Bounded work | `_run_git` caps stdout bytes; `read_at_commit` caps `MAX_FILE_AT_COMMIT`; `read_file` caps `MAX_READ_BYTES`; `run_cmd` has wall-clock timeout, bounded captured output, concurrent reader threads and kills the process; tool results are truncated head+tail | `codeintel.py`, `tools.py::_run_bounded`, security tests for output cap, oversize commit read, bounded `read_file`, scrubbed `run_cmd` env/cwd |
| `run_cmd` | Policy validates argv length/arg length/type/NUL, uses the scrubbed environment and `cwd` confined to the sandbox root, still disabled unless `CAIRN_ALLOW_RUN_CMD=1` and argv allowlisted; not advertised when disabled | `guardrails.py::check_command`, `tools.py`, `test_command_policy_bounds_argv`, `test_run_cmd_uses_scrubbed_env_and_sandbox_cwd`, `test_policy_does_not_advertise_dangerous_tool_by_default` |
| Paths and patterns | `Policy.resolve_path` rejects NUL before resolving and resolves symlinks/`..`; code tools reject absolute paths, `..`, drive/UNC escapes and NUL; explicit empty `path` is rejected rather than treated as absent; search patterns and SHAs are length/format checked | `guardrails.py`, `codeintel.py`, tests `test_resolve_path_rejects_nul`, `test_codeintel_rejects_bad_paths_and_patterns` |
| Telemetry files | `FilesSource` only reads regular non-symlink files under the source root, enforces `MAX_FILE_BYTES` while reading, and treats missing/malformed files as empty | `telemetry.py`, `test_telemetry_bounds_and_symlink_containment` |
| Memory files | Notes larger than `MAX_NOTE_BYTES` or symlinks are skipped; approver/resolution lengths bounded; `index.jsonl` is rebuilt atomically through a temp file in the directory; refuses to write through a symlinked index; creates notes exclusively; approved notes embed canonical `report_json` plus `report_sha256`, and revalidation recomputes the report hash, checks causal metadata against the embedded report and matches the index row | `memory.py`, `test_memory_skips_oversized_notes`, `test_memory_rejects_oversized_approver_and_resolution`, `test_memory_skips_symlink_notes_and_refuses_symlink_index`, `test_embedded_report_hash_and_causal_metadata_are_revalidated` |
| Provider URL and redirects | `CAIRN_BASE_URL` must be non-empty http(s), no credentials/query/fragment/whitespace/control chars; remote hosts require HTTPS; plain HTTP only for loopback, or explicitly with `CAIRN_ALLOW_INSECURE_HTTP=1`; redirects are never followed (no Authorization forwarding); response size capped at 4 MiB | `providers.py::_validate_base_url`, `_NoRedirect`, `test_provider_url_policy`, `test_provider_refuses_redirects` |
| Cassettes | Loading validates byte cap, JSON shape, response/message types, tool-call argument types, usage numeric types and turn limits; saving writes atomically with temp-file perms and refuses malformed data | `providers.py`, `test_cassette_validation_rejects_malformed_shapes` |
| Verifier | Quotes must be at least 4 characters with verifiable alphanumeric content; `ref` (when present) must appear in that tool's output; commit prefixes only match at a hex-token boundary (not inside a longer SHA); symbols need token boundaries; every SHA cited in `root_cause` (including full 40-char SHAs) must agree with `causal_change`; schema caps quote at 4000 chars and bounds evidence/fields; with a repository, `verify_report` proves commit existence, changed path and token-boundary symbol; transcripts are version/type validated and size-bounded at the CLI | `verify.py`, `codeintel.py`, `output.py`, `cli.py`, verifier tests in `test_security.py`, `test_verify.py` and `test_cli.py` |
| Prompt injection posture | Tool output and retrieved notes are explicitly marked untrusted data in the system prompt; output is truncated; report claims are grounding-checked; no remediation tool exists | `loop.py` prompt, verifier, architecture/security docs |
| CLI inputs | Alerts capped at 8,000 chars; `remember` report file/stdin capped at `MAX_REPORT_BYTES` with bounded reads; `verify` report/transcript files or stdin are bounded and only one may be stdin; save outputs fail cleanly; failures exit non-zero with a plain error | `cli.py`, `test_cli_rejects_oversized_alert`, `test_verify_cli_structural_gate_and_bad_inputs` |
| Web/UI supply chain | Static UI has strict CSP (`default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; connect-src 'none'; base-uri 'none'; form-action 'none'`), no inline scripts/styles/handlers, no external requests/fonts, and DOM creation uses `textContent` only (no `innerHTML`, `eval`, `new Function`); animations are CSS/vanilla JS with reduced-motion fallbacks; CI actions pinned to commit SHAs; Dependabot + CodeQL configured | `ui/`, `tests/test_ui.py`, `.github/workflows/*.yml`, `.github/dependabot.yml` |

### Security caveats

- The blameless filter is a guardrail, not a semantic proof; humans still review
  memory notes.
- Prompt injection is mitigated (grounding, truncation, no remediation action)
  but not solved; keep a human in front of any suggested fix or external action.
- The browser verifier is a deterministic mirror for the demo. Python
  `verify.py` is the enforcement point in the loop; if you change one, update
  the other — `tests/test_ui.py` compares both outputs on every preset.
- Symlink tests skip on Windows hosts without symlink privilege; CI runs on
  Ubuntu where they execute.
- The static UI's CSP meta is defense-in-depth; GitHub Pages also serves HTTPS.
  There is no server-side component in `ui/`.
- Legacy incident notes without the embedded `report_json`/index fields remain
  readable and still get git commit/path/symbol checks, but only newer notes get
  full report-hash and index-row binding. Transcript-only `cairn verify` proves
  transcript grounding; structural git facts require `--repo` (or a repo-aware
  `verify_report` call, as in the loop).

---

## 3. Static UI

Files:

- `ui/index.html` — static page; sections in order: hero replay terminal
  (with "Compare the field" CTA), home benchmark strip `#home-benchmark`, stats
  strip, stack marquee `#stack` ("No customer logos yet", no pause control),
  why/flow (with static `#flow-connectors` SVG inside `.flow-wrap`), verifier
  workbench, benchmark scorecard, competitive landscape benchmark `#landscape`
  (statement, comparison bar chart `#bench-rows`, proof counts, matrix, peer
  cards), memory ledger, security (with `privacy.html` link), accessible FAQ
  button/region accordion, showcase card `#showcase` (verify/replay/memory
  tabs), full-bleed closing CTA `#adopt` with CSS topographic contours, footer;
  plus `#toast` status region.
- `ui/privacy.html` — standalone privacy & security page linked from the
  primary nav, `#security` section, closing CTA and footer; sections cover the
  static site, data locations, security model, limits/non-goals and private
  vulnerability disclosure, with the same strict CSP as the index.
- `ui/privacy.js` — reveal-only script for the privacy page (no network, no
  storage, no HTML injection).
- `ui/styles.css` — monochrome dark editorial theme: original grayscale
  landscape backdrop with fixed legibility scrim, frosted-glass header and cards,
  serif display headings, clean sans body text and mono labels; semantic
  green/red only for pass/fail state; responsive to 390 px; home benchmark
  proof reel/pills, stack marquee, benchmark bar chart, showcase code panel,
  closing contours, FAQ CSS grid fold, flow connector strokes, reveal/chip-pop,
  shimmer, count-up/toast transitions, focus-visible styles, legal-page styles
  and complete `prefers-reduced-motion: reduce` overrides.
- `ui/assets/background.webp` — original procedural grayscale landscape backdrop
  (2400x1350, generated locally; no third-party imagery).
- `ui/app.js` — renders all generated content from `window.CAIRN_DATA` using
  `textContent`; wires preset buttons, live form edits, reset and verdict, the
  home benchmark, landscape matrix and comparison chart, stack marquee, showcase
  tabs, accessible FAQ state (`aria-expanded`, `aria-hidden`, `inert`), scroll
  reveals/shimmer/proof reels, count-up stats, SVG flow connectors with
  `ResizeObserver`/font/load redraws, and toast announcements.
- `ui/verifier.js` — UMD browser/Node mirror of `src/cairn/verify.py` (transcript
  grounding; repo structural checks remain Python-side).
- `ui/data.js` — generated artifact; do not edit by hand.
- `ui/favicon.svg` — inline local icon.
- `scripts/build_ui_data.py` — builds the demo repo, replays
  `evals/cassettes/disk_full.json`, runs `verify_report` on grounded and tampered
  reports, writes/revalidates an approved memory note in a temp directory
  (with name and directory for index binding), runs the benchmark scorecard,
  reads successful `AgentResult.tool_outputs`, derives the competitive
  benchmark proof counts from those same runs, and emits deterministic JSON.
- `scripts/build_ui_background.py` — optional dev generator for the original
  backdrop image (Pillow + numpy; not a runtime dependency).

Regenerate and check:

```bash
python scripts/build_ui_data.py
python scripts/build_ui_data.py --check
```

Preview locally:

```bash
python -m http.server 8000 -d ui
# open http://127.0.0.1:8000/
```

Or open `ui/index.html` directly; scripts are local, and no network requests are
made.

Determinism: `ui/data.js` contains no wall-clock timestamps or temp paths; the
memory approval timestamp is fixed at `2026-12-24T00:00:00+00:00`, and the demo
repo path in the stale-note message is sanitized to `<demo-repo>`. Tests assert
freshness, invariants, no temp paths, HTML/CSP rules, no inline handlers/styles,
no HTML-injection sinks, existing DOM ids, Node syntax checks, landscape
benchmark sourcing/honesty/proof parity, home benchmark order/hooks/data parity,
new section order/motion hooks, stack marquee, chart, showcase and closing
reduced-motion CSS invariants, privacy-page lockdown/content/self-containment,
FAQ button/region accessibility structure, motion/reduced-motion CSS invariants,
and Python/JS verifier parity on all five presets.

### Competitive benchmark

The `#landscape` section compares Cairn with six systems reviewed from their
public product pages and documentation on 2026-12-24:

- incident.io Investigations — https://incident.io/ai
- Resolve.ai — https://www.resolve.ai/
- Traversal — https://www.traversal.com/
- Rootly Atlas — https://rootly.com/ai
- NeuBird — https://www.neubird.ai/
- HolmesGPT — https://github.com/HolmesGPT/holmesgpt

What these systems solve publicly: hosted telemetry correlation, alert triage,
evidence-backed RCA narratives, approval-gated remediation and incident memory
inside their platforms; the open-source agent queries live stacks read-only with
broad integrations. What none of them expose publicly as a user-runnable check:
a per-claim verbatim quote verifier over a captured transcript, causal claims
bound to real git commit/path/symbol objects, approval/report-SHA/git-revision
memory revalidated locally against the repository, and deterministic offline
replay with stale-cassette detection.

The section labels these as **public capability claims, not hands-on tests**;
"not claimed" means not stated in the material reviewed, not proof of absence.
The matrix deliberately includes a row where Cairn is `no` (live integrations,
alerting and autonomous remediation), and the measured proof strip is computed
from the same generated verifier presets, replay scorecard and memory ledger —
never hand-written. Regenerate `ui/data.js` after editing peers, matrix rows or
the disclosure in `scripts/build_ui_data.py`.

Inside the same section, `#bench-rows` adds a monochrome segmented bar chart
derived at runtime from `data.landscape.matrix` (no peer claim or number is
hand-copied into markup): one Cairn row, one row per hosted peer grouped as
"Hosted AI SRE · category read", and HolmesGPT. Each of the six segments matches
one capability in matrix order, readouts count `full` / `partial` / `not
claimed` from the matrix, and a capability key plus footnote keep the
category-level hosted read explicit.

### Home benchmark, new sections and motion

`#home-benchmark` sits after the hero and before the stats strip. Its four proof
cards (`1/1` grounded accepted, `4/4` tampered rejected, `4/4` replay cases,
`1/1` memory revalidated) use the same `proofCardSpecs` data as `#landscape`, its
proof reel lists the five measured facts (duplicated group `aria-hidden="true"`),
and its six peer pills, gap line (rows with `cairn === "no"`), disclosure and
reviewed date are rendered from `data.landscape`. The hero CTA "Compare the
field" links here, and a "Full matrix" link continues to `#landscape`.

Beneath the stats strip, `#stack` (`setupStackMarquee`) builds two
opposite-scrolling rows from local `STACK_ROWS` — stack pieces, file formats and
model paths actually present in this repository - duplicated once with
`aria-hidden="true"` for a seamless loop. It carries the honest note "No customer
logos yet" and has no pause button; its CSS animation runs only while the strip
is in view, and each group spans at least the viewport (`min-width: 100vw`,
reset to `min-width: 0` under reduced motion) so the duplicated group never
shows beside the first on wide screens.

After the FAQ, `#showcase` (`setupShowcase`) is a background-image feature card
with `verify`, `replay` and `memory` tabs. Code-panel lines are generated at
runtime from `data.showcase`, `data.verifier.tool_outputs` and
`data.memory.approved`; tabs switch `aria-pressed`, file label, status chip and
lines. `#adopt` is the full-bleed closing CTA: pure CSS repeating-radial-gradient
topographic contours, the serif "That's the whole harness. No frills. Just
proof." statement, and GitHub plus privacy buttons.

`ui/privacy.html` + `ui/privacy.js` is the standalone privacy and security page,
linked from the nav, `#security` section, closing CTA and footer. It covers this
static site, where data lives in Cairn, the threat model, limits/non-goals and
private vulnerability disclosure under the same CSP and content rules as the
index.

Motion stays monochrome and self-contained: section reveals and chip/pill pops
via `IntersectionObserver`, a pause-on-hover/focus proof reel, the
opposite-scrolling stack marquee, sequential benchmark bar growth, showcase
code-line reveals with a blinking caret, slow closing-contour drift, a slow
staggered shimmer on the home proof cards, count-ups for `.stat strong` and
proof totals, a sliding verifier toast, SVG flow connectors with `pathLength=1`
redrawn on layout changes, and an accessible FAQ button/region accordion with a
CSS grid fold. `prefers-reduced-motion: reduce` staticizes every effect, hides
the duplicate reel/marquee groups and caret, wraps the marquee, keeps all
reveals, segments, code lines and connectors fully visible, and stops contour
drift and shimmer; `app.js`/`privacy.js` also skip observers/count-ups when
reduced motion is requested.

Browser checks performed during this audit (headless Edge/Chromium):

- Opened via `http://127.0.0.1` and `file://`.
- Initial preset renders `PASS · every claim grounded in tool output` and
  `matches Python verifier · 0 errors`.
- Selecting `tampered_quote` switches the verdict to fail with one error; fixing
  the quote passes; entering `not-a-sha` produces three errors; reset restores the
  active preset.
- Layout checked at 390 px and 1440 px with no horizontal page overflow.
- Home benchmark: 4 proof cards, 2 reel groups / 5 facts with the duplicate
  `aria-hidden="true"`, 6 peer pills, gap text and reviewed date present; reveal,
  pills, shimmer and reel animation states settle correctly; the reel runs in
  view and pauses on focus. Stats count up to `4/4`, `4/4`, `6`, `MIT`.
- Flow: 5 paths all `pathLength=1`; desktop paths route through the row gap
  (serpentine wrap) and mobile paths draw vertically in one column; stroke dash
  settles at `0`.
- FAQ: only item 1 starts open with correct `aria-expanded`/`aria-hidden`/`inert`;
  opening item 2 closes item 1; closing item 2 leaves all closed.
- Toast: verifier submit shows the PASS announcement and hides after ~3 s.
- Reduced motion: reel animation `none`, duplicate group `display: none`,
  reveals/pills fully opaque with no transform, shimmer `none`/hidden, connector
  dash `0` with no transition, FAQ/toast transitions `0s`, and final stat/proof
  values unchanged.
- Stack marquee: 9 unique marks per row duplicated once (`aria-hidden="true"`),
  18 `.stack-mark` nodes per row; computed animation `stack-marquee-scroll` runs
  46 s normal on row A and reverse on row B; each `.stack-marquee-group` is at
  least 1440 px wide at a 1440 px viewport so only one copy of the row is visible
  at a time; no pause toggle exists in the markup, and hover/focus still pauses
  the animation while the strip is in view.
- Comparison chart: 3 group labels ("In-repo proof", "Hosted AI SRE · category
  read", "Open-source SRE agent"), 7 rows (Cairn, 5 hosted peers, HolmesGPT),
  6 segments per row; computed readouts are `5/6` for Cairn and `1/6` for each
  hosted peer and HolmesGPT; summary, capability key, footnote and per-bar
  `aria-label`s are present, and segments settle at transform `none`.
- Showcase and closing: the default verify tab renders `.cairn/verify.json` /
  `grounded` with six code lines and a caret; replay and memory tabs switch
  `aria-pressed`, file, status (`offline`, `revalidated`) and code lines; lines
  settle opaque. Closing contours compute `contours-drift`; the heading is 92 px
  at 1440 px and 44 px at 390 px, with CTA buttons fitting at both widths.
- Privacy page: title "Privacy & security — Cairn", only `privacy.js` loaded,
  six section anchors, 6 summary cards, 7 data-table rows, 8 limit cards and
  `aria-current="page"` on the active nav item; the table scrolls inside
  `.table-scroll` at 390 px (316 px visible / 720 px scroll) without page
  overflow, and the limits grid collapses to one column.
- New layout checks at 390 px: no horizontal page overflow; comparison rows use
  the `"peer readout" / "bar bar"` grid; the showcase panel (316 px) fits inside
  the card (358 px); closing actions fit; desktop and mobile privacy views show
  no page overflow.
- Reduced motion for the new sections: stack marquee animation `none` with
  duplicate hidden, benchmark segments and showcase lines fully visible with no
  transform, code caret hidden, and closing contours static.

Deployment: `.github/workflows/pages.yml` checks data freshness and deploys `ui/`
to GitHub Pages on pushes to `main` (or manual dispatch). Enable **Settings →
Pages → Build and deployment → GitHub Actions** once on the repository; the
workflow fails at `configure-pages` until this is done, and it does not run
from an unmerged branch. PR #10 was merged on 2026-12-24 (`b89ded4`). PR #13
(`feat/competitive-benchmark`) merged on 2026-12-25 (`4c5bebd`), carrying the
sourced benchmark, product-gap fixes and home benchmark/motion changes; PR #14
(`fix/codeql-action-v4`) merged on 2026-12-25 (`2c935a1`), bumping both CodeQL
action steps to v4.39.7 and superseding Dependabot PRs #12 and #4. The follow-up
PR on `feat/ui-showcase-privacy` (PR #15) carries the stack marquee, comparison
chart, showcase, closing CTA and privacy page; it is left open for maintainer
review and is not merged by this pass. PR #1 was merged on 2026-12-23 (`882e225`,
containing the rename/code-intelligence commit `f263236`).

---

## 4. Verification log

Run from the repository root on 2026-12-25:

```text
python scripts/build_ui_data.py --check   # ui/data.js is up to date
ruff check .                              # All checks passed!
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -q
python evals/runner.py                    # PASSED 4/4 (100%), memory=4/4
python scripts/verify.py                  # verify: 4/4 checks passed
```

Test count: **198 tests** collected — **196 passed, 2 skipped** on the Windows
checkout (Python 3.12). The two skips are the symlink tests in
`tests/test_security.py` that require symlink privilege; Linux CI (Python 3.11 and
3.12) runs them. `tests/test_ui.py` (including the Node v24 verifier parity and
syntax checks), `tests/test_security.py` and `tests/test_demo.py` passed along with
the loop, verifier, memory, CLI, provider and code-intelligence suites;
`evals/test_evals.py` ran all 4. The browser checks were performed separately
with headless Edge at 1440 px and 390 px; they confirmed the three five-second
answers above the fold, the four-step `#journey`, the 960×600 local GIF loading
from the same origin, the `cairn demo` hero terminal, the replay showcase view,
no console errors or external requests, no horizontal overflow, and reduced-motion
flattening.

Benchmark scorecard (deterministic scripted cassettes):

- `bad_deploy`, `slow_query`, `disk_full`, `ci_test_failure`: status `ok`, 6
  steps, 700 input / 180 output tokens each, $0.0000 (2800/720 total), memory
  precision `4/4`, gate `PASSED 4/4`.
- The cassettes, the `cairn demo` sample and its GIF are scripted benchmarks
  against the deterministic demo repo and a synthetic job log, not live-model
  recordings or real GitHub Actions runs. They still verify request hashes, tool
  behavior and grounding end to end.

---

## 5. Residual risks and follow-ups

1. **No live-model benchmark in CI.** The four-case scripted gate stabilizes
   prompts, tool schemas, telemetry, memory and grounding, but it is not an
   accuracy benchmark for a particular hosted model. Use `--record` on real
   alerts to extend the dataset before making broad model-performance claims.
2. **Prompt injection is mitigated, not eliminated.** Keep human review in front
   of suggested remediation and any new tools that add write or network actions.
3. **GitHub-side configuration.** CodeQL, Pages and Dependabot take effect once
   the workflows are on the default branch (or opened as PRs). Pages requires
   enabling GitHub Actions as the source; until then the `pages` workflow fails
   at `configure-pages` with `Get Pages site failed ... Not Found`. Branch
   protection or required checks for `codeql` and `ci` are repository settings,
   not files in this change.
4. **UI/Python verifier parity is test-enforced, not shared code.** The Python
   verifier is authoritative; the JS mirror is demo-only over transcript
   grounding. Structural repository checks (`--repo` / `verify_report(..., repo=)`)
   are implemented only in Python and require the repository on disk; the
   browser mirror cannot and does not claim to prove them. The parity test fails
   if preset error text or ordering diverges.
5. **Legacy memory notes and transcript-only verification are weaker paths.**
   Notes written before the report embedding/index binding still receive git
   commit/path/symbol validation and, when a recorded SHA-256 exists, hash-format
   checks, but full report-binding and index-row checks apply to notes created
   with the embedded `report_json`. Likewise `cairn verify` without `--repo`
   proves transcript grounding only; run with `--repo` in CI for structural git
   guarantees.
