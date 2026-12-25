"""Offline product demo: investigate the bundled failed-workflow sample.

    cairn demo

No model, API key or network is used. The command builds the deterministic
demo repository locally, replays the `ci_test_failure` cassette against the
synthetic failed-job log fixture through the real read-only tools, runs the
grounding verifier, and prints the resulting report.

The sample is a deterministic scripted benchmark, not a recording of a live
model or a real GitHub Actions run. See `fixtures/ci/failed-workflow/README.md`.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import shutil
import sys
import tempfile
from pathlib import Path

from cairn.config import DEFAULT_TOOLS, Settings
from cairn.loop import run
from cairn.providers import MockProvider
from cairn.types import Budget
from cairn.verify import build_transcript

CI_TASK = (
    "GitHub Actions workflow `ci` failed in job `test (3.12)` at step "
    "`Run pytest -q`. Investigate the likely cause and correlate it with "
    "recent changes."
)

DEMO_STEPS = 12
DEMO_COST_USD = 0.25


def _package_demo_dir() -> Path:
    return Path(__file__).resolve().parent / "_demo"


def _checkout_root() -> Path | None:
    root = Path(__file__).resolve().parents[2]
    needed = (
        root / "fixtures" / "demo_repo" / "build.py",
        root / "fixtures" / "ci" / "failed-workflow" / "logs.txt",
        root / "fixtures" / "memory" / "incident-2026-11-03-disk_full.md",
        root / "evals" / "cassettes" / "ci_test_failure.json",
    )
    return root if all(path.is_file() for path in needed) else None


def _assets() -> tuple[Path, Path, Path, Path]:
    """Return (repo_builder, source_dir, memory_dir, cassette)."""
    root = _checkout_root()
    if root is not None:
        return (
            root / "fixtures" / "demo_repo" / "build.py",
            root / "fixtures" / "ci" / "failed-workflow",
            root / "fixtures" / "memory",
            root / "evals" / "cassettes" / "ci_test_failure.json",
        )
    bundled = _package_demo_dir()
    candidate = (
        bundled / "build.py",
        bundled / "source",
        bundled / "memory",
        bundled / "ci_test_failure.json",
    )
    if all(path.exists() for path in candidate):
        return candidate
    raise FileNotFoundError(
        "the demo assets were not found; run `cairn demo` from a source checkout "
        "or reinstall the package"
    )


def _load_builder(path: Path):
    spec = importlib.util.spec_from_file_location("cairn_demo_repo_build", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load demo repository builder from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.build_demo_repo


def demo_environment(repo_dir: Path) -> tuple[Settings, Path, Path]:
    """Build the deterministic demo repo in `repo_dir` and return its settings."""
    builder, source_dir, memory_dir, cassette = _assets()
    build_demo_repo = _load_builder(builder)
    build_demo_repo(repo_dir)
    settings = Settings(
        provider="mock",
        model="mock-model",
        repo_root=str(repo_dir),
        fixture_path="",
        source_dir=str(source_dir),
        memory_dir=str(memory_dir),
        allowed_tools=frozenset(DEFAULT_TOOLS),
        max_steps=DEMO_STEPS,
        max_cost_usd=DEMO_COST_USD,
    )
    return settings, cassette, source_dir


def run_demo(
    repo_dir: Path | None = None,
    *,
    output_format: str = "markdown",
    quiet: bool = False,
    save_report: str | None = None,
    save_transcript: str | None = None,
    stream=None,
):
    """Run the offline CI sample and print its verified report.

    Returns (exit_code, AgentResult). Exit code is 0 only when the replay
    reaches status "ok" with a grounded report.
    """
    stream = stream or sys.stdout
    tmp: Path | None = None
    keep_repo = repo_dir is not None
    try:
        if repo_dir is None:
            tmp = Path(tempfile.mkdtemp(prefix="cairn-demo-"))
            repo_path = tmp / "repo"
        else:
            repo_path = Path(repo_dir).expanduser().resolve()
            if repo_path.exists() and any(repo_path.iterdir()):
                raise ValueError(
                    f"demo repository directory is not empty: {repo_path}"
                )
        try:
            settings, cassette, source_dir = demo_environment(repo_path)
        except (OSError, ValueError, ImportError) as exc:
            print(f"cairn: cannot prepare the demo: {exc}", file=sys.stderr)
            return 2, None

        if not quiet:
            print("CAIRN DEMO - failed GitHub Actions workflow", file=stream)
            print(
                f"sample: {source_dir.name}/logs.txt (synthetic failed job log)",
                file=stream,
            )
            print(
                "mode:   deterministic scripted replay, offline, no live model",
                file=stream,
            )
            print(f"task:   {CI_TASK}", file=stream)
            print("-" * 72, file=stream)

        provider = MockProvider.from_cassette(cassette)
        budget = Budget(max_steps=DEMO_STEPS, max_cost_usd=DEMO_COST_USD)
        result = run(CI_TASK, provider=provider, settings=settings, budget=budget)

        if not quiet:
            if result.trace:
                print(result.trace.render(), file=stream)
                print("-" * 72, file=stream)
            print(f"RESULT: {result.status}", file=stream)
            if result.status == "ok":
                print(
                    "GROUNDING: verified (every evidence quote matched a tool result)",
                    file=stream,
                )
            print("=" * 72, file=stream)

        if result.report is not None:
            from cairn.formatters import format_incident_report

            if output_format == "json":
                print(result.report.model_dump_json(indent=2), file=stream)
            else:
                if stream is sys.stdout:
                    _configure_stdout_for_markdown()
                print(format_incident_report(result.report.model_dump()), file=stream)
        elif quiet:
            print(f"reason: {result.reason}", file=sys.stderr)
        else:
            print(f"reason: {result.reason}", file=stream)
        if not quiet and keep_repo:
            print(f"demo repository kept at: {repo_path}", file=stream)

        if save_report:
            if result.report is None:
                print(
                    "cairn demo: no grounded report was produced; --save-report wrote nothing",
                    file=sys.stderr,
                )
            else:
                Path(save_report).write_text(
                    result.report.model_dump_json(indent=2) + "\n", encoding="utf-8"
                )
        if save_transcript:
            transcript = build_transcript(
                result.task, result.tool_outputs, result.known_memories
            )
            Path(save_transcript).write_text(
                json.dumps(transcript, indent=2) + "\n", encoding="utf-8"
            )
        return (0 if result.status == "ok" else 1), result
    except (OSError, ValueError) as exc:
        print(f"cairn demo: {exc}", file=sys.stderr)
        return 2, None
    finally:
        if tmp is not None:
            shutil.rmtree(tmp, ignore_errors=True)


def _configure_stdout_for_markdown() -> None:
    """Let Windows consoles print the report instead of crashing on cp1252."""
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is None:
        return
    with contextlib.suppress(OSError, ValueError):
        reconfigure(encoding="utf-8")
