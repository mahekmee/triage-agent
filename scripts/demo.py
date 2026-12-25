"""Investigate the bundled failed GitHub Actions workflow sample offline.

    python scripts/demo.py

Builds the deterministic demo repository, reads the synthetic failed-job log
through the `files` connector, replays the `ci_test_failure` cassette, verifies
every evidence quote against the recorded tool output, and prints the report.
No model, API key or network is needed. Flags mirror `cairn demo`
(`--format json|markdown`, `--quiet`, `--repo PATH`, `--save-report`,
`--save-transcript`).
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for _p in (ROOT / "src", ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from cairn.cli import main  # noqa: E402


def main_entry(argv: list[str] | None = None) -> int:
    args = list(argv if argv is not None else sys.argv[1:])
    return main(["demo", *args])


if __name__ == "__main__":
    raise SystemExit(main_entry())
