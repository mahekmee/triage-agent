# Providers and model configuration

Cairn separates the agent loop from model access behind a small `Provider` protocol (one method: `complete`). This page covers the live providers, the offline replay path and the settings that bound a run.

Cairn reads **process environment variables only**. It never auto-loads `.env`, `.env.local` or a config file. `.env.example` in the repository is a reference you can copy into your shell, CI secrets or service manager.

## Choosing a mode

| Mode | How | Network | Use for |
|---|---|---|---|
| Offline demo | `cairn demo` | None (blocked in tests) | First run, reviewing the legacy report format, reproducing the website data |
| Deterministic baseline | `cairn investigate --deterministic`, `cairn github investigate --deterministic` | None for local; GitHub REST only for `github` | Deterministic collection, classification and an honest `inconclusive` structured report with no model call |
| Replay | `cairn triage --replay <cassette.json>`, `cairn investigate --replay <cassette.json>` | None (plus GitHub REST if source is a run) | Re-running a recorded/scripted investigation deterministically |
| Live Anthropic | `CAIRN_PROVIDER=anthropic` | HTTPS to Anthropic | Live legacy triage or structured investigation with the optional Anthropic SDK |
| Live OpenAI-compatible | `CAIRN_PROVIDER=openai-compatible` | HTTPS (or loopback HTTP) to your endpoint | Local models (Ollama, vLLM, LM Studio) or any hosted OpenAI-compatible API |
| Record | `cairn triage --record <cassette.json>` | Live provider | Capturing a live legacy run so it can be replayed |

There is no implicit mock or canned report: live triage and structured investigation (without `--deterministic` or `--replay`) refuse to run without a configured live provider. The `mock` provider is test-only and used by the offline demo and evals; `cairn benchmark run --live` refuses mock and replay providers so scripted output is never reported as live accuracy.

## Anthropic

Requirements: Python extra `anthropic` (`pip install -e ".[anthropic]"` from a clone, or `pipx inject cairn-agent anthropic`).

```bash
export CAIRN_PROVIDER=anthropic
export CAIRN_MODEL=claude-sonnet-4-5
export ANTHROPIC_API_KEY=sk-ant-...
```

`ANTHROPIC_API_KEY` takes precedence for this provider; `CAIRN_API_KEY` is also accepted if you prefer one variable name. The adapter translates Cairn's messages, tool schemas and tool results to the Anthropic Messages API, caps response size and time, and reports token usage back to the budget and trace.

## OpenAI-compatible endpoints

The built-in stdlib adapter calls `POST {CAIRN_BASE_URL}/chat/completions` with a Bearer token when `CAIRN_API_KEY` is set. It works with Ollama, vLLM, LM Studio, OpenRouter and similar services.

```bash
export CAIRN_PROVIDER=openai-compatible
export CAIRN_BASE_URL=http://127.0.0.1:11434/v1
export CAIRN_MODEL=your-model
export CAIRN_API_KEY=            # blank for local Ollama
```

### URL rules

`CAIRN_BASE_URL` is validated before any request:

- must be an `http` or `https` URL with a host;
- must not embed credentials (`user:pass@`), a query string or a fragment;
- non-loopback hosts require `https`;
- plain `http` is allowed only for loopback (`localhost`, `127.0.0.1`, `::1`), or if you explicitly opt in with `CAIRN_ALLOW_INSECURE_HTTP=1`;
- redirects are refused, so an `Authorization` header cannot be forwarded to another host;
- responses and wall time are capped.

### Pricing and budgets

Budgets are enforced regardless of provider:

| Variable | Default | Effect |
|---|---|---|
| `CAIRN_MAX_STEPS` | `25` (demo: `12`) | Maximum agent loop iterations (`15` is a sensible CI value) |
| `CAIRN_MAX_COST_USD` | `1.0` (demo: `0.25`) | Stops the loop when the estimated spend would exceed this |
| `CAIRN_TOOL_TIMEOUT_S` | `10` | Per-tool wall-clock timeout (git helpers also bound output size) |
| `CAIRN_PRICE_INPUT_PER_M` | unset | USD per 1M input tokens for models without built-in pricing |
| `CAIRN_PRICE_OUTPUT_PER_M` | unset | USD per 1M output tokens for models without built-in pricing |

One step is one model call; retries for transient provider errors use exponential backoff with jitter and do not consume a step. Step and token limits are independent of the dollar budget. If the loop stops because a budget is exhausted, the run ends with `budget_exhausted` and produces no report.

For self-hosted or unlisted models, set `CAIRN_PRICE_INPUT_PER_M` and `CAIRN_PRICE_OUTPUT_PER_M`; otherwise cost is reported as `$0.0000` and the step/token limits remain your guardrails.

## Record and replay

```bash
# Live run, saved then immediately replayed by Cairn to confirm identical status and steps
cairn triage --record /tmp/investigation.cassette.json --repo . \
  --source-dir /outside/telemetry "CI failed in test (3.12). Investigate."

# Offline deterministic replay
cairn triage --replay /tmp/investigation.cassette.json --repo . \
  --source-dir /outside/telemetry --quiet "CI failed in test (3.12). Investigate."
```

`--record` only wraps a live provider (it refuses the test-only mock). Every recorded response is bound to a SHA-256 request hash over the conversation (including tool outputs) and tool schemas. On replay the hash is recomputed; if prompts, tool specs, memory, telemetry or outputs have changed, replay fails loudly with `cassette_stale` instead of returning a report built from mismatched inputs. Cassettes are size-capped and schema-validated before use.

Committed cassettes in `evals/cassettes/` are **deterministic scripted benchmarks against real read-only tools, not live-model recordings**. `cairn demo` uses `ci_test_failure.json` from that set.

## Data sent to a model

A live legacy `cairn triage` run sends the task (alert text), retrieved memory notes, tool schemas and the results of read-only tools the model calls to your configured provider. A live structured investigation (`cairn investigate`, `cairn github investigate`) sends the generated task, fixed instructions, scrubbed bounded evidence snippets inside `<untrusted_evidence>` tags with catalog IDs, bounded tool results and verification feedback. GitHub tokens and API keys are never sent to the model. Nothing else leaves the machine; `cairn github investigate` separately talks only to the configured GitHub REST origin. A local OpenAI-compatible endpoint keeps model data on your network. See [DATA.md](DATA.md) for the full table.

## Prompt injection and safety

Logs, diffs, metrics and repository files are attacker-controllable in a real incident. Cairn treats them as untrusted data, truncates outputs, never evaluates or executes them, verifies every evidence quote against recorded tool output, and has no remediation tools. These controls reduce false claims and blast radius but do not eliminate prompt injection. Keep a human review step before acting on any report or proposed fix. See [`SECURITY.md`](../SECURITY.md).

## Adding a provider

Implement `complete()` in `src/cairn/providers.py`, keep vendor imports lazy, wire it into `build_provider`, and add it to `LIVE_PROVIDERS` in `src/cairn/cli.py`. Add wire-conversion, refusal and failure tests in `tests/test_providers.py`; see [`CONTRIBUTING.md`](../CONTRIBUTING.md).
