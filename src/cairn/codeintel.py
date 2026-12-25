"""Git-native code understanding: read-only helpers over a local repository.

No vendor, no index, no graph database: git already stores the history, blame
and diffs. Every call uses an argv list (never a shell), literal pathspecs,
a wall-clock timeout and bounded output. Author identity is deliberately not
returned, keeping incident records blameless.

Hardening: git runs with a scrubbed environment (only PATH/HOME/TEMP and the
GIT_* settings this module sets, never inherited GIT_* variables or user/system
config), `-c safe.directory=<repo>` for just this repository, no external diff
or textconv drivers, and a hard byte cap on captured stdout/stderr.
"""

from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path

GIT_TIMEOUT_S = 8.0
MAX_LINE_CHARS = 240
MAX_OUTPUT_BYTES = 256 * 1024
MAX_SEARCH_PATTERN = 200
MAX_FILE_AT_COMMIT = 2 * 1024 * 1024
STDERR_BYTES = 8 * 1024

_SHA_RE = re.compile(r"^[0-9a-fA-F]{4,64}$")
_ENV_KEYS = (
    "PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT",
    "TEMP", "TMP", "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH",
)


class GitError(RuntimeError):
    """A git invocation failed or input was unsafe; surfaced as a tool error."""


def _git_env() -> dict[str, str]:
    """Minimal environment: do not inherit GIT_* knobs or user/system config."""
    env = {key: os.environ[key] for key in _ENV_KEYS if key in os.environ}
    env.update(
        {
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_LITERAL_PATHSPECS": "1",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_PAGER": "cat",
            "LC_ALL": "C",
            "LANG": "C",
        }
    )
    return env


def _drain(stream, chunks: list[bytes], limit: int, state: dict[str, object], key: str) -> None:
    """Read a pipe up to `limit` bytes, then close it so git stops writing."""
    try:
        remaining = limit
        while remaining > 0:
            chunk = stream.read(min(8192, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        if remaining == 0:
            # Probe one more byte to learn whether git had more to say.
            extra = stream.read(1)
            if extra:
                chunks.append(extra)  # caller only uses the capped slice
                state["overflow"] = True
    except OSError:
        pass
    finally:
        with suppress(OSError, ValueError):
            stream.close()


def _run_git(
    repo: Path,
    *args: str,
    timeout: float = GIT_TIMEOUT_S,
    max_output: int = MAX_OUTPUT_BYTES,
) -> tuple[str, int, str, bool]:
    """Run git read-only in `repo`; return (stdout, returncode, stderr, truncated)."""
    repo_abs = str(Path(repo).resolve())
    argv = [
        "git",
        "--no-pager",
        "-c", f"safe.directory={repo_abs}",
        "-c", "core.pager=cat",
        "-c", "core.fsmonitor=false",
        "-C", repo_abs,
        *args,
    ]
    try:
        proc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell, scrubbed env
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=_git_env(),
            shell=False,
        )
    except FileNotFoundError as exc:
        raise GitError("git executable not found on PATH") from exc
    except OSError as exc:
        raise GitError(f"could not start git: {exc}") from exc

    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []
    state: dict[str, object] = {"overflow": False}
    readers = [
        threading.Thread(
            target=_drain, args=(proc.stdout, out_chunks, max_output, state, "out"), daemon=True
        ),
        threading.Thread(
            target=_drain, args=(proc.stderr, err_chunks, STDERR_BYTES, state, "err"), daemon=True
        ),
    ]
    for reader in readers:
        reader.start()

    timed_out = False
    deadline = time.monotonic() + max(0.1, timeout)
    while proc.poll() is None:
        if state["overflow"]:
            with suppress(OSError):
                proc.kill()
            break
        if time.monotonic() > deadline:
            timed_out = True
            with suppress(OSError):
                proc.kill()
            break
        time.sleep(0.02)
    with suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=2)
    for reader in readers:
        reader.join(timeout=2)

    if timed_out:
        raise GitError(f"git {args[0] if args else '?'} timed out after {timeout}s")

    truncated = bool(state["overflow"])
    stdout = b"".join(out_chunks)[:max_output].decode("utf-8", errors="replace")
    stderr = b"".join(err_chunks)[:STDERR_BYTES].decode("utf-8", errors="replace")
    if truncated:
        marker = "\n[bounded git output: truncated]"
        stdout = stdout[: max(0, max_output - len(marker))] + marker
    return stdout, proc.returncode, stderr, truncated


def _git(
    repo: Path,
    *args: str,
    timeout: float = GIT_TIMEOUT_S,
    ok_codes: tuple[int, ...] = (0,),
    max_output: int = MAX_OUTPUT_BYTES,
) -> str:
    stdout, code, stderr, truncated = _run_git(
        repo, *args, timeout=timeout, max_output=max_output
    )
    if code not in ok_codes and not truncated:
        detail = stderr.strip()
        raise GitError(detail or f"git {args[0] if args else '?'} exited {code}")
    return stdout


def _ensure_repo(repo: Path) -> None:
    if not repo.is_dir():
        raise GitError(f"repository path does not exist: {repo}")
    try:
        top = _git(repo, "rev-parse", "--show-toplevel").strip()
    except GitError as exc:
        raise GitError(f"{repo} is not a git repository root: {exc}") from exc
    try:
        same = Path(top).resolve() == repo.resolve()
    except OSError:
        same = False
    if not same:
        raise GitError(f"{repo} is not a git repository root (repository root is {top})")


def _safe_rel(path: str) -> str:
    text = (path or "").strip()
    if not text:
        raise GitError("path must not be empty")
    if "\x00" in text:
        raise GitError("path must not contain NUL bytes")
    pure = Path(text)
    if (
        pure.is_absolute()
        or pure.drive
        or pure.anchor
        or text.startswith(("/", "\\"))
        or ".." in pure.parts
    ):
        raise GitError(f"path must be relative inside the repository: {path!r}")
    return pure.as_posix()


def _check_commit(commit: str) -> str:
    sha = (commit or "").strip()
    if not _SHA_RE.match(sha):
        raise GitError(
            "commit must be a hex SHA (short like 9f3ac21 or full 40 chars); "
            f"got {commit!r}"
        )
    return sha


def _clamp(value: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise GitError(f"expected an integer, got {value!r}") from exc
    return max(low, min(high, number))


def _shorten(line: str, cap: int = MAX_LINE_CHARS) -> str:
    return line if len(line) <= cap else line[:cap] + " [truncated]"


def search_code(
    repo: Path, pattern: str, path: str | None = None, limit: int = 50
) -> str:
    """Search tracked files with git grep; returns path:line:text matches."""
    _ensure_repo(repo)
    if not isinstance(pattern, str) or not pattern.strip():
        raise GitError("pattern must not be empty")
    if len(pattern) > MAX_SEARCH_PATTERN:
        raise GitError(f"pattern is too long (max {MAX_SEARCH_PATTERN} characters)")
    if "\x00" in pattern:
        raise GitError("pattern must not contain NUL bytes")
    cap = _clamp(limit, 1, 200)
    args = ["grep", "-n", "-I", "-E", "--no-color", "-m", "50", "-e", pattern]
    if path is not None:
        args += ["--", _safe_rel(path)]
    lines = [
        line for line in _git(repo, *args, ok_codes=(0, 1)).splitlines() if line.strip()
    ]
    if not lines:
        scope = f" in {path}" if path else ""
        return f"no matches for pattern {pattern!r}{scope}"
    kept = [_shorten(line) for line in lines[:cap]]
    if len(lines) > cap:
        kept.append(f"[{len(lines) - cap} more matches not shown; narrow the pattern]")
    return "\n".join(kept)


def recent_changes(
    repo: Path,
    since: str | None = None,
    until: str | None = None,
    paths: list[str] | None = None,
    limit: int = 20,
) -> str:
    """List recent commits with hash, date, subject and changed files."""
    _ensure_repo(repo)
    cap = _clamp(limit, 1, 50)
    args = ["log", "--no-merges", "-n", str(cap), "--format=commit %H %aI %s", "--name-only"]
    if since:
        args.append(f"--since={since}")
    if until:
        args.append(f"--until={until}")
    if paths:
        args += ["--", *(_safe_rel(p) for p in paths)]
    out = _git(repo, *args)
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    if not lines:
        return "no commits in range"
    formatted = [
        line if line.startswith("commit ") else f"  {_shorten(line)}" for line in lines
    ]
    return "\n".join(formatted)


def pickaxe(
    repo: Path,
    string: str,
    since: str | None = None,
    until: str | None = None,
    limit: int = 20,
) -> str:
    """Commits whose changes altered the number of occurrences of `string`."""
    _ensure_repo(repo)
    needle = string or ""
    if not needle.strip():
        raise GitError("string must not be empty")
    if len(needle) > MAX_SEARCH_PATTERN:
        raise GitError(f"string is too long (max {MAX_SEARCH_PATTERN} characters)")
    cap = _clamp(limit, 1, 50)
    args = ["log", "--no-merges", "-n", str(cap), "--format=commit %H %aI %s", f"-S{needle}"]
    if since:
        args.append(f"--since={since}")
    if until:
        args.append(f"--until={until}")
    out = _git(repo, *args).strip()
    return out or f"no commits changed occurrences of {needle!r}"


def show_change(repo: Path, commit: str, path: str | None = None) -> str:
    """Show one commit's metadata and diff, without author identity."""
    _ensure_repo(repo)
    sha = _check_commit(commit)
    args = [
        "show", "--no-color", "--no-ext-diff", "--no-textconv", "--no-notes",
        "--format=commit %H%nDate: %aI%nSubject: %s",
        "--stat", "--patch", "--unified=3", sha,
    ]
    if path is not None:
        args += ["--", _safe_rel(path)]
    return _git(repo, *args).strip()


def blame(repo: Path, path: str, line: int) -> str:
    """Show the commit that last changed one line (no author identity)."""
    _ensure_repo(repo)
    rel = _safe_rel(path)
    number = _clamp(line, 1, 10_000_000)
    out = _git(repo, "blame", "--line-porcelain", f"-L{number},{number}", "--", rel)
    lines = out.splitlines()
    if not lines:
        raise GitError(f"no blame output for {rel}:{number}")
    sha = lines[0].split(" ", 1)[0]
    meta: dict[str, str] = {}
    code = ""
    for raw in lines[1:]:
        if raw.startswith("\t"):
            code = raw[1:]
            break
        key, _, value = raw.partition(" ")
        if key not in meta:
            meta[key] = value
    try:
        date = datetime.fromtimestamp(int(meta.get("committer-time", "0")), UTC).date().isoformat()
    except (ValueError, OSError):
        date = "unknown-date"
    summary = meta.get("summary", "").strip()
    return (
        f"{rel}:{number}: {_shorten(code.strip())}\n"
        f"last changed in commit {sha} on {date} ({summary})"
    )


def commit_exists(repo: Path, commit: str) -> bool:
    """Return True when `commit` resolves to a commit in `repo`."""
    _ensure_repo(repo)
    sha = _check_commit(commit)
    _, code, _, _ = _run_git(repo, "cat-file", "-e", f"{sha}^{{commit}}")
    return code == 0


def normalize_relpath(path: str) -> str:
    """Validate and normalize a repo-relative path (no absolute paths or `..`)."""
    return _safe_rel(path)


def changed_paths(repo: Path, commit: str) -> list[str]:
    """Return the repo-relative paths changed by `commit` (including root commits)."""
    _ensure_repo(repo)
    sha = _check_commit(commit)
    out = _git(
        repo,
        "diff-tree", "--no-commit-id", "--name-only", "-r", "--no-renames",
        "--root", "-m", "-z", sha,
    )
    seen: set[str] = set()
    paths: list[str] = []
    for raw in out.split("\x00"):
        rel = raw.strip()
        if rel and rel not in seen:
            seen.add(rel)
            paths.append(rel)
    return paths


def has_symbol(symbol: str, text: str) -> bool:
    """True when `symbol` occurs in `text` bounded by non-identifier characters."""
    token = (symbol or "").strip()
    if not token or token == "-" or len(token) > 200:
        return False
    if any(ch in token for ch in "\r\n\x00"):
        return False
    return bool(
        re.search(
            r"(?<![A-Za-z0-9_])" + re.escape(token) + r"(?![A-Za-z0-9_])", text
        )
    )


def read_at_commit(repo: Path, commit: str, path: str) -> str:
    """Read one file as it existed at `commit`; raises GitError if absent/too big."""
    _ensure_repo(repo)
    sha = _check_commit(commit)
    rel = _safe_rel(path)
    spec = f"{sha}:{rel}"
    size_text, code, stderr, _ = _run_git(repo, "cat-file", "-s", spec)
    if code != 0:
        raise GitError(stderr.strip() or f"cannot read {rel} at {sha}")
    try:
        size = int(size_text.strip())
    except ValueError as exc:
        raise GitError(f"unexpected size for {rel} at {sha}: {size_text.strip()!r}") from exc
    if size > MAX_FILE_AT_COMMIT:
        raise GitError(
            f"{rel} at {sha[:7]} is {size} bytes; refusing to read more than "
            f"{MAX_FILE_AT_COMMIT} bytes"
        )
    content, code, stderr, truncated = _run_git(
        repo, "show", spec, max_output=MAX_FILE_AT_COMMIT + 1
    )
    if code != 0 or truncated:
        raise GitError(stderr.strip() or f"cannot read {rel} at {sha}")
    return content
