"""Git-native code understanding: read-only helpers over a local repository.

No vendor, no index, no graph database: git already stores the history, blame
and diffs. Every call uses an argv list (never a shell), literal pathspecs,
a wall-clock timeout and bounded output. Author identity is deliberately not
returned, keeping incident records blameless.
"""

from __future__ import annotations

import os
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path

GIT_TIMEOUT_S = 8.0
MAX_LINE_CHARS = 240

_SHA_RE = re.compile(r"^[0-9a-fA-F]{4,64}$")


class GitError(RuntimeError):
    """A git invocation failed or input was unsafe; surfaced as a tool error."""


def _run_git(
    repo: Path, *args: str, timeout: float = GIT_TIMEOUT_S
) -> subprocess.CompletedProcess[bytes]:
    env = {
        **os.environ,
        "GIT_LITERAL_PATHSPECS": "1",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_TERMINAL_PROMPT": "0",
        "LC_ALL": "C",
    }
    argv = ["git", "--no-pager", "-C", str(repo), *args]
    try:
        return subprocess.run(  # noqa: S603 - argv list, no shell, fixed git
            argv, capture_output=True, timeout=timeout, env=env, shell=False
        )
    except FileNotFoundError as exc:
        raise GitError("git executable not found on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise GitError(f"git {args[0]} timed out after {timeout}s") from exc


def _git(
    repo: Path,
    *args: str,
    timeout: float = GIT_TIMEOUT_S,
    ok_codes: tuple[int, ...] = (0,),
) -> str:
    proc = _run_git(repo, *args, timeout=timeout)
    if proc.returncode not in ok_codes:
        stderr = proc.stderr.decode("utf-8", errors="replace").strip()
        raise GitError(stderr or f"git {args[0]} exited {proc.returncode}")
    return proc.stdout.decode("utf-8", errors="replace")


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
    pure = Path(text)
    if pure.is_absolute() or ".." in pure.parts:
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
    if not (pattern or "").strip():
        raise GitError("pattern must not be empty")
    cap = _clamp(limit, 1, 200)
    args = ["grep", "-n", "-I", "-E", "--no-color", "-e", pattern]
    if path:
        args += ["--", _safe_rel(path)]
    lines = [line for line in _git(repo, *args, ok_codes=(0, 1)).splitlines() if line.strip()]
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
        "show", "--no-color", "--format=commit %H%nDate: %aI%nSubject: %s",
        "--stat", "--patch", "--unified=3", sha,
    ]
    if path:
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
    proc = _run_git(repo, "cat-file", "-e", f"{sha}^{{commit}}")
    return proc.returncode == 0


def read_at_commit(repo: Path, commit: str, path: str) -> str:
    """Read one file as it existed at `commit`; raises GitError if absent."""
    _ensure_repo(repo)
    sha = _check_commit(commit)
    return _git(repo, "show", f"{sha}:{_safe_rel(path)}")
