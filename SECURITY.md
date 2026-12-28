# Security Policy

## Reporting a vulnerability

Open a private security advisory via GitHub
(**Security → Advisories → Report a vulnerability**) at
[github.com/mahekmee/triage-agent](https://github.com/mahekmee/triage-agent/security/advisories/new)
rather than a public issue.

Please include the affected version, a minimal reproduction and impact. We aim to acknowledge within 72 hours.

## Scope and threat model

Cairn treats model output as untrusted, and treats logs, diffs, PR metadata and repository files as attacker-controllable input. The harness is designed to investigate and report, not to act on a production host. This applies to both the structured investigation path (`cairn investigate`, `cairn github investigate`, `cairn report`, `cairn benchmark run`) and the legacy triage path (`cairn triage`, `cairn demo`, `cairn verify`, memory verbs).

### 1. Sandbox and tool permissions

- `read_file` is confined to the configured repository root and resolves `..` and symlinks before checking containment (`src/cairn/guardrails.py::Policy::resolve_path`). See `tests/test_guardrails.py::test_symlink_style_prefix_is_not_enough`.
- Tools are deny-by-default: a tool absent from `CAIRN_ALLOWED_TOOLS` is neither advertised nor dispatchable, and policy checks never read model output.
- `run_cmd` is disabled by default. Enabling it requires `CAIRN_ALLOW_RUN_CMD=1`, uses an argv allowlist and never invokes a shell. Treat enabling it as your own risk decision.
- Telemetry fixtures are loaded by the telemetry tools only. They are intentionally kept outside the repository sandbox so `read_file` cannot read an incident's answer key.

### 2. Code intelligence

Git helpers in `src/cairn/codeintel.py` are read-only: search, log, show, pickaxe, blame, `commit_exists` and `read_at_commit`. They invoke git with argv lists (no shell), literal pathspecs, a timeout, bounded output, validated commit SHAs and relative-path checks. Author names and emails are not returned.

The child process environment is scrubbed: inherited `GIT_*` knobs and secrets are dropped, global and system git config are disabled, prompt and pager behaviour are disabled, and any repository trust override is scoped to the single target repository. Commit file reads and git output are size-capped. See `tests/test_security.py`.

### 3. Model provider traffic

- `CAIRN_BASE_URL` accepts only an http(s) URL with a host and no credentials, query string or fragment. Non-loopback hosts require `https`; plain http is allowed only for loopback (`localhost`, `127.0.0.1`, `::1`), or explicitly for a trusted local network with `CAIRN_ALLOW_INSECURE_HTTP=1`.
- OpenAI-compatible requests never follow redirects, so an `Authorization` header cannot be forwarded to another host. Response bytes and wall clock are capped.
- Recorded/replayed cassettes are size-capped and schema-validated before use; request hashes tie every recorded response to the exact conversation and tool schemas that produced it.

### 4. Verifier and memory integrity

- `verify.py` requires meaningful quotes (minimum length and alphanumeric content), checks optional `ref` values against that tool's output, matches commit prefixes only at hex-token boundaries and symbols only at token boundaries, and requires commit SHAs cited in `root_cause` (including full 40-character SHAs) to agree with `causal_change`.
- Structured investigation evidence is frozen (`EvidenceRecord` with `MappingProxyType` provenance), content-hashed and deterministically ID'd. `EvidenceCatalog.from_dict` rejects unknown keys, malformed IDs or statuses, and content/hash mismatches. `ClaimDraft` rejects model-supplied status fields; `claims.py` decides evidence validity, source reliability, temporal correlation, causal support, status and confidence. Unknown evidence IDs are rejected and counted, never silently ignored; causal claims are never `verified` and are capped at `partially_supported`/`correlated_only`/confidence `<= 0.55`; `established_root_cause` is always null. Tests live in `tests/test_evidence.py`, `tests/test_claims.py`, `tests/test_reporting.py` and `tests/test_security_investigation.py`.
- Memory notes larger than the cap or symlinked are skipped; approval identities and resolutions are length-bounded; derived `index.jsonl` writes are atomic and refuse symlinked targets. `tests/test_security.py` covers these boundaries (symlink tests need symlink privilege and run on Linux CI).

### 5. GitHub Actions REST integration

- `github_actions.py` is read-only. It fetches the workflow run, jobs, failed job and step logs, log annotations, run artifact metadata (never archives), the workflow definition, head commit diff, associated pull requests and recent history through documented REST endpoints. It never edits, re-runs or cancels runs. The example requests only `actions: read` and `contents: read`; `checks: read` is not requested.
- Tokens come from `GITHUB_TOKEN` or `GH_TOKEN` and are sent only as `Authorization: Bearer` to the configured API origin (`https://api.github.com` by default; `GITHUB_API_URL` must be HTTPS with no credentials, query or fragment, except loopback HTTP in tests). Redirects are followed at most three times, only to HTTPS (or loopback HTTP), and the `Authorization` header is stripped whenever the host changes. The token is never placed in prompts, reports, logs, error messages or artifacts, and error details are scrubbed.
- `scrubbing.py` removes the active token by value plus GitHub token formats, provider keys, private keys, AWS keys, Slack tokens, bearer/basic headers, secret-like assignments and URL credentials before logs, diffs or metadata are stored, reported or shown to a model.
- Request count (30), JSON response size (2 MiB), log size (2 MiB), jobs (100; 5 failed logs), diff files (25), commit message length, recent commits (10), PRs (5) and files per PR (50) are bounded. All API failures (expired/missing logs, permission denied, rate limit, oversize, server/network/timeout, redirect) become non-`ok` evidence plus `collection_issues`; collection never silently drops them.
- The `workflow_run` example runs from the default branch, checks out the default branch with `persist-credentials: false` (never untrusted PR head code), requests read-only permissions and relies on GitHub not providing repository secrets to fork pull requests. `--event-path` validates `workflow_run` payloads, rejects symlinked or oversized event files and skips non-failure completions.

### 6. Prompt injection

Logs, diffs, metrics and repository files are attacker-controllable in a real incident. A malicious log line can contain instructions for the model. Cairn limits impact structurally:

- tool output, collected evidence and retrieved notes are marked as untrusted data (the structured path wraps evidence in `<untrusted_evidence>` blocks with an instruction not to follow instructions inside them), truncated and never eval'd or executed;
- the model has no shell or write tools by default; `run_cmd` is disabled unless explicitly enabled with an argv allowlist and no shell, and the structured path exposes only the read-only allowlisted tools;
- the report must cite catalog evidence IDs/quotes and is verified deterministically; evidence is scrubbed, requests and outputs are bounded, and timeouts apply;
- the agent has no remediation action — it only proposes next steps or a `suggested_fix`, and the structured report never establishes a root cause automatically.

These controls reduce false claims and blast radius, but they do not make prompt injection impossible. A determined injection can still influence a model's explanation or suggested next step, so keep a human review step in front of any action. See [`docs/GITHUB_ACTIONS.md`](docs/GITHUB_ACTIONS.md) and [`docs/DATA.md`](docs/DATA.md) for artifact and external-transmission guidance.

### 7. Incident memory writes

`cairn remember` requires an explicit non-blank `--approved-by`, refuses reports without evidence, revalidates causal changes against the repository, creates new `INC-NNN.md` files exclusively (never overwriting), and rejects explicit blame or identifying-person language. The language filter is a guardrail, not a semantic proof of blamelessness; review notes before committing them to shared memory. `cairn memory --verify` marks notes whose stored commits, paths or symbols no longer match the repository as stale.

### 8. Secrets and data handling

- API keys and GitHub tokens are read from environment variables only (`ANTHROPIC_API_KEY`, `CAIRN_API_KEY`, `GITHUB_TOKEN`, `GH_TOKEN`). Do not commit `.env`.
- `.env` files are not auto-loaded; export settings in your shell or service environment.
- A live run (`cairn triage`, `cairn investigate`, `cairn github investigate`) sends the alert/task, fixed instructions, scrubbed bounded evidence or tool results and retrieved memory to the configured model provider. `--deterministic` makes no model call. Use a local OpenAI-compatible endpoint if data must stay on your network. See [`docs/DATA.md`](docs/DATA.md) for the exact list.
- `--save-report`, `--save-transcript`, traces, raw model output and recorded cassettes can contain scrubbed log, diff or repository content. Treat them as potentially sensitive and review before sharing. The GitHub Actions example uploads a scrubbed report/log artifact with 7-day retention; narrow retention or disable upload as needed.
- Evidence catalogs and reports treat collected content as untrusted text; Markdown rendering escapes report content. Scripted benchmark cassettes contain only synthetic demo-repo data and the benchmark dataset is synthetic.

### 9. Static UI and repository supply chain

- `ui/` is a static, self-contained demo: strict Content-Security-Policy meta, no inline scripts/styles or event handlers, no external fonts/requests, and all content rendered with `textContent` rather than HTML injection. The Python verifier remains the enforcement point; the browser verifier is a demo mirror checked for parity in tests.
- GitHub Actions in `.github/workflows/` are pinned to commit SHAs. CodeQL, Dependabot and the GitHub Pages workflow are configured under `.github/`. See `docs/AUDIT.md` for the 0.2 audit and its limitations.

## Supported versions

Security fixes target the latest `0.3.x` release.
