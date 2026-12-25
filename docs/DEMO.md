# Product demo

The [README](../README.md#product-demo-60-90-seconds) embeds a 64-second looping demo image (`ui/assets/cairn-demo.gif`). This page contains the scene-by-scene script, the commands to reproduce it, and the truthfulness notes.

## What the demo is — and is not

- **It is** a deterministic, scripted, offline replay of a **synthetic failed-workflow sample** (`fixtures/ci/failed-workflow/logs.txt`) against the deterministic demo repository (`fixtures/demo_repo/build.py`) and the scripted cassette `evals/cassettes/ci_test_failure.json`.
- **It is not** a recording of a live model, and **not** a real GitHub Actions run.
- Every number, quote, source, commit, path, symbol and uncertainty shown in the GIF is read at render time from an actual `cairn.demo.run_demo` execution plus a fresh `verify_report` pass (`scripts/build_demo_media.py`).
- The frames are drawn with Pillow, carry the label `OFFLINE REPLAY` and the footer `synthetic failed-job log · deterministic scripted replay · no live model · no network`.

The GIF is 960×600, 16 frames, 63.5 seconds, under 2 MB. These bounds (dimensions, at least 12 frames, 60–90 s, under 2 MB) are asserted in `tests/test_ui.py`.

## Scene-by-scene script

| # | Seconds | Kicker | What is on screen |
|---|---|---|---|
| 01 | 3.5 | Product demo · deterministic offline replay | Title "CI failed. Here's why, with proof." and the five-second answers: what, who, why different |
| 02 | 4.0 | The failed workflow | `ci / test (3.12)`, step `Run pytest -q`, conclusion failure; the normalized synthetic job log with the failing `test_write_segment` lines highlighted |
| 03 | 4.0 | Collecting context · tool 1 of 5 | `query_logs` with `level=ERROR`; the three ENOSPC error lines (WAL write, ingest halted, segment write); annotation "the ERROR lines show writes failing with no space left on device." |
| 04 | 4.0 | Collecting context · tool 2 of 5 | `query_logs` searching `test_write_segment`; the failing test's `OSError: [Errno 28] No space left on device`; annotation "the failing test ended with OSError ENOSPC." |
| 05 | 4.0 | Collecting context · tool 3 of 5 | `recent_changes` (limit 8), first three of six commits shown; annotation "Correlate the failure with a recent change; inspect 4fd97a5 next." |
| 06 | 4.0 | Collecting context · tool 4 of 5 | `show_change` for `4fd97a5`, `src/ingest/config.py`; `-LOG_DIR` / `+LOG_DIR` diff excerpt; annotation about `/var/log/ingest` moving to `/data/ingest/logs` |
| 07 | 4.0 | Collecting context · tool 5 of 5 | `read_file` of `ops/logrotate.conf`; annotation "ops/logrotate.conf still only rotates logs under the old path." |
| 08–11 | 14.0 | Evidence verification · quote 1–4 of 4 | Each evidence quote verbatim with source, optional ref, and `✓ VERIFIED`; four-dot progress |
| 12 | 5.0 | The report · summary & root cause | Summary and root-cause prose; severity `SEV2`, confidence `88.0%`, two uncertainties stated; causal change `4fd97a5 · src/ingest/config.py · LOG_DIR` |
| 13 | 4.5 | The report · causal change | Commit, file, symbol, summary; the recorded `-LOG_DIR` / `+LOG_DIR` lines; "Verified: commit exists · it changed this path · the symbol occurs there." |
| 14 | 4.0 | The report · proposed next step | Suggested fix and the read-only-by-construction note |
| 15 | 4.5 | The report · what remains uncertain | The two stated uncertainties; four checks verified against tool output and git; "Open questions stay in the report instead of being guessed away." |
| 16 | 4.0 | Try it on your own failed workflow | Install command, `cairn demo`, links to quick start, GitHub Actions example, evidence and providers docs; honesty disclaimer |

Total: 63.5 s. The four evidence quotes are, in order: one `query_logs` failure line, one `query_logs` ENOSPC line, the `show_change` `+LOG_DIR` line with ref `src/ingest/config.py:6`, and the `read_file` line from `ops/logrotate.conf` (no ref because `read_file` output has no filename/line numbers).

## Reproduce it

Run the demo itself first (no model, no network):

```bash
pipx install "git+https://github.com/mahekmee/triage-agent.git"
cairn demo
```

From a clone, `python scripts/demo.py` runs the same thing. To regenerate the GIF deterministically (requires Pillow and a local TrueType font; on Linux DejaVu/Liberation fonts work):

```bash
python scripts/build_demo_media.py
# wrote .../ui/assets/cairn-demo.gif (438400 bytes, 16 frames, 63.5s)

# optional: also write each frame as PNG for inspection
python scripts/build_demo_media.py --preview-dir /tmp/cairn-frames
```

`--out PATH` writes the GIF elsewhere. The script exits with an error if the demo replay fails or the report fails verification, and warns if the total duration falls outside 60–90 seconds.

When should you regenerate?

- after changing the demo sample, cassette, demo report wording or prompt (any of these changes what the frames show);
- after changing the homepage answers or documented links shown in scene 16;
- after changing `scripts/build_demo_media.py` itself.

`uv`/CI does not regenerate the GIF; the committed asset is checked by `tests/test_ui.py`.

## Quick checks for the demo

```bash
# Demo runs offline and prints the verified report
cairn demo --quiet --format json | head

# Duration, frame count, dimensions and size of the committed GIF
python - <<'PY'
import struct
raw = open("ui/assets/cairn-demo.gif", "rb").read()
width, height = struct.unpack("<HH", raw[6:10])
delays = [struct.unpack("<H", raw[p+4:p+6])[0] * 10 for p in range(len(raw)-7) if raw[p:p+3] == b"\x21\xf9\x04"]
print(width, height, len(delays), sum(delays) / 1000, len(raw))
PY
```

## Text version of the demo

If animations are unavailable or you prefer reading, the same story is in:

- [`README.md`](../README.md) — five-second answers, quick start, example report, evidence verification;
- [`docs/QUICKSTART.md`](QUICKSTART.md) — step-by-step first run;
- [`docs/EVIDENCE.md`](EVIDENCE.md) — what verification proves and what it does not;
- [`ui/index.html`](../ui/index.html) — the static site with the embedded GIF and a browser mirror of the verifier.
