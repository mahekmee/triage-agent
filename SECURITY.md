# Security Policy

## Reporting a vulnerability

Open a private security advisory via GitHub
(**Security → Advisories → Report a vulnerability**) at
[github.com/mahekmee/triage-agent](https://github.com/mahekmee/triage-agent/security/advisories/new)
rather than a public issue.

Please include the affected version, a minimal reproduction and impact. We aim to acknowledge within 72 hours.

## Scope and threat model

Cairn treats model output as untrusted. The harness is designed to investigate and report, not to act on a production host.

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
- Memory notes larger than the cap or symlinked are skipped; approval identities and resolutions are length-bounded; derived `index.jsonl` writes are atomic and refuse symlinked targets. `tests/test_security.py` covers these boundaries (symlink tests need symlink privilege and run on Linux CI).

### 5. Prompt injection

Logs, diffs, metrics and repository files are attacker-controllable in a real incident. A malicious log line can contain instructions for the model. Cairn limits impact structurally:

- tool output and retrieved notes are marked as untrusted data, truncated and never eval'd or executed;
- the report must quote verbatim tool output and is grounding-verified;
- the agent has no remediation action — it only proposes a `suggested_fix`.

These controls reduce false claims and blast radius, but they do not make prompt injection impossible. A determined injection can still influence a model's explanation or suggested fix, so keep a human review step in front of any action.

### 6. Incident memory writes

`cairn remember` requires an explicit non-blank `--approved-by`, refuses reports without evidence, revalidates causal changes against the repository, creates new `INC-NNN.md` files exclusively (never overwriting), and rejects explicit blame or identifying-person language. The language filter is a guardrail, not a semantic proof of blamelessness; review notes before committing them to shared memory. `cairn memory --verify` marks notes whose stored commits, paths or symbols no longer match the repository as stale.

### 7. Secrets and data handling

- API keys are read from environment variables only. Do not commit `.env`.
- `.env` files are not auto-loaded; export settings in your shell or service environment.
- A live run sends the alert, retrieved memory, tool schemas and tool results to the configured model provider. Use a local OpenAI-compatible endpoint if data must stay on your network.
- Traces, raw model output and recorded cassettes can contain telemetry or repository content. Treat them as potentially sensitive and redact before sharing.
- Scripted benchmark cassettes contain only synthetic demo-repo data.

### 8. Static UI and repository supply chain

- `ui/` is a static, self-contained demo: strict Content-Security-Policy meta, no inline scripts/styles or event handlers, no external fonts/requests, and all content rendered with `textContent` rather than HTML injection. The Python verifier remains the enforcement point; the browser verifier is a demo mirror checked for parity in tests.
- GitHub Actions in `.github/workflows/` are pinned to commit SHAs. CodeQL, Dependabot and the GitHub Pages workflow are configured under `.github/`. See `docs/AUDIT.md` for the full audit and its limitations.

## Supported versions

Security fixes target the latest `0.2.x` release.
