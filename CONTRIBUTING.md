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

No API key is required for the test suite, linter or eval gate: they run offline against deterministic scripted cassettes. CI makes no live model calls.

## Verify before you push

```bash
ruff check .
pytest -q                 # unit, behavioral, CLI, demo and eval tests
python evals/runner.py    # readable eval gate, must be PASSED 4/4 (100%)
python scripts/build_ui_data.py --check   # generated UI data is fresh
python scripts/verify.py  # runs lint, tests, UI-data check and evals offline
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
- **Keep the public claim truthful.** Cairn is a read-only CLI, not a GitHub App, and has no native GitHub or other vendor API integration. GitHub Actions usage is plain CLI steps (`workflow_run`, `gh run view --log-failed`, `--source-dir`). Do not present the scripted demo, GIF or benchmark as live-model recordings or real Actions runs.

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

### Change memory or the report schema

- Update `src/cairn/output.py`, `src/cairn/verify.py` and `src/cairn/memory.py` together when a field is added or changed.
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
