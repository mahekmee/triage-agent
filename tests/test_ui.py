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
    assert showcase["grounded"] is True
    assert showcase["steps"] == 6
    assert showcase["tool_calls"] == 5
    assert len(showcase["evidence_checks"]) == 3
    assert all(ev["verified"] and ev["excerpt"] for ev in showcase["evidence_checks"])
    assert showcase["planted_commit"] == showcase["report"]["causal_change"]["commit"]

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
    assert totals["cases"] == 3
    assert totals["passed"] == 3
    assert totals["memory_ok"] == 3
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


def test_ui_contains_no_third_party_references() -> None:
    for name in ("index.html", "styles.css", "app.js", "verifier.js", "data.js"):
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
        "landscape",
        "landscape-proof",
        "landscape-head",
        "landscape-body",
        "landscape-note",
        "landscape-peers",
        "memory-approved",
        "security",
    ):
        assert section in ids


def test_ui_scripts_avoid_html_injection_sinks() -> None:
    for name in ("app.js", "verifier.js"):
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
    for name in ("data.js", "verifier.js", "app.js"):
        result = subprocess.run(
            [node, "--check", str(UI / name)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
