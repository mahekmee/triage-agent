"""Cairn CLI.

    cairn triage "Alert: checkout error rate spiked to 35% at 14:05." --repo .
    cairn triage "..." --replay evals/cassettes/disk_full.json --format markdown
    cairn triage "..." --replay evals/cassettes/disk_full.json \
        --save-report report.json --save-transcript transcript.json
    cairn verify --report report.json --transcript transcript.json --repo . [--format json]
    cairn remember --report report.json --approved-by alice --repo .
    cairn memory [query] [--verify] [--why]
    cairn forget INC-001
    cairn bench
    cairn investigate --repo . --failure ./fixtures/failure.log
    cairn investigate --repo . --junit ./reports/junit.xml --deterministic
    cairn investigate --repo . --build-log ./build.log --container-log ./docker-build.log
    cairn investigate --repo . --sarif ./reports/lint.sarif --junit ./reports/junit.xml
    cairn github investigate --repository owner/repo --run-id RUN_ID
    cairn github investigate --event-path "$GITHUB_EVENT_PATH"
    cairn report report.json --format markdown
    cairn benchmark run [--format json]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from contextlib import suppress
from pathlib import Path

from cairn.collection import CollectionError
from cairn.config import Settings, load_settings
from cairn.formatters import format_incident_report
from cairn.github_actions import (
    GitHubAPIError,
    GitHubEventError,
    github_token_from_env,
    load_event_file,
    parse_workflow_run_event,
)
from cairn.investigate import InvestigationResult, investigate_github, investigate_local
from cairn.loop import build_provider, run
from cairn.memory import (
    MemoryError,
    forget_incident,
    load_entries,
    retrieve,
    revalidate,
    write_incident,
)
from cairn.output import IncidentReport
from cairn.providers import MockProvider, ProviderError, RecordingProvider
from cairn.reporting import InvestigationReport
from cairn.scrubbing import scrub_text
from cairn.types import Budget
from cairn.verify import build_transcript, parse_transcript, verify_report

LIVE_PROVIDERS = {"anthropic", "openai-compatible", "openai_compatible", "openai", "ollama",
                  "omniroute", "lmstudio", "vllm"}
MAX_ALERT_CHARS = 8000
MAX_REPORT_BYTES = 1024 * 1024
MAX_TRANSCRIPT_BYTES = 8 * 1024 * 1024
MAX_INVESTIGATION_REPORT_BYTES = 4 * 1024 * 1024


def _read_input(path_text: str, limit: int, label: str) -> str:
    """Read a bounded UTF-8 report/transcript file, or stdin for ``-``."""
    if path_text == "-":
        raw = sys.stdin.read(limit + 1)
        if len(raw) > limit:
            raise ValueError(f"stdin for {label} is larger than {limit} characters")
        return raw
    path = Path(path_text)
    try:
        if path.stat().st_size > limit:
            raise ValueError(f"{label} file is larger than {limit} bytes")
        with path.open("rb") as handle:
            data = handle.read(limit + 1)
    except OSError as exc:
        raise ValueError(f"cannot read {label}: {exc}") from exc
    if len(data) > limit:
        raise ValueError(f"{label} is larger than {limit} bytes")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{label} is not valid UTF-8: {exc}") from exc


def _write_output(path_text: str, text: str, label: str) -> str | None:
    """Write a report/transcript file; return an error message on failure."""
    path = Path(path_text).expanduser()
    try:
        if path.is_dir():
            raise OSError("path is a directory")
        path.write_text(text, encoding="utf-8", newline="\n")
    except OSError as exc:
        return f"cannot write {label} to {path}: {exc}"
    return None


def _read_bounded_stdin(limit: int) -> str:
    raw = sys.stdin.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f"stdin is larger than {limit} characters")
    return raw


def _configure_stdout_for_markdown() -> None:
    """Let Windows consoles print the report instead of crashing on cp1252."""
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is None:
        return
    with suppress(OSError, ValueError):
        reconfigure(encoding="utf-8")


def _replay_matches(
    cassette: str, task: str, settings: Settings, expected: tuple[str, int]
) -> bool:
    """Re-run the task from the cassette; compare status and step count."""
    replay = MockProvider.from_cassette(cassette)
    budget = Budget(max_steps=settings.max_steps, max_cost_usd=settings.max_cost_usd)
    result = run(task, provider=replay, settings=settings, budget=budget)
    steps = result.budget.steps_used if result.budget else 0
    return (result.status, steps) == expected


def _fail(message: str, code: int = 2) -> int:
    print(f"cairn: {message}", file=sys.stderr)
    return code


def _apply_overrides(settings: Settings, args: argparse.Namespace) -> Settings:
    if getattr(args, "repo", None):
        settings.repo_root = args.repo
    if getattr(args, "fixture", None) is not None:
        settings.fixture_path = args.fixture or ""
    if getattr(args, "source_dir", None) is not None:
        settings.source_dir = args.source_dir or ""
    if getattr(args, "memory_dir", None):
        settings.memory_dir = args.memory_dir
    return settings


# --------------------------------------------------------------------------- #
# triage
# --------------------------------------------------------------------------- #


def _cmd_triage(args: argparse.Namespace) -> int:
    task = " ".join(args.alert).strip()
    if not task:
        return _fail("triage needs an alert string")
    if len(task) > MAX_ALERT_CHARS:
        return _fail(f"alert is too long (max {MAX_ALERT_CHARS} characters)")
    settings = _apply_overrides(load_settings(), args)
    output_format = (args.format or ("markdown" if args.quiet else "json")).lower()

    recorder: RecordingProvider | None = None
    try:
        if args.replay:
            provider = MockProvider.from_cassette(args.replay)
        elif args.record:
            if settings.provider.strip().lower() not in LIVE_PROVIDERS:
                return _fail(
                    "--record needs a live model: set CAIRN_PROVIDER=openai-compatible "
                    "(CAIRN_MODEL, CAIRN_BASE_URL) or CAIRN_PROVIDER=anthropic first"
                )
            recorder = RecordingProvider(
                build_provider(settings),
                args.record,
                metadata={
                    "provider": settings.provider,
                    "model": settings.model,
                    "task": task,
                },
            )
            provider = recorder
        else:
            provider = None  # run() builds the configured live provider or fails
    except Exception as exc:  # bad cassette path, missing key, etc.
        return _fail(str(exc))

    budget = Budget(max_steps=settings.max_steps, max_cost_usd=settings.max_cost_usd)
    result = run(task, provider=provider, settings=settings, budget=budget)

    if not args.quiet:
        print("=" * 72)
        print("TRACE")
        print("=" * 72)
        if result.trace:
            print(result.trace.render())
            print("-" * 72)
            print(json.dumps(result.trace.summary(), indent=2))
        print("=" * 72)
        print(f"RESULT: {result.status}")
        if result.status == "ok":
            print("GROUNDING: verified (every evidence quote matched a tool result)")
        print("=" * 72)

    if result.report:
        if output_format == "markdown":
            _configure_stdout_for_markdown()
            print(format_incident_report(result.report.model_dump()))
        else:
            print(result.report.model_dump_json(indent=2))
    elif args.quiet:
        if result.reason:
            print(f"reason: {result.reason}", file=sys.stderr)
        if result.raw_output:
            print(f"raw: {result.raw_output[:500]}", file=sys.stderr)
    else:
        print(f"reason: {result.reason}")
        if result.raw_output:
            print(f"raw: {result.raw_output[:500]}")

    if args.save_transcript:
        transcript = build_transcript(
            result.task or task, result.tool_outputs, result.known_memories
        )
        error = _write_output(
            args.save_transcript, json.dumps(transcript, indent=2) + "\n", "transcript"
        )
        if error:
            return _fail(error)
    if args.save_report:
        if result.report is None:
            print(
                "cairn: no grounded report was produced; --save-report wrote nothing",
                file=sys.stderr,
            )
        else:
            error = _write_output(
                args.save_report,
                result.report.model_dump_json(indent=2) + "\n",
                "report",
            )
            if error:
                return _fail(error)

    if recorder is not None:
        path = recorder.save()
        expected = (result.status, result.budget.steps_used if result.budget else 0)
        verified = _replay_matches(str(path), task, settings, expected)
        if not args.quiet:
            print("-" * 72)
            print(f"RECORDED  {len(recorder.responses)} model responses -> {path}")
            print(
                "VERIFIED  cassette replays with identical status and step count"
                if verified
                else "WARNING   replay diverged from the recorded run; do not trust this cassette"
            )
        elif not verified:
            print(
                "WARNING   replay diverged from the recorded run; do not trust this cassette",
                file=sys.stderr,
            )
        if not verified:
            return 1

    return 0 if result.status == "ok" else 1


# --------------------------------------------------------------------------- #
# verify
# --------------------------------------------------------------------------- #


def _cmd_verify(args: argparse.Namespace) -> int:
    if args.report == "-" and args.transcript == "-":
        return _fail("only one of --report or --transcript can be read from stdin")
    try:
        report_raw = _read_input(args.report, MAX_REPORT_BYTES, "report")
        transcript_raw = _read_input(args.transcript, MAX_TRANSCRIPT_BYTES, "transcript")
    except ValueError as exc:
        return _fail(str(exc))
    try:
        report = IncidentReport.model_validate_json(report_raw)
    except ValueError as exc:
        return _fail(f"report is not a valid IncidentReport JSON: {exc}")
    try:
        payload = json.loads(transcript_raw)
        _task, tool_outputs, known_memories = parse_transcript(payload)
    except (json.JSONDecodeError, ValueError) as exc:
        return _fail(f"transcript is not valid: {exc}")

    repo = Path(args.repo).expanduser().resolve() if args.repo else None
    errors = verify_report(report, tool_outputs, known_memories, repo=repo)
    ok = not errors
    if (args.format or "text").lower() == "json":
        print(json.dumps({"ok": ok, "errors": errors}, indent=2))
    elif ok:
        print("PASS: report is grounded in the transcript")
    else:
        label = "error" if len(errors) == 1 else "errors"
        print(f"FAIL: {len(errors)} grounding {label}")
        for item in errors:
            print(f"- {item}")
    return 0 if ok else 1


# --------------------------------------------------------------------------- #
# remember
# --------------------------------------------------------------------------- #


def _cmd_remember(args: argparse.Namespace) -> int:
    settings = _apply_overrides(load_settings(), args)
    try:
        if args.report == "-":
            raw = _read_bounded_stdin(MAX_REPORT_BYTES)
        else:
            report_path = Path(args.report)
            if report_path.stat().st_size > MAX_REPORT_BYTES:
                return _fail(f"report file is larger than {MAX_REPORT_BYTES} bytes")
            with report_path.open("rb") as handle:
                raw = handle.read(MAX_REPORT_BYTES + 1).decode("utf-8")
            if len(raw.encode("utf-8")) > MAX_REPORT_BYTES:
                return _fail(f"report is larger than {MAX_REPORT_BYTES} bytes")
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return _fail(f"cannot read report: {exc}")
    if len(raw.encode("utf-8")) > MAX_REPORT_BYTES:
        return _fail(f"report is larger than {MAX_REPORT_BYTES} bytes")
    try:
        report = IncidentReport.model_validate_json(raw)
    except ValueError as exc:
        return _fail(f"report is not a valid IncidentReport JSON: {exc}")

    if report.causal_change:
        ok, note = revalidate(
            {
                "causal_commit": report.causal_change.commit,
                "causal_path": report.causal_change.path or "-",
                "causal_symbol": report.causal_change.symbol or "-",
            },
            Path(settings.repo_root).expanduser().resolve(),
        )
        if not ok:
            return _fail(f"refusing to remember unverifiable causal change: {note}")

    try:
        path = write_incident(
            report,
            approved_by=args.approved_by,
            incidents_dir=Path(settings.memory_dir).expanduser(),
            resolution=args.resolution,
        )
    except MemoryError as exc:
        return _fail(str(exc), code=1)
    print(path)
    return 0


# --------------------------------------------------------------------------- #
# memory
# --------------------------------------------------------------------------- #


def _root_cause_excerpt(body: str, limit: int = 110) -> str:
    marker = "## Root Cause"
    if marker in body:
        rest = body.split(marker, 1)[1].strip()
        paragraph = rest.split("\n\n", 1)[0]
        text = " ".join(paragraph.split())
    else:
        text = " ".join(body.split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _cmd_memory(args: argparse.Namespace) -> int:
    settings = _apply_overrides(load_settings(), args)
    directory = Path(settings.memory_dir).expanduser()
    if args.query:
        entries = retrieve(" ".join(args.query), directory, limit=10)
        if not entries:
            print("no matching incidents")
            return 0
    else:
        entries = load_entries(directory)
    all_ok = True
    for entry in entries:
        meta = entry.meta
        print(entry.name)
        header = "  ".join(
            f"{key}={meta[key]}"
            for key in ("id", "date", "severity", "approved_by", "approved_at")
            if meta.get(key)
        )
        if header:
            print(f"  {header}")
        if meta.get("causal_commit") and meta["causal_commit"] != "-":
            print(
                f"  change: {meta['causal_commit']} "
                f"{meta.get('causal_path', '-')} {meta.get('causal_symbol', '-')}".rstrip()
            )
        print(f"  cause: {_root_cause_excerpt(entry.body)}")
        if args.why:
            detail = f"score={entry.score:g}"
            if entry.matched:
                detail += f" matched={','.join(entry.matched)}"
            if entry.signature:
                detail += f" signature={','.join(entry.signature)}"
            print(f"  why: {detail}")
        if args.verify:
            ok, note = revalidate(
                entry.meta,
                Path(settings.repo_root).expanduser().resolve(),
                name=entry.name,
                incidents_dir=directory,
            )
            all_ok = all_ok and ok
            print(f"  verify: {'ok' if ok else 'STALE'} — {note}")
    return 0 if all_ok else 1


def _cmd_forget(args: argparse.Namespace) -> int:
    settings = _apply_overrides(load_settings(), args)
    try:
        path = forget_incident(Path(settings.memory_dir).expanduser(), args.incident_id)
    except MemoryError as exc:
        return _fail(str(exc), code=1)
    print(path)
    return 0


def _cmd_demo(args: argparse.Namespace) -> int:
    from cairn.demo import run_demo

    repo_dir = Path(args.repo).expanduser().resolve() if args.repo else None
    code, _result = run_demo(
        repo_dir,
        output_format=(args.format or "markdown").lower(),
        quiet=args.quiet,
        save_report=args.save_report,
        save_transcript=args.save_transcript,
    )
    return code


# --------------------------------------------------------------------------- #
# bench
# --------------------------------------------------------------------------- #


def _cmd_bench(args: argparse.Namespace) -> int:
    root = Path(__file__).resolve().parents[2]
    runner = root / "evals" / "runner.py"
    if not runner.is_file():
        return _fail(
            "bench dataset is in the source checkout (evals/runner.py); "
            "run `cairn bench` from a clone of the repository"
        )
    sys.path.insert(0, str(root))
    from evals.runner import main as bench_main

    return bench_main()


# --------------------------------------------------------------------------- #
# investigate / github investigate / report / benchmark
# --------------------------------------------------------------------------- #


def _structured_provider(
    args: argparse.Namespace, settings: Settings
) -> tuple[object | None, str | None]:
    """Resolve the provider for structured investigations.

    Returns ``(provider, error)``. ``error`` is a configuration message that
    maps to exit code 2; ``(None, None)`` means deterministic mode (no model).
    """
    if getattr(args, "deterministic", False):
        return None, None
    replay = getattr(args, "replay", None)
    if replay:
        try:
            return MockProvider.from_cassette(replay), None
        except Exception as exc:
            return None, scrub_text(f"cannot load replay cassette: {exc}")[0]
    try:
        return build_provider(settings), None
    except ProviderError as exc:
        return None, f"{exc} (or pass --deterministic to run without a model)"
    except Exception as exc:
        return None, scrub_text(f"{type(exc).__name__}: {exc}")[0]


def _finish_investigation(result: InvestigationResult, args: argparse.Namespace) -> int:
    """Print/save the structured report and map the run status to an exit code.

    Exit codes: 0 when the investigation completed (``status == ok``, even if
    the evidence only supports an ``inconclusive`` report), 1 when it did not
    complete cleanly (provider error, invalid/ungrounded output, budget
    exhaustion, stale cassette), 2 for usage/input/configuration errors.
    """
    report = result.report
    quiet = bool(getattr(args, "quiet", False))
    if not quiet:
        print(
            f"cairn: status={result.status} investigation={report.investigation_status} "
            f"category={report.failure_classification.category} "
            f"evidence={report.execution.evidence_count} "
            f"collection_issues={report.execution.collection_issues}",
            file=sys.stderr,
        )
        if result.reason:
            print(f"cairn: reason={result.reason}", file=sys.stderr)
    if getattr(args, "save_report", None):
        error = _write_output(args.save_report, report.to_json() + "\n", "report")
        if error:
            return _fail(error)
    _configure_stdout_for_markdown()
    output_format = (getattr(args, "format", None) or "markdown").lower()
    if output_format == "json":
        print(report.to_json())
    else:
        sys.stdout.write(report.to_markdown())
    return 0 if result.status == "ok" else 1


def _cmd_investigate(args: argparse.Namespace) -> int:
    settings = _apply_overrides(load_settings(), args)
    junit_args = list(getattr(args, "junit", None) or [])
    build_args = list(getattr(args, "build_log", None) or [])
    container_args = list(getattr(args, "container_log", None) or [])
    sarif_args = list(getattr(args, "sarif", None) or [])
    if not args.failure and not (junit_args or build_args or container_args or sarif_args):
        return _fail(
            "investigate requires --failure and/or --junit, or --build-log / "
            "--container-log / --sarif"
        )
    provider, error = _structured_provider(args, settings)
    if error:
        return _fail(error)
    repo_root = Path(settings.repo_root).expanduser().resolve()
    failure_path = Path(args.failure).expanduser() if args.failure else None
    junit_paths = [Path(raw).expanduser() for raw in junit_args]
    build_paths = [Path(raw).expanduser() for raw in build_args]
    container_paths = [Path(raw).expanduser() for raw in container_args]
    sarif_paths = [Path(raw).expanduser() for raw in sarif_args]
    deterministic = bool(args.deterministic)
    if not args.quiet:
        if failure_path is not None:
            print(
                f"cairn: collecting local failure log {failure_path} in {repo_root} ...",
                file=sys.stderr,
            )
        for junit_path in junit_paths:
            print(
                f"cairn: collecting local JUnit XML report {junit_path} in {repo_root} ...",
                file=sys.stderr,
            )
        for build_path in build_paths:
            print(
                f"cairn: collecting local build log {build_path} in {repo_root} ...",
                file=sys.stderr,
            )
        for container_path in container_paths:
            print(
                f"cairn: collecting local container build log {container_path} in {repo_root} ...",
                file=sys.stderr,
            )
        for sarif_path in sarif_paths:
            print(
                f"cairn: collecting local SARIF report {sarif_path} in {repo_root} ...",
                file=sys.stderr,
            )
    budget = None if deterministic else Budget(
        max_steps=settings.max_steps, max_cost_usd=settings.max_cost_usd
    )
    try:
        result = investigate_local(
            repo_root,
            failure_path,
            junit_paths=junit_paths,
            build_log_paths=build_paths,
            container_log_paths=container_paths,
            sarif_paths=sarif_paths,
            provider=None if deterministic else provider,  # type: ignore[arg-type]
            settings=settings,
            budget=budget,
            deterministic=deterministic,
        )
    except CollectionError as exc:
        return _fail(str(exc))
    except Exception as exc:
        return _fail(scrub_text(f"{type(exc).__name__}: {exc}")[0], code=1)
    return _finish_investigation(result, args)


def _cmd_github_investigate(args: argparse.Namespace) -> int:
    settings = _apply_overrides(load_settings(), args)
    event_name = os.environ.get("GITHUB_EVENT_NAME", "").strip()
    repository = (args.repository or "").strip() or None
    run_id: int | str | None = args.run_id
    if args.event_path:
        if event_name and event_name != "workflow_run":
            return _fail(
                "--event-path reads workflow_run events only "
                f"(GITHUB_EVENT_NAME={event_name!r})"
            )
        try:
            payload = load_event_file(args.event_path)
            event = parse_workflow_run_event(
                payload, event_name=event_name or "workflow_run"
            )
        except (GitHubEventError, GitHubAPIError) as exc:
            return _fail(str(exc))
        if not event.should_investigate:
            if not args.quiet:
                print(
                    f"cairn: skipping workflow run {event.run_id}: {event.skip_reason}",
                    file=sys.stderr,
                )
            return 0
        if repository is not None and repository != event.repository:
            return _fail(
                f"--repository {repository!r} does not match event repository "
                f"{event.repository!r}"
            )
        if run_id is not None and str(run_id).strip() != str(event.run_id):
            return _fail(f"--run-id {run_id!r} does not match event run id {event.run_id}")
        repository = event.repository
        run_id = event.run_id
    if not repository:
        repository = os.environ.get("GITHUB_REPOSITORY", "").strip() or None
    if not repository or run_id is None or str(run_id).strip() == "":
        return _fail(
            "github investigate requires --repository and --run-id "
            "(or --event-path with a workflow_run payload)"
        )
    provider, error = _structured_provider(args, settings)
    if error:
        return _fail(error)
    token = github_token_from_env()
    if not args.quiet:
        print(
            f"cairn: collecting GitHub Actions evidence for {repository} run {run_id} ...",
            file=sys.stderr,
        )
        if not token:
            print(
                "cairn: GITHUB_TOKEN/GH_TOKEN is not set; unauthenticated GitHub API "
                "requests are rate-limited",
                file=sys.stderr,
            )
    deterministic = bool(args.deterministic)
    budget = None if deterministic else Budget(
        max_steps=settings.max_steps, max_cost_usd=settings.max_cost_usd
    )
    try:
        result = investigate_github(
            repository,
            run_id,
            token=token,
            provider=None if deterministic else provider,  # type: ignore[arg-type]
            settings=settings,
            budget=budget,
            deterministic=deterministic,
        )
    except GitHubAPIError as exc:
        return _fail(str(exc))
    except Exception as exc:
        return _fail(scrub_text(f"{type(exc).__name__}: {exc}")[0], code=1)
    return _finish_investigation(result, args)


def _cmd_report(args: argparse.Namespace) -> int:
    try:
        raw = _read_input(
            args.input or "-", MAX_INVESTIGATION_REPORT_BYTES, "investigation report"
        )
    except ValueError as exc:
        return _fail(str(exc))
    try:
        report = InvestigationReport.model_validate_json(raw)
    except ValueError as exc:
        return _fail(f"report is not a valid InvestigationReport JSON: {exc}")
    output_format = (args.format or "markdown").lower()
    _configure_stdout_for_markdown()
    text = report.to_json() + "\n" if output_format == "json" else report.to_markdown()
    if args.output:
        error = _write_output(args.output, text, "report")
        if error:
            return _fail(error)
        if not args.quiet:
            print(f"cairn: wrote {args.output}", file=sys.stderr)
        return 0
    sys.stdout.write(text)
    return 0


def _cmd_benchmark(args: argparse.Namespace) -> int:
    from cairn.benchmark import run_benchmark_command

    return run_benchmark_command(args)


# --------------------------------------------------------------------------- #
# parser
# --------------------------------------------------------------------------- #


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cairn",
        description="AI-powered CI failure investigator with verified evidence.",
    )
    sub = parser.add_subparsers(dest="verb", required=True)

    t = sub.add_parser("triage", help="investigate one alert")
    t.add_argument("alert", nargs="+", help="alert text")
    t.add_argument("--repo", help="repository under investigation (default CAIRN_REPO or .)")
    t.add_argument("--fixture", help="telemetry JSON fixture for this incident")
    t.add_argument(
        "--source-dir",
        dest="source_dir",
        help="directory of log/deploy/metric files (files connector; overrides --fixture)",
    )
    t.add_argument("--memory-dir", dest="memory_dir", help="incident memory directory")
    t.add_argument("--format", choices=("json", "markdown"), default=None)
    t.add_argument("--quiet", action="store_true", help="print only the report")
    group = t.add_mutually_exclusive_group()
    group.add_argument("--replay", help="replay a recorded cassette (no model or network)")
    group.add_argument("--record", help="record a live run to a cassette and verify it")
    t.add_argument(
        "--save-report", dest="save_report", default=None,
        help="write the resulting IncidentReport JSON for `cairn verify`",
    )
    t.add_argument(
        "--save-transcript", dest="save_transcript", default=None,
        help="write the successful tool outputs and supplied memory names for `cairn verify`",
    )
    t.set_defaults(func=_cmd_triage)

    v = sub.add_parser(
        "verify", help="verify a saved report against a saved tool-output transcript"
    )
    v.add_argument(
        "--report", required=True, help="IncidentReport JSON path, or - for stdin"
    )
    v.add_argument(
        "--transcript", required=True,
        help="transcript JSON path from --save-transcript, or - for stdin",
    )
    v.add_argument("--repo", help="repository used to structurally verify causal_change")
    v.add_argument("--format", choices=("text", "json"), default="text")
    v.set_defaults(func=_cmd_verify)

    r = sub.add_parser("remember", help="write an approved, grounded incident note")
    r.add_argument("--report", required=True, help="IncidentReport JSON path, or - for stdin")
    r.add_argument("--approved-by", dest="approved_by", required=True)
    r.add_argument("--resolution", default=None, help="optional resolution summary")
    r.add_argument("--memory-dir", dest="memory_dir", help="incident memory directory")
    r.add_argument("--repo", help="repository used to revalidate causal_change")
    r.set_defaults(func=_cmd_remember)

    m = sub.add_parser("memory", help="list or search incident memory")
    m.add_argument("query", nargs="*", help="optional search text")
    m.add_argument("--memory-dir", dest="memory_dir", help="incident memory directory")
    m.add_argument("--repo", help="repository used when verifying stored changes")
    m.add_argument("--verify", action="store_true", help="revalidate stored causal changes")
    m.add_argument("--why", action="store_true", help="show retrieval score and matched terms")
    m.set_defaults(func=_cmd_memory)

    f = sub.add_parser("forget", help="delete one incident note (memory correction)")
    f.add_argument("incident_id", help="incident id, e.g. INC-001")
    f.add_argument("--memory-dir", dest="memory_dir", help="incident memory directory")
    f.set_defaults(func=_cmd_forget)

    b = sub.add_parser("bench", help="run the deterministic benchmark / eval gate")
    b.set_defaults(func=_cmd_bench)

    d = sub.add_parser(
        "demo", help="investigate the bundled failed-workflow sample offline"
    )
    d.add_argument(
        "--repo",
        default=None,
        help="keep the deterministic demo repository at this path (default: temporary)",
    )
    d.add_argument("--format", choices=("json", "markdown"), default="markdown")
    d.add_argument(
        "--quiet", action="store_true", help="print only the grounded report"
    )
    d.add_argument(
        "--save-report", dest="save_report", default=None,
        help="write the resulting IncidentReport JSON",
    )
    d.add_argument(
        "--save-transcript", dest="save_transcript", default=None,
        help="write the successful tool outputs and supplied memory names",
    )
    d.set_defaults(func=_cmd_demo)

    def add_investigation_options(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--repo",
            help="repository root for read-only code tools (default CAIRN_REPO or .)",
        )
        p.add_argument("--fixture", help="telemetry JSON fixture for optional tools")
        p.add_argument(
            "--source-dir",
            dest="source_dir",
            help="directory of log/deploy/metric files for optional tools",
        )
        p.add_argument(
            "--format", choices=("markdown", "json"), default="markdown",
            help="report format printed to stdout (default: markdown)",
        )
        p.add_argument(
            "--save-report", dest="save_report", default=None,
            help="write the structured InvestigationReport JSON to this path",
        )
        p.add_argument(
            "--quiet", action="store_true", help="suppress progress messages on stderr"
        )
        mode = p.add_mutually_exclusive_group()
        mode.add_argument(
            "--deterministic", action="store_true",
            help="collect evidence and classify deterministically; no model is called",
        )
        mode.add_argument(
            "--replay", default=None,
            help="replay a recorded model cassette (no live model calls)",
        )

    inv = sub.add_parser(
        "investigate",
        help="investigate local CI inputs and emit a structured report",
    )
    inv.add_argument(
        "--failure", default=None,
        help="path to the failed job log (optional when another input is given)",
    )
    inv.add_argument(
        "--junit", action="append", default=[], metavar="PATH",
        help=(
            "path to a JUnit XML test report (repeatable; may be used with "
            "or without other inputs)"
        ),
    )
    inv.add_argument(
        "--build-log", dest="build_log", action="append", default=[], metavar="PATH",
        help=(
            "path to a build-tool log such as Maven, Gradle, npm, pip or MSBuild "
            "(repeatable)"
        ),
    )
    inv.add_argument(
        "--container-log", dest="container_log", action="append", default=[], metavar="PATH",
        help=(
            "path to a container build log such as Docker/BuildKit or Podman "
            "(repeatable)"
        ),
    )
    inv.add_argument(
        "--sarif", action="append", default=[], metavar="PATH",
        help=(
            "path to a SARIF static-analysis report (repeatable; tool name, rule, "
            "file, line and bounded findings are extracted)"
        ),
    )
    add_investigation_options(inv)
    inv.set_defaults(func=_cmd_investigate)

    gh = sub.add_parser("github", help="GitHub Actions integration")
    gh_sub = gh.add_subparsers(dest="github_command", required=True)
    ghi = gh_sub.add_parser(
        "investigate",
        help="investigate a failed GitHub Actions workflow run via the REST API",
    )
    ghi.add_argument(
        "--repository", default=None,
        help="owner/repo (default: event payload or GITHUB_REPOSITORY)",
    )
    ghi.add_argument(
        "--run-id", dest="run_id", default=None,
        help="workflow run id (default: event payload)",
    )
    ghi.add_argument(
        "--event-path", dest="event_path", default=None,
        help=(
            "path to a workflow_run event JSON (for example $GITHUB_EVENT_PATH); "
            "only failed completions are investigated and other events are skipped"
        ),
    )
    add_investigation_options(ghi)
    ghi.set_defaults(func=_cmd_github_investigate)

    rep = sub.add_parser(
        "report",
        help="render a structured InvestigationReport JSON as Markdown or JSON",
    )
    rep.add_argument(
        "input", nargs="?", default="-",
        help="InvestigationReport JSON path, or - for stdin (default: -)",
    )
    rep.add_argument(
        "--format", choices=("markdown", "json"), default="markdown",
        help="output format (default: markdown)",
    )
    rep.add_argument(
        "--output", default=None,
        help="write the rendered report to this file instead of stdout",
    )
    rep.add_argument(
        "--quiet", action="store_true", help="suppress status messages on stderr"
    )
    rep.set_defaults(func=_cmd_report)

    bm = sub.add_parser("benchmark", help="evaluation benchmark over labeled cases")
    bm_sub = bm.add_subparsers(dest="benchmark_command", required=True)
    bmr = bm_sub.add_parser("run", help="run the benchmark suite")
    bmr.add_argument("--format", choices=("text", "json"), default="text")
    bmr.add_argument(
        "--output", default=None,
        help="also write machine-readable JSON results to this path",
    )
    bmr.add_argument(
        "--dataset", default=None,
        help="path to a benchmark dataset JSON (default: the dataset bundled with Cairn)",
    )
    bmr.add_argument(
        "--category", action="append", default=None,
        help="limit to a failure category (repeatable)",
    )
    bmr.add_argument(
        "--case", dest="case_ids", action="append", default=None,
        help="limit to a case id (repeatable)",
    )
    bmr.add_argument(
        "--live", action="store_true",
        help=(
            "opt-in live-model evaluation using the configured provider "
            "(costs tokens and is not deterministic)"
        ),
    )
    bmr.add_argument(
        "--quiet", action="store_true", help="suppress progress messages on stderr"
    )
    bmr.set_defaults(func=_cmd_benchmark)
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(argv if argv is not None else sys.argv[1:])
    verbs = {
        "triage", "verify", "remember", "memory", "forget", "bench", "demo",
        "investigate", "github", "report", "benchmark",
        "-h", "--help",
    }
    if not argv:
        _parser().print_help()
        return 2
    if argv[0] not in verbs:
        argv = ["triage", *argv]  # convenience: cairn "alert" == cairn triage "alert"
    args = _parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
