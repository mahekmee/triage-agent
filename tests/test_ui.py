"""Static UI tests: generated data freshness, security posture, verifier parity."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from cairn.output import IncidentReport
from cairn.verify import verify_report

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "ui"
DATA_JS = UI / "data.js"
PRESET_IDS = [
    "grounded",
    "tampered_quote",
    "fabricated_commit",
    "phantom_symbol",
    "false_memory",
]


def _load_data() -> dict:
    raw = DATA_JS.read_text(encoding="utf-8")
    marker = "window.CAIRN_DATA = "
    start = raw.index(marker) + len(marker)
    payload = raw[start:].strip()
    assert payload.endswith(";")
    return json.loads(payload[:-1])


def _node() -> str:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    return node


def test_ui_data_matches_generator() -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "build_ui_data.py"), "--check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stderr + result.stdout


def test_ui_data_invariants() -> None:
    data = _load_data()
    showcase = data["showcase"]
    assert showcase["status"] == "ok"
    assert showcase["case"] == "ci_test_failure"
    assert showcase["grounded"] is True
    assert showcase["steps"] == 6
    assert showcase["tool_calls"] == 5
    assert len(showcase["evidence_checks"]) == 4
    assert all(ev["verified"] and ev["excerpt"] for ev in showcase["evidence_checks"])
    assert showcase["planted_commit"] == showcase["report"]["causal_change"]["commit"]
    assert showcase["report"]["causal_change"]["path"] == "src/ingest/config.py"
    assert showcase["report"]["causal_change"]["symbol"] == "LOG_DIR"
    assert showcase["report"]["past_context"] is None
    assert len(showcase["report"]["uncertainties"]) == 2
    assert any(ev["source"] == "query_logs" for ev in showcase["evidence_checks"])
    assert any(ev["source"] == "show_change" for ev in showcase["evidence_checks"])
    assert any(ev["source"] == "read_file" for ev in showcase["evidence_checks"])

    presets = data["verifier"]["presets"]
    assert [preset["id"] for preset in presets] == PRESET_IDS
    grounded = presets[0]
    assert grounded["expected_ok"] is True
    assert grounded["expected_errors"] == []
    for preset in presets[1:]:
        assert preset["expected_ok"] is False
        assert preset["expected_errors"]

    approved = data["memory"]["approved"]
    assert approved["approved_by"] == "alice"
    assert approved["revalidation"]["ok"] is True
    assert len(approved["report_sha256"]) == 64
    assert approved["index_rows"] == 1
    assert data["memory"]["stale_demo"]["revalidation"]["ok"] is False
    assert "<demo-repo>" in data["memory"]["stale_demo"]["revalidation"]["note"]
    assert data["memory"]["retrieved_prior"]

    totals = data["benchmark"]["totals"]
    assert totals["cases"] == 4
    assert totals["passed"] == 4
    assert totals["memory_ok"] == 4
    assert "deterministic scripted" in data["benchmark"]["honesty_note"]


def test_ui_landscape_benchmark_matches_proof() -> None:
    data = _load_data()
    landscape = data["landscape"]
    assert landscape["reviewed"] == "2026-12-24"
    assert "not a hands-on test" in landscape["disclosure"]
    assert "read-only" in landscape["disclosure"]

    columns = [col["id"] for col in landscape["columns"]]
    assert columns == ["saas", "oss", "cairn"]
    assert len(landscape["peers"]) >= 5
    for peer in landscape["peers"]:
        for field in ("name", "kind", "public_claim", "left_open", "source"):
            assert peer[field].strip()

    allowed = {"yes", "partial", "no", "not claimed"}
    assert len(landscape["matrix"]) >= 5
    for row in landscape["matrix"]:
        assert row["capability"].strip()
        for col in columns:
            assert row[col] in allowed
            assert row[col + "_note"].strip()
    assert any(row["cairn"] == "no" for row in landscape["matrix"])

    proof = landscape["proof"]
    presets = data["verifier"]["presets"]
    assert proof["verifier_presets"] == len(presets) == 5
    assert proof["verifier_grounded"] == sum(1 for p in presets if p["expected_ok"])
    assert proof["verifier_accepted"] == proof["verifier_grounded"]
    assert proof["verifier_tampered"] == sum(
        1 for p in presets if not p["expected_ok"]
    )
    assert proof["verifier_rejected"] == proof["verifier_tampered"]
    assert proof["verifier_errors"] == sum(
        len(p["expected_errors"]) for p in presets
    )
    totals = data["benchmark"]["totals"]
    assert proof["replay_passed"] == totals["passed"]
    assert proof["replay_cases"] == totals["cases"]
    assert proof["memory_revalidated"] == 1
    assert proof["memory_stale_rejected"] == 1


def test_generated_presets_match_python_verifier() -> None:
    data = _load_data()
    outputs = data["verifier"]["tool_outputs"]
    known = tuple(data["verifier"]["known_memories"])
    for preset in data["verifier"]["presets"]:
        report = IncidentReport.model_validate(preset["report"])
        assert verify_report(report, outputs, known) == preset["expected_errors"]


def test_generated_data_contains_no_temp_paths() -> None:
    raw = DATA_JS.read_text(encoding="utf-8")
    assert "cairn-ui-" not in raw
    assert "<demo-repo>" in raw


def test_ui_html_is_self_contained_and_locked_down() -> None:
    html = (UI / "index.html").read_text(encoding="utf-8")
    csp = re.search(
        r'<meta http-equiv="Content-Security-Policy" content="([^"]+)"', html
    )
    assert csp
    policy = csp.group(1)
    for directive in (
        "default-src 'none'",
        "script-src 'self'",
        "style-src 'self'",
        "connect-src 'none'",
        "base-uri 'none'",
        "form-action 'none'",
    ):
        assert directive in policy

    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html, re.I)
    assert not re.search(r"\son[a-z]+\s*=", html, re.I)
    assert not re.search(r"\sstyle\s*=", html, re.I)
    assert "javascript:" not in html.lower()
    assert "http://" not in html

    srcs = re.findall(r'\ssrc="([^"]+)"', html)
    assert srcs
    for src in srcs:
        assert not re.match(r"https?://", src)
        assert (UI / src).is_file(), f"missing UI asset: {src}"

    links = re.findall(r'<link[^>]+href="([^"]+)"', html)
    assert links
    for link in links:
        assert not re.match(r"https?://", link)
        assert (UI / link).is_file(), f"missing linked asset: {link}"

    scripts = re.findall(r'<script[^>]+src="([^"]+)"', html)
    assert scripts == ["data.js", "verifier.js", "app.js"]

    for asset in ("styles.css", "app.js", "verifier.js"):
        text = (UI / asset).read_text(encoding="utf-8")
        assert not re.search(r"https?://", text), f"{asset} references a URL"
        assert "@import" not in text


def _gif_timing(path: Path) -> tuple[int, int, int, int]:
    """Return (width, height, frame count, total duration ms) from a GIF."""
    import struct

    raw = path.read_bytes()
    assert raw[:6] in (b"GIF87a", b"GIF89a")
    width, height = struct.unpack("<HH", raw[6:10])
    delays = [
        struct.unpack("<H", raw[pos + 4 : pos + 6])[0] * 10
        for pos in range(len(raw) - 7)
        if raw[pos : pos + 3] == b"\x21\xf9\x04"
    ]
    return width, height, len(delays), sum(delays)


def test_ui_homepage_answers_positioning_in_five_seconds() -> None:
    html = (UI / "index.html").read_text(encoding="utf-8")
    assert "AI-powered CI failure investigator" in html
    assert html.count('class="hero-answer"') == 3
    assert '<dl class="hero-answers"' in html
    for question, answer in (
        ("What is it?", "An AI-powered CI failure investigator."),
        ("Who is it for?", "Developers and platform engineers using GitHub Actions."),
        ("Why is it different?", "It verifies the evidence behind its conclusions."),
    ):
        assert f"<dt>{question}</dt>" in html
        assert f"<dd>{answer}</dd>" in html

    meta = re.search(r'<meta name="description" content="([^"]+)"', html)
    assert meta and "GitHub Actions" in meta.group(1)
    assert "verifies the evidence" in meta.group(1)
    assert "<title>Cairn — AI-powered CI failure investigator</title>" in html

    hero = html[html.index('class="hero container"') : html.index('id="journey"')]
    assert "CI failed." in hero
    assert "Here's why, with proof." in hero
    assert html.index('id="top"') < html.index('id="journey"') < html.index('id="home-benchmark"')


def test_ui_journey_and_demo_media_are_present_and_truthful() -> None:
    html = (UI / "index.html").read_text(encoding="utf-8")
    assert html.count('class="card journey-step') == 4
    for needle in (
        "A GitHub workflow fails",
        "Cairn collects context",
        "Job logs",
        "Recent commits",
        "Changed files",
        "Relevant test output",
        "Cairn investigates",
        "Identifies the likely failure cause",
        "Correlates code changes",
        "Checks alternative explanations",
        "Validates evidence",
        "Engineer receives a report",
        "Evidence verified",
        "What remains uncertain",
    ):
        assert needle in html, needle

    assert 'src="assets/cairn-demo.gif"' in html
    assert 'width="960" height="600"' in html
    assert "deterministic offline replay" in html
    assert "synthetic failed-workflow sample" in html
    assert "not a live-model recording" in html
    gif = UI / "assets" / "cairn-demo.gif"
    assert gif.is_file()
    width, height, frames, total_ms = _gif_timing(gif)
    assert (width, height) == (960, 600)
    assert frames >= 12
    assert 60_000 <= total_ms <= 90_000
    assert gif.stat().st_size < 2_000_000


def test_ui_hero_terminal_and_showcase_wire_both_views() -> None:
    app = (UI / "app.js").read_text(encoding="utf-8")
    assert app.count("function setupShowcase(") == 1
    assert app.count("function setupHeroTerminal(") == 1
    init = app[app.index("function init()") :]
    assert init.count("setupHeroTerminal();") == 1
    assert init.count("setupShowcase();") == 1

    terminal_start = app.index("function setupHeroTerminal()")
    evidence_marker = "/* ------------------------------------------------------------- evidence */"
    terminal = app[terminal_start : app.index(evidence_marker)]
    assert '["cairn demo", "t-cmd"]' in terminal
    assert "read-only tool" in terminal
    assert "uncertainties" in terminal
    assert "past_context" in terminal
    assert "3 read-only tools" not in terminal
    assert "showcase.steps" in terminal

    showcase = app[app.index("function showcaseViews()") : app.index("function setupShowcase()")]
    assert "past_context" in showcase
    assert "ci_test_failure" in showcase
    assert "cairn demo" in showcase
    assert "disk_full" not in showcase


def test_ui_contains_no_third_party_references() -> None:
    for name in (
        "index.html",
        "privacy.html",
        "styles.css",
        "app.js",
        "verifier.js",
        "privacy.js",
        "data.js",
    ):
        text = (UI / name).read_text(encoding="utf-8").lower()
        for needle in ("usejog", "forerunner", "reference audit"):
            assert needle not in text, f"{name} references {needle}"


def test_app_script_uses_existing_ids() -> None:
    html = (UI / "index.html").read_text(encoding="utf-8")
    ids = set(re.findall(r'\bid="([^"]+)"', html))
    app = (UI / "app.js").read_text(encoding="utf-8")
    used = set(re.findall(r'byId\("([^"]+)"\)', app))
    assert used
    assert used <= ids, f"app.js references missing ids: {sorted(used - ids)}"
    for section in (
        "hero-terminal",
        "verifier",
        "preset-list",
        "verdict",
        "benchmark",
        "scorecard-body",
        "home-benchmark",
        "home-benchmark-reviewed",
        "home-benchmark-proof",
        "home-benchmark-reel",
        "home-benchmark-peers",
        "home-benchmark-gap",
        "home-benchmark-note",
        "landscape",
        "landscape-proof",
        "landscape-head",
        "landscape-body",
        "landscape-note",
        "landscape-peers",
        "memory-approved",
        "security",
        "faq-list",
        "flow-connectors",
        "toast",
        "stack-marquee",
        "stack-marquee-row-a",
        "stack-marquee-row-b",
        "bench-rows",
        "bench-summary",
        "bench-cap-key",
        "bench-footnote",
        "showcase-code",
        "showcase-file",
        "showcase-status",
    ):
        assert section in ids


def test_ui_privacy_page_is_self_contained_and_locked_down() -> None:
    html = (UI / "privacy.html").read_text(encoding="utf-8")
    assert (UI / "privacy.js").is_file()
    csp = re.search(
        r'<meta http-equiv="Content-Security-Policy" content="([^"]+)"', html
    )
    assert csp
    policy = csp.group(1)
    for directive in (
        "default-src 'none'",
        "script-src 'self'",
        "style-src 'self'",
        "img-src 'self'",
        "font-src 'self'",
        "connect-src 'none'",
        "base-uri 'none'",
        "form-action 'none'",
    ):
        assert directive in policy

    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html, re.I)
    assert not re.search(r"\son[a-z]+\s*=", html, re.I)
    assert not re.search(r"\sstyle\s*=", html, re.I)
    assert "javascript:" not in html.lower()
    assert "http://" not in html

    for src in re.findall(r'\ssrc="([^"]+)"', html):
        assert not re.match(r"https?://", src)
        assert (UI / src).is_file(), f"missing UI asset: {src}"
    for link in re.findall(r'<link[^>]+href="([^"]+)"', html):
        assert not re.match(r"https?://", link)
        assert (UI / link).is_file(), f"missing linked asset: {link}"

    assert re.findall(r'<script[^>]+src="([^"]+)"', html) == ["privacy.js"]
    assert 'href="index.html"' in html
    js = (UI / "privacy.js").read_text(encoding="utf-8")
    assert not re.search(r"https?://", js)
    assert "@import" not in js

    for name in ("app.js", "verifier.js", "privacy.js"):
        source = (UI / name).read_text(encoding="utf-8")
        for api in (
            "fetch(",
            "XMLHttpRequest",
            "WebSocket",
            "sendBeacon",
            "localStorage",
            "sessionStorage",
            "document.cookie",
        ):
            assert api not in source, f"{name} uses {api}"


def test_ui_privacy_page_covers_privacy_and_security() -> None:
    html = (UI / "privacy.html").read_text(encoding="utf-8")
    for anchor in (
        "privacy-summary",
        "privacy-site",
        "privacy-data",
        "security-model",
        "non-goals",
        "report-vulnerability",
    ):
        assert f'id="{anchor}"' in html
    for needle in (
        "No cookies, no",
        "no analytics",
        "connect-src 'none'",
        "CAIRN_PROVIDER",
        "CAIRN_BASE_URL",
        "CAIRN_ALLOWED_TOOLS",
        "CAIRN_ALLOW_RUN_CMD",
        "Prompt-injection posture",
        "Not prompt-injection-proof",
        "security/advisories/new",
        "SECURITY.md",
        "src/cairn/verify.py",
    ):
        assert needle in html

    index = (UI / "index.html").read_text(encoding="utf-8")
    assert index.count('href="privacy.html"') >= 3
    assert 'href="#home-benchmark"' in index


def test_ui_index_new_sections_and_presentation_hooks() -> None:
    html = (UI / "index.html").read_text(encoding="utf-8")
    app = (UI / "app.js").read_text(encoding="utf-8")
    styles = (UI / "styles.css").read_text(encoding="utf-8")

    assert html.index('class="stats-strip"') < html.index('id="stack"') < html.index('id="why"')
    assert (
        html.index('id="landscape"')
        < html.index('id="bench-rows"')
        < html.index('id="landscape-proof"')
    )
    assert html.index('id="faq"') < html.index('id="showcase"') < html.index('id="adopt"')
    for needle in ("showcase-tab", "showcase-panel", "closing-contours", "bench-rows"):
        assert needle in html

    assert "setupStackMarquee" in app and "setupBenchChart" in app and "setupShowcase" in app
    assert "setupHeroTerminal" in app and "cairn demo" in app
    assert "STACK_ROWS" in app and "landscape.matrix" in app
    assert "stack-marquee-toggle" not in html
    assert "marquee-toggle" not in html
    assert "marquee-toggle" not in app
    assert "marquee-toggle" not in styles
    assert "is-paused" not in app
    assert ".stack-marquee.is-paused" not in styles
    assert "@keyframes stack-marquee-scroll" in styles
    assert "min-width: 100vw" in styles
    assert "min-width: 0" in styles
    assert "@keyframes code-line-in" in styles
    assert "@keyframes contours-drift" in styles
    assert ".bench-bar" in styles and ".stack-mark" in styles
    for needle in (
        ".hero-answers",
        ".hero-answer",
        ".journey-grid",
        ".journey-step",
        ".demo-figure",
    ):
        assert needle in styles

    reduce = styles[styles.index("@media (prefers-reduced-motion: reduce)") :]
    for needle in (
        ".stack-marquee-dup",
        ".stack-marquee-track",
        ".showcase-bg",
        ".code-caret",
        ".bench-row .seg",
    ):
        assert needle in reduce, f"reduced-motion block missing {needle}"


def test_ui_scripts_avoid_html_injection_sinks() -> None:
    for name in ("app.js", "verifier.js", "privacy.js"):
        source = (UI / name).read_text(encoding="utf-8")
        for sink in (
            "innerHTML",
            "outerHTML",
            "insertAdjacentHTML",
            "document.write",
            "eval(",
            "new Function",
            "createContextualFragment",
        ):
            assert sink not in source, f"{name} uses {sink}"


def test_browser_verifier_matches_generated_presets() -> None:
    node = _node()
    script = r"""
const fs = require("fs");
const vm = require("vm");
const verifier = require("./ui/verifier.js");
const sandbox = { window: {} };
vm.runInNewContext(fs.readFileSync("./ui/data.js", "utf8"), sandbox);
const data = sandbox.window.CAIRN_DATA;
const ids = [];
for (const preset of data.verifier.presets) {
  const got = verifier.verifyReport(
    preset.report,
    data.verifier.tool_outputs,
    data.verifier.known_memories
  );
  if (JSON.stringify(got) !== JSON.stringify(preset.expected_errors)) {
    console.error(preset.id + " mismatch", got, preset.expected_errors);
    process.exit(1);
  }
  ids.push(preset.id);
}
console.log(JSON.stringify(ids));
"""
    result = subprocess.run(
        [node, "-e", script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    assert json.loads(result.stdout.strip()) == PRESET_IDS


def test_ui_scripts_parse_with_node() -> None:
    node = _node()
    for name in ("data.js", "verifier.js", "app.js", "privacy.js"):
        result = subprocess.run(
            [node, "--check", str(UI / name)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr


def test_ui_home_benchmark_hooks_and_position() -> None:
    html = (UI / "index.html").read_text(encoding="utf-8")
    app = (UI / "app.js").read_text(encoding="utf-8")
    landscape = _load_data()["landscape"]

    assert html.index('id="top"') < html.index('id="home-benchmark"')
    assert html.index('id="home-benchmark"') < html.index('class="stats-strip"')
    assert html.index('class="stats-strip"') < html.index('id="why"')
    assert 'href="#home-benchmark"' in html
    assert 'href="#landscape"' in html
    assert 'id="home-benchmark-proof" data-shimmer' in html

    for field in (
        "home-benchmark-proof",
        "home-benchmark-reel",
        "home-benchmark-peers",
        "home-benchmark-gap",
        "home-benchmark-note",
        "home-benchmark-reviewed",
    ):
        assert f'byId("{field}")' in app

    # The home section reads all of its facts from the generated landscape data.
    assert "data.landscape" in app
    assert "landscape.proof" in app
    assert "landscape.peers" in app
    assert "landscape.matrix" in app
    assert "landscape.disclosure" in app
    assert "landscape.reviewed" in app
    assert landscape["reviewed"]
    assert len(landscape["peers"]) == 6
    assert all(row["capability"] for row in landscape["matrix"] if row["cairn"] == "no")
    assert any(row["cairn"] == "no" for row in landscape["matrix"])
    for key in (
        "verifier_accepted",
        "verifier_grounded",
        "verifier_rejected",
        "verifier_tampered",
        "verifier_errors",
        "replay_passed",
        "replay_cases",
        "memory_revalidated",
        "memory_stale_rejected",
    ):
        assert isinstance(landscape["proof"][key], int)


def test_ui_faq_accordion_is_accessible_without_native_details() -> None:
    html = (UI / "index.html").read_text(encoding="utf-8")
    assert "<details" not in html
    assert "<summary" not in html

    buttons = re.findall(
        r'<button[^>]*class="faq-toggle"[^>]*id="([^"]+)"[^>]*'
        r'aria-expanded="(true|false)"[^>]*aria-controls="([^"]+)"[^>]*>',
        html,
    )
    assert len(buttons) == 6
    panels = dict(
        re.findall(
            r'<div class="faq-panel" id="([^"]+)" role="region" '
            r'aria-labelledby="([^"]+)">',
            html,
        )
    )
    assert len(panels) == 6
    for index, (button_id, expanded, panel_id) in enumerate(buttons):
        assert button_id == f"faq-toggle-{index + 1}"
        assert panel_id == f"faq-panel-{index + 1}"
        assert panel_id in panels
        assert panels[panel_id] == button_id
        assert expanded == ("true" if index == 0 else "false")
    assert html.count('class="faq-item is-open"') == 1
    assert 'id="faq-panel-1" role="region" aria-labelledby="faq-toggle-1"' in html

    styles = (UI / "styles.css").read_text(encoding="utf-8")
    assert ".faq-panel {" in styles
    assert "grid-template-rows: 0fr" in styles
    assert "grid-template-rows: 1fr" in styles
    assert ".faq-panel-inner" in styles
    assert "overflow: hidden" in styles


def test_ui_motion_hooks_keep_monochrome_reduced_motion_fallbacks() -> None:
    html = (UI / "index.html").read_text(encoding="utf-8")
    app = (UI / "app.js").read_text(encoding="utf-8")
    styles = (UI / "styles.css").read_text(encoding="utf-8")

    assert re.search(
        r'<div class="flow-wrap"[^>]*>\s*'
        r'<svg class="flow-connectors" id="flow-connectors" '
        r'aria-hidden="true" focusable="false"></svg>\s*<ol class="flow"',
        html,
    )
    assert 'document.createElementNS(svg.namespaceURI, "path")' in app
    assert 'setAttribute("pathLength", "1")' in app
    assert "ResizeObserver" in app
    assert "IntersectionObserver" in app
    assert "prefers-reduced-motion: reduce" in app
    assert "setupHomeBenchmark" in app and "setupFaq" in app
    assert "setupReveal" in app and "setupShimmer" in app
    assert "setupProofReels" in app and "setupCountUps" in app
    assert "setupFlowConnectors" in app

    # Animations stay within the monochrome palette and pause when out of view.
    assert "animation-play-state: paused" in styles
    assert "@keyframes proof-reel-scroll" in styles
    assert "@keyframes card-shimmer" in styles
    assert "stroke-dashoffset: 0.25s" not in styles
    assert "transition: stroke-dashoffset 0.25s cubic-bezier(0.3, 0.7, 0.2, 1)" in styles
    assert "opacity 0.18s ease-out" in styles
    assert "transition: grid-template-rows" in styles
    assert "transition:\n    opacity 0.22s cubic-bezier(0.2, 0.8, 0.2, 1)" in styles
    assert ".toast.show" in styles
    assert ".score-totals[data-shimmer].in .total-card::after" in styles

    reduce = styles[styles.index("@media (prefers-reduced-motion: reduce)") :]
    for needle in (
        "animation: none !important",
        "transition: none !important",
        "opacity: 1 !important",
        "transform: none !important",
        "stroke-dashoffset: 0 !important",
        "width: auto",
        "flex-wrap: wrap",
        "display: none !important",
    ):
        assert needle in reduce, f"reduced-motion block missing {needle}"

    # No new external or third-party assets slipped into the page.
    assert "url(" not in styles
    assert "connect-src 'none'" in html
