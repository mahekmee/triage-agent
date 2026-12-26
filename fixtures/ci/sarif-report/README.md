# Synthetic SARIF fixture

`report.sarif` is a small hand-written SARIF 2.1.0 report for a Ruff static
analysis run. It is synthetic fixture data, not the output of a real project.

Use it with the local collector:

```sh
cairn investigate --repo . --sarif fixtures/ci/sarif-report/report.sarif --deterministic
```

The report contains one `F821` error at `src/app.py:12:5` and one `F401`
warning at `src/app.py:3:1`, so it classifies as `static_analysis`.
