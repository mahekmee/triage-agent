# Evidence verification and limits

Cairn's difference is that it **verifies the evidence behind its conclusions**. This page describes the contract, what the verifier checks, how to reproduce and tamper with a report, and — just as importantly — what verification does not prove.

## The contract

Every run validates the model's output in two stages:

1. **Schema validation** (`src/cairn/output.py`) — extracts a JSON object from the model's final message (bare, fenced, or with surrounding prose) and validates it as an `IncidentReport`.
2. **Grounding verification** (`src/cairn/verify.py`) — checks every claim in the report against the tool outputs that actually occurred in that run.

A run reaches status `ok` only when both pass. Schema or grounding errors are fed back to the model for a bounded retry (at most two); if retries are exhausted, the run ends as `invalid_output` or `ungrounded` and returns no report.

Invariant: **no claim without a quote, no memory without a grounded report, no causal claim without a change.**

## Report schema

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

## What the verifier checks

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

That is why the report ends: *Waiting for human review and approval before executing.* Cairn proposes; a human decides.
