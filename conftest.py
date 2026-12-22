from __future__ import annotations

import sys
from pathlib import Path

# Make `src/` and the repo root importable without an editable install.
ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
for p in (SRC, ROOT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import pytest  # noqa: E402
from fixtures.demo_repo.build import build_demo_repo  # noqa: E402

from cairn.config import DEFAULT_TOOLS  # noqa: E402
from cairn.guardrails import Policy  # noqa: E402

FIXTURES = ROOT / "fixtures"


@pytest.fixture(scope="session")
def repo_data(tmp_path_factory):
    repo = tmp_path_factory.mktemp("cairn-demo-repo")
    shas = build_demo_repo(repo)
    return repo, shas


@pytest.fixture
def repo_root(repo_data) -> Path:
    return repo_data[0]


@pytest.fixture
def repo_shas(repo_data) -> dict[str, str]:
    return repo_data[1]


@pytest.fixture
def telemetry_dir() -> Path:
    return FIXTURES / "telemetry"


@pytest.fixture
def memory_fixture_dir() -> Path:
    return FIXTURES / "memory"


@pytest.fixture
def policy(repo_root: Path) -> Policy:
    return Policy(
        allowed_tools=frozenset(DEFAULT_TOOLS),
        allow_run_cmd=False,
        sandbox_root=repo_root,
    )
