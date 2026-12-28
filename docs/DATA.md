# Data flow and privacy

Cairn is local-first and read-only by construction. This page explains what Cairn reads, what stays on disk, what a live model call sends and what the static site does.

## Summary

- **No hosted service.** Cairn is a CLI you run locally or in your own CI. There is no Cairn account, backend, database, vector store or telemetry endpoint.
- **Local by default.** Alerts, telemetry, reports, transcripts, cassettes and incident memory stay wherever you point Cairn on disk.
- **Offline paths make no network calls.** `cairn demo`, tests, evals and `--replay` are tested with all socket connections blocked.
- **Network only when you configure it or request GitHub data.** `cairn github investigate` reads the failed run from the GitHub REST API (`https://api.github.com` or `GITHUB_API_URL`) using `GITHUB_TOKEN`/`GH_TOKEN`. A live model run talks only to the model endpoint you set via `CAIRN_PROVIDER`/`CAIRN_BASE_URL`. `--deterministic`, `--replay` and local `cairn investigate` with `--deterministic` make no model calls; local collection makes no network calls.
- **Read-only tools.** Cairn never edits files, opens pull requests, commits or re-runs workflows. `run_cmd` is off by default.

## What Cairn reads

| Input | Where it comes from | How the agent sees it |
|---|---|---|
| Task / alert text | CLI argument, a local failure-log task, or the `workflow_run` metadata in an Actions step | User message |
| Failure log (structured path) | `cairn investigate --failure PATH` (local, max 2 MiB) or failed job logs from the GitHub Actions REST API (`cairn github investigate`, max 2 MiB each) | Scrubbed, bounded evidence records and prompt excerpts |
| JUnit XML test report (structured path) | `cairn investigate --junit PATH` (local, repeatable, max 2 MiB each, with or without `--failure`) | Scrubbed, bounded `junit_report` evidence (suite/test counts and retained failing test cases) and prompt excerpts |
| Build-tool log (structured path) | `cairn investigate --build-log PATH` (local, repeatable, max 2 MiB each, any combination of inputs) | Scrubbed, bounded `build_log` evidence (detected tool, matched error lines or tail fallback) and prompt excerpts |
| Container build log (structured path) | `cairn investigate --container-log PATH` (local, repeatable, max 2 MiB each, any combination of inputs) | Scrubbed, bounded `container_build_log` evidence (detected tool, failed step, matched error lines or tail fallback) and prompt excerpts |
| SARIF static-analysis report (structured path) | `cairn investigate --sarif PATH` (local, repeatable, max 2 MiB each, any combination of inputs; SARIF 2.0.0/2.1.0 JSON) | Scrubbed, bounded `sarif_report` evidence (tool, schema version, result counts and up to 20 findings with rule/location) and prompt excerpts |
| Workflow run, jobs, logs, failed step logs, log annotations, artifact metadata, workflow definition, commit, diff, associated PRs and history (structured path) | GitHub Actions REST API with `GITHUB_TOKEN`/`GH_TOKEN` | Normalized evidence records (JSON/patch/log/annotation/artifact-metadata/YAML content, scrubbed and clipped; annotations, step logs, artifact metadata and workflow definitions bounded; artifact archives are never downloaded) |
| Job logs (legacy path) | `--source-dir` (`logs.txt` / `*.log`) or `--fixture` JSON | Only through the read-only `query_logs` tool |
| Deploy events (legacy path) | `--source-dir` (`deploys.json` or `deploys.jsonl`) or `--fixture` | Only through `list_deploys` |
| Metrics (legacy path) | `--source-dir` (`metrics.json` or `metrics/<name>.json|csv`) or `--fixture` | Only through `get_metric` |
| Repository files and history | `--repo PATH` (default `CAIRN_REPO` or `.`); the REST example checks out the default branch | Through read-only tools: `read_file`, `search_code`, `recent_changes`, `show_change`, `pickaxe`, `blame` |
| Prior incident notes | `--memory-dir PATH` (default `CAIRN_MEMORY_DIR` or `incidents`) | Top matching notes injected as retrieved context only when they clear the relevance threshold |
| Saved report + transcript | `cairn verify` (legacy path) | No model; re-runs grounding verification |
| Saved structured report | `cairn report FILE --format markdown|json` | No model, no network; re-renders or validates `InvestigationReport` JSON |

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

When you run `cairn triage` or a structured investigation (`cairn investigate`, `cairn github investigate`) with a live provider, the following leaves your machine and goes to the endpoint you configured:

1. **The task text** (alert, CI failure description or generated GitHub failure summary).
2. **Retrieved memory notes** that matched the task (legacy path), if any, plus a short note when memory was consulted.
3. **System instructions and tool schemas** — the fixed prompt and the JSON schemas of the tools enabled by `CAIRN_ALLOWED_TOOLS`.
4. **Evidence the model is asked to reason over** — for the structured path, scrubbed, bounded snippets of collected evidence inside `<untrusted_evidence>` tags with catalog evidence IDs; for the legacy path, tool results the model requested (bounded/truncated log queries, git output, file snippets, metrics and deploys, plus ERROR/DENIED observations).
5. **The model's own prior turns** in the conversation, and validation feedback when output fails schema or verification checks.

GitHub tokens, API keys and scrubbed secret patterns are never placed in model context. GitHub API traffic goes only to the configured GitHub REST origin, with the token in the `Authorization` header and never in a URL. There are no analytics, crash reports, update checks or telemetry uploads.

If data must not leave your network, use a local OpenAI-compatible endpoint (`CAIRN_BASE_URL=http://127.0.0.1:<port>/v1`). Cloud providers receive the data listed above subject to their own data policies.

## What stays on disk

| Artifact | Written when | Contains |
|---|---|---|
| Structured report (`--save-report` on `investigate`/`github investigate`) | You pass the flag | `InvestigationReport` JSON (schema `1.0`): scrubbed evidence excerpts, logs, classification, verified claims, hypotheses, missing information and metadata |
| Legacy report (`--save-report` on `triage`/`demo`) | You pass the flag | The schema-validated, grounding-verified `IncidentReport` |
| Transcript (`--save-transcript`) | You pass the flag | Task, **successful** tool outputs only, and supplied memory note names (version 1). Failed/denied calls are never saved. |
| Evidence blobs (`BlobStore`) | Only when a `blob_store` is passed through the Python API | Content larger than the inline limit is addressed once by `blob://<sha256>`. The CLI does not configure a blob store, so oversized content stays a bounded inline preview marked `truncated` (`full_content=not_stored`); no hidden cache is written |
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

- API keys and GitHub tokens are read from environment variables (`ANTHROPIC_API_KEY`, `CAIRN_API_KEY`, `GITHUB_TOKEN`, `GH_TOKEN`) only.
- Cairn does not auto-load `.env`; setting a variable in a file has no effect until you export it or inject it as a CI secret.
- GitHub tokens, provider keys, private keys, authorization headers, password/token assignments and URL credentials are scrubbed from collected logs, diffs, task metadata and error messages before storage, reporting or model context. The active GitHub token is also removed by exact value wherever it occurs.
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

There are two examples; see [`GITHUB_ACTIONS.md`](GITHUB_ACTIONS.md) for details.

- **REST integration (`examples/github-actions/investigate-failed-run.yml`):** the separate `workflow_run` workflow passes `GITHUB_TOKEN: ${{ github.token }}` to `cairn github investigate --event-path "$GITHUB_EVENT_PATH"`. Cairn calls the GitHub REST API (`actions: read`, `contents: read`) to collect the run, failed job logs, failed step logs, log annotations, run artifact metadata (no archive downloads), the workflow definition, commit diff, associated pull requests and recent history. It does not request `checks: read`. The token is used only for the API origin, never sent to the model and never written to the report, logs or artifacts. All collected text is scrubbed before storage and reporting. The checkout is the default branch (not untrusted PR head code) with `persist-credentials: false`. The uploaded artifact contains the scrubbed report and log; retention is 7 days in the example.
- **Legacy CLI staging (`examples/github-actions/failed-workflow-triage.yml`):** `gh run view <run-id> --log-failed` stages the failed job log in `${{ runner.temp }}` outside the checkout for the duration of the job, and `cairn triage --source-dir` investigates it with the checked-out repository. A live run sends the review context to the model provider configured via repository secrets. Fork pull requests do not receive repository secrets by default; see the workflow examples' comments.
- **External model transmission:** if you configure a cloud model provider, scrubbed evidence and logs leave GitHub's runner for that provider. Use a local OpenAI-compatible endpoint or `--deterministic` where data must not be sent to a third-party model provider. Blacksmith/WarpBuild runners are supported only through standard GitHub Actions compatibility; there is no vendor-specific integration.
