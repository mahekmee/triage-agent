#!/usr/bin/env bash
# Wrapper for chat agents / automation on macOS and Linux.
#
# Usage:
#   ./scripts/run_triage.sh "checkout error rate 35%"

set -euo pipefail

if [ "$#" -ne 1 ]; then
    echo "Usage: $0 \"<alert text>\"" >&2
    exit 1
fi

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd -- "$script_dir/.." && pwd)"

if [ -f "$repo_root/.venv/bin/activate" ]; then
    # Native POSIX venv (macOS / Linux).
    # shellcheck disable=SC1091
    source "$repo_root/.venv/bin/activate"
    python_bin="python"
    # Work even when the package was not installed with `pip install -e .`.
    export PYTHONPATH="$repo_root/src${PYTHONPATH:+:$PYTHONPATH}"
elif [ -f "$repo_root/.venv/Scripts/python.exe" ]; then
    # Git Bash / MSYS / WSL: use the Windows interpreter directly. Sourcing
    # Scripts/activate does not work here because it writes Windows paths.
    python_bin="$repo_root/.venv/Scripts/python.exe"
    if command -v cygpath >/dev/null 2>&1; then
        windows_src="$(cygpath -w "$repo_root/src")"
    elif command -v wslpath >/dev/null 2>&1; then
        windows_src="$(wslpath -w "$repo_root/src")"
    else
        windows_src=""
    fi
    if [ -n "$windows_src" ]; then
        export PYTHONPATH="$windows_src${PYTHONPATH:+;$PYTHONPATH}"
    fi
else
    echo "Virtual environment not found at '$repo_root/.venv'. Create it with: python3 -m venv .venv" >&2
    exit 1
fi

cd "$repo_root"

if "$python_bin" -m triage_agent --format markdown --quiet "$1"; then
    exit 0
else
    exit 1
fi
