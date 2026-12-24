"""Security hardening regression tests: environment, bounds, symlinks, URLs."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from cairn import codeintel, memory, providers, telemetry
from cairn.cli import main
from cairn.codeintel import GitError
from cairn.guardrails import PermissionDenied, Policy
from cairn.output import IncidentReport
from cairn.providers import OpenAICompatibleProvider, ProviderError
from cairn.tools import ALL_SPECS, build_registry
from cairn.types import ToolCall
from cairn.verify import verify_report

SHA = "abcdef1234567890abcdef1234567890abcdef12"
OTHER = "1234567890abcdef1234567890abcdef12345678"


def _symlink_or_skip(target: Path, link: Path) -> None:
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError) as exc:  # pragma: no cover - host policy
        pytest.skip(f"symlinks unavailable on this host: {exc}")


def _report(**overrides) -> IncidentReport:
    data = {
        "severity": "SEV2",
        "summary": "Ingest halted because writes to /data failed at 02:16.",
        "root_cause": "The data volume filled up and writes failed.",
        "confidence": 0.8,
        "evidence": [
            {
                "source": "query_logs",
                "detail": "segment write failed",
                "quote": "no space left on device",
            }
        ],
        "suggested_fix": "Clear old logs and verify rotation.",
        "causal_change": None,
        "past_context": None,
    }
    data.update(overrides)
    return IncidentReport.model_validate(data)


# --------------------------------------------------------------------------- #
# Code intelligence / git environment
# --------------------------------------------------------------------------- #


def test_git_env_is_scrubbed_of_inherited_knobs(monkeypatch) -> None:
    monkeypatch.setenv("GIT_DIR", "/tmp/evil")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/tmp/evil-config")
    monkeypatch.setenv("GIT_SSH_COMMAND", "evil")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret-value")
    env = codeintel._git_env()
    assert "GIT_DIR" not in env
    assert "GIT_SSH_COMMAND" not in env
    assert "ANTHROPIC_API_KEY" not in env
    assert env["GIT_CONFIG_GLOBAL"] == os.devnull
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_LITERAL_PATHSPECS"] == "1"


def test_git_commands_ignore_hostile_git_env(
    repo_root: Path, repo_shas: dict[str, str], monkeypatch
) -> None:
    monkeypatch.setenv("GIT_DIR", "/definitely/not/here")
    out = codeintel.recent_changes(repo_root, limit=10)
    assert repo_shas["bad_deploy"] in out


def test_run_git_output_is_capped(repo_root: Path) -> None:
    stdout, _, _, truncated = codeintel._run_git(
        repo_root, "log", "--format=%H %s", max_output=64
    )
    assert truncated is True
    assert len(stdout.encode("utf-8")) <= 64


def test_codeintel_rejects_oversize_file_at_commit(
    repo_root: Path, repo_shas: dict[str, str], monkeypatch
) -> None:
    monkeypatch.setattr(codeintel, "MAX_FILE_AT_COMMIT", 10)
    with pytest.raises(GitError, match="refusing to read"):
        codeintel.read_at_commit(repo_root, repo_shas["bad_deploy"], "src/payments/client.py")


def test_codeintel_rejects_bad_paths_and_patterns(repo_root: Path) -> None:
    for bad in ("../etc/passwd", "/etc/passwd", "", "a\x00b"):
        with pytest.raises(GitError):
            codeintel.search_code(repo_root, "def", path=bad)
    if os.name == "nt":
        with pytest.raises(GitError):
            codeintel.search_code(repo_root, "def", path="C:outside")
    with pytest.raises(GitError, match="too long"):
        codeintel.search_code(repo_root, "a" * (codeintel.MAX_SEARCH_PATTERN + 1))
    with pytest.raises(GitError, match="hex SHA"):
        codeintel.show_change(repo_root, "not-a-sha")


# --------------------------------------------------------------------------- #
# Guardrails, read_file and run_cmd
# --------------------------------------------------------------------------- #


def test_command_policy_bounds_argv(repo_root: Path) -> None:
    policy = Policy(
        allowed_tools=frozenset({"run_cmd"}),
        allow_run_cmd=True,
        sandbox_root=repo_root,
    )
    with pytest.raises(PermissionDenied):
        policy.check_command(["ls"] * 33)
    with pytest.raises(PermissionDenied):
        policy.check_command(["ls", "bad\x00arg"])
    with pytest.raises(PermissionDenied):
        policy.check_command(["ls", "x" * 501])
    with pytest.raises(PermissionDenied):
        policy.check_command(["ls", 123])  # type: ignore[list-item]


def test_resolve_path_rejects_nul(policy: Policy) -> None:
    with pytest.raises(PermissionDenied):
        policy.resolve_path("src/payments/client.py\x00.png")


def test_read_file_is_bounded(policy: Policy, repo_root: Path) -> None:
    reg = build_registry(policy)
    target = repo_root / "big.txt"
    target.write_bytes(b"a" * (512 * 1024 + 100))
    out = reg.dispatch(ToolCall("c1", "read_file", {"path": "big.txt"}))
    assert out.ok is True
    assert len(out.content) <= 512 * 1024 + 200
    assert "truncated" in out.content

    denied = reg.dispatch(ToolCall("c2", "read_file", {"path": "src"}))
    assert denied.ok is False
    assert denied.error == "permission_denied"


def test_run_cmd_uses_scrubbed_env_and_sandbox_cwd(
    repo_root: Path, monkeypatch
) -> None:
    monkeypatch.setenv("CAIRN_TEST_SECRET", "do-not-leak")
    exe = sys.executable
    policy = Policy(
        allowed_tools=frozenset({"run_cmd"}),
        allow_run_cmd=True,
        sandbox_root=repo_root,
        cmd_allowlist=frozenset({exe}),
    )
    reg = build_registry(policy)
    code = (
        "import os; print(os.getcwd().replace(chr(92), '/')); "
        "print(os.environ.get('CAIRN_TEST_SECRET', 'MISSING'))"
    )
    out = reg.dispatch(ToolCall("c1", "run_cmd", {"argv": [exe, "-c", code]}))
    assert out.ok is True, out.content
    lines = out.content.splitlines()
    assert lines[0].lower().endswith(str(repo_root.resolve()).replace("\\", "/").lower())
    assert "MISSING" in out.content
    assert "do-not-leak" not in out.content


def test_policy_does_not_advertise_dangerous_tool_by_default(policy: Policy) -> None:
    reg = build_registry(policy)
    assert ALL_SPECS["run_cmd"].dangerous is True
    assert "run_cmd" not in {spec.name for spec in reg.specs()}


# --------------------------------------------------------------------------- #
# Providers: URL policy, redirects, cassette validation
# --------------------------------------------------------------------------- #


def test_provider_url_policy(monkeypatch) -> None:
    monkeypatch.delenv("CAIRN_ALLOW_INSECURE_HTTP", raising=False)
    for bad in (
        "http://example.com/v1",
        "https://user:pass@example.com/v1",
        "https://example.com/v1?key=1",
        "https://example.com/v1#frag",
        "ftp://example.com/v1",
        "http://[::1",
        "https://example.com/v1\nX: y",
        "",
    ):
        with pytest.raises(ProviderError):
            OpenAICompatibleProvider(bad, "model")
    OpenAICompatibleProvider("http://127.0.0.1:11434/v1", "model")
    OpenAICompatibleProvider("http://localhost:11434/v1", "model")
    OpenAICompatibleProvider("https://api.example.com/v1", "model")

    monkeypatch.setenv("CAIRN_ALLOW_INSECURE_HTTP", "1")
    OpenAICompatibleProvider("http://192.168.1.5:8000/v1", "model")


def test_provider_refuses_redirects() -> None:
    req = SimpleNamespace(full_url="https://api.example.com/v1/chat/completions")
    handler = providers._NoRedirect()
    with pytest.raises(ProviderError, match="redirect"):
        handler.redirect_request(req, None, 302, "Found", {}, "https://evil.example")


def test_cassette_validation_rejects_malformed_shapes(tmp_path: Path, monkeypatch) -> None:
    good = {"responses": [{"message": {"role": "assistant", "content": "ok"}}]}
    path = tmp_path / "c.json"
    path.write_text(json.dumps(good), encoding="utf-8")
    assert providers.MockProvider.from_cassette(path) is not None

    for bad in (
        {"responses": "nope"},
        {"responses": [{"message": {"role": "assistant", "content": 123}}]},
        {"responses": [{"message": {"role": "assistant", "tool_calls": "x"}}]},
        {"responses": [{"message": {"role": "assistant"}, "usage": {"input_tokens": "x"}}]},
    ):
        path.write_text(json.dumps(bad), encoding="utf-8")
        with pytest.raises(ValueError, match="invalid cassette"):
            providers.MockProvider.from_cassette(path)

    monkeypatch.setattr(providers, "MAX_CASSETTE_BYTES", 5)
    path.write_text(json.dumps(good), encoding="utf-8")
    with pytest.raises(ValueError, match="larger than"):
        providers.MockProvider.from_cassette(path)


# --------------------------------------------------------------------------- #
# Verifier hardening
# --------------------------------------------------------------------------- #


def test_quote_needs_verifiable_content() -> None:
    report = _report(
        evidence=[{"source": "query_logs", "detail": "noise", "quote": "----"}]
    )
    errors = verify_report(report, {"query_logs": ["----"]})
    assert any("no verifiable content" in e for e in errors)


def test_evidence_ref_must_appear_in_tool_output() -> None:
    outputs = {"show_change": [f"commit {SHA}\n+LOG_DIR = '/data/logs'"]}
    report = _report(
        evidence=[
            {
                "source": "show_change",
                "detail": "LOG_DIR changed",
                "quote": "+LOG_DIR = '/data/logs'",
                "ref": "src/other.py:99",
            }
        ]
    )
    errors = verify_report(report, outputs)
    assert any("does not appear" in e and "ref" in e for e in errors)


def test_commit_prefix_cannot_match_mid_sha_and_symbol_needs_boundary() -> None:
    report = _report(
        evidence=[
            {
                "source": "recent_changes",
                "detail": "commit",
                "quote": SHA[:7],
            }
        ],
        causal_change={
            "commit": SHA,
            "path": "src/ingest/config.py",
            "symbol": "LOG_DIR",
        },
    )
    outputs = {
        "recent_changes": [f"commit f{SHA} Move logs\n  src/ingest/config.py\n+LOG_DIR_EXTRA = 1"]
    }
    errors = verify_report(report, outputs)
    assert any("no code tool result contains" in e for e in errors)

    outputs_ok = {
        "recent_changes": [
            f"commit {SHA} Move logs\n  src/ingest/config.py\n+LOG_DIR_EXTRA = 1"
        ]
    }
    errors = verify_report(report, outputs_ok)
    assert any("causal_change.symbol" in e for e in errors)


def test_full_sha_in_root_cause_must_match_causal_change() -> None:
    outputs = {
        "recent_changes": [f"commit {SHA} Move logs\n  src/ingest/config.py"],
        "query_logs": ["no space left on device"],
    }
    report = _report(
        root_cause=f"Introduced in {OTHER} which filled the volume.",
        evidence=[
            {"source": "query_logs", "detail": "write failed", "quote": "no space left on device"},
            {"source": "recent_changes", "detail": "commit", "quote": SHA[:7]},
        ],
        causal_change={"commit": SHA, "path": "src/ingest/config.py"},
    )
    errors = verify_report(report, outputs)
    assert any("root_cause references commit" in e for e in errors)


def test_schema_bounds_reject_oversized_quote() -> None:
    with pytest.raises(ValueError):
        _report(
            evidence=[
                {"source": "query_logs", "detail": "huge", "quote": "x" * 5000}
            ]
        )


# --------------------------------------------------------------------------- #
# Memory and telemetry file safety
# --------------------------------------------------------------------------- #


def test_memory_skips_oversized_notes(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "INC-001.md").write_text("small grounded note", encoding="utf-8")
    monkeypatch.setattr(memory, "MAX_NOTE_BYTES", 10)
    assert memory.load_entries(tmp_path) == []


def test_memory_rejects_oversized_approver_and_resolution(tmp_path: Path, monkeypatch) -> None:
    report = _report()
    with pytest.raises(memory.ApprovalRequiredError):
        memory.write_incident(report, approved_by="a" * 201, incidents_dir=tmp_path)
    with pytest.raises(memory.MemoryError):
        memory.write_incident(
            report, approved_by="alice", incidents_dir=tmp_path, resolution="r" * 2001
        )


def test_memory_skips_symlink_notes_and_refuses_symlink_index(tmp_path: Path) -> None:
    memory_dir = tmp_path / "incidents"
    memory_dir.mkdir()
    outside = tmp_path / "outside.md"
    outside.write_text("outside secret", encoding="utf-8")
    (memory_dir / "INC-001.md").write_text("real note", encoding="utf-8")
    _symlink_or_skip(outside, memory_dir / "INC-002.md")

    entries = memory.load_entries(memory_dir)
    assert [entry.name for entry in entries] == ["INC-001.md"]

    target = tmp_path / "index-target.jsonl"
    target.write_text("keep", encoding="utf-8")
    _symlink_or_skip(target, memory_dir / "index.jsonl")
    with pytest.raises(memory.MemoryError, match="refusing to write"):
        memory.refresh_index(memory_dir)
    assert target.read_text(encoding="utf-8") == "keep"


def test_telemetry_bounds_and_symlink_containment(
    tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path / "telemetry"
    root.mkdir()
    (root / "logs.txt").write_text("safe line\n", encoding="utf-8")
    outside = tmp_path / "secret.log"
    outside.write_text("SECRET_TOKEN\n", encoding="utf-8")
    _symlink_or_skip(outside, root / "leak.log")

    state = telemetry.FilesSource(root).state()
    assert state.logs == ("safe line",)

    monkeypatch.setattr(telemetry, "MAX_FILE_BYTES", 5)
    assert telemetry.FilesSource(root).state().logs == ()


# --------------------------------------------------------------------------- #
# CLI input bounds
# --------------------------------------------------------------------------- #


def test_cli_rejects_oversized_alert(capsys) -> None:
    code = main(["triage", "x" * 8001])
    assert code == 2
    assert "too long" in capsys.readouterr().err
