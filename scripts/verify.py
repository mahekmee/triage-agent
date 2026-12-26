"""Reproducible verification: lint, tests, generated UI data, evals and benchmark.

    python scripts/verify.py          # current interpreter / environment
    python scripts/verify.py --venv   # isolated temporary venv, editable install

The five commands mirror the README "Verify the checkout" block. Tests run
with pytest plugin autoload disabled so an ambient plugin cannot change
collection, and CAIRN_* environment variables are cleared so a local shell
configuration cannot alter the result.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _clean_env() -> dict[str, str]:
    env = dict(os.environ)
    for key in list(env):
        if key.startswith("CAIRN_") or key == "ANTHROPIC_API_KEY":
            env.pop(key, None)
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    src = str(ROOT / "src")
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src}{os.pathsep}{existing}" if existing else src
    return env


def _tool(python_exe: str, name: str) -> list[str]:
    suffix = ".exe" if os.name == "nt" else ""
    candidate = Path(python_exe).with_name(f"{name}{suffix}")
    if candidate.is_file():
        return [str(candidate)]
    found = shutil.which(name)
    if found:
        return [found]
    return [python_exe, "-m", name]


def _run(label: str, argv: list[str], env: dict[str, str], timeout: float | None = None) -> bool:
    print(f"==> {label}: {' '.join(argv)}", flush=True)
    try:
        proc = subprocess.run(
            argv, cwd=ROOT, env=env, check=False, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        print(f"TIMEOUT {label} after {timeout:g}s", flush=True)
        return False
    if proc.returncode != 0:
        print(f"FAILED {label} (exit {proc.returncode})", flush=True)
        return False
    return True


def _verify(python_exe: str, env: dict[str, str]) -> int:
    commands = [
        ("lint", [*_tool(python_exe, "ruff"), "check", "."]),
        ("tests", [python_exe, "-m", "pytest", "-q"]),
        ("ui-data", [python_exe, "scripts/build_ui_data.py", "--check"]),
        ("evals", [python_exe, "evals/runner.py"]),
        ("benchmark", [python_exe, "-m", "cairn.cli", "benchmark", "run", "--quiet"]),
    ]
    results = [_run(label, argv, env) for label, argv in commands]
    passed = sum(results)
    print(f"verify: {passed}/{len(results)} checks passed")
    return 0 if passed == len(results) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--venv",
        action="store_true",
        help="create a temporary isolated virtualenv and install -e .[dev] before verifying",
    )
    args = parser.parse_args(argv)
    env = _clean_env()
    if not args.venv:
        return _verify(sys.executable, env)

    with tempfile.TemporaryDirectory(prefix="cairn-verify-") as tmp:
        venv_dir = Path(tmp) / ".venv"
        print(f"==> creating isolated venv at {venv_dir}", flush=True)
        venv.EnvBuilder(with_pip=True).create(venv_dir)
        scripts = venv_dir / ("Scripts" if os.name == "nt" else "bin")
        python_exe = str(scripts / ("python.exe" if os.name == "nt" else "python"))
        install = [
            python_exe, "-m", "pip", "install", "-q",
            "--disable-pip-version-check", "--no-input",
            "--retries", "1", "--timeout", "20",
            "-e", ".[dev]",
        ]
        if not _run("install", install, env, timeout=120):
            print(
                "isolated install failed (needs package-index access for build/dev deps); "
                "run `python scripts/verify.py` without --venv to check the current environment",
                flush=True,
            )
            return 1
        return _verify(python_exe, env)


if __name__ == "__main__":
    raise SystemExit(main())
