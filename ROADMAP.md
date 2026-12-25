# Roadmap

Cairn is an AI-powered CI failure investigator for developers and platform engineers using GitHub Actions. Its difference is that it verifies the evidence behind its conclusions. This roadmap describes where help is most useful; it is a direction, not a promise or a schedule.

## Now (available today)

- **Offline first run** — `cairn demo` investigates a synthetic failed GitHub Actions workflow sample with no model, API key or network.
- **CI failure investigation** — telemetry from a directory of files (`--source-dir`: `logs.txt`/`*.log`, deploys, metrics) or a JSON fixture, combined with read-only git tools over a repository.
- **Evidence verification** — every evidence quote must be a verbatim substring of a successful tool output; causal claims name a real commit/path/symbol checked against the transcript and (with `--repo`) against git.
- **Stated uncertainties** — bounded, schema-validated `uncertainties` rendered before the proposed action.
- **Standalone offline re-verification** — `cairn verify --report ... --transcript ... [--repo ...]`.
- **Approval-gated incident memory** — `cairn remember` writes approved notes with embedded report hash; `cairn memory --verify/--why`; `cairn forget`.
- **GitHub Actions usage example** — plain read-only CLI steps triggered by `workflow_run` and staged with `gh run view --log-failed`.
- **Model providers** — Anthropic, OpenAI-compatible endpoints (local or hosted), record/replay.
- **Static demo site** — strict CSP, no external requests, browser mirror of the verifier.

## Next (most useful contributions)

In rough order of value:

1. **More real-world CI failure patterns in the scripted eval.** The bundled set has four cases (three planted regressions plus the failed-workflow sample). Add cases for flaky/network failures, dependency/install failures, permission and cache errors, multi-job dependencies, and a failure where *no* recent change is responsible so the agent must not invent a causal change.
2. **More `files` connector inputs.** Structured test reports (JUnit XML), GitHub Actions step summaries, and container/build logs. Keep it zero-dependency and read-only.
3. **More workflow examples.** GitLab CI and generic shell-runner examples alongside the GitHub Actions ones, following the same honest pattern (stage logs with the platform's CLI, then run Cairn).
4. **Better evidence presentation.** Grouped quotes with file/line highlights, and an optional SARIF or PR-comment renderer that keeps verification status visible.
5. **Provider coverage.** Additional OpenAI-compatible wire details (tool-call streaming is intentionally not required), and usage/cost accuracy for more models.
6. **Windows and cross-platform polish.** More tests on Windows path handling and console output.

## Considering (needs design and discussion)

- **Optional auto-comment on a failed run / PR** — only as an explicit workflow step, never as an autonomous fix.
- **Richer retrieval** — better ranking for incident memory; still no vector database or hosted service.
- **Multi-run comparison** — correlating the same failure across several recent runs of the same workflow, while keeping evidence quotes verifiable.
- **Richer structural git checks** — e.g. checking that a cited symbol is actually on a changed line, without making the verifier slow on large repositories.

## Not planned

- **Applying fixes, pushing commits or opening pull requests.** Cairn proposes; a human decides.
- **A hosted Cairn service, account system or telemetry upload.**
- **A GitHub App, webhook server or other native GitHub API integration.** CI integration stays plain read-only CLI steps.
- **Autonomous remediation or a shell tool enabled by default.**
- **Claiming benchmark accuracy from a tiny scripted dataset or from unverified live-model runs.**

## How to help

- Pick an item from **Next**, open an issue or draft PR describing the case, and follow [`CONTRIBUTING.md`](CONTRIBUTING.md).
- The highest-value PRs add a deterministic eval case that exposes a real failure mode, or a docs fix that makes the first run work on an environment we missed.
- Found a bug? Use the bug report issue template (`.github/ISSUE_TEMPLATE/bug_report.yml`). Found a vulnerability? Report it privately per [`SECURITY.md`](SECURITY.md).
