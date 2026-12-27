# Contributing

Thanks for looking. Cairn is a small harness with a deliberately strict safety and grounding contract, so contributions that make that contract clearer or stronger are as welcome as features.

## Setup

```bash
git clone https://github.com/mahekmee/triage-agent.git
cd triage-agent
python -m venv .venv
source .venv/bin/activate        # Windows: .\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
```

Add `anthropic` if you are working on the Anthropic adapter:

```bash
pip install -e ".[dev,anthropic]"
```

No API key, GitHub token or network is required for the test suite, linter, eval gate or benchmark baseline: they run offline against deterministic scripted cassettes and an in-memory synthetic GitHub transport. CI makes no live model or live GitHub API calls.

## Verify before you push

```bash
ruff check .
pytest -q                 # unit, behavioral, CLI, demo, security, benchmark and eval tests
python evals/runner.py    # readable legacy eval gate, must be PASSED 4/4 (100%)
cairn benchmark run       # 112-case synthetic deterministic baseline (needs PYTHONPATH=src from a clone)
python scripts/build_ui_data.py --check   # generated UI data is fresh
python scripts/verify.py  # runs lint, tests, UI-data check, evals and benchmark baseline offline
```

The same checks run in CI on Python 3.11 and 3.12. If an unrelated ambient pytest plugin causes collection errors locally, isolate the environment with `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 pytest -q` (or let `scripts/verify.py` handle it).

## Working on the demo and docs

- `cairn demo` (or `python scripts/demo.py`) runs the bundled synthetic failed-workflow sample offline. It uses `fixtures/ci/failed-workflow/logs.txt`, the deterministic demo repository from `fixtures/demo_repo/build.py`, and `evals/cassettes/ci_test_failure.json`. After changing the demo task, prompt, tools, fixtures or cassette, run `python scripts/build_cassettes.py` and `python scripts/build_ui_data.py`.
- `python scripts/build_demo_media.py` regenerates `ui/assets/cairn-demo.gif` from a real offline demo run plus a fresh `verify_report` pass. It needs Pillow and a local TrueType font and is not run in CI; the committed GIF is checked by `tests/test_ui.py` (dimensions, at least 12 frames, 60–90 s, under 2 MB).
- Keep the honesty labels on the demo, GIF and benchmark: scripted deterministic offline replay of a synthetic sample — not a live-model recording and not a real GitHub Actions run. `docs/DEMO.md` records the scene script and regeneration command.
- Keep the docs' sample report verbatim in sync with `cairn demo --quiet --format markdown`; `README.md` and `docs/EVIDENCE.md` quote it.

## The rules that matter

- **Preserve the invariant:** no claim without a quote, no memory without a grounded report, no causal claim without a change.
- **Do not change agent behavior without a test or eval that would catch a regression.** Prompts, tool descriptions and schemas are code. Changing them alters request hashes, so scripted cassettes go stale — the eval will tell you, and you should regenerate them intentionally.
- **Keep code tools read-only and sandboxed.** No shell execution for git; use argv lists, timeouts, bounded output and relative-path validation. Do not return author names or emails in code-tool output.
- **Keep agent output untrusted.** Model output is schema-validated and grounding-verified before it becomes a report or memory. Do not add a path that bypasses either check.
- **Blameless records.** Incident memory rejects explicit blame and identifying language; keep reports focused on systems and contributing factors.
- **Keep the public claim truthful.** Cairn is a read-only CLI, not a GitHub App or hosted service. GitHub Actions usage is offered two ways: the REST integration example (`examples/github-actions/investigate-failed-run.yml`, `cairn github investigate`) and the legacy `gh run view --log-failed` + `cairn triage --source-dir` example. Do not present the scripted demo, GIF, eval gate or synthetic benchmark as live-model recordings, real Actions runs or real-repository accuracy. Live-model benchmark mode and the REST integration must stay opt-in and unmeasured in CI unless credentials are explicitly configured.
- **Keep evidence immutable and verification deterministic.** Collection modules never call a model. Only `claims.py`/`reporting.py` decide statuses; a model-supplied status field is rejected. Causal claims are never `verified`, `established_root_cause` is always null, and unknown evidence IDs are rejected. Collection failures become non-`ok` evidence plus `collection_issues`, not silent drops.
- **Never expose secrets.** Tokens and API keys stay out of prompts, logs, reports, artifacts and error messages; extend `scrubbing.py` patterns and tests when adding a new secret shape. Keep GitHub permissions read-only in examples.

## Common changes

### Add a tool

1. Define a `ToolSpec` in `src/cairn/tools.py` (name, description, JSON Schema, timeout, result cap). The description is part of the prompt — be specific and tell the model how to cite exact output.
2. Implement the handler in `tools.py`, register it in `build_registry`, and add it to `ALL_SPECS`.
3. Add its name to `DEFAULT_TOOLS` in `config.py` only if it is safe by default; dangerous tools need a separate policy gate.
4. Add a test in `tests/test_tools.py` covering success, a failure path and (if relevant) containment.
5. If it affects prompts/tool specs, regenerate cassettes with `python scripts/build_cassettes.py` and run the eval gate.

### Add an eval scenario

1. Plant a deterministic commit and change in `fixtures/demo_repo/build.py` (fixed filenames, timestamps and LF bytes; no author identity in evidence).
2. Add telemetry that corroborates the fault in `fixtures/telemetry/<name>.json`, outside the repository sandbox.
3. Add an isolated memory note in `fixtures/memory/` if the scenario should retrieve past context.
4. Add a scripted scenario to `scripts/build_cassettes.py` whose evidence quotes are asserted to exist in real tool output, then run `python scripts/build_cassettes.py`.
5. Add a `Case(...)` row to `DATASET` in `evals/runner.py` with expected keywords, planted commit key, exact path and symbol.
6. Run `python evals/runner.py` and `pytest -q`.

### Add a provider

Implement the `Provider` protocol in `src/cairn/providers.py` (one method: `complete`). Keep vendor SDK imports lazy so the base install stays dependency-light. Add it to `build_provider`, add wire-conversion/failure tests in `tests/test_providers.py`, and update `LIVE_PROVIDERS` in `cli.py` if it is a live provider.

### Change evidence collection, verification or the benchmark

- Add or change normalized evidence only in `evidence.py`/`collection.py`/`github_actions.py`; keep records frozen, hashed and replayable, and add tests for missing/expired/permission/rate-limit failures and tampered catalogs (`tests/test_evidence.py`, `tests/test_github_actions.py`, `tests/test_security_investigation.py`).
- Claim semantics live in `claims.py`; report shape and Markdown live in `reporting.py`. Add acceptance **and** rejection tests for statuses, unknown IDs, postdating changes and the causal cap (`tests/test_claims.py`, `tests/test_reporting.py`).
- Benchmark cases are synthetic: regenerate `benchmarks/dataset.json` with `python scripts/build_benchmark_dataset.py`, keep it ≥50 cases across the six categories plus incomplete-evidence abstention cases, and never present baseline output as live-model accuracy. `tests/test_benchmark.py` covers dataset shape, determinism, filters, metrics and live-mode provider refusal.
- CLI changes to `investigate`, `github investigate`, `report` or `benchmark run` need tests in `tests/test_cli_investigate.py` (exit codes, progress without `--quiet`, skip behavior for non-failure events).

### Change memory or the report schema

- Update `src/cairn/output.py`, `src/cairn/verify.py` and `src/cairn/memory.py` together when a legacy field is added or changed. The structured schema is separate in `reporting.py`; do not silently mix the two.
- Add verifier tests for rejection as well as acceptance, memory tests for refusal paths, and regenerate scripted cassettes if tool output or the prompt changes.

## Commit style

Use Conventional Commits scoped to the subsystem, for example:

```text
feat(codeintel): add pickaxe tool
fix(verify): reject mismatched causal symbol
test(memory): cover blame filter false positive
docs(readme): document replay hashes
```

Explain **why** in the commit body; the diff already shows what changed. Do not commit `.venv`, `.env`, caches, traces or `.demo-repo`.
