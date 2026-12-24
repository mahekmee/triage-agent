# Cairn v0.2 release audit

**Date:** 2026-12-24
**Scope:** `feat/cairn-v0.2` (`cairn-agent` 0.2.0 plus Unreleased) and the new
static UI in `ui/`.
**Method:** source and test review and local offline runs. This is an engineering
release audit, not a third-party penetration test.

There is no `docs/PLAN.md` in the repository. The plan of record is the
[CHANGELOG](../CHANGELOG.md) (Unreleased plus 0.2.0), so section 1 maps every
claimed feature to its implementation and verification.

---

## 1. Plan completeness

**Verdict: complete.** Every Unreleased and 0.2.0 item maps to code and passing
tests. Two areas were not previously covered by the plan and were added during
this pass: the security hardening regression suite (`tests/test_security.py`)
and the static UI (`ui/` + `scripts/build_ui_data.py` + `tests/test_ui.py`).

### Unreleased items

| Claim | Implementation | Verification |
|---|---|---|
| `files` telemetry connector (`--source-dir` / `CAIRN_SOURCE_DIR`) | `src/cairn/telemetry.py` (`FilesSource`, `build_source`), `config.py`, `cli.py`, `tools.py` | `tests/test_telemetry.py` (6 tests), loop wiring test |
| Memory signatures, derived `index.jsonl`, recency decay, `memory --why` | `src/cairn/memory.py` (`extract_signature`, `retrieve`, `refresh_index`), `cli.py` | `tests/test_memory.py` (signature/decay/index/why cases), `tests/test_cli.py::test_memory_why_and_forget` |
| Approval record (`approved_at`, `report_sha256`) | `src/cairn/memory.py` (`write_incident`, `format_incident_document`) | `tests/test_memory.py::test_write_incident_records_approval_hash_signature_and_index` |
| `cairn forget <id>` | `src/cairn/memory.py::forget_incident`, `cli.py` | `tests/test_memory.py::test_forget_incident_deletes_note_and_refreshes_index`, CLI test |
| Benchmark scorecard (tokens, cost, wall time, p50/p95, memory precision) | `evals/runner.py`, `cli.py::_cmd_bench` | `tests/test_runner.py`, `tests/test_evals.py`, eval gate output |
| Reproducible checks (`verify.py`, CI matrix, offline tests) | `scripts/verify.py`, `.github/workflows/ci.yml`, `tests/test_offline.py` | Local verify run, offline socket-blocking tests |
| Distribution docs (`llms.txt`, `SKILL.md`, example workflow) | root files, `examples/github-actions/incident-triage.yml` | Present and cross-linked from README; workflow is documentation and is not executed in CI |

### 0.2.0 items

| Claim | Implementation | Verification |
|---|---|---|
| Git-native read-only code tools | `src/cairn/codeintel.py`, `tools.py` schemas | `tests/test_codeintel.py` (10 tests), `tests/test_tools.py` |
| Grounding verifier | `src/cairn/verify.py`, retry integration in `loop.py` | `tests/test_verify.py` (10 tests), `tests/test_security.py` verifier cases, loop retry tests |
| Approved incident memory | `src/cairn/memory.py`, `cli.py` | `tests/test_memory.py`, `tests/test_cli.py` |
| Retrieval-ranked memory | `src/cairn/memory.py::retrieve` | `tests/test_memory.py` retrieval/threshold/ranking cases |
| `cairn memory` and `cairn bench` verbs | `src/cairn/cli.py` | `tests/test_cli.py`, `tests/test_runner.py`, eval gate |
| Deterministic demo repository | `fixtures/demo_repo/build.py` | `fixtures/demo_repo` fixed SHAs, `scripts/build_cassettes.py`, evals |
| Exact-localization eval scoring | `evals/runner.py` | `tests/test_evals.py`, gate `3/3` |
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
  (`scripts/build_ui_data.py`) and eleven UI tests in `tests/test_ui.py`,
  including a competitive benchmark sourced from public competitor pages.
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
| Memory files | Notes larger than `MAX_NOTE_BYTES` or symlinks are skipped; approver/resolution lengths bounded; `index.jsonl` is rebuilt atomically through a temp file in the directory; refuses to write through a symlinked index; creates notes exclusively | `memory.py`, `test_memory_skips_oversized_notes`, `test_memory_rejects_oversized_approver_and_resolution`, `test_memory_skips_symlink_notes_and_refuses_symlink_index` |
| Provider URL and redirects | `CAIRN_BASE_URL` must be non-empty http(s), no credentials/query/fragment/whitespace/control chars; remote hosts require HTTPS; plain HTTP only for loopback, or explicitly with `CAIRN_ALLOW_INSECURE_HTTP=1`; redirects are never followed (no Authorization forwarding); response size capped at 4 MiB | `providers.py::_validate_base_url`, `_NoRedirect`, `test_provider_url_policy`, `test_provider_refuses_redirects` |
| Cassettes | Loading validates byte cap, JSON shape, response/message types, tool-call argument types, usage numeric types and turn limits; saving writes atomically with temp-file perms and refuses malformed data | `providers.py`, `test_cassette_validation_rejects_malformed_shapes` |
| Verifier | Quotes must be at least 4 characters with verifiable alphanumeric content; `ref` (when present) must appear in that tool's output; commit prefixes only match at a hex-token boundary (not inside a longer SHA); symbols need token boundaries; every SHA cited in `root_cause` (including full 40-char SHAs) must agree with `causal_change`; schema caps quote at 4000 chars and bounds evidence/fields | `verify.py`, `output.py`, verifier tests in `test_security.py` and `test_verify.py` |
| Prompt injection posture | Tool output and retrieved notes are explicitly marked untrusted data in the system prompt; output is truncated; report claims are grounding-checked; no remediation tool exists | `loop.py` prompt, verifier, architecture/security docs |
| CLI inputs | Alerts capped at 8,000 chars; `remember` report file/stdin capped at `MAX_REPORT_BYTES` with bounded reads; failures exit non-zero with a plain error | `cli.py`, `test_cli_rejects_oversized_alert` |
| Web/UI supply chain | Static UI has strict CSP (`default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; connect-src 'none'; base-uri 'none'; form-action 'none'`), no inline scripts/styles/handlers, no external requests/fonts, and DOM creation uses `textContent` only (no `innerHTML`, `eval`, `new Function`); CI actions pinned to commit SHAs; Dependabot + CodeQL configured | `ui/`, `tests/test_ui.py`, `.github/workflows/*.yml`, `.github/dependabot.yml` |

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

---

## 3. Static UI

Files:

- `ui/index.html` — static page; sections: hero replay terminal, why/flow,
  verifier workbench, benchmark scorecard, competitive landscape benchmark,
  memory ledger, security, FAQ, adoption, footer.
- `ui/styles.css` — monochrome dark editorial theme: original grayscale
  landscape backdrop with fixed legibility scrim, frosted-glass header and cards,
  serif display headings, clean sans body text and mono labels; semantic
  green/red only for pass/fail state; responsive to 390 px, reduced-motion
  handling, focus-visible styles.
- `ui/assets/background.webp` — original procedural grayscale landscape backdrop
  (2400x1350, generated locally; no third-party imagery).
- `ui/app.js` — renders all generated content from `window.CAIRN_DATA` using
  `textContent`; wires preset buttons, live form edits, reset and verdict.
- `ui/verifier.js` — UMD browser/Node mirror of `src/cairn/verify.py`.
- `ui/data.js` — generated artifact; do not edit by hand.
- `ui/favicon.svg` — inline local icon.
- `scripts/build_ui_data.py` — builds the demo repo, replays
  `evals/cassettes/disk_full.json`, runs `verify_report` on grounded and tampered
  reports, writes/revalidates an approved memory note in a temp directory, runs
  the benchmark scorecard, derives the competitive benchmark proof counts from
  those same runs, and emits deterministic JSON.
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
benchmark sourcing/honesty/proof parity, and Python/JS verifier parity on all
five presets.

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

Browser checks performed during this audit (headless Edge/Chromium):

- Opened via `http://127.0.0.1` and `file://`.
- Initial preset renders `PASS · every claim grounded in tool output` and
  `matches Python verifier · 0 errors`.
- Selecting `tampered_quote` switches the verdict to fail with one error; fixing
  the quote passes; entering `not-a-sha` produces three errors; reset restores the
  active preset.
- Layout checked at 390 px and 1440 px with no horizontal page overflow.

Deployment: `.github/workflows/pages.yml` checks data freshness and deploys `ui/`
to GitHub Pages on pushes to `main` (or manual dispatch). Enable **Settings →
Pages → Build and deployment → GitHub Actions** once on the repository. The
workflow does not run from an unmerged branch. PR #1 was merged on 2026-12-23
(`882e225`, containing the rename/code-intelligence commit `f263236`); the
follow-up commits in this audit (`032d05b`, `b525d80`) are carried by PR #2 and
left open and unmerged for maintainer review.

---

## 4. Verification log

Run from the repository root on 2026-12-24:

```text
python scripts/build_ui_data.py --check   # ui/data.js is up to date
ruff check .                              # All checks passed!
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -q
python evals/runner.py                    # PASSED 3/3 (100%), memory=3/3
python scripts/verify.py                  # 4/4 checks passed
```

Test count: **174 tests** collected — **172 passed, 2 skipped** on the Windows
checkout (Python 3.12). The two skips are the symlink tests in
`tests/test_security.py` that require symlink privilege; Linux CI (Python 3.11 and
3.12) runs them. `tests/test_ui.py` ran all 11 tests (Node v24 available for the
JavaScript parity and syntax checks), and `evals/test_evals.py` ran all 4. The
JavaScript-language browser checks were performed separately with headless
Edge/Chromium, as described in section 3.

Benchmark scorecard (deterministic scripted cassettes):

- `bad_deploy`, `slow_query`, `disk_full`: status `ok`, 6 steps, 700 input / 180
  output tokens each, $0.0000, memory precision `3/3`, gate `PASSED 3/3`.
- The cassettes are scripted benchmarks against a real deterministic demo repo,
  not live-model recordings. They still verify request hashes, tool behavior and
  grounding end to end.

---

## 5. Residual risks and follow-ups

1. **No live-model benchmark in CI.** The three-case scripted gate stabilizes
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
   verifier is authoritative; the JS mirror is demo-only. The parity test fails
   if preset error text or ordering diverges.
5. **Dependabot splits the CodeQL action pair.** Open PRs #12 (`init` to v4.39.7)
   and #4 (`analyze` to v4.39.7) are both `mergeable=true` (no git conflict) but
   fail `codeql / analyze (python)` because all `github/codeql-action` steps in
   a workflow must run the same version. Group `github/codeql-action` in
   `.github/dependabot.yml` or bump both steps in one PR; never merge the halves
   separately. PR #10 was merged on 2026-12-24 (`b89ded4`).
