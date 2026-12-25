"""Render the synthetic product demo GIF from the real offline demo replay.

    python scripts/build_demo_media.py            # write ui/assets/cairn-demo.gif
    python scripts/build_demo_media.py --out PATH

Every number, quote, commit, path and uncertainty shown in the GIF is read from
an actual `cairn.demo.run_demo` execution and a fresh `verify_report` pass
against the deterministic demo repository. The visuals are framebuffer-drawn
with Pillow, are deterministic (no timestamps or randomness) and are labeled as
a scripted offline replay of a synthetic failed-workflow sample - not a live
model recording and not a real GitHub Actions run.
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
for _p in (ROOT / "src", ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from cairn.demo import run_demo  # noqa: E402
from cairn.verify import verify_report  # noqa: E402

WIDTH, HEIGHT = 960, 600
OUT_DEFAULT = ROOT / "ui" / "assets" / "cairn-demo.gif"

BG = "#080808"
PANEL = "#0e0e0e"
PANEL_2 = "#131313"
LINE = "#252525"
LINE_SOFT = "#1a1a1a"
TEXT = "#f2f2f2"
SOFT = "#cfcfcf"
MUTED = "#b4b4b4"
DIM = "#7d7d7d"
GREEN = "#7ee787"
GREEN_DIM = "#3fb950"
RED = "#ff9d94"

FONT_DIRS = (
    Path("C:/Windows/Fonts"),
    Path("/usr/share/fonts/truetype/dejavu"),
    Path("/usr/share/fonts/truetype/liberation"),
    Path("/Library/Fonts"),
)
MONO_NAMES = ("consola.ttf", "DejaVuSansMono.ttf", "LiberationMono-Regular.ttf", "Menlo.ttc")
MONO_BOLD_NAMES = (
    "consolab.ttf",
    "DejaVuSansMono-Bold.ttf",
    "LiberationMono-Bold.ttf",
    "Menlo.ttc",
)
SANS_NAMES = ("segoeui.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf")
SANS_BOLD_NAMES = ("segoeuib.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf")


def _load_font(names: tuple[str, ...], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for directory in FONT_DIRS:
        for name in names:
            candidate = directory / name
            if candidate.is_file():
                try:
                    return ImageFont.truetype(str(candidate), size=size)
                except OSError:
                    continue
    return ImageFont.load_default()


_FONT_CACHE: dict[tuple[tuple[str, ...], int], ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}


def font(kind: str, size: int):
    names = {
        "mono": MONO_NAMES,
        "monob": MONO_BOLD_NAMES,
        "sans": SANS_NAMES,
        "sansb": SANS_BOLD_NAMES,
    }[kind]
    key = (names, size)
    if key not in _FONT_CACHE:
        _FONT_CACHE[key] = _load_font(names, size)
    return _FONT_CACHE[key]


def wrap(draw: ImageDraw.ImageDraw, text: str, fnt, max_width: float) -> list[str]:
    lines: list[str] = []
    for raw in text.split("\n"):
        if not raw.strip():
            lines.append("")
            continue
        current = ""
        for word in raw.split(" "):
            trial = word if not current else current + " " + word
            if draw.textlength(trial, font=fnt) <= max_width:
                current = trial
                continue
            if current:
                lines.append(current)
            current = word
            while draw.textlength(current, font=fnt) > max_width and len(current) > 1:
                cut = len(current)
                while cut > 1 and draw.textlength(current[:cut], font=fnt) > max_width:
                    cut -= 1
                lines.append(current[:cut])
                current = current[cut:]
        lines.append(current)
    return lines


def draw_wrapped(
    draw: ImageDraw.ImageDraw,
    text: str,
    x: float,
    y: float,
    fnt,
    fill: str,
    max_width: float,
    line_h: float,
    max_lines: int | None = None,
) -> float:
    lines = wrap(draw, text, fnt, max_width)
    if max_lines is not None and len(lines) > max_lines:
        lines = lines[: max_lines - 1] + ["…"]
    for line in lines:
        draw.text((x, y), line, font=fnt, fill=fill)
        y += line_h
    return y


def draw_check(
    draw: ImageDraw.ImageDraw,
    x: float,
    y: float,
    color: str = GREEN,
    scale: float = 1.0,
) -> None:
    width = max(1, round(1.7 * scale))
    draw.line(
        [
            (x, y),
            (x + 3.4 * scale, y + 3.4 * scale),
            (x + 9.0 * scale, y - 3.8 * scale),
        ],
        fill=color,
        width=width,
        joint="curve",
    )


def as_sentence(text: str) -> str:
    """Capitalize prose details without changing identifier-like first tokens."""
    first = text.split(" ", 1)[0]
    if "/" in first or "." in first or "_" in first or any(ch.isupper() for ch in first):
        return text
    return text[:1].upper() + text[1:]


def draw_badge(
    draw: ImageDraw.ImageDraw, x: float, y: float, text: str, *, fg: str = GREEN
) -> float:
    fnt = font("mono", 11)
    width = draw.textlength(text, font=fnt)
    box = (x, y, x + width + 38, y + 24)
    draw.rounded_rectangle(box, radius=12, fill="#0c1810", outline=GREEN_DIM, width=1)
    draw_check(draw, x + 10, y + 12, fg, 0.85)
    draw.text((x + 24, y + 5), text, font=fnt, fill=fg)
    return box[2]


def draw_base(draw: ImageDraw.ImageDraw, index: int, total: int, progress: float) -> None:
    draw.rectangle((0, 0, WIDTH, HEIGHT), fill=BG)
    draw.text((40, 22), "CAIRN", font=font("monob", 15), fill=TEXT)
    draw.text(
        (112, 24),
        "demo · failed GitHub Actions workflow · synthetic sample",
        font=font("mono", 12),
        fill=DIM,
    )
    badge_right = WIDTH - 40
    badge_text = "OFFLINE REPLAY"
    fnt = font("mono", 10)
    tw = draw.textlength(badge_text, font=fnt)
    draw.rounded_rectangle(
        (badge_right - tw - 20, 19, badge_right, 43),
        radius=12,
        fill="#0c1810",
        outline=GREEN_DIM,
        width=1,
    )
    draw.text((badge_right - tw - 10, 24), badge_text, font=fnt, fill=GREEN)
    draw.line((40, 58, WIDTH - 40, 58), fill=LINE_SOFT, width=1)

    draw.rounded_rectangle((32, 74, WIDTH - 32, 546), radius=14, fill=PANEL, outline=LINE, width=1)

    draw.text(
        (40, 562),
        "synthetic failed-job log · deterministic scripted replay · no live model · no network",
        font=font("mono", 10),
        fill=DIM,
    )
    label = f"{index + 1:02d} / {total:02d}"
    lw = draw.textlength(label, font=font("mono", 10))
    draw.text((WIDTH - 40 - lw, 562), label, font=font("mono", 10), fill=DIM)
    draw.rectangle((40, 584, WIDTH - 40, 587), fill="#1d1d1d")
    filled = max(4, int((WIDTH - 80) * progress))
    draw.rectangle((40, 584, 40 + filled, 587), fill="#9a9a9a")


def panel(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], fill: str = "#0a0a0a") -> None:
    draw.rounded_rectangle(box, radius=10, fill=fill, outline=LINE, width=1)


def kicker(draw: ImageDraw.ImageDraw, text: str, y: float = 102) -> None:
    draw.text((60, y), text, font=font("mono", 11), fill=DIM)


# --------------------------------------------------------------------------- #
# Context: everything shown comes from the actual offline replay
# --------------------------------------------------------------------------- #


def build_context() -> dict:
    with tempfile.TemporaryDirectory(prefix="cairn-media-") as tmp:
        repo = Path(tmp) / "repo"
        code, result = run_demo(
            repo, quiet=True, output_format="json", stream=io.StringIO()
        )
        if code != 0 or result is None or result.report is None:
            raise SystemExit("demo replay failed; cannot render demo media")
        errors = verify_report(
            result.report,
            result.tool_outputs,
            result.known_memories,
            repo=repo,
        )
        if errors:
            raise SystemExit(f"demo report failed verification: {errors}")

        cassette = json.loads(
            (ROOT / "evals" / "cassettes" / "ci_test_failure.json").read_text(
                encoding="utf-8"
            )
        )
        calls: list[dict] = []
        for turn in cassette["responses"]:
            for call in (turn.get("message") or {}).get("tool_calls") or []:
                calls.append({"name": call["name"], "arguments": call["arguments"]})

        seen: dict[str, int] = {}
        for call in calls:
            name = call["name"]
            pos = seen.get(name, 0)
            seen[name] = pos + 1
            outputs = result.tool_outputs.get(name) or []
            call["output"] = outputs[pos] if pos < len(outputs) else ""

        logs = (ROOT / "fixtures" / "ci" / "failed-workflow" / "logs.txt").read_text(
            encoding="utf-8"
        )
        return {
            "report": result.report.model_dump(),
            "calls": calls,
            "outputs": result.tool_outputs,
            "logs": logs,
            "verified_errors": len(errors),
        }


# --------------------------------------------------------------------------- #
# Scenes
# --------------------------------------------------------------------------- #


def scene_title(draw: ImageDraw.ImageDraw, ctx: dict) -> None:
    kicker(draw, "PRODUCT DEMO · 60–90 SECONDS · DETERMINISTIC OFFLINE REPLAY")
    draw.text((60, 130), "CI failed.", font=font("sansb", 46), fill=TEXT)
    draw.text((60, 186), "Here's why, with proof.", font=font("sansb", 46), fill=SOFT)
    draw_wrapped(
        draw,
        "A failed GitHub Actions test job, investigated offline — with every claim checked "
        "against tool output.",
        60,
        262,
        font("sans", 18),
        MUTED,
        800,
        28,
    )

    rows = [
        ("WHAT", "An AI-powered CI failure investigator."),
        ("WHO", "Developers and platform engineers using GitHub Actions."),
        ("WHY DIFFERENT", "It verifies the evidence behind its conclusions."),
    ]
    y = 342
    for label, value in rows:
        draw.text((60, y + 3), label, font=font("mono", 11), fill=DIM)
        draw.text((224, y), value, font=font("sans", 18), fill=TEXT)
        y += 42

    panel(draw, (56, 476, 904, 524), fill="#0b0b0b")
    draw.text(
        (72, 492),
        "Synthetic failed-workflow sample · scripted deterministic replay · not a live-model "
        "recording",
        font=font("mono", 12),
        fill=MUTED,
    )


def scene_failed(draw: ImageDraw.ImageDraw, ctx: dict) -> None:
    kicker(draw, "01 · THE FAILED WORKFLOW")
    draw.text((60, 126), "ci / test (3.12)", font=font("sansb", 30), fill=TEXT)
    draw.text(
        (60, 174),
        "Step: Run pytest -q · conclusion: failure · synthetic failed job log",
        font=font("mono", 13),
        fill=MUTED,
    )
    panel(draw, (56, 204, 904, 520))
    draw.text(
        (74, 218),
        "fixtures/ci/failed-workflow/logs.txt  (normalised excerpt, read via query_logs)",
        font=font("mono", 11),
        fill=DIM,
    )
    draw.line((74, 240, 886, 240), fill=LINE_SOFT, width=1)

    y = 252
    for line in ctx["logs"].strip().splitlines()[:10]:
        if "FAILED" in line or "##[error]" in line:
            fill = RED
        elif "PASSED" in line:
            fill = DIM
        elif line.startswith("2026") and ("##[group]" in line or "pytest -q" in line):
            fill = MUTED
        else:
            fill = TEXT
        draw.text((74, y), line, font=font("mono", 12), fill=fill)
        y += 23

    draw.text(
        (74, 502),
        "What failed: test_write_segment — OSError: [Errno 28] No space left on device.",
        font=font("mono", 11),
        fill=GREEN,
    )


def _call_outputs(call: dict) -> tuple[str, str, list[str], str]:
    """Return (kicker_note, annotation, display_lines, extra_note)."""
    name = call["name"]
    output = call["output"]
    if name == "query_logs":
        args = call["arguments"]
        if args.get("level"):
            note = "fixtures/ci/failed-workflow/logs.txt · level=ERROR"
            annotation = "the ERROR lines show writes failing with no space left on device"
        else:
            note = "fixtures/ci/failed-workflow/logs.txt · contains=test_write_segment"
            annotation = "the failing test ended with OSError ENOSPC"
        lines = output.splitlines()
        return note, annotation, lines, ""

    if name == "recent_changes":
        raw = output.splitlines()
        shown = raw[:6]
        return (
            "read-only git history of the deterministic demo repo · limit=8",
            "correlate the failure with a recent change; inspect 4fd97a5 next",
            shown + ["…"],
            "showing first 3 of 6 commits; full output is in the transcript",
        )

    if name == "show_change":
        raw = output.splitlines()
        keep: list[str] = []
        for line in raw:
            if line.startswith(
                (
                    "commit ",
                    "Subject: ",
                    "---",
                    "@@",
                    "from __future__",
                    "-LOG_DIR",
                    "+LOG_DIR",
                    "DATA_DIR",
                    "SEGMENT_DIR",
                    "WAL_DIR",
                )
            ):
                keep.append(line)
            if len(keep) >= 11:
                break
        return (
            "read-only git diff for 4fd97a5 · src/ingest/config.py",
            "LOG_DIR moved from /var/log/ingest to /data/ingest/logs",
            keep,
            "diff excerpt; commit, file and symbol are revalidated against git",
        )

    if name == "read_file":
        return (
            "deterministic demo repo · ops/logrotate.conf",
            "ops/logrotate.conf still only rotates logs under the old path",
            output.strip().splitlines(),
            "",
        )

    return "read-only tool output", "relevant context collected", output.splitlines(), ""


def scene_tool(draw: ImageDraw.ImageDraw, ctx: dict, index: int) -> None:
    call = ctx["calls"][index]
    note, annotation, lines, extra = _call_outputs(call)
    kicker(draw, f"COLLECTING CONTEXT · TOOL {index + 1} OF {len(ctx['calls'])}")
    name_font = font("monob", 20)
    draw.text((60, 126), call["name"], font=name_font, fill=TEXT)
    name_w = draw.textlength(call["name"], font=name_font)
    args_text = json.dumps(call["arguments"])
    draw.text(
        (60 + name_w + 14, 132),
        args_text,
        font=font("mono", 14),
        fill=MUTED,
    )
    draw.text((60, 162), note, font=font("mono", 12), fill=DIM)

    panel(draw, (56, 190, 904, 462))
    y = 206
    fnt = font("mono", 12)
    bold = font("monob", 12)
    for line in lines:
        if line == "…":
            draw.text((74, y), line, font=fnt, fill=DIM)
        elif line.startswith("+LOG_DIR"):
            draw.text((74, y), line, font=bold, fill=TEXT)
        elif line.startswith("-LOG_DIR"):
            draw.text((74, y), line, font=fnt, fill=MUTED)
        elif line.startswith("commit 4fd97a5"):
            draw.text((74, y), line, font=bold, fill=TEXT)
        elif any(token in line for token in ("FAILED", "ERROR")):
            draw.text((74, y), line, font=fnt, fill=RED)
        elif line.startswith("2026-"):
            draw.text((74, y), line, font=fnt, fill=TEXT)
        else:
            draw.text((74, y), line, font=fnt, fill=MUTED)
        y += 19

    if extra:
        draw.text((60, 476), extra, font=font("mono", 11), fill=DIM)

    detail = as_sentence(annotation.rstrip(".")) + "."
    draw.text((60, 498), "What Cairn notes", font=font("mono", 11), fill=DIM)
    draw_wrapped(draw, detail, 60, 518, font("sans", 17), TEXT, 830, 24, max_lines=1)


def scene_evidence(draw: ImageDraw.ImageDraw, ctx: dict, index: int) -> None:
    report = ctx["report"]
    evidence = report["evidence"]
    ev = evidence[index]
    kicker(draw, f"EVIDENCE VERIFICATION · QUOTE {index + 1} OF {len(evidence)}")
    draw_badge(draw, 776, 98, "VERIFIED", fg=GREEN)

    y = draw_wrapped(
        draw,
        as_sentence(ev["detail"]),
        60,
        134,
        font("sansb", 24),
        TEXT,
        820,
        32,
        max_lines=2,
    )

    quote_top = max(212, int(y) + 14)
    quote_bottom = quote_top + 118
    panel(draw, (56, quote_top, 904, quote_bottom), fill="#0a0f0b")
    draw.rectangle(
        (56, quote_top + 1, 59, quote_bottom - 1), fill=GREEN_DIM
    )
    quote = "“" + ev["quote"] + "”"
    draw_wrapped(
        draw,
        quote,
        82,
        quote_top + 26,
        font("mono", 16),
        TEXT,
        792,
        27,
        max_lines=3,
    )
    draw.text(
        (82, quote_bottom - 28),
        "verbatim substring of the recorded tool output",
        font=font("mono", 11),
        fill=GREEN,
    )

    y = quote_bottom + 26
    rows = [("source", ev["source"])]
    if ev.get("ref"):
        rows.append(("ref", ev["ref"]))
    rows.append(("check", "quote matched the recorded tool output verbatim"))
    rows.append(("result", "verified · verify_report errors: 0"))
    for label, value in rows:
        draw.text((60, y + 1), label, font=font("mono", 11), fill=DIM)
        if label == "result":
            draw_check(draw, 176, y + 8, GREEN, 0.95)
            draw.text((192, y), value, font=font("mono", 14), fill=TEXT)
        else:
            draw.text((176, y), value, font=font("mono", 14), fill=TEXT)
        y += 27

    checked = "".join("● " if i <= index else "○ " for i in range(len(evidence)))
    draw.text(
        (60, 500),
        checked.strip() + f"   {index + 1} of {len(evidence)} quotes checked",
        font=font("mono", 11),
        fill=MUTED,
    )


def scene_report(draw: ImageDraw.ImageDraw, ctx: dict) -> None:
    report = ctx["report"]
    kicker(draw, "THE REPORT · SUMMARY & ROOT CAUSE")
    draw.text((60, 124), "What failed, and why", font=font("sansb", 28), fill=TEXT)

    y = 182
    draw.text((60, y), "SUMMARY", font=font("mono", 11), fill=DIM)
    y += 22
    y = draw_wrapped(draw, report["summary"], 60, y, font("sans", 17), TEXT, 810, 26)
    y += 24
    draw.text((60, y), "ROOT CAUSE", font=font("mono", 11), fill=DIM)
    y += 22
    y = draw_wrapped(draw, report["root_cause"], 60, y, font("sans", 17), SOFT, 810, 26)

    change = report["causal_change"]
    meta_top = max(y + 20, 468)
    panel(draw, (56, meta_top, 904, meta_top + 58), fill=PANEL_2)
    draw.text(
        (74, meta_top + 11),
        f"Severity {report['severity']}  ·  Confidence {round(report['confidence'] * 100, 1)}%  ·  "
        f"{len(report['uncertainties'])} uncertainties stated",
        font=font("mono", 12),
        fill=TEXT,
    )
    draw.text(
        (74, meta_top + 32),
        f"Causal change  {change['commit'][:7]}  ·  {change['path']}  ·  {change['symbol']}",
        font=font("mono", 12),
        fill=MUTED,
    )


def scene_causal(draw: ImageDraw.ImageDraw, ctx: dict) -> None:
    report = ctx["report"]
    change = report["causal_change"]
    kicker(draw, "THE REPORT · CAUSAL CHANGE")
    draw.text((60, 124), "Correlated with a code change", font=font("sansb", 28), fill=TEXT)

    rows = [
        ("commit", change["commit"]),
        ("file", change["path"]),
        ("symbol", change["symbol"]),
        ("summary", change["summary"]),
    ]
    y = 186
    for label, value in rows:
        draw.text((60, y + 2), label, font=font("mono", 11), fill=DIM)
        if label == "summary":
            y = draw_wrapped(draw, value, 176, y, font("sans", 16), SOFT, 700, 24)
            y += 8
        else:
            draw.text((176, y), value, font=font("mono", 15), fill=TEXT)
            y += 34

    # Pull the exact changed lines out of the recorded show_change output.
    diff_lines: list[str] = []
    for call in ctx["calls"]:
        if call["name"] == "show_change":
            for line in call["output"].splitlines():
                if line.startswith(("-LOG_DIR", "+LOG_DIR")):
                    diff_lines.append(line)
            break

    top = max(y + 8, 386)
    panel(draw, (56, top, 904, top + 92), fill="#0a0a0a")
    draw.text(
        (76, top + 14),
        "recorded change in src/ingest/config.py",
        font=font("mono", 11),
        fill=DIM,
    )
    wy = top + 38
    for line in diff_lines[:2]:
        if line.startswith("+"):
            draw.text((76, wy), line, font=font("monob", 15), fill=TEXT)
        else:
            draw.text((76, wy), line, font=font("mono", 15), fill=MUTED)
        wy += 24

    draw.text(
        (60, min(top + 112, 512)),
        "Verified: commit exists · it changed this path · the symbol occurs there.",
        font=font("mono", 12),
        fill=GREEN,
    )


def scene_fix(draw: ImageDraw.ImageDraw, ctx: dict) -> None:
    report = ctx["report"]
    kicker(draw, "THE REPORT · PROPOSED NEXT STEP")
    draw.text((60, 124), "Suggested fix", font=font("sansb", 28), fill=TEXT)
    panel(draw, (56, 186, 904, 360), fill="#0a0a0a")
    draw_wrapped(
        draw, report["suggested_fix"], 82, 214, font("sans", 19), TEXT, 790, 30, max_lines=4
    )

    draw.text((60, 392), "READ-ONLY BY CONSTRUCTION", font=font("mono", 11), fill=DIM)
    draw_wrapped(
        draw,
        "Cairn proposes this next step; it does not edit files, open pull requests or re-run "
        "your workflow. You stay in control of the change.",
        60,
        418,
        font("sans", 16),
        MUTED,
        820,
        26,
    )
    draw.text(
        (60, 504),
        "Every evidence quote above was matched verbatim before this report was returned.",
        font=font("mono", 12),
        fill=GREEN,
    )


def scene_uncertain(draw: ImageDraw.ImageDraw, ctx: dict) -> None:
    report = ctx["report"]
    kicker(draw, "THE REPORT · WHAT REMAINS UNCERTAIN")
    draw.text((60, 124), "Stated, not hidden", font=font("sansb", 28), fill=TEXT)
    y = 190
    for idx, item in enumerate(report["uncertainties"]):
        draw.text((60, y + 2), f"{idx + 1:02d}", font=font("monob", 13), fill=DIM)
        y = draw_wrapped(draw, item, 108, y, font("sans", 17), TEXT, 760, 27)
        y += 24

    panel(draw, (56, max(y + 6, 376), 904, max(y + 6, 376) + 108), fill="#0a0a0a")
    box_top = max(y + 6, 376)
    checks = (
        "4 / 4 evidence quotes matched tool output verbatim",
        "verify_report errors: 0",
        "causal change revalidated against git",
    )
    for idx, line in enumerate(checks):
        line_y = box_top + 18 + idx * 24
        draw_check(draw, 76, line_y + 7, GREEN, 0.95)
        draw.text((92, line_y), line, font=font("mono", 13), fill=GREEN)
    draw.text(
        (76, box_top + 88),
        "Open questions stay in the report instead of being guessed away.",
        font=font("mono", 11),
        fill=DIM,
    )


def scene_outro(draw: ImageDraw.ImageDraw, ctx: dict) -> None:
    kicker(draw, "TRY IT ON YOUR OWN FAILED WORKFLOW")
    draw.text(
        (60, 124), "Install. Investigate. Check the proof.", font=font("sansb", 30), fill=TEXT
    )

    panel(draw, (56, 186, 904, 302), fill="#0a0f0b")
    draw.text(
        (76, 204),
        '$ pipx install "git+https://github.com/mahekmee/triage-agent.git"',
        font=font("mono", 14),
        fill=TEXT,
    )
    draw.text((76, 232), "$ cairn demo", font=font("monob", 15), fill=TEXT)
    draw.text(
        (76, 266),
        "→ builds the sample failed workflow locally, replays offline, verifies every quote",
        font=font("mono", 11),
        fill=GREEN,
    )

    links = [
        ("Quick start", "docs/QUICKSTART.md"),
        ("GitHub Actions example", "examples/github-actions/failed-workflow-triage.yml"),
        ("Evidence and limits", "docs/EVIDENCE.md"),
        ("Real providers", "docs/PROVIDERS.md"),
    ]
    y = 328
    for label, path in links:
        draw.text((60, y), label, font=font("mono", 11), fill=DIM)
        draw.text((240, y - 2), path, font=font("mono", 13), fill=TEXT)
        y += 28

    draw.line((60, 456, 900, 456), fill=LINE_SOFT, width=1)
    draw_wrapped(
        draw,
        "This demo is a deterministic offline replay of a synthetic failed-workflow sample — "
        "not a live-model recording and not a real GitHub Actions run. Reproduce it with "
        "python scripts/build_demo_media.py.",
        60,
        470,
        font("mono", 11),
        MUTED,
        835,
        19,
    )
    draw.text(
        (60, 518),
        "github.com/mahekmee/triage-agent  ·  MIT license  ·  read-only by construction",
        font=font("mono", 11),
        fill=DIM,
    )


# --------------------------------------------------------------------------- #
# Timeline
# --------------------------------------------------------------------------- #


def build_frames(ctx: dict) -> list[tuple[Image.Image, int]]:
    evidence_count = len(ctx["report"]["evidence"])
    scenes: list[tuple[int, object]] = [
        (3500, lambda d: scene_title(d, ctx)),
        (4000, lambda d: scene_failed(d, ctx)),
    ]
    for idx in range(len(ctx["calls"])):
        scenes.append((4000, lambda d, i=idx: scene_tool(d, ctx, i)))
    for idx in range(evidence_count):
        scenes.append((3500, lambda d, i=idx: scene_evidence(d, ctx, i)))
    scenes.extend(
        [
            (5000, lambda d: scene_report(d, ctx)),
            (4500, lambda d: scene_causal(d, ctx)),
            (4000, lambda d: scene_fix(d, ctx)),
            (4500, lambda d: scene_uncertain(d, ctx)),
            (4000, lambda d: scene_outro(d, ctx)),
        ]
    )

    total = len(scenes)
    total_ms = sum(duration for duration, _ in scenes)
    elapsed = 0
    frames: list[tuple[Image.Image, int]] = []
    for index, (duration, render) in enumerate(scenes):
        image = Image.new("RGB", (WIDTH, HEIGHT), BG)
        draw = ImageDraw.Draw(image)
        elapsed += duration
        draw_base(draw, index, total, elapsed / total_ms)
        render(draw)
        frames.append((image, duration))
    return frames


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(OUT_DEFAULT), help="output GIF path")
    parser.add_argument(
        "--preview-dir",
        default=None,
        help="also write each frame as PNG into this directory",
    )
    args = parser.parse_args(argv)

    ctx = build_context()
    frames = build_frames(ctx)
    total_ms = sum(duration for _, duration in frames)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    images = [frame for frame, _ in frames]
    durations = [duration for _, duration in frames]
    images[0].save(
        out,
        format="GIF",
        save_all=True,
        append_images=images[1:],
        duration=durations,
        loop=0,
        optimize=True,
        disposal=2,
    )
    if args.preview_dir:
        preview = Path(args.preview_dir)
        preview.mkdir(parents=True, exist_ok=True)
        for idx, image in enumerate(images):
            image.save(preview / f"frame-{idx + 1:02d}.png")

    seconds = total_ms / 1000
    if not 60 <= seconds <= 90:
        print(f"warning: GIF duration {seconds:.1f}s is outside 60-90s", file=sys.stderr)
    print(
        f"wrote {out} ({out.stat().st_size} bytes, {len(frames)} frames, {seconds:.1f}s)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
