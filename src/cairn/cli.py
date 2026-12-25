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
"""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import suppress
from pathlib import Path

from cairn.config import Settings, load_settings
from cairn.formatters import format_incident_report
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
from cairn.providers import MockProvider, RecordingProvider
from cairn.types import Budget
from cairn.verify import build_transcript, parse_transcript, verify_report

LIVE_PROVIDERS = {"anthropic", "openai-compatible", "openai_compatible", "openai", "ollama",
                  "omniroute", "lmstudio", "vllm"}
MAX_ALERT_CHARS = 8000
MAX_REPORT_BYTES = 1024 * 1024
MAX_TRANSCRIPT_BYTES = 8 * 1024 * 1024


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
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(argv if argv is not None else sys.argv[1:])
    verbs = {
        "triage", "verify", "remember", "memory", "forget", "bench", "demo",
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
