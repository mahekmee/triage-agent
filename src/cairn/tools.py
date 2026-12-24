"""The tool layer: schemas the model sees, and the guarded dispatch that runs them.

The central production insight: THE TOOL SCHEMA IS THE PROMPT. A vague
description produces vague calls. A tool that dumps 50 MB of logs kills the
context window on step 2. Design tools as if the model is a smart, extremely
literal junior engineer who cannot see your codebase.

Three rules this module enforces:
  1. Every tool call is bounded by a timeout (a tool that hangs hangs the run).
  2. Tool failures are RETURNED, not raised. The model reads the error and can
     recover. An exception would abort a 20-step run over a typo'd path.
  3. Results are truncated to a model-sized budget. Context is scarce.
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
import subprocess
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cairn import codeintel
from cairn.guardrails import PermissionDenied, Policy
from cairn.telemetry import TelemetrySource, build_source
from cairn.types import ToolCall, ToolSpec

MAX_READ_BYTES = 512 * 1024
_SAFE_CMD_ENV_KEYS = (
    "PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT",
    "TEMP", "TMP", "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH",
)


@dataclass
class _BoundedResult:
    stdout: str
    stderr: str
    returncode: int
    truncated: bool = False
    timed_out: bool = False


def _cmd_env() -> dict[str, str]:
    """Minimal environment for run_cmd: no inherited secrets or loader knobs."""
    return {key: os.environ[key] for key in _SAFE_CMD_ENV_KEYS if key in os.environ}


def _drain(stream, chunks: list[bytes], limit: int, state: dict[str, bool]) -> None:
    try:
        remaining = limit
        while remaining > 0:
            chunk = stream.read(min(8192, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        if remaining == 0:
            extra = stream.read(1)
            if extra:
                state["truncated"] = True
    except OSError:
        pass
    finally:
        with contextlib.suppress(OSError):
            stream.close()


def _run_bounded(
    argv: list[str], *, cwd: str, timeout: float, max_output: int
) -> _BoundedResult:
    """Run an allowlisted argv with a fixed cwd, scrubbed env, timeout and byte cap."""
    proc = subprocess.Popen(  # noqa: S603 - argv list, no shell, policy-checked
        argv,
        cwd=cwd,
        env=_cmd_env(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        shell=False,
    )
    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []
    state = {"truncated": False}
    readers = [
        threading.Thread(
            target=_drain, args=(proc.stdout, out_chunks, max_output, state), daemon=True
        ),
        threading.Thread(
            target=_drain, args=(proc.stderr, err_chunks, 8 * 1024, state), daemon=True
        ),
    ]
    for reader in readers:
        reader.start()
    timed_out = False
    deadline = time.monotonic() + timeout
    while proc.poll() is None:
        if state["truncated"]:
            proc.kill()
            break
        if time.monotonic() > deadline:
            timed_out = True
            proc.kill()
            break
        time.sleep(0.02)
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    for reader in readers:
        reader.join(timeout=2)
    return _BoundedResult(
        stdout=b"".join(out_chunks)[:max_output].decode("utf-8", errors="replace"),
        stderr=b"".join(err_chunks)[: 8 * 1024].decode("utf-8", errors="replace"),
        returncode=proc.returncode if proc.returncode is not None else -1,
        truncated=bool(state["truncated"]),
        timed_out=timed_out,
    )

# --------------------------------------------------------------------------- #
# Schemas — what the model is allowed to ask for
# --------------------------------------------------------------------------- #

QUERY_LOGS = ToolSpec(
    name="query_logs",
    description=(
        "Search the service's runtime logs. Returns matching log lines, newest "
        "first. Filter with `level` and/or `contains` (e.g. 'timeout', "
        "'no space left'). Copy exact lines into evidence quotes."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "level": {"type": "string", "enum": ["DEBUG", "INFO", "WARN", "ERROR"]},
            "contains": {"type": "string", "description": "case-insensitive substring"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
        },
        "required": [],
    },
    max_result_chars=6_000,
)

LIST_DEPLOYS = ToolSpec(
    name="list_deploys",
    description=(
        "List recent deployments, newest first, with timestamp, version and "
        "the deployed change subject. Correlate incident onset with a deploy."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10}
        },
        "required": [],
    },
)

GET_METRIC = ToolSpec(
    name="get_metric",
    description=(
        "Fetch a time series for one metric: request_latency_p99_ms, "
        "error_rate_pct, cpu_pct, mem_pct, disk_pct, db_connections. "
        "Returns the last N samples as 'HH:MM  value' lines."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "enum": [
                    "request_latency_p99_ms",
                    "error_rate_pct",
                    "cpu_pct",
                    "mem_pct",
                    "disk_pct",
                    "db_connections",
                ],
            },
            "samples": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
        },
        "required": ["name"],
    },
)

READ_FILE = ToolSpec(
    name="read_file",
    description=(
        "Read a text file from the repository under investigation. Paths are "
        "relative to the repository root. Use for current contents; use "
        "show_change to see what a commit changed."
    ),
    input_schema={
        "type": "object",
        "properties": {"path": {"type": "string"}},
        "required": ["path"],
    },
)

SEARCH_CODE = ToolSpec(
    name="search_code",
    description=(
        "Regex search tracked files at HEAD with git grep. Returns path:line:text "
        "matches. Use to find where a log message or symbol lives."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "extended regular expression"},
            "path": {"type": "string", "description": "optional relative file/dir filter"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
        },
        "required": ["pattern"],
    },
    max_result_chars=5_000,
)

RECENT_CHANGES = ToolSpec(
    name="recent_changes",
    description=(
        "List recent git commits (hash, date, subject, changed files), newest "
        "first. Optionally filter by `paths` and a `since` date. This is the "
        "primary way to find candidate commits; then confirm with show_change."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "since": {"type": "string", "description": "git date/relative e.g. '2 days ago'"},
            "until": {"type": "string"},
            "paths": {"type": "array", "items": {"type": "string"}},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
        },
        "required": [],
    },
    max_result_chars=5_000,
)

SHOW_CHANGE = ToolSpec(
    name="show_change",
    description=(
        "Show one commit's metadata and unified diff (optionally for one path). "
        "Use it to confirm the commit, file and symbol that introduced a "
        "regression; copy exact diff lines into evidence quotes."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "commit": {"type": "string", "description": "commit SHA (short or full)"},
            "path": {"type": "string", "description": "optional relative path filter"},
        },
        "required": ["commit"],
    },
    max_result_chars=7_000,
)

PICKAXE = ToolSpec(
    name="pickaxe",
    description=(
        "Find commits whose diff changed how many times `string` occurs "
        "(git log -S). Use with a literal string from a query, log line or "
        "symbol when you do not know which commit touched it."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "string": {"type": "string", "description": "literal text to track"},
            "since": {"type": "string"},
            "until": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
        },
        "required": ["string"],
    },
)

BLAME = ToolSpec(
    name="blame",
    description=(
        "Show the commit that last changed one line of a file (no author "
        "identity). Use with a path and 1-based line number to trace a line "
        "back to a change."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "line": {"type": "integer", "minimum": 1},
        },
        "required": ["path", "line"],
    },
    max_result_chars=2_000,
)

RUN_CMD = ToolSpec(
    name="run_cmd",
    description=(
        "Run a read-only diagnostic command on the host. Pass argv as a list, "
        "e.g. ['df', '-h']. Only a small allowlist of read-only commands is "
        "permitted. Disabled unless explicitly enabled."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "argv": {
                "type": "array",
                "items": {"type": "string"},
                "description": "command and arguments, e.g. ['df','-h']",
            }
        },
        "required": ["argv"],
    },
    dangerous=True,
)

ALL_SPECS: dict[str, ToolSpec] = {
    s.name: s
    for s in (
        QUERY_LOGS,
        LIST_DEPLOYS,
        GET_METRIC,
        READ_FILE,
        SEARCH_CODE,
        RECENT_CHANGES,
        SHOW_CHANGE,
        PICKAXE,
        BLAME,
        RUN_CMD,
    )
}


# --------------------------------------------------------------------------- #
# Dispatch
# --------------------------------------------------------------------------- #


@dataclass
class ToolOutcome:
    """Everything the tracer and the model need to know about one call."""

    call_id: str
    name: str
    arguments: dict[str, Any]
    content: str
    ok: bool
    error: str | None = None
    truncated: bool = False


@dataclass
class ToolRegistry:
    """Binds specs to implementations and executes them safely."""

    policy: Policy
    handlers: dict[str, Callable[..., Any]] = field(default_factory=dict)
    _pool: ThreadPoolExecutor = field(default_factory=lambda: ThreadPoolExecutor(max_workers=4))

    def register(self, name: str, fn: Callable[..., Any]) -> None:
        self.handlers[name] = fn

    def specs(self) -> list[ToolSpec]:
        """Only advertise tools the policy actually allows. Advertising a tool
        the model can't run is how you get wasted steps and confused behavior.
        """
        return [
            spec
            for name, spec in ALL_SPECS.items()
            if name in self.policy.allowed_tools
            and not (spec.dangerous and not self.policy.allow_run_cmd)
        ]

    def dispatch(self, call: ToolCall) -> ToolOutcome:
        spec = ALL_SPECS.get(call.name)
        if spec is None:
            return ToolOutcome(
                call.id, call.name, call.arguments,
                content=f"ERROR: no tool named '{call.name}'. Available: "
                f"{[s.name for s in self.specs()]}",
                ok=False, error="unknown_tool",
            )

        try:
            self.policy.check_tool(call.name)
        except PermissionDenied as exc:
            return ToolOutcome(
                call.id, call.name, call.arguments,
                content=f"DENIED: {exc}", ok=False, error="permission_denied",
            )

        handler = self.handlers.get(call.name)
        if handler is None:
            return ToolOutcome(
                call.id, call.name, call.arguments,
                content=f"ERROR: tool '{call.name}' has no implementation bound",
                ok=False, error="unbound_tool",
            )

        try:
            raw = handler(**call.arguments)
        except TypeError as exc:
            return ToolOutcome(
                call.id, call.name, call.arguments,
                content=f"ERROR: bad arguments for '{call.name}': {exc}",
                ok=False, error="bad_arguments",
            )
        except PermissionDenied as exc:
            return ToolOutcome(
                call.id, call.name, call.arguments,
                content=f"DENIED: {exc}", ok=False, error="permission_denied",
            )
        except Exception as exc:  # tool bug must not abort the run
            return ToolOutcome(
                call.id, call.name, call.arguments,
                content=f"ERROR: tool '{call.name}' failed: {type(exc).__name__}: {exc}",
                ok=False, error="tool_exception",
            )

        text, truncated = truncate_result(_stringify(raw), spec.max_result_chars)
        return ToolOutcome(call.id, call.name, call.arguments, text, ok=True, truncated=truncated)

    def dispatch_with_timeout(self, call: ToolCall, timeout_s: float) -> ToolOutcome:
        """Wall-clock cap. A tool that hangs must not hang the run."""
        future = self._pool.submit(self.dispatch, call)
        try:
            return future.result(timeout=timeout_s)
        except FutureTimeout:
            return ToolOutcome(
                call.id, call.name, call.arguments,
                content=f"ERROR: tool '{call.name}' timed out after {timeout_s}s",
                ok=False, error="timeout",
            )


def _stringify(raw: Any) -> str:
    if isinstance(raw, str):
        return raw
    return json.dumps(raw, indent=2, default=str)


def truncate_result(text: str, max_chars: int) -> tuple[str, bool]:
    """Head + tail truncation.

    Naive `text[:n]` throws away the END of a stack trace or the tail of a log,
    which is usually where the answer is. Keeping head AND tail is the cheap
    trick that preserves both the request and the error.
    """
    if len(text) <= max_chars:
        return text, False
    head = int(max_chars * 0.6)
    tail = max_chars - head
    omitted = len(text) - max_chars
    return (
        f"{text[:head]}\n\n... [{omitted} chars omitted — refine your query to "
        f"see more] ...\n\n{text[-tail:]}",
        True,
    )


# --------------------------------------------------------------------------- #
# Implementations
# --------------------------------------------------------------------------- #


def build_registry(
    policy: Policy,
    fixture_path: str | Path | None = None,
    source_dir: str | Path | None = None,
    source: TelemetrySource | None = None,
) -> ToolRegistry:
    """Wire implementations; `policy` enforces repo confinement at the point of use.

    Telemetry comes from an explicit `source`, or from `source_dir` (the
    zero-dependency files connector), or else from the JSON fixture.
    """
    reg = ToolRegistry(policy=policy)
    telemetry = source if source is not None else build_source(fixture_path, source_dir)

    def query_logs(
        level: str | None = None, contains: str | None = None, limit: int = 50
    ) -> str:
        lines = list(telemetry.state().logs)
        if level:
            lines = [ln for ln in lines if f" {level.upper()} " in ln]
        if contains:
            needle = contains.lower()
            lines = [ln for ln in lines if needle in ln.lower()]
        if not lines:
            return "no matching log lines"
        return "\n".join(lines[-max(1, min(200, int(limit))) :][::-1])

    def list_deploys(limit: int = 10) -> str:
        deploys = list(telemetry.state().deploys)
        cap = max(1, min(50, int(limit)))
        return "\n".join(
            f"{d['ts']}  {d['version']}  {d.get('commit', '')}" for d in deploys[-cap:][::-1]
        ) or "no deploys recorded"

    def get_metric(name: str, samples: int = 20) -> str:
        series = telemetry.state().metrics.get(name)
        if not series:
            return f"unknown metric '{name}'"
        pts = series[-max(1, min(100, int(samples))) :]
        return f"{name} (last {len(pts)} samples):\n" + "\n".join(
            f"  {t}  {v}" for t, v in pts
        )

    def read_file(path: str) -> str:
        target = policy.resolve_path(path)
        try:
            st = target.stat()
        except OSError as exc:
            raise FileNotFoundError(f"no such file: {path}") from exc
        if not stat.S_ISREG(st.st_mode):
            raise PermissionDenied(f"not a regular file: {path}")
        with target.open("rb") as handle:
            raw = handle.read(MAX_READ_BYTES + 1)
        text = raw[:MAX_READ_BYTES].decode("utf-8", errors="replace")
        if len(raw) > MAX_READ_BYTES:
            text += f"\n[file truncated at {MAX_READ_BYTES} bytes]"
        return text

    repo = policy.sandbox_root
    reg.register("query_logs", query_logs)
    reg.register("list_deploys", list_deploys)
    reg.register("get_metric", get_metric)
    reg.register("read_file", read_file)
    reg.register("search_code", lambda pattern, path=None, limit=50: codeintel.search_code(
        repo, pattern, path=path, limit=limit
    ))
    reg.register("recent_changes", lambda since=None, until=None, paths=None, limit=20:
        codeintel.recent_changes(repo, since=since, until=until, paths=paths, limit=limit))
    reg.register("show_change", lambda commit, path=None: codeintel.show_change(
        repo, commit, path=path
    ))
    reg.register("pickaxe", lambda string, since=None, until=None, limit=20:
        codeintel.pickaxe(repo, string, since=since, until=until, limit=limit))
    reg.register("blame", lambda path, line: codeintel.blame(repo, path, line))

    def run_cmd(argv: list[str]) -> str:
        policy.check_command(argv)
        result = _run_bounded(
            argv, cwd=str(policy.sandbox_root), timeout=5.0, max_output=64 * 1024
        )
        if result.timed_out:
            raise TimeoutError(f"command timed out after 5s: {argv[0]}")
        out = (result.stdout + result.stderr).strip()
        if result.truncated:
            out += "\n[command output truncated]"
        return out or f"(no output, exit {result.returncode})"

    reg.register("run_cmd", run_cmd)
    return reg
