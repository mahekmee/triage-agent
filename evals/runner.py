"""Eval harness: real repository localization scored against planted changes.

An eval has three parts:
  1. a DATASET of alerts whose cause is known (planted in a deterministic repo)
  2. a SCORER that checks the report's prose, exact causal commit/path/symbol
  3. a GATE that fails CI when any case regresses

The benchmark cassettes are deterministic scripted runs against the read-only
git tools, not recordings of a live language model. They still record request
hashes, so a prompt, tool-schema, telemetry or memory change that would alter
the requests shows up as a stale cassette instead of silently passing.

Grounding is enforced before scoring: a run only reaches status "ok" after
`verify.py` proves every evidence quote came from a tool that actually ran.
This runner then checks that the located change is the planted one.
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

# Allow `python evals/runner.py` without an editable install.
REPO = Path(__file__).resolve().parent.parent
for _p in (REPO / "src", REPO):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from fixtures.demo_repo.build import build_demo_repo  # noqa: E402

from cairn.config import DEFAULT_TOOLS, Settings  # noqa: E402
from cairn.demo import CI_TASK  # noqa: E402
from cairn.loop import run  # noqa: E402
from cairn.providers import MockProvider  # noqa: E402
from cairn.types import Budget  # noqa: E402

FIXTURES = REPO / "fixtures"
TELEMETRY = FIXTURES / "telemetry"
MEMORY = FIXTURES / "memory"


@dataclass
class Case:
    name: str
    fixture: str
    task: str
    cassette: str
    # keywords that must appear in root_cause or summary (case-insensitive)
    must_match: tuple[str, ...]
    # key into the planted commit map returned by build_demo_repo
    causal_key: str
    causal_path: str
    causal_symbol: str
    max_steps: int = 12
    max_cost_usd: float = 0.25
    expect_memory_cited: bool = False
    # When set, use the files connector from fixtures/<source_dir> instead of
    # a JSON telemetry fixture.
    source_dir: str = ""


@dataclass
class Score:
    case: str
    status: str
    passed: bool
    matched: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    steps: int = 0
    cost_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    wall_ms: float = 0.0
    memory_ok: bool = True
    notes: list[str] = field(default_factory=list)


# The golden dataset: one alert per regression planted in the demo repository.
DATASET: list[Case] = [
    Case(
        name="bad_deploy",
        fixture="bad_deploy.json",
        task="Alert: checkout error rate spiked to 35% at 14:05. Investigate.",
        cassette="bad_deploy.json",
        must_match=("retry", "payments"),
        causal_key="bad_deploy",
        causal_path="src/payments/client.py",
        causal_symbol="should_retry",
    ),
    Case(
        name="slow_query",
        fixture="slow_query.json",
        task="Alert: p99 latency 2400ms at 11:55. Investigate.",
        cassette="slow_query.json",
        must_match=("connection", "pool"),
        causal_key="slow_query",
        causal_path="src/orders/repository.py",
        causal_symbol="pending_orders",
    ),
    Case(
        name="disk_full",
        fixture="disk_full.json",
        task="Alert: ingest halted with write failures at 02:16. Investigate.",
        cassette="disk_full.json",
        must_match=("disk", "log"),
        causal_key="disk_full",
        causal_path="src/ingest/config.py",
        causal_symbol="LOG_DIR",
        expect_memory_cited=True,
    ),
    Case(
        name="ci_test_failure",
        fixture="",
        task=CI_TASK,
        cassette="ci_test_failure.json",
        must_match=("disk", "logrotate"),
        causal_key="disk_full",
        causal_path="src/ingest/config.py",
        causal_symbol="LOG_DIR",
        source_dir="ci/failed-workflow",
    ),
]


def score_result(case: Case, result, shas: dict[str, str]) -> Score:
    """Score one finished run against the planted cause."""
    sc = Score(case=case.name, status=result.status, passed=False)
    if result.budget:
        sc.steps = result.budget.steps_used
        sc.cost_usd = round(result.budget.cost_usd, 6)
    if result.trace:
        summary = result.trace.summary()
        sc.input_tokens = int(summary.get("input_tokens", 0))
        sc.output_tokens = int(summary.get("output_tokens", 0))
        sc.wall_ms = float(summary.get("wall_ms", 0.0))

    if result.status != "ok" or result.report is None:
        if result.status == "cassette_stale":
            sc.notes.append(
                f"STALE CASSETTE {case.cassette} - the harness no longer builds the "
                f"recorded requests. Regenerate with scripts/build_cassettes.py. "
                f"({result.reason})"
            )
        else:
            sc.notes.append(
                f"run did not produce a grounded report ({result.status}: {result.reason})"
            )
        return sc

    report = result.report
    haystack = f"{report.root_cause} {report.summary}".lower()
    for keyword in case.must_match:
        (sc.matched if keyword.lower() in haystack else sc.missing).append(keyword)

    if not report.evidence:
        sc.notes.append("no evidence cited")
    elif not any(ev.source in {"search_code", "recent_changes", "show_change", "pickaxe", "blame"}
                 for ev in report.evidence):
        sc.notes.append("no code-tool evidence item cited")

    memory_cited = bool(report.past_context)
    if case.expect_memory_cited and not memory_cited:
        sc.memory_ok = False
        sc.notes.append("expected a past_context citation but the report cited none")
    elif not case.expect_memory_cited and memory_cited:
        sc.memory_ok = False
        sc.notes.append(f"unexpected past_context citation: {report.past_context!r}")

    expected_commit = shas[case.causal_key]
    change = report.causal_change
    if change is None:
        sc.notes.append("no causal_change reported")
    else:
        if not change.commit.lower().startswith(expected_commit[:7].lower()):
            sc.notes.append(
                f"causal commit {change.commit} != planted {expected_commit}"
            )
        if change.path != case.causal_path:
            sc.notes.append(f"causal path {change.path!r} != {case.causal_path!r}")
        if change.symbol != case.causal_symbol:
            sc.notes.append(f"causal symbol {change.symbol!r} != {case.causal_symbol!r}")

    sc.passed = not sc.missing and not sc.notes
    return sc


def run_all(
    cassette_dir: Path | None = None,
    telemetry_dir: Path | None = None,
    memory_dir: Path | None = None,
) -> list[Score]:
    cassette_dir = cassette_dir or (Path(__file__).resolve().parent / "cassettes")
    telemetry_dir = telemetry_dir or TELEMETRY
    memory_dir = memory_dir or MEMORY

    tmp = Path(tempfile.mkdtemp(prefix="cairn-eval-"))
    try:
        repo = tmp / "repo"
        shas = build_demo_repo(repo)
        scores: list[Score] = []
        for case in DATASET:
            settings = Settings(
                provider="mock",
                model="mock-model",
                repo_root=str(repo),
                fixture_path=str(telemetry_dir / case.fixture) if case.fixture else "",
                source_dir=str(FIXTURES / case.source_dir) if case.source_dir else "",
                memory_dir=str(memory_dir),
                allowed_tools=DEFAULT_TOOLS,
                max_steps=case.max_steps,
                max_cost_usd=case.max_cost_usd,
            )
            provider = MockProvider.from_cassette(cassette_dir / case.cassette)
            result = run(
                case.task,
                provider=provider,
                settings=settings,
                budget=Budget(max_steps=case.max_steps, max_cost_usd=case.max_cost_usd),
            )
            scores.append(score_result(case, result, shas))
        return scores
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    rank = (len(ordered) - 1) * pct
    lo = int(rank)
    hi = min(lo + 1, len(ordered) - 1)
    frac = rank - lo
    return ordered[lo] + (ordered[hi] - ordered[lo]) * frac


def scorecard_totals(scores: list[Score]) -> dict[str, float]:
    steps = [float(s.steps) for s in scores]
    return {
        "cases": len(scores),
        "passed": sum(1 for s in scores if s.passed),
        "steps_p50": round(_percentile(steps, 0.50), 2),
        "steps_p95": round(_percentile(steps, 0.95), 2),
        "input_tokens": sum(s.input_tokens for s in scores),
        "output_tokens": sum(s.output_tokens for s in scores),
        "cost_usd": round(sum(s.cost_usd for s in scores), 6),
        "wall_ms": round(sum(s.wall_ms for s in scores), 1),
        "memory_ok": sum(s.memory_ok for s in scores),
    }


def main() -> int:
    scores = run_all()
    totals = scorecard_totals(scores)
    total = int(totals["cases"])
    passed = int(totals["passed"])
    header = (
        f"{'case':<12} {'status':<18} {'pass':<5} {'steps':<5} "
        f"{'tok in/out':<11} {'cost':<8} {'wall_ms':<8} missing"
    )
    print(header)
    print("-" * 88)
    for s in scores:
        print(
            f"{s.case:<12} {s.status:<18} {str(s.passed):<5} "
            f"{s.steps:<5} {f'{s.input_tokens}/{s.output_tokens}':<11} "
            f"${s.cost_usd:<7.4f} {s.wall_ms:<8.1f} {','.join(s.missing) or '-'}"
        )
        for note in s.notes:
            print(f"    note: {note}")
    print("-" * 88)
    print(
        f"steps p50={totals['steps_p50']:g} p95={totals['steps_p95']:g}  "
        f"tokens={int(totals['input_tokens'])}/{int(totals['output_tokens'])}  "
        f"cost=${totals['cost_usd']:.4f}  wall_ms={totals['wall_ms']:.1f}  "
        f"memory={int(totals['memory_ok'])}/{total}"
    )
    print(f"PASSED {passed}/{total}  ({passed / total:.0%})")
    # The gate: below 100% is a regression.
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
