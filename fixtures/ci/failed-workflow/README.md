# Sample failed workflow fixture

Synthetic, deterministic fixture for the quick-start CI investigation. It is a
normalized excerpt of a failed `ci` workflow job (`test (3.12)`), not a real
GitHub Actions run and contains no customer data.

- `logs.txt` is read by the zero-dependency `files` connector
  (`cairn triage --source-dir fixtures/ci/failed-workflow`) and exposed to the
  agent only through `query_logs`.
- `run.json` records the workflow/job/ref metadata for humans; the connector
  ignores it.

The paired offline cassette is `evals/cassettes/ci_test_failure.json` and uses
the deterministic demo repository built by `fixtures/demo_repo/build.py`.
Run the full sample with:

```bash
python scripts/demo.py
```
