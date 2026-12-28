# Evidence verification and limits

Cairn's difference is that it **verifies the evidence behind its conclusions**. This page describes both verification paths — the structured evidence catalog and deterministic claim verification introduced in 0.3.0, and the legacy transcript grounding verifier used by `cairn demo`/`cairn triage`/`cairn verify` — how to reproduce and tamper with a report, and, just as importantly, what verification does not prove.

## Structured evidence and claim verification (0.3.0)

`cairn investigate` and `cairn github investigate` collect evidence before any model runs, freeze it, and then have deterministic code — not the model — decide what each proposed claim establishes.

### Normalized immutable evidence (`src/cairn/evidence.py`)

Every collected item (workflow run, job, job log, failed step log, log annotation, run artifact metadata, workflow definition, commit, diff, associated PR, history, local failure log, JUnit XML report, build-tool log, container build log, SARIF static-analysis report, git history/diff, read-only tool output) is an `EvidenceRecord` with:

| Field | Meaning |
|---|---|
| `evidence_id` | Deterministic `ev_<12 hex>`, derived from source type, source identifier, content hash and collection status; rejected if malformed |
| `source_type` | e.g. `github_run`, `github_job`, `github_log`, `github_step_log`, `github_annotation`, `github_artifacts`, `github_workflow`, `github_commit`, `github_diff`, `github_pr`, `github_history`, `local_log`, `junit_report`, `build_log`, `container_build_log`, `sarif_report`, `git_history`, `git_diff`, `tool`, `memory`, `config` |
| `source_id` | Provider/repository/path identifier (for tools: `tool/<name>/<hash>`) |
| `timestamp` | Source timestamp when known |
| `repository`, `commit_sha`, `file_path` | Context (SHA validated as 7–40 hex; paths bounded and NUL-free) |
| `content` / `content_ref` | Scrubbed, bounded content, or a `blob://<sha256>` reference when a `BlobStore` is configured |
| `content_hash` | SHA-256 of the content; tampering fails `EvidenceCatalog.from_dict` |
| `collection_status` | `ok`, `truncated`, `missing`, `expired`, `permission_denied`, `rate_limited` or `error` |
| `provenance` | Read-only mapping with collector, endpoint, error kind, clipping or truncation metadata |

Records are frozen (`MappingProxyType` provenance) and deduplicated on identical entries. Missing or failed collection is explicit evidence plus a `collection_issues` note; an `ok` record must have content or a content reference. Local JUnit XML reports are parsed deterministically with the standard library only: DTD/entity declarations are rejected, bytes/test-case counts/retained failing cases/stack-trace text are bounded, syntax/root errors become `error` evidence, missing files become `missing` and oversized files become `truncated`, each with a collection issue. Local build-tool logs (`build_log`, source ID `local-build/<file>`, collector `local-build`) and container build logs (`container_build_log`, source ID `local-container/<file>`, collector `local-container`) are treated as untrusted text: the whole input is scrubbed before parsing; bytes (2 MiB), line length (400 chars), retained diagnostics (20) and failed-step length (300 chars) are bounded; tool detection recognizes Maven, Gradle, Cargo, npm, yarn, MSBuild, Go, Make, CMake, pip, Python and webpack for build logs and BuildKit, Docker and Podman for container logs; each input becomes one deterministic summary record listing matched error lines (or a bounded tail with `fallback=tail` when none is recognized) and, for containers, the failed step. Missing, non-file, unreadable, invalid-path and byte-oversized inputs become `missing`/`error`/`truncated` evidence plus collection issues; capped diagnostics/lines/step mark the record `truncated` with `capped=true`, `truncated_at_bytes` and `original_size_bytes` provenance. SARIF static-analysis reports (`sarif_report`, source ID `local-sarif/<file>`, collector `local-sarif`) are parsed as untrusted JSON with the standard library only: SARIF versions 2.0.0 and 2.1.0 are accepted, bytes (2 MiB), runs (10), retained findings (20), rule definitions (200), tool/rule/message/location text lengths and timestamps are bounded, `NaN`/`Infinity` are rejected, rule default levels are used when a result has no explicit level, and every rendered string is scrubbed before storage (rendered content is scrubbed again on cataloguing). Each input becomes one deterministic summary record naming the tool (and version for a single tool), schema version, run and result counts and bounded findings with level, rule, message, file/line/column; missing, non-file, invalid-path, unreadable, oversized (not parsed, content omitted, with `original_size_bytes`/`max_bytes` provenance), malformed or unsupported reports become `missing`/`error`/`truncated` evidence plus collection issues; capped findings/runs/text mark the record `truncated` with `capped=true` and a `reason`. Content over the inline limit is stored once in a content-addressed, symlink-safe `BlobStore` when one is supplied, referenced by hash and given a truncated preview; without a blob store the preview is marked `truncated` and `full_content=not_stored`. Catalog serialization (`to_dict`/`from_dict`) is lossless and rejects unknown keys, bad IDs, bad statuses and content/hash mismatches. GitHub log annotations (`github_annotation`, source ID `<repo>/run/<id>/job/<job>/annotation/<ordinal>`, collector `github_api`) are extracted deterministically from failed job logs (`::error`/`::warning` workflow commands and `##[error]`/`##[warning]` runner lines, optional ISO timestamp, workflow-command escapes decoded once), unescaped fields are scrubbed, messages/file/title/line/column are bounded (20 annotations per job, 500/300/120 chars) and each record links to its log evidence in provenance; they are high-reliability failure evidence, and deduplicated/over-cap annotations keep the first 20 with a collection issue. GitHub workflow definitions (`github_workflow`, source ID `<repo>/run/<id>/workflow/<path>`, collector `github_api`) are fetched at the head commit as raw YAML (256 KiB cap, `truncated_at_bytes` provenance) only for a validated relative `.github/workflows/*.yml|yaml` path from run metadata; invalid paths and fetch failures become non-`ok` evidence plus collection issues, oversized definitions are `truncated`, and the scrubbed YAML is context evidence rather than a failure source. GitHub failed step logs (`github_step_log`, source ID `<repo>/run/<id>/job/<job>/step/<n>`, collector `github_api`) are fetched only for failed steps of failed jobs whose main log was retrieved, capped at 256 KiB (256 KiB cap, `truncated_at_bytes` provenance) and at 2 steps per job / 5 step logs per run (excess disclosed as collection issues with no record), scrubbed, stored with job/step/step-number/step-conclusion and parent log evidence provenance, and treated as high-reliability failure evidence. GitHub artifact metadata (`github_artifacts`, source ID `<repo>/run/<id>/artifacts`, collector `github_api`) stores only bounded metadata (`id`, `name`, `size_in_bytes`, `expired`, `created_at`, `expires_at`, `updated_at`) for at most 100 artifacts with scrubbed names/timestamps, the reported total count and no archive download; zero artifacts add no record, over-cap lists are `truncated`, fetch failures become non-`ok` evidence plus collection issues, and the record is high-reliability context evidence, not a failure or change source.

### Deterministic claim verification (`src/cairn/claims.py`)

The model only proposes a `DraftReport` (`reporting.py`) containing claims, hypotheses, alternatives, missing information and next steps. A model cannot supply a verification status: `ClaimDraft` forbids extra fields such as `verification_status`. Deterministic code then evaluates each claim:

| Dimension | Values |
|---|---|
| `evidence_validity` | `valid`, `partial`, `invalid`, `missing` — references must resolve to catalog IDs; at least one usable (`ok`/`truncated`) record; supplied quotes must occur verbatim in record content |
| `source_reliability` | `high`, `medium`, `low`, `unusable` — computed from source type, tool name and collection status (e.g. truncated high-reliability sources downgrade to medium) |
| `temporal_correlation` | `before_failure`, `after_failure`, `unknown`, `not_applicable` — compares change timestamp to failure evidence timestamp |
| `causal_support` | `not_claimed`, `correlated_only`, `insufficient`, `contradicted` |
| `verification_status` | `verified`, `partially_supported`, `unsupported`, `inconclusive` |
| `confidence` | Adjusted by Cairn, not copied blindly from the model; causal claims capped at `0.55` |

Rules:

1. **Unknown evidence IDs are rejected and counted.** `validate_claim_refs` and claim verification never silently ignore an ID that is not in the catalog; such a claim becomes `unsupported` and the report counts `unknown_evidence_rejected`.
2. **A valid observation is not causation.** An observation supported by usable evidence with no conflicting quotes can be `verified`. A causal claim is **never** `verified`.
3. **Causal claims cap at `partially_supported`.** With usable failure evidence plus usable change evidence cited, a causal claim gets `partially_supported`, `causal_support=correlated_only` and confidence `<= 0.55`, with a remaining uncertainty saying the change predates the failure but causation is not proven.
4. **Log-only causal claims are `inconclusive`.** A valid log quote alone cannot support a causal explanation (`insufficient`).
5. **Postdating changes contradict the claim.** If the cited change is timestamped after the failure, the claim is `unsupported` with `causal_support=contradicted`.
6. **Unknown or missing evidence yields `inconclusive` or `unsupported`,** never a verified status.

### Structured report contract (`src/cairn/reporting.py`)

`InvestigationReport` (`schema_version: "1.0"`, `extra="forbid"`) has these sections in fixed order:

1. `summary` — incident summary: title, status, failure category, repository/commit, confidence, `root_cause_established=false`, `established_root_cause=null`
2. `workflow` — provider, repository, run/workflow metadata, failed jobs, associated pull requests
3. `failure_classification` — deterministic rule-table category, secondary candidates, confidence, matched signals, basis evidence IDs, explanation
4. `relevant_logs` — bounded log excerpts with status and evidence IDs
5. `relevant_code_changes` — diff/commit/history excerpts with evidence IDs
6. `hypotheses` — proposed explanations with `is_established=false` always, status and confidence
7. `supporting_evidence` — normalized evidence items with content or reference, hash, status, provenance and `referenced_by`
8. `verification` — summary counts, claim list with all dimensions, causal cap, rules applied
9. `alternative_explanations`
10. `missing_information` — from collection, deterministic baseline, model or verifier, with evidence IDs
11. `next_investigation_steps` — each with rationale and evidence IDs
12. `execution` — schema/cairn version, transcript mode, provider/model, terminal reason, steps, retries, tool calls/errors, tokens, cost, wall time, evidence count and collection issues

Hypotheses are derived from verified claims and carry statuses such as `supported_by_evidence` (confidence `<= 0.8`), `supported_by_correlation_only` (`<= 0.55`), `unresolved` (`<= 0.25`) or `unsupported` (`0.0`); never `is_established`. `investigation_status` is `investigated` only when there is usable failure evidence, an accepted draft, at least one supported claim and terminal reason `ok`; otherwise `inconclusive`. Report fields and Markdown are a pure function of the collection, classification, claims and draft: field order is fixed, and `cairn report report.json --format markdown` re-renders the same JSON without re-investigating. Every verification check lives in `claims.py`, `reporting.py` and their tests.

## Legacy grounding contract (0.2.0)

Every legacy `cairn triage`/`cairn demo` run validates the model's output in two stages:

1. **Schema validation** (`src/cairn/output.py`) — extracts a JSON object from the model's final message (bare, fenced, or with surrounding prose) and validates it as an `IncidentReport`.
2. **Grounding verification** (`src/cairn/verify.py`) — checks every claim in the report against the tool outputs that actually occurred in that run.

A run reaches status `ok` only when both pass. Schema or grounding errors are fed back to the model for a bounded retry (at most two); if retries are exhausted, the run ends as `invalid_output` or `ungrounded` and returns no report.

Invariant: **no claim without a quote, no memory without a grounded report, no causal claim without a change.**

## Legacy IncidentReport schema

| Field | Required | Rules |
|---|---|---|
| `severity` | yes | One of `SEV1`, `SEV2`, `SEV3`, `SEV4` |
| `summary` | yes | Short prose summary of what failed |
| `root_cause` | yes | Short prose explanation of why; any commit SHAs cited must agree with `causal_change.commit` |
| `confidence` | yes | Number from 0 to 1 |
| `evidence` | yes, non-empty | List of evidence items (below) |
| `causal_change` | no (nullable) | `{ "commit", "path", "symbol", "summary" }` |
| `past_context` | no (nullable) | Citation of a supplied prior incident note |
| `suggested_fix` | yes | Proposed action; never executed |
| `uncertainties` | no (default `[]`) | Up to 10 short strings (each 3–400 chars) naming what remains unknown |

Each `evidence` item has:

- `source` — the exact name of a read-only tool that was called successfully in this run;
- `detail` — a short human-readable description;
- `quote` — an exact substring of that tool's recorded output (4–4000 chars; must carry meaningful content);
- `ref` — optional `path:line`-style locator that must also appear in that tool's output.

Example (from the bundled demo):

```json
{
  "severity": "SEV2",
  "summary": "The `test (3.12)` job failed in `test_write_segment` because the runner ran out of disk space while writing a segment.",
  "root_cause": "Commit 4fd97a5 ... moved LOG_DIR to /data/ingest/logs without updating ops/logrotate.conf ...",
  "confidence": 0.88,
  "evidence": [
    {
      "source": "query_logs",
      "detail": "the failing test ended with OSError ENOSPC",
      "quote": "FAILED tests/test_ingest.py::test_write_segment - OSError: [Errno 28] No space left on device"
    },
    {
      "source": "show_change",
      "detail": "LOG_DIR moved from /var/log/ingest to /data/ingest/logs",
      "quote": "+LOG_DIR = \"/data/ingest/logs\"",
      "ref": "src/ingest/config.py:6"
    }
  ],
  "causal_change": {
    "commit": "4fd97a5d6db7508393d68da8b9da757e7249acf5",
    "path": "src/ingest/config.py",
    "symbol": "LOG_DIR",
    "summary": "LOG_DIR moved under /data without updating ops/logrotate.conf."
  },
  "past_context": null,
  "suggested_fix": "Update ops/logrotate.conf ...",
  "uncertainties": [
    "Only the failed `test (3.12)` job log was provided; other jobs and runners in the workflow were not checked.",
    "The fixture is a normalised job-log excerpt, so earlier build steps and raw runner disk metrics were not available."
  ]
}
```

## What the legacy verifier checks

### 1. Sources are real

Every `evidence[].source` must be the exact name of a tool that ran **successfully** in this run. A tool that was denied by policy, unknown, timed out or failed with an error does not count; its output is not in the transcript of successful outputs.

### 2. Quotes are verbatim

Every `evidence[].quote` must be a meaningful, exact substring of that source's recorded output, case and whitespace preserved. Paraphrases, "cleaned up" log lines and invented values fail.

If `ref` is supplied, it must also appear in that tool's output. In the demo, the `read_file` evidence has no `ref` because the `read_file` tool output contains only file contents — no filename or line number — so any `path:line` ref would fail verification. A `show_change` output does contain file headers and line numbers, so its evidence can cite `src/ingest/config.py:6`.

### 3. Causal claims are anchored

If `causal_change` is set:

- `commit` must be a 7–40 character hexadecimal SHA returned by a **code tool** (git-aware tool) in this run;
- at least one evidence item must come from a code tool;
- the path (and symbol, when given) must appear in code-tool output from this run;
- any commit SHA cited in `root_cause` must agree with `causal_change.commit` (prefix or full form; commit prefixes are matched at hex-token boundaries and symbols at token boundaries so `LOG_DIR` does not match `LOG_DIRECTORY`);
- with `--repo` (or `repo=` in the Python API), git is consulted to prove the commit exists, the path is among the paths that commit changed, the file is readable at that commit, and the symbol occurs at token boundaries in that file at that commit.

### 4. Memory citations are real

If `past_context` is set, it must name an incident note supplied to the model for this run. In the CI demo no prior note is retrieved (`past_context` is `null`), so none can be cited.

### 5. Uncertainties are structured and visible

`uncertainties` is optional, schema-validated (list of short strings, max 10) and rendered under `**Uncertainties**` before `**Proposed Action**` in Markdown. Stating an uncertainty is not proof of thoroughness, but it keeps open questions in the report instead of silently guessing them away.

## Reproduce verification offline

```bash
cairn demo --repo .demo-repo --quiet \
  --save-report report.json --save-transcript transcript.json

cairn verify --report report.json --transcript transcript.json --repo .demo-repo
# PASS: report is grounded in the transcript

cairn verify --report report.json --transcript transcript.json --repo .demo-repo --format json
# {"ok": true, "errors": []}
```

Without `--repo`, the transcript checks (1, 2, 3a, 4) still run; with `--repo`, the structural git checks run too.

## Tamper walkthrough

Try breaking one claim in the saved report and re-verifying:

```bash
python - <<'PY'
import json
report = json.load(open("report.json", encoding="utf-8"))
report["evidence"][0]["quote"] = "the volume was completely full"
json.dump(report, open("tampered.json", "w", encoding="utf-8"))
PY

cairn verify --report tampered.json --transcript transcript.json --repo .demo-repo
# FAIL ... not a verbatim substring ...
echo $?   # 1
```

Other edits that fail verification:

- changing the `source` to a tool that was never called;
- changing `causal_change.commit` to a commit that exists in the repository but is not in the code-tool output — or one that exists in output but did not touch the named path (caught by `--repo`);
- replacing `causal_change.symbol` with a symbol not in the file at that commit;
- citing a `past_context` note that was not supplied for the run;
- using a 40-character commit SHA in `root_cause` that disagrees with `causal_change.commit`.

`--report` or `--transcript` may be `-` for stdin (not both). Exit codes: `0` pass, `1` rejected, `2` malformed/unsupported input or usage error.

## Transcript and report files

`--save-transcript` writes:

```json
{
  "version": 1,
  "task": "...",
  "tool_outputs": {"query_logs": ["..."], "show_change": ["..."]},
  "known_memories": ["incident-...md"]
}
```

Only successful tool outputs are recorded. Each output is a string; the parser rejects unsupported versions, wrong types and malformed structures, and the CLI caps input size. `--save-report` writes the `IncidentReport` JSON (it is written only when a report exists).

## Memory integrity (separate check)

Approved incident notes are written only by `cairn remember` with an explicit non-blank `--approved-by`, and they embed the canonical approved report, its SHA-256, a deterministic retrieval signature and causal metadata. `cairn memory --verify --repo PATH` recomputes the hash, checks metadata matches the embedded report, revalidates commit/path/symbol against git, and matches the derived `index.jsonl` row. Notes that no longer match are reported as stale.

## What verification does NOT prove

Verification proves **faithfulness to evidence**, not truth in the world:

- A quote can be genuine and still be an unrepresentative excerpt of the logs. Evidence relevance is a human judgement.
- A grounded `causal_change` proves a commit changed that path and the symbol occurs there; it does **not** prove that change caused the failure. Correlation remains a testable hypothesis for the engineer.
- `confidence`, `severity`, `summary`, `root_cause` prose and `suggested_fix` are not mechanically provable; only their structural claims (cited SHAs, grounding, schema) are checked.
- Quote matching confirms the text came from a tool output; it cannot tell whether the log itself is truthful (logs and repository files are untrusted input).
- `uncertainties` are the model's own statement of gaps, not an exhaustive audit of everything it did not check.
- In the structured path, a `partially_supported` causal claim with `correlated_only` support proves only that usable failure and change evidence exist and the change predates the failure; it does not prove the change caused the failure. The report never establishes a root cause.
- Structured evidence reflects what the GitHub API or local files returned at collection time. Expired logs, missing permissions, rate limits or truncated responses are reported as non-`ok` evidence and missing information, and lead to `inconclusive` when usable failure evidence or a supported claim is absent.
- In `--deterministic` mode no model is called, so there are no claims or hypotheses and the report is always `inconclusive`; deterministic classification confidence is rule strength, not a probability of root cause.
- Tampering checks apply to loaded evidence catalogs and claim references; neither path proves that the model's prose summary or suggested next step is correct or safe to execute without human review.

That is why the legacy report ends: *Waiting for human review and approval before executing.* Cairn proposes; a human decides.
