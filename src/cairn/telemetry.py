"""Load telemetry from a fixture file or a directory of log/metric/deploy files.

Telemetry is deliberately kept OUTSIDE the repository sandbox: the agent reads
it only through query_logs/list_deploys/get_metric, never with read_file. That
closes the "agent can read its own answer key" hole for fixture-based runs.

Two zero-dependency sources are supported behind the same interface:

* `FixtureSource` — one JSON file with `logs`, `deploys` and `metrics` keys.
* `FilesSource` — a directory of plain files, suitable for staging or a mounted
  volume:

    <dir>/logs.txt (or any *.log files)
    <dir>/deploys.json        (JSON list, or {"deploys": [...]})
    <dir>/metrics.json        (JSON object mapping metric name -> series)
    <dir>/metrics/<name>.json or <name>.csv  (optional alternative)

Missing or malformed data yields EMPTY so tools return a clear "no data".
Every read is bounded in bytes and count; files loaded through `FilesSource`
must resolve inside the source directory (symlink escapes are skipped).
"""

from __future__ import annotations

import json
import stat
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Protocol

MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_LOG_LINES = 50_000
MAX_DEPLOYS = 5_000
MAX_SERIES_POINTS = 20_000


@dataclass(frozen=True)
class TelemetryState:
    logs: tuple[str, ...]
    deploys: tuple[dict, ...]
    metrics: dict[str, list[list]]


EMPTY = TelemetryState(logs=(), deploys=(), metrics={})


class TelemetrySource(Protocol):
    """Anything that can provide logs, deploys and metrics for a run."""

    def state(self) -> TelemetryState: ...


def _read_bounded(path: Path, root: Path | None = None) -> str | None:
    """Read a regular file inside `root` (when given), capped at MAX_FILE_BYTES."""
    try:
        resolved = path.resolve()
        if root is not None:
            base = root.resolve()
            if resolved != base and base not in resolved.parents:
                return None
        info = resolved.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_BYTES:
            return None
        with resolved.open("rb") as handle:
            raw = handle.read(MAX_FILE_BYTES + 1)
    except (OSError, RuntimeError):
        return None
    if len(raw) > MAX_FILE_BYTES:
        return None
    return raw.decode("utf-8", errors="replace")


def _parse_state(data: object) -> TelemetryState:
    if not isinstance(data, dict):
        return EMPTY
    metrics = data.get("metrics") or {}
    if not isinstance(metrics, dict):
        metrics = {}
    logs = data.get("logs") or []
    deploys = data.get("deploys") or []
    if not isinstance(logs, list) or not isinstance(deploys, list):
        return EMPTY
    return TelemetryState(
        logs=tuple(str(line) for line in logs[:MAX_LOG_LINES]),
        deploys=tuple(dict(d) for d in deploys[:MAX_DEPLOYS] if isinstance(d, dict)),
        metrics={
            str(k): _coerce_series(v) for k, v in list(metrics.items())[:500]
        },
    )


def _coerce_series(value: object) -> list[list]:
    if not isinstance(value, list):
        return []
    points: list[list] = []
    for item in value[-MAX_SERIES_POINTS:]:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            points.append([item[0], item[1]])
    return points


@dataclass(frozen=True)
class FixtureSource:
    """Load one telemetry JSON fixture from disk."""

    path: str | Path | None = None

    def state(self) -> TelemetryState:
        if not self.path:
            return EMPTY
        candidate = Path(self.path)
        try:
            stat_result = candidate.stat()
            return _parse_cached(str(candidate.resolve()), stat_result.st_mtime_ns)
        except (OSError, json.JSONDecodeError, TypeError, UnicodeDecodeError):
            return EMPTY


@lru_cache(maxsize=32)
def _parse_cached(path_str: str, mtime_ns: int) -> TelemetryState:
    text = _read_bounded(Path(path_str))
    if text is None:
        return EMPTY
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, RecursionError):
        return EMPTY
    return _parse_state(data)


@dataclass(frozen=True)
class FilesSource:
    """Load telemetry from a directory of plain log, deploy and metric files."""

    directory: str | Path

    def state(self) -> TelemetryState:
        root = Path(self.directory)
        if not root.is_dir():
            return EMPTY
        logs = self._logs(root)
        deploys = self._deploys(root)
        metrics = self._metrics(root)
        return TelemetryState(logs=tuple(logs), deploys=tuple(deploys), metrics=metrics)

    @staticmethod
    def _logs(root: Path) -> list[str]:
        files: list[Path] = []
        logs_txt = root / "logs.txt"
        if logs_txt.is_file():
            files.append(logs_txt)
        files.extend(sorted(p for p in root.rglob("*.log") if p.is_file()))
        lines: list[str] = []
        seen: set[Path] = set()
        for path in files:
            try:
                resolved = path.resolve()
            except (OSError, RuntimeError):
                continue
            if resolved in seen:
                continue
            seen.add(resolved)
            text = _read_bounded(path, root)
            if text is None:
                continue
            for line in text.splitlines():
                if line.strip():
                    lines.append(line)
                    if len(lines) >= MAX_LOG_LINES:
                        return lines
        return lines

    @staticmethod
    def _deploys(root: Path) -> list[dict]:
        deploys_json = root / "deploys.json"
        text = _read_bounded(deploys_json, root)
        if text is not None:
            try:
                data = json.loads(text)
            except (json.JSONDecodeError, RecursionError):
                data = None
            if isinstance(data, dict):
                data = data.get("deploys")
            if isinstance(data, list):
                return [dict(d) for d in data[:MAX_DEPLOYS] if isinstance(d, dict)]
        deploys_jsonl = root / "deploys.jsonl"
        text = _read_bounded(deploys_jsonl, root)
        if text is not None:
            out: list[dict] = []
            for line in text.splitlines():
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                except (json.JSONDecodeError, RecursionError):
                    return []
                if isinstance(item, dict):
                    out.append(item)
                    if len(out) >= MAX_DEPLOYS:
                        break
            return out
        return []

    @staticmethod
    def _metrics(root: Path) -> dict[str, list[list]]:
        metrics: dict[str, list[list]] = {}
        text = _read_bounded(root / "metrics.json", root)
        if text is not None:
            try:
                data = json.loads(text)
            except (json.JSONDecodeError, RecursionError):
                data = None
            if isinstance(data, dict):
                if isinstance(data.get("metrics"), dict):
                    data = data["metrics"]
                for name, series in list(data.items())[:500]:
                    if isinstance(series, list):
                        metrics[str(name)] = _coerce_series(series)
        metrics_dir = root / "metrics"
        if metrics_dir.is_dir():
            for path in sorted(metrics_dir.iterdir()):
                if not path.is_file() or path.suffix not in {".json", ".csv"}:
                    continue
                name = path.stem
                if name in metrics:
                    continue
                text = _read_bounded(path, root)
                if text is None:
                    continue
                if path.suffix == ".json":
                    try:
                        data = json.loads(text)
                    except (json.JSONDecodeError, RecursionError):
                        continue
                    if isinstance(data, dict) and isinstance(data.get("metrics"), dict):
                        data = data["metrics"]
                    if isinstance(data, list):
                        metrics[name] = _coerce_series(data)
                else:
                    points: list[list] = []
                    for line in text.splitlines():
                        if not line.strip() or line.lstrip().startswith("#"):
                            continue
                        parts = [part.strip() for part in line.split(",")]
                        if len(parts) >= 2:
                            points.append([parts[0], _parse_metric_value(parts[1])])
                        if len(points) >= MAX_SERIES_POINTS:
                            break
                    metrics[name] = points
        return metrics


def _parse_metric_value(raw: str) -> object:
    try:
        number = float(raw)
    except ValueError:
        return raw
    return int(number) if number.is_integer() else number


def load_state(path: str | Path | None) -> TelemetryState:
    """Backward-compatible helper: load one fixture JSON file."""
    return FixtureSource(path).state()


def build_source(
    fixture_path: str | Path | None = None,
    source_dir: str | Path | None = None,
) -> TelemetrySource:
    """Choose the files connector when configured, otherwise the fixture."""
    if source_dir:
        return FilesSource(source_dir)
    return FixtureSource(fixture_path)
