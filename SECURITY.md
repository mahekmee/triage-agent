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

### 3. Prompt injection

Logs, diffs, metrics and repository files are attacker-controllable in a real incident. A malicious log line can contain instructions for the model. Cairn limits impact structurally:

- tool output is data, truncated and never eval'd or executed;
- the report must quote verbatim tool output and is grounding-verified;
- the agent has no remediation action — it only proposes a `suggested_fix`.

These controls reduce false claims and blast radius, but they do not make prompt injection impossible. A determined injection can still influence a model's explanation or suggested fix, so keep a human review step in front of any action.

### 4. Incident memory writes

`cairn remember` requires an explicit non-blank `--approved-by`, refuses reports without evidence, revalidates causal changes against the repository, creates new `INC-NNN.md` files exclusively (never overwriting), and rejects explicit blame or identifying-person language. The language filter is a guardrail, not a semantic proof of blamelessness; review notes before committing them to shared memory. `cairn memory --verify` marks notes whose stored commits, paths or symbols no longer match the repository as stale.

### 5. Secrets and data handling

- API keys are read from environment variables only. Do not commit `.env`.
- `.env` files are not auto-loaded; export settings in your shell or service environment.
- A live run sends the alert, retrieved memory, tool schemas and tool results to the configured model provider. Use a local OpenAI-compatible endpoint if data must stay on your network.
- Traces, raw model output and recorded cassettes can contain telemetry or repository content. Treat them as potentially sensitive and redact before sharing.
- Scripted benchmark cassettes contain only synthetic demo-repo data.

## Supported versions

Security fixes target the latest `0.2.x` release.
