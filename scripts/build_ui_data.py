"""Build `ui/data.js` from real deterministic replay runs and verifier checks.

The committed UI is a static, self-contained demo. Its numbers are not
hand-written: this script builds the deterministic demo repository, replays
the benchmark cassettes, runs `verify.py` on grounded and tampered reports,
writes and revalidates an approved incident note, and runs the eval scorecard.
Nothing here needs a network or a live model.

    python scripts/build_ui_data.py            # write ui/data.js
    python scripts/build_ui_data.py --check    # fail if ui/data.js is stale
"""

from __future__ import annotations

import argparse
import copy
import json
import shutil
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for _p in (ROOT / "src", ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from evals.runner import DATASET, MEMORY, TELEMETRY, run_all  # noqa: E402
from fixtures.demo_repo.build import build_demo_repo  # noqa: E402

from cairn import __version__  # noqa: E402
from cairn.config import DEFAULT_TOOLS, Settings  # noqa: E402
from cairn.loop import run  # noqa: E402
from cairn.memory import (  # noqa: E402
    load_entries,
    retrieve,
    revalidate,
    write_incident,
)
from cairn.output import IncidentReport  # noqa: E402
from cairn.providers import MockProvider  # noqa: E402
from cairn.types import Budget  # noqa: E402
from cairn.verify import verify_report  # noqa: E402

CASSETTES = ROOT / "evals" / "cassettes"
SHOWCASE = "disk_full"


def _tool_outputs(result) -> dict[str, list[str]]:
    names: dict[str, str] = {}
    outputs: dict[str, list[str]] = {}
    for message in result.messages:
        if message.role == "assistant":
            for call in message.tool_calls:
                names[call.id] = call.name
        elif message.role == "tool":
            name = names.get(message.tool_call_id or "", "unknown")
            outputs.setdefault(name, []).append(message.content or "")
    return outputs


def _replay_showcase(repo: Path, shas: dict[str, str]) -> tuple[dict, IncidentReport]:
    case = next(c for c in DATASET if c.name == SHOWCASE)
    settings = Settings(
        provider="mock",
        model="mock-model",
        repo_root=str(repo),
        fixture_path=str(TELEMETRY / case.fixture),
        memory_dir=str(MEMORY),
        allowed_tools=DEFAULT_TOOLS,
        max_steps=case.max_steps,
        max_cost_usd=case.max_cost_usd,
    )
    provider = MockProvider.from_cassette(CASSETTES / case.cassette)
    result = run(
        case.task,
        provider=provider,
        settings=settings,
        budget=Budget(max_steps=case.max_steps, max_cost_usd=case.max_cost_usd),
    )
    if result.status != "ok" or result.report is None:
        raise SystemExit(f"showcase replay failed: {result.status}: {result.reason}")

    outputs = _tool_outputs(result)
    report = result.report
    evidence_checks = []
    for ev in report.evidence:
        quote = ev.quote.strip()
        matched = next((out for out in outputs.get(ev.source, []) if quote in out), None)
        if matched is None:
            excerpt, start, length = "", 0, 0
        else:
            idx = matched.find(quote)
            left = max(0, idx - 180)
            right = min(len(matched), idx + len(quote) + 180)
            excerpt = matched[left:right]
            start, length = idx - left, len(quote)
        evidence_checks.append(
            {
                "source": ev.source,
                "detail": ev.detail,
                "quote": ev.quote,
                "ref": ev.ref,
                "verified": matched is not None,
                "excerpt": excerpt,
                "highlight_start": start,
                "highlight_length": length,
            }
        )

    trace = result.trace.summary() if result.trace else {}
    showcase = {
        "case": SHOWCASE,
        "task": case.task,
        "status": result.status,
        "steps": result.budget.steps_used if result.budget else 0,
        "input_tokens": trace.get("input_tokens", 0),
        "output_tokens": trace.get("output_tokens", 0),
        "cost_usd": trace.get("cost_usd", 0.0),
        "tool_calls": trace.get("tool_calls", 0),
        "grounded": True,
        "planted_commit": shas[case.causal_key],
        "evidence_checks": evidence_checks,
        "report": report.model_dump(mode="json"),
    }
    return {"showcase": showcase, "outputs": outputs, "report": report, "case": case}, report


def _make_presets(
    report: IncidentReport,
    outputs: dict[str, list[str]],
    known_memories: list[str],
) -> dict:
    base = report.model_dump(mode="json")

    def mutate(change) -> IncidentReport:
        data = copy.deepcopy(base)
        change(data)
        return IncidentReport.model_validate(data)

    def first_source(data: dict, source: str) -> dict:
        for ev in data["evidence"]:
            if ev["source"] == source:
                return ev
        return data["evidence"][0]

    def tampered_quote(data: dict) -> None:
        ev = first_source(data, "query_logs")
        ev["quote"] = ev["quote"].strip() + " [paraphrased]"

    def fabricated_commit(data: dict) -> None:
        data["causal_change"]["commit"] = "0000000"

    def phantom_symbol(data: dict) -> None:
        data["causal_change"]["symbol"] = "LOG_DIR_SHADOW"

    def false_memory(data: dict) -> None:
        data["past_context"] = "incident-2099-01-01-ghost.md: a similar disk incident."

    specs = [
        (
            "grounded",
            "Grounded report",
            "Every quote, commit, file, symbol and memory citation came from the transcript.",
            lambda _data: None,
        ),
        (
            "tampered_quote",
            "Tampered quote",
            "A plausible paraphrase was appended to a real log quote.",
            tampered_quote,
        ),
        (
            "fabricated_commit",
            "Fabricated commit",
            "The causal SHA was changed to 0000000, which no code tool returned.",
            fabricated_commit,
        ),
        (
            "phantom_symbol",
            "Wrong symbol",
            "The causal symbol was swapped for LOG_DIR_SHADOW, absent from the diff.",
            phantom_symbol,
        ),
        (
            "false_memory",
            "Uncited memory",
            "past_context cites a note that was never supplied to the run.",
            false_memory,
        ),
    ]
    presets = []
    for preset_id, label, blurb, change in specs:
        candidate = mutate(change)
        errors = verify_report(candidate, outputs, tuple(known_memories))
        presets.append(
            {
                "id": preset_id,
                "label": label,
                "blurb": blurb,
                "report": candidate.model_dump(mode="json"),
                "expected_errors": errors,
                "expected_ok": not errors,
            }
        )
    return {
        "tool_outputs": outputs,
        "known_memories": known_memories,
        "presets": presets,
    }


def _memory_section(repo: Path, report: IncidentReport, placeholder: str) -> dict:
    tmp = Path(tempfile.mkdtemp(prefix="cairn-ui-memory-"))
    try:
        path = write_incident(
            report,
            approved_by="alice",
            incidents_dir=tmp,
            resolution="Roll back the LOG_DIR move and update logrotate to cover the new path.",
            today=date(2026, 12, 24),
        )
        entries = load_entries(tmp)
        entry = next(e for e in entries if e.name == path.name)
        ok, note = revalidate(entry.meta, repo)
        meta = entry.meta
        approved = {
            "name": entry.name,
            "id": meta.get("id", ""),
            "date": meta.get("date", ""),
            "severity": meta.get("severity", ""),
            "approved_by": meta.get("approved_by", ""),
            "approved_at": meta.get("approved_at", ""),
            "report_sha256": meta.get("report_sha256", ""),
            "signature": meta.get("signature", "").split(),
            "causal_commit": meta.get("causal_commit", ""),
            "causal_path": meta.get("causal_path", ""),
            "causal_symbol": meta.get("causal_symbol", ""),
            "revalidation": {"ok": ok, "note": note.replace(str(repo), placeholder)},
            "index_rows": len((tmp / "index.jsonl").read_text(encoding="utf-8").splitlines()),
        }
        stale_meta = dict(meta, causal_commit="0" * 40)
        stale_ok, stale_note = revalidate(stale_meta, repo)
        stale = {
            "causal_commit": stale_meta["causal_commit"],
            "revalidation": {"ok": stale_ok, "note": stale_note.replace(str(repo), placeholder)},
        }
        return {"approved": approved, "stale_demo": stale}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _benchmark_section() -> dict:
    scores = {score.case: score for score in run_all()}
    cases = []
    for case in DATASET:
        score = scores[case.name]
        cases.append(
            {
                "name": case.name,
                "task": case.task,
                "status": score.status,
                "passed": score.passed,
                "steps": score.steps,
                "input_tokens": score.input_tokens,
                "output_tokens": score.output_tokens,
                "cost_usd": score.cost_usd,
                "memory_ok": score.memory_ok,
                "expect_memory_cited": case.expect_memory_cited,
                "expected_causal_path": case.causal_path,
                "expected_causal_symbol": case.causal_symbol,
                "notes": score.notes,
            }
        )
    return {
        "cases": cases,
        "totals": {
            "cases": len(cases),
            "passed": sum(1 for c in cases if c["passed"]),
            "memory_ok": sum(1 for c in cases if c["memory_ok"]),
            "input_tokens": sum(c["input_tokens"] for c in cases),
            "output_tokens": sum(c["output_tokens"] for c in cases),
            "cost_usd": round(sum(c["cost_usd"] for c in cases), 6),
        },
        "honesty_note": (
            "Committed cassettes are deterministic scripted benchmarks against a freshly "
            "built demo repository, not recordings of a live model."
        ),
    }


def build_data() -> dict:
    tmp = Path(tempfile.mkdtemp(prefix="cairn-ui-data-"))
    try:
        repo = tmp / "repo"
        shas = build_demo_repo(repo)
        showcase_bundle, report = _replay_showcase(repo, shas)
        outputs = showcase_bundle["outputs"]
        case = showcase_bundle["case"]
        known = tuple(entry.name for entry in retrieve(case.task, MEMORY))
        placeholder = "<demo-repo>"
        memory = _memory_section(repo, report, placeholder)
        memory["retrieved_prior"] = [
            {
                "name": entry.name,
                "score": entry.score,
                "matched": list(entry.matched),
                "has_causal_change": bool(entry.meta.get("causal_commit")),
            }
            for entry in retrieve(case.task, MEMORY)
        ]
        return {
            "project": {
                "name": "Cairn",
                "package": "cairn-agent",
                "version": __version__,
                "license": "MIT",
            },
            "showcase": showcase_bundle["showcase"],
            "verifier": _make_presets(report, outputs, list(known)),
            "benchmark": _benchmark_section(),
            "memory": memory,
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def render_js(data: dict) -> str:
    body = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False)
    body = body.replace("</", "<\\/")
    return (
        "// Generated by scripts/build_ui_data.py from real deterministic replay runs.\n"
        "// Do not edit by hand; run `python scripts/build_ui_data.py` instead.\n"
        f"window.CAIRN_DATA = {body};\n"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(ROOT / "ui" / "data.js"))
    parser.add_argument(
        "--check", action="store_true", help="fail if the existing output is stale"
    )
    args = parser.parse_args(argv)
    out = Path(args.out)
    rendered = render_js(build_data())
    if args.check:
        if not out.is_file() or out.read_text(encoding="utf-8") != rendered:
            print(
                f"{out} is stale; regenerate with python scripts/build_ui_data.py",
                file=sys.stderr,
            )
            return 1
        print(f"{out} is up to date")
        return 0
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(rendered, encoding="utf-8", newline="\n")
    print(f"wrote {out} ({len(rendered)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
