"""Loads one telemetry fixture from disk.

The fixture is deliberately kept OUTSIDE the repository sandbox: the agent
reads telemetry only through query_logs/list_deploys/get_metric, never with
read_file. That closes the "agent can read its own answer key" hole.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


@dataclass(frozen=True)
class TelemetryState:
    logs: tuple[str, ...]
    deploys: tuple[dict, ...]
    metrics: dict[str, list[list]]


EMPTY = TelemetryState(logs=(), deploys=(), metrics={})


def load_state(path: str | Path | None) -> TelemetryState:
    """Read one telemetry JSON file. Missing/unreadable data yields EMPTY so
    the agent sees a clear "no data" instead of a crash."""
    if not path:
        return EMPTY
    candidate = Path(path)
    try:
        stat = candidate.stat()
        return _parse_cached(str(candidate.resolve()), stat.st_mtime_ns)
    except (OSError, json.JSONDecodeError, TypeError, UnicodeDecodeError):
        return EMPTY


@lru_cache(maxsize=32)
def _parse_cached(path_str: str, mtime_ns: int) -> TelemetryState:
    data = json.loads(Path(path_str).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return EMPTY
    metrics = data.get("metrics") or {}
    return TelemetryState(
        logs=tuple(str(line) for line in data.get("logs", [])),
        deploys=tuple(dict(d) for d in data.get("deploys", [])),
        metrics={str(k): list(v) for k, v in metrics.items()},
    )
