# IncidentOps AI

> **IncidentOps AI is a Blameless Memory incident response agent designed for a Switch room.** It investigates alerts, and more importantly, it learns from past incidents stored alongside the room to solve future ones faster.

[![CI](https://github.com/Maherimtiyaz/triage-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/Maherimtiyaz/triage-agent/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![License](https://img.shields.io/badge/license-MIT-green)
![Tests](https://img.shields.io/badge/tests-89%20passing-brightgreen)
![Evals](https://img.shields.io/badge/evals-3%2F3-success)

**One alert → one investigated incident → one human-approved Room Document → one more memory for next time.**

On-call teams rarely lose incidents. They lose the **memory of incidents**. The next disk-full page starts from zero because the last disk-full postmortem is buried in a wiki, a chat thread, or somebody's head. This project turns each resolved incident into memory that the next investigation can cite.

### Scope

This repository is the **runnable local harness**, not a Switch SDK integration. The Switch-room flow below is the collaboration model the harness is built around. Switch Console had Windows issues during the hackathon, so every command and result in this README was produced with the local fallback. No Switch API is called.

What is **not** in this repo:

- a live Switch Console integration;
- a separate web dashboard (the local fallback is the CLI trace view plus the Markdown report);
- autonomous remediation (the agent proposes; a human approves);
- a verified real-model run (the optional providers are configurable, but the verification below uses the offline mock).

---

## What it does

Given one alert string, IncidentOps AI:

1. **Loads Blameless Memory** — reads the 3 newest `.md` files in `incidents/` and injects them into the system prompt with the line:
   > Here are past incidents. If the current symptoms match, cite them in your report.
2. **Investigates with read-only tools** — `query_logs`, `list_deploys`, `get_metric`, and sandboxed `read_file`, with budgets, retries, timeouts, and evidence validation.
3. **Produces a schema-validated report** — severity, summary, root cause, confidence, cited evidence, proposed action, and an optional `past_context` citation.
4. **Renders chat-ready Markdown** — `--format markdown`; `--quiet` makes stdout only the final report.
5. **Records the resolution** — the scribe writes `incidents/INC-NNN.md` with cause, timeline, impact, and resolution, but only with `--approved`, and never over an existing file.
6. **Proves it still works** — 89 tests and a 3/3 eval gate replay deterministic cassettes.

The default provider is an offline mock. No API key, network, or paid model is required.

---

## Architecture

The diagram is the **intended Switch-room flow**. The local harness implements Triage, Blameless Memory, and Scribe. The Reviewer and Human Approval steps are represented in the report/approval contract, not as separate always-running agents.

```mermaid
flowchart LR
    Chat["💬 Chat Channel<br/>alert + conversation"] --> Room["🏠 Switch Room<br/>shared incident memory"]
    Room --> Triage["🩺 Role: Triage (Agent)<br/>investigate + cite evidence"]
    Triage --> Reviewer["🔍 Role: Reviewer (Agent)<br/>challenge findings + reassignable"]
    Reviewer --> Approval{"Human Approval<br/>approve or request changes"}
    Approval -->|approved| Scribe["📝 Role: Scribe (Agent)<br/>writes Room Document"]
    Approval -->|changes requested| Triage
    Scribe --> Room
    Room --> Chat
```

**Local mapping**

| Room concept | Runnable local implementation |
|---|---|
| Shared incident memory | Markdown files in `incidents/`, injected into the prompt |
| Triage agent | `python -m triage_agent` |
| Reviewer challenge | Report is marked *Waiting for @reviewer and human approval* |
| Human approval | `--approved` flag on the scribe |
| Scribe | `python -m triage_agent.scribe` |
| Room Document | `incidents/INC-NNN.md` |

### Use of Switch

Switch is not decoration around the agents. It is the shared state that makes the roles a team instead of three isolated prompts.

Without Switch:

- the agents **cannot share the room's incident memory**;
- the **reviewer role cannot be reassigned** when an agent goes offline;
- the **approval trail is lost**.

The local fallback approximates the memory and approval parts with files and a required flag. It does **not** provide live role reassignment or a durable multi-agent audit log.

---

## Blameless Memory

Past incidents live in [`incidents/`](incidents/) as plain Markdown:

```text
incidents/
└── incident-2026-11-03-disk_full.md
```

Before every investigation, the harness reads the **3 most recent incident files**, newest first, and injects them into the system prompt. When the mock provider sees an injected incident heading and a `## Root Cause` paragraph, it adds a `past_context` citation to the final report. A real model is expected to decide whether the symptoms actually match.

The verified CLI output includes:

```markdown
**Past Context**
Relevant past incident: incident-2026-11-03-disk_full.md: Log rotation failed: the `logrotate` configuration was not reloaded after the service's log path changed, so old archives accumulated until the volume filled.
```

The memory is blameless by design: it records systems, symptoms, evidence, and follow-ups — not individuals.

---

## Setup from a clean clone

### Verified environment

The install and verification commands below were run on **Windows with Python 3.12.10**, in a **fresh virtual environment**, using the working tree at this commit:

- `python -m pytest -o addopts="" -q` → **89 passed**
- `python evals/runner.py` → **PASSED 3/3 (100%)**
- `ruff check .` → **All checks passed**

The macOS/Linux commands use the same steps with `python3` and `source .venv/bin/activate`. They were not exercised in this Windows environment.

### 1. Clone and install

Windows (PowerShell):

```powershell
git clone https://github.com/Maherimtiyaz/triage-agent.git
cd triage-agent

py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
```

macOS / Linux:

```bash
git clone https://github.com/Maherimtiyaz/triage-agent.git
cd triage-agent

python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
```

No API key is required for the default mock provider.

> Settings come from process environment variables. `.env.example` documents them, but the harness does **not** auto-load a `.env` file. Export variables in your shell if you change providers.

### 2. Verify the checkout

```bash
python -m pytest -o addopts="" -q
python evals/runner.py
ruff check .
```

Expected:

```text
89 passed

case         status             pass  steps  cost     missing
------------------------------------------------------------------------
bad_deploy   ok                 True  4      $0.0000  -
slow_query   ok                 True  3      $0.0000  -
disk_full    ok                 True  3      $0.0000  -
------------------------------------------------------------------------
PASSED 3/3  (100%)

All checks passed!
```

The eval runner replays recorded cassettes. Each cassette is bound to a hash of the request that produced it, so a changed prompt or tool output fails as `cassette_stale` instead of silently replaying a stale answer.

### 3. Run one investigation

Chat-ready Markdown, with no trace noise:

```bash
python -m triage_agent --format markdown --quiet "Alert: ingest halted at 02:16."
```

Actual output from the verified run:

```markdown
🚨 **INCIDENT REPORT**
**Severity:** SEV2
**Confidence:** 82.0%

**Summary**
Checkout began failing after the 13:58 deploy, affecting ~35% of traffic.

**Root Cause**
Deploy v2.4.1 regressed the payments client, causing a 35% error rate.

**Past Context**
Relevant past incident: incident-2026-11-03-disk_full.md: Log rotation failed: the `logrotate` configuration was not reloaded after the service's log path changed, so old archives accumulated until the volume filled.

**Evidence**
- v2.4.1 deployed at 13:58, minutes before onset (Source: list_deploys)
- ERROR 'upstream 500 from payments' after 14:00 (Source: query_logs)
- error_rate_pct rose from 0.4 to 35.0 (Source: get_metric)

**Proposed Action**
Roll back to v2.4.0 and investigate the payments client change.

*Waiting for @reviewer and human approval before executing.*
```

`--quiet` suppresses the trace, cost summary, result banner, and recording diagnostics. On failure, stdout stays empty and diagnostics go to stderr.

### 4. Open the local fallback "dashboard"

The local fallback UI is dashboard/room.html — a single-page simulation of the Switch room, used for the demo video because Switch Console’s background controller could not spawn the agent on Windows.

```bash
python -m triage_agent "Alert: ingest halted at 02:16."
```

It prints each model call, tool call, latency, token count, cost, and terminal status. This is the same information a dashboard would show, without a browser or Switch Console.

### 5. Wrapper scripts

The wrappers accept one alert argument, run the Markdown/quiet path, and exit `0` on success or `1` on failure.

Windows (verified):

```powershell
.\scripts\run_triage.ps1 "checkout error rate 35%"
```

Shell (verified here under WSL using the Windows venv):

```bash
bash ./scripts/run_triage.sh "checkout error rate 35%"
```

On macOS/Linux the wrapper uses `.venv/bin/activate`; that native path was not exercised in this Windows environment.

### 6. Write a Room Document with the scribe

The scribe refuses to write without explicit approval, refuses to overwrite an existing file, and rejects explicit blame language.

```bash
python -m triage_agent.scribe \
  --cause "Log rotation failed after the service log path changed." \
  --timeline "02:16 alert; 02:22 cause identified; 02:40 disk restored." \
  --impact "Ingest paused for 24 minutes; no data loss." \
  --resolution "Cleared old archives and reloaded logrotate." \
  --approved \
  --incidents-dir .\tmp-incidents
```

Verified output:

```text
tmp-incidents\INC-001.md
```

The file format is:

```markdown
# Incident: INC-001 — 2026-11-04

**Status:** Resolved

## Cause

Log rotation failed after the service log path changed.

## Timeline

02:16 alert; 02:22 cause identified; 02:40 disk restored.

## Impact

Ingest paused for 24 minutes; no data loss.

## Resolution

Cleared old archives and reloaded logrotate.

> This document is blameless: it focuses on systems and contributing factors, not people.
```

Without `--approved`:

```text
scribe: explicit approval required: pass --approved (or approved=True)
exit 1
```

With blameful content:

```text
scribe: cause contains blameful or identifying language; rewrite it in system-focused, blameless terms
exit 1
```

Overwrite refusal is covered by the test suite. IDs scan only files named `INC-<digits>.md`, so the legacy `incident-2026-11-03-disk_full.md` memory note does not affect numbering.

---

## Demo: 3-minute walkthrough

No video file is committed. This is the sequence the 3-minute demo follows:

| Time | What happens |
|---|---|
| **0:00–0:25** | A disk-full alert lands in the chat channel. The local incident memory already contains a past disk-full caused by failed log rotation. |
| **0:25–0:55** | Triage runs: `list_deploys`, `query_logs`, and `get_metric` against the victim fixtures. The terminal trace shows every step. |
| **0:55–1:30** | The report is rendered as Markdown. It cites evidence by tool name and includes **Past Context** pointing at the prior incident. |
| **1:30–2:00** | The report shows the reviewer/human-approval gate. Nothing is executed. |
| **2:00–2:25** | A human approves. The scribe is invoked with `--approved`. |
| **2:25–2:50** | The scribe writes `INC-001.md` with cause, timeline, impact, resolution, and a blameless footer. |
| **2:50–3:00** | The next run loads that document as Blameless Memory, demonstrating the loop. |

---

## Existed before the hackathon / Built during the hackathon

### Existed before the hackathon

At the pre-hackathon commit `46ab73d` (2026-10-25), these were already present and working. I re-ran the suite from a detached worktree: **54 tests passed** and **evals passed 3/3**.

- the bounded agent loop with step/cost budgets, context compaction, retries, and terminal statuses;
- tool schemas and guarded dispatch with deny-by-default policy, path sandboxing, timeouts, and truncation;
- schema-validated `IncidentReport` (without `past_context`);
- trace, token, latency, and cost accounting;
- the mock provider, record/replay cassettes with request hashes, and Anthropic/OpenAI-compatible adapters;
- the victim service fixtures and the three golden incident evals;
- CI, architecture docs, `SECURITY.md`, `CONTRIBUTING.md`, `CHANGELOG.md`, and the `Makefile`.

### Built during the hackathon

- **Blameless Memory**: the `incidents/` note, the 3-newest loader, the exact prompt line, the optional `past_context` schema field, and mock citation extraction from the injected prompt.
- **Markdown output**: `formatters.py`, plus CLI `--format markdown` and `--quiet`.
- **Scribe**: `scribe.py` with auto-incrementing `INC-NNN` IDs, exclusive writes, `--approved`, and explicit blame-language checks.
- **Wrappers**: `scripts/run_triage.ps1` and `scripts/run_triage.sh`.
- **Tests**: Markdown/quiet/harness-level output tests, Blameless Memory tests, and scribe tests. The current tree has **89 tests**, all verified above.
- **Packaging and docs**: `incidents/` and `scripts/` included in the source distribution; this README rewrite.

Not built during the hackathon: a live Switch Console integration, a web dashboard, multi-agent orchestration, or a verified real-model run.

---

## Configuration

All settings are environment-driven.

| Variable | Default | Meaning |
|---|---|---|
| `TRIAGE_PROVIDER` | `mock` | `mock`, `anthropic`, or `openai-compatible` |
| `TRIAGE_MODEL` | `mock-model` | Model id; drives pricing lookup |
| `TRIAGE_BASE_URL` | `http://127.0.0.1:11434/v1` | Endpoint for `openai-compatible` |
| `TRIAGE_API_KEY` | — | Key for `openai-compatible`; blank for local Ollama |
| `ANTHROPIC_API_KEY` | — | Required only for `anthropic` |
| `TRIAGE_VICTIM_ROOT` | `victim` | Sandbox root the agent may read |
| `TRIAGE_ALLOWED_TOOLS` | `query_logs,list_deploys,get_metric,read_file` | Comma-separated allowlist |
| `TRIAGE_ALLOW_RUN_CMD` | `0` | Enables the `run_cmd` tool |
| `TRIAGE_MAX_STEPS` | `25` | Hard step ceiling |
| `TRIAGE_MAX_COST_USD` | `1.0` | Hard spend ceiling |
| `TRIAGE_TOOL_TIMEOUT_S` | `10` | Per-tool wall clock |

The optional real-model paths were not exercised in the verification runs above. The default mock path is the one covered by tests, evals, and the CLI output shown here.

---

## Testing and evals

```bash
python -m pytest -o addopts="" -q   # 89 tests
python evals/runner.py              # 3/3 golden incidents
ruff check .                        # lint
```

The 7 harness-level tests in `tests/test_harness_output.py` run the real CLI with the deterministic mock provider and assert:

- Markdown output is chat-ready;
- `--quiet` puts only the report on stdout, with diagnostics on stderr;
- quiet defaults to Markdown but honors an explicit `--format json`;
- the report cites the repository incident memory;
- only the 3 newest incident files are cited;
- missing memory produces no `Past Context` section.

The formatter unit tests cover the exact Markdown block and section ordering. The memory tests cover loading, prompt injection, and mock citation. The scribe tests cover ID generation, format, approval, overwrite, and blameful-content refusals.

---

## Project layout

```text
src/triage_agent/
  cli.py           run one investigation; --format, --quiet, replay/record
  formatters.py    Markdown report rendering
  loop.py          bounded agent loop + Blameless Memory injection
  output.py        IncidentReport schema + validation
  providers.py     mock / record-replay / Anthropic / OpenAI-compatible
  scribe.py        write incidents/INC-NNN.md with approval and refusals
  tools.py         schemas + guarded dispatch
  guardrails.py    policy, sandbox, budget accounting
  tracing.py       trace events + summary
  context.py       context compaction
incidents/         incident memory (past notes + new Room Documents)
scripts/           run_triage.ps1 / run_triage.sh wrappers
victim/            the toy service you own and can break
evals/             golden dataset, scorer, cassettes
tests/             unit, behavioral, and harness-level tests
docs/              architecture deep-dive
```

---

## Further reading

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — full run diagram, data flow, and invariants
- [`SECURITY.md`](SECURITY.md) — sandboxing, prompt injection, and secrets
- [`CONTRIBUTING.md`](CONTRIBUTING.md) — change workflow and commit style
- [`CHANGELOG.md`](CHANGELOG.md) — what shipped

## License

MIT — see [LICENSE](LICENSE).
