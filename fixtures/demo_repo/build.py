"""Build a small deterministic multi-file git repository with planted regressions.

Everything is fixed (content, author, committer, timestamps), files are written
with LF bytes and autocrlf is disabled, so commit SHAs are stable across
machines. Used by tests, evals, and `scripts/build_cassettes.py`.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

PAYMENTS_BASE = '''"""Payments client used by checkout."""

from __future__ import annotations

from dataclasses import dataclass

RETRY_BUDGET = 20


@dataclass
class RetryPolicy:
    max_retries: int = 3
    base_delay_s: float = 0.2

    def should_retry(self, attempts: int) -> bool:
        return attempts < self.max_retries

    def delay_for(self, attempt: int) -> float:
        return self.base_delay_s * (2 ** attempt)


class PaymentsClient:
    def __init__(self, transport, retry_policy: RetryPolicy | None = None) -> None:
        self._transport = transport
        self._retry_policy = retry_policy or RetryPolicy()

    def charge(self, amount_cents: int) -> str:
        attempts = 0
        while True:
            try:
                return self._transport.charge(amount_cents)
            except ConnectionError:
                if not self._retry_policy.should_retry(attempts):
                    raise
                attempts += 1
'''

PAYMENTS_TELEMETRY = PAYMENTS_BASE.replace(
    "RETRY_BUDGET = 20\n", "RETRY_BUDGET = 20\nRETRY_BUDGET_SOFT_LIMIT = 50\n"
)

PAYMENTS_REGRESSION = PAYMENTS_TELEMETRY.replace(
    "        return attempts < self.max_retries\n",
    "        return True  # retry until upstream recovers\n",
)

ORDERS_BASE = '''"""Order persistence queries."""

from __future__ import annotations

PENDING_QUERY = "SELECT id, total_cents FROM orders WHERE status = ? LIMIT 100"


def pending_orders(cursor, limit: int = 100) -> list[tuple]:
    query = "SELECT id, total_cents FROM orders WHERE status = ? LIMIT 100"
    cursor.execute(query, ("pending",))
    return cursor.fetchmany(limit)
'''

ORDERS_REGRESSION = '''"""Order persistence queries."""

from __future__ import annotations

PENDING_QUERY = "SELECT id, total_cents FROM orders WHERE status = ? LIMIT 100"


def pending_orders(cursor, limit: int = 100) -> list[tuple]:
    query = "SELECT * FROM orders WHERE status = ?"
    cursor.execute(query, ("pending",))
    return cursor.fetchall()
'''

INGEST_CONFIG_BASE = '''"""Runtime paths for the ingest service."""

from __future__ import annotations

DATA_DIR = "/data"
LOG_DIR = "/var/log/ingest"
SEGMENT_DIR = "/data/segments"
WAL_DIR = "/data/wal"
'''

INGEST_CONFIG_REGRESSION = INGEST_CONFIG_BASE.replace(
    'LOG_DIR = "/var/log/ingest"', 'LOG_DIR = "/data/ingest/logs"'
)

WRITER_BASE = '''"""Segment writer for ingest."""

from __future__ import annotations

from src.ingest.config import LOG_DIR, SEGMENT_DIR, WAL_DIR


def write_segment(segment_id: int) -> str:
    target = f"{SEGMENT_DIR}/{segment_id:06d}.seg"
    with open(target, "wb") as handle:
        handle.write(b"")
    with open(f"{WAL_DIR}/0007.wal", "ab") as wal:
        wal.write(b"checkpoint\\n")
    return target


def rotate_logs() -> str:
    return LOG_DIR
'''

LOGROTATE = """/var/log/ingest/*.log {
    daily
    rotate 7
    compress
    missingok
    notifempty
}
"""

SERVICE_README = """# Checkout and ingest service (demo fixture)

Small multi-file service used by Cairn's tests and benchmark.
"""

SEARCH_BASE = '''"""Search indexer helper."""

from __future__ import annotations

MAX_ATTEMPTS = 2


def index_with_retry(index, document: str) -> None:
    for attempt in range(MAX_ATTEMPTS):
        try:
            index.put(document)
            return
        except TimeoutError:
            if attempt == MAX_ATTEMPTS - 1:
                raise
'''

SEARCH_STABILIZE = '''"""Search indexer helper."""

from __future__ import annotations

import time

MAX_ATTEMPTS = 3
BACKOFF_S = 0.1


def index_with_retry(index, document: str) -> None:
    for attempt in range(MAX_ATTEMPTS):
        try:
            index.put(document)
            return
        except TimeoutError:
            if attempt == MAX_ATTEMPTS - 1:
                raise
            time.sleep(BACKOFF_S)
'''

# (key, timestamp, commit message, {path: content})
COMMITS: list[tuple[str | None, str, str, dict[str, str]]] = [
    (
        None,
        "2026-10-01T09:00:00+0000",
        "Initial ingest and checkout services",
        {
            "README.md": SERVICE_README,
            "src/payments/client.py": PAYMENTS_BASE,
            "src/orders/repository.py": ORDERS_BASE,
            "src/ingest/config.py": INGEST_CONFIG_BASE,
            "src/ingest/writer.py": WRITER_BASE,
            "ops/logrotate.conf": LOGROTATE,
            "src/search/index.py": SEARCH_BASE,
        },
    ),
    (
        None,
        "2026-10-08T11:30:00+0000",
        "Add payments retry budget telemetry",
        {"src/payments/client.py": PAYMENTS_TELEMETRY},
    ),
    (
        None,
        "2026-10-12T16:10:00+0000",
        "Stabilize search index retry",
        {"src/search/index.py": SEARCH_STABILIZE},
    ),
    (
        "disk_full",
        "2026-10-15T13:20:00+0000",
        "Move ingest logs under the data volume",
        {"src/ingest/config.py": INGEST_CONFIG_REGRESSION},
    ),
    (
        "slow_query",
        "2026-10-17T07:40:00+0000",
        "Use unbounded pending order scan",
        {"src/orders/repository.py": ORDERS_REGRESSION},
    ),
    (
        "bad_deploy",
        "2026-10-17T13:40:00+0000",
        "Refactor payments client retry policy",
        {"src/payments/client.py": PAYMENTS_REGRESSION},
    ),
]


def _git(dest: Path, *args: str, env: dict[str, str] | None = None) -> str:
    proc = subprocess.run(  # noqa: S603 - argv list, no shell, fixed git
        ["git", "-C", str(dest), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
        shell=False,
    )
    return proc.stdout.strip()


def build_demo_repo(dest: Path) -> dict[str, str]:
    """Create the repo at `dest` and return {key: commit_sha} for planted changes."""
    dest.mkdir(parents=True, exist_ok=True)
    base_env = {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Release Bot",
        "GIT_AUTHOR_EMAIL": "release@demo.invalid",
        "GIT_COMMITTER_NAME": "Release Bot",
        "GIT_COMMITTER_EMAIL": "release@demo.invalid",
    }
    _git(dest, "init", "-q", env=base_env)
    _git(dest, "symbolic-ref", "HEAD", "refs/heads/main", env=base_env)
    _git(dest, "config", "core.autocrlf", "false", env=base_env)
    _git(dest, "config", "commit.gpgsign", "false", env=base_env)
    _git(dest, "config", "user.name", "Release Bot", env=base_env)
    _git(dest, "config", "user.email", "release@demo.invalid", env=base_env)

    shas: dict[str, str] = {}
    for key, timestamp, message, files in COMMITS:
        for rel, content in files.items():
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content.encode("utf-8"))
        stage_env = {
            **base_env,
            "GIT_AUTHOR_DATE": timestamp,
            "GIT_COMMITTER_DATE": timestamp,
        }
        _git(dest, "add", "-A", env=stage_env)
        _git(dest, "commit", "-q", "-m", message, env=stage_env)
        if key:
            shas[key] = _git(dest, "rev-parse", "HEAD", env=stage_env)
    return shas
