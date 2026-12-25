# Data flow and privacy

Cairn is local-first and read-only by construction. This page explains what Cairn reads, what stays on disk, what a live model call sends and what the static site does.

## Summary

- **No hosted service.** Cairn is a CLI you run locally or in your own CI. There is no Cairn account, backend, database, vector store or telemetry endpoint.
- **Local by default.** Alerts, telemetry, reports, transcripts, cassettes and incident memory stay wherever you point Cairn on disk.
- **Offline paths make no network calls.** `cairn demo`, tests, evals and `--replay` are tested with all socket connections blocked.
- **Network only when you configure a provider.** A live `cairn triage` run talks only to the model endpoint you set via `CAIRN_PROVIDER`/`CAIRN_BASE_URL`.
- **Read-only tools.** Cairn never edits files, opens pull requests, commits or re-runs workflows. `run_cmd` is off by default.

## What Cairn reads

| Input | Where it comes from | How the agent sees it |
|---|---|---|
| Task / alert text | CLI argument, or the `workflow_run` metadata in an Actions step | User message |
| Job logs | `--source-dir` (`logs.txt` / `*.log`) or `--fixture` JSON | Only through the read-only `query_logs` tool |
| Deploy events | `--source-dir` (`deploys.json` or `deploys.jsonl`) or `--fixture` | Only through `list_deploys` |
| Metrics | `--source-dir` (`metrics.json` or `metrics/<name>.json|csv`) or `--fixture` | Only through `get_metric` |
| Repository files and history | `--repo PATH` (default `CAIRN_REPO` or `.`) | Through read-only tools: `read_file`, `search_code`, `recent_changes`, `show_change`, `pickaxe`, `blame` |
| Prior incident notes | `--memory-dir PATH` (default `CAIRN_MEMORY_DIR` or `incidents`) | Top matching notes injected as retrieved context only when they clear the relevance threshold |
| Saved report + transcript | `cairn verify` | No model; re-runs grounding verification |

Telemetry and the repository are separate inputs. Telemetry is intentionally kept **outside** the repository sandbox so `read_file` cannot read the answer key; the agent reaches telemetry only through the telemetry tools. The agent never sees the filesystem directory listing of the telemetry source.

The `files` connector ignores unknown files. In `fixtures/ci/failed-workflow`, `run.json` is metadata for humans and is not loaded.

### `--source-dir` layout

```text
<dir>/
  logs.txt                # or any *.log files (recursively found)
  deploys.json            # optional: JSON list or {"deploys": [...]}
  deploys.jsonl           # optional alternative: one JSON object per line
  metrics.json            # optional: {"metric_name": [[timestamp, value], ...], ...}
  metrics/<name>.json     # optional alternative: one metric per file
  metrics/<name>.csv      # optional alternative: CSV points
```

Sources are size-bounded, reject symlinked or escaping paths, skip malformed entries instead of crashing, and expose only syntactically valid log lines. When both `--source-dir` and `--fixture` are given, `--source-dir` wins (the CLI sets the source directory explicitly).

## What a live run sends to the model

When you run `cairn triage` with a live provider, the following leaves your machine and goes to the endpoint you configured:

1. **The task text** (alert or CI failure description).
2. **Retrieved memory notes** that matched the task, if any, plus a short note when memory was consulted.
3. **System instructions and tool schemas** — the fixed prompt and the JSON schemas of the tools enabled by `CAIRN_ALLOWED_TOOLS`.
4. **Tool results the model requested** — bounded/truncated log queries, git output, file snippets, metrics and deploys, plus ERROR/DENIED observations for failed tool calls.
5. **The model's own prior turns** in the conversation, and validation feedback when a report fails schema or grounding checks.

Nothing is sent anywhere else. There is no analytics, crash reporting, update check or telemetry upload.

If data must not leave your network, use a local OpenAI-compatible endpoint (`CAIRN_BASE_URL=http://127.0.0.1:<port>/v1`). Cloud providers receive the data listed above subject to their own data policies.

## What stays on disk

| Artifact | Written when | Contains |
|---|---|---|
| `report.json` (`--save-report`) | You pass the flag | The schema-validated, grounding-verified `IncidentReport` |
| `transcript.json` (`--save-transcript`) | You pass the flag | Task, **successful** tool outputs only, and supplied memory note names (version 1). Failed/denied calls are never saved. |
| Incident notes (`cairn remember`) | You explicitly approve a grounded report | `INC-NNN.md` with approver, timestamp, report SHA-256, embedded canonical report, retrieval signature and causal metadata; derived `index.jsonl` |
| Replay cassettes (`--record`) | You pass the flag on a live run | Conversation responses bound to request hashes; may contain model text derived from your data |
| Demo repository (`cairn demo --repo PATH`) | You pass `--repo` | The deterministic synthetic repository, built only from shipped fixture code |
| Demo report/transcript | You pass `--save-report`/`--save-transcript` | The synthetic sample's verified report and transcript |

Cairn does not write a hidden cache, log file or database. Temporary demo repositories are deleted when `cairn demo` runs without `--repo`.

### Sensitive artifacts

Reports, transcripts, cassettes and memory notes can contain log lines, code, file paths or deploy metadata from your systems. Treat them like any other incident artifact:

- `--save-report` / `--save-transcript` write exactly where you point them; nothing is redacted automatically.
- `--record` cassettes capture model output and the conversation context, so store them with the same care as the incident data.
- Do not paste raw logs, secrets or API keys into public issues. See the bug report template and [`SECURITY.md`](../SECURITY.md) for private vulnerability reporting.

## Secret handling

- API keys are read from environment variables (`ANTHROPIC_API_KEY`, `CAIRN_API_KEY`) only.
- Cairn does not auto-load `.env`; setting a variable in a file has no effect until you export it or inject it as a CI secret.
- Git helpers run with a scrubbed environment: inherited `GIT_*` knobs and secrets are dropped, global/system git config is disabled, and pathspecs are literal.
- The static site makes no requests at all, so it never receives or transmits data.

## The static website (`ui/`)

The files under `ui/` are plain static assets served as-is (locally with `python -m http.server`, or on GitHub Pages from `main`). They are a demo mirror of the Python verifier, not a replacement for it.

- **Strict Content-Security-Policy** on every page: `default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; connect-src 'none'; base-uri 'none'; form-action 'none'`.
- **No inline scripts, inline styles or inline event handlers.** Only same-origin `app.js`, `verifier.js`, `privacy.js`, `data.js`, `styles.css`, local images and the local fonts/SVG.
- **No cookies, `localStorage`, `sessionStorage`, analytics, external fonts, CDNs or third-party requests.** Tests assert absence of `fetch`, `XMLHttpRequest`, `sendBeacon` and URL literals in scripts.
- **Generated text is rendered with `textContent`**, never `innerHTML`; the verifier page has no network path to send anything anywhere.
- **Data is generated from the offline demo.** `ui/data.js` is built deterministically by `scripts/build_ui_data.py` from the deterministic demo repository, scripted cassettes, a temporary memory note and the eval gate. It contains no visitor data and no wall-clock timestamps.

See `ui/privacy.html` for the site's own privacy and security page.

## GitHub Actions

When you use the example workflow, GitHub Actions exposes the failed run's log through `gh run view <run-id> --log-failed`, which authenticates with the job's scoped `GITHUB_TOKEN` (`actions: read`, `contents: read`). Cairn itself performs no GitHub API calls. The staged log lives in `${{ runner.temp }}` outside the checkout for the duration of the job. A live run sends the review context to the model provider you configured via repository secrets. Fork pull requests do not receive repository secrets by default; see the workflow example's comments.
