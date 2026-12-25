"""Git-native code intelligence tests over the deterministic demo repo."""

from __future__ import annotations

from pathlib import Path

import pytest

from cairn import codeintel
from cairn.codeintel import GitError


def test_recent_changes_lists_planted_commits(repo_root: Path, repo_shas: dict[str, str]) -> None:
    out = codeintel.recent_changes(repo_root, limit=10)
    assert "Refactor payments client retry policy" in out
    assert "Use unbounded pending order scan" in out
    assert "Move ingest logs under the data volume" in out
    assert "src/payments/client.py" in out
    assert repo_shas["bad_deploy"] in out
    # author identity must not leak into incident evidence
    assert "Release Bot" not in out
    assert "release@demo.invalid" not in out


def test_recent_changes_filters_by_path_and_limit(repo_root: Path) -> None:
    only_payments = codeintel.recent_changes(repo_root, paths=["src/payments/client.py"], limit=5)
    assert "src/payments/client.py" in only_payments
    assert "src/orders/repository.py" not in only_payments
    # initial commit, telemetry commit, and the planted retry-policy change
    assert len([ln for ln in only_payments.splitlines() if ln.startswith("commit ")]) == 3
    assert "Initial ingest and checkout services" in only_payments

    one = codeintel.recent_changes(repo_root, limit=1)
    assert len([ln for ln in one.splitlines() if ln.startswith("commit ")]) == 1


def test_show_change_contains_diff_without_author(
    repo_root: Path, repo_shas: dict[str, str]
) -> None:
    out = codeintel.show_change(repo_root, repo_shas["bad_deploy"], "src/payments/client.py")
    assert f"commit {repo_shas['bad_deploy']}" in out
    assert "Subject: Refactor payments client retry policy" in out
    assert "+        return True  # retry until upstream recovers" in out
    assert "-        return attempts < self.max_retries" in out
    assert "Author:" not in out
    assert "Release Bot" not in out


def test_show_change_accepts_short_sha_and_rejects_bad_sha(
    repo_root: Path, repo_shas: dict[str, str]
) -> None:
    short = repo_shas["slow_query"][:7]
    out = codeintel.show_change(repo_root, short, "src/orders/repository.py")
    assert f"commit {repo_shas['slow_query']}" in out
    with pytest.raises(GitError):
        codeintel.show_change(repo_root, "HEAD; rm -rf /")
    with pytest.raises(GitError):
        codeintel.show_change(repo_root, "deadbeefdeadbeef")
    with pytest.raises(GitError):
        codeintel.show_change(repo_root, repo_shas["slow_query"], "../outside.txt")


def test_search_code_finds_literals_and_bounds_output(repo_root: Path) -> None:
    out = codeintel.search_code(repo_root, "SELECT \\* FROM orders")
    assert "src/orders/repository.py:" in out
    assert "SELECT * FROM orders" in out
    assert codeintel.search_code(repo_root, "definitely_not_present_xyz").startswith("no matches")
    limited = codeintel.search_code(repo_root, "def |class |return ", limit=2)
    assert "more matches not shown" in limited


def test_search_code_path_filter_stays_inside_repo(repo_root: Path) -> None:
    out = codeintel.search_code(repo_root, "LOG_DIR", path="src/ingest")
    assert "src/ingest/config.py" in out
    assert "src/ingest/writer.py" in out
    with pytest.raises(GitError):
        codeintel.search_code(repo_root, "LOG_DIR", path="../outside")


def test_pickaxe_locates_commit_that_introduced_string(
    repo_root: Path, repo_shas: dict[str, str]
) -> None:
    out = codeintel.pickaxe(repo_root, "SELECT * FROM orders")
    assert repo_shas["slow_query"] in out
    assert "Use unbounded pending order scan" in out
    none = codeintel.pickaxe(repo_root, "never_existed_anywhere_123")
    assert "no commits changed occurrences" in none


def test_blame_reports_commit_without_author(repo_root: Path, repo_shas: dict[str, str]) -> None:
    # line 9 is the query line changed by the planted regression
    out = codeintel.blame(repo_root, "src/orders/repository.py", 9)
    assert "src/orders/repository.py:9:" in out
    assert repo_shas["slow_query"] in out
    assert "Release Bot" not in out
    with pytest.raises(GitError):
        codeintel.blame(repo_root, "../outside.py", 1)


def test_commit_exists_and_read_at_commit(repo_root: Path, repo_shas: dict[str, str]) -> None:
    assert codeintel.commit_exists(repo_root, repo_shas["disk_full"]) is True
    assert codeintel.commit_exists(repo_root, "0" * 40) is False
    old = codeintel.read_at_commit(repo_root, repo_shas["disk_full"], "src/ingest/config.py")
    assert 'LOG_DIR = "/data/ingest/logs"' in old
    # at disk_full time the later bad_deploy regression had not landed yet
    before = codeintel.read_at_commit(
        repo_root, repo_shas["disk_full"], "src/payments/client.py"
    )
    assert "return attempts < self.max_retries" in before
    with pytest.raises(GitError):
        codeintel.read_at_commit(repo_root, repo_shas["disk_full"], "../README.md")


def test_rejects_directory_that_is_not_a_repo(tmp_path: Path) -> None:
    with pytest.raises(GitError, match="not a git repository root"):
        codeintel.recent_changes(tmp_path)
    with pytest.raises(GitError, match="does not exist"):
        codeintel.recent_changes(tmp_path / "missing")


def test_changed_paths_and_relpath_normalization(
    repo_root: Path, repo_shas: dict[str, str]
) -> None:
    disk_paths = codeintel.changed_paths(repo_root, repo_shas["disk_full"])
    assert "src/ingest/config.py" in disk_paths
    assert "src/orders/repository.py" not in disk_paths

    deploy_paths = codeintel.changed_paths(repo_root, repo_shas["bad_deploy"])
    assert "src/payments/client.py" in deploy_paths
    assert "src/orders/repository.py" not in deploy_paths

    assert codeintel.normalize_relpath("./src//ingest/./config.py") == "src/ingest/config.py"
    for bad in ("", "../outside.txt", "/etc/passwd", "src/\x00x"):
        with pytest.raises(GitError):
            codeintel.normalize_relpath(bad)


def test_has_symbol_requires_token_boundaries_and_literal_match() -> None:
    source = 'LOG_DIR = "/data/ingest/logs"\nshould_retry(self)\n'
    assert codeintel.has_symbol("LOG_DIR", source) is True
    assert codeintel.has_symbol("should_retry", source) is True
    assert codeintel.has_symbol("LOG", source) is False
    assert codeintel.has_symbol("DIR", source) is False
    assert codeintel.has_symbol("a.b", "axb") is False
    assert codeintel.has_symbol("", source) is False
    assert codeintel.has_symbol("-", source) is False
