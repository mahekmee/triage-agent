"""Guardrails: budgets, permissions, sandboxing, and output validation.

Two ideas carry this whole module:

1. DENY BY DEFAULT. A tool runs only if it is on the allowlist. Dangerous
   tools need a second, deliberate opt-in. The model cannot talk its way past
   a policy check because the check does not read model output.

2. VALIDATE, DON'T TRUST. Anything the model returns that your system then
   *acts on* is checked against a schema (output.py) and grounded against the
   tool results actually observed (verify.py).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from cairn.types import Budget


class PermissionDenied(Exception):
    """Raised inside a tool when policy forbids the action."""


@dataclass
class Policy:
    """The blast-radius controller for tools."""

    allowed_tools: frozenset[str]
    allow_run_cmd: bool
    sandbox_root: Path
    cmd_allowlist: frozenset[str] = frozenset(
        {"ls", "cat", "tail", "head", "grep", "df", "du", "ps", "date", "uptime"}
    )

    def check_tool(self, name: str) -> None:
        if name not in self.allowed_tools:
            raise PermissionDenied(
                f"tool '{name}' is not on the allowlist. "
                f"Allowed: {sorted(self.allowed_tools)}"
            )

    def check_command(self, argv: list[str]) -> None:
        """run_cmd is the one tool that can destroy the host. Three gates:
        the feature flag, the allowlist, and a no-shell-exec rule (the caller
        must pass argv, never a string, so pipes/redirects can't sneak in).
        """
        if not self.allow_run_cmd:
            raise PermissionDenied(
                "run_cmd is disabled. Set CAIRN_ALLOW_RUN_CMD=1 to enable it."
            )
        if not isinstance(argv, list) or not argv:
            raise PermissionDenied("empty command")
        if len(argv) > 32:
            raise PermissionDenied("too many arguments (max 32)")
        for item in argv:
            if not isinstance(item, str) or len(item) > 500 or "\x00" in item:
                raise PermissionDenied("each argument must be a short string without NUL")
        if argv[0] not in self.cmd_allowlist:
            raise PermissionDenied(
                f"command '{argv[0]}' is not allowlisted. "
                f"Allowed: {sorted(self.cmd_allowlist)}"
            )

    def resolve_path(self, relative: str) -> Path:
        """Path sandbox. `Path.resolve()` collapses `..` and symlinks, then we
        assert the result is still inside the root. This is the classic
        path-traversal bug and it is trivial to get wrong with naive string
        prefix checks.
        """
        if not isinstance(relative, str) or "\x00" in relative:
            raise PermissionDenied("path must be a string without NUL bytes")
        root = self.sandbox_root.resolve()
        try:
            candidate = (root / relative).resolve()
        except (OSError, RuntimeError) as exc:
            raise PermissionDenied(f"cannot resolve path '{relative}': {exc}") from exc
        if candidate != root and root not in candidate.parents:
            raise PermissionDenied(f"path '{relative}' escapes sandbox root {root}")
        return candidate


def account_usage(budget: Budget, input_tokens: int, output_tokens: int, price: dict) -> None:
    """Charge tokens and dollars to the live budget."""
    budget.tokens_used += input_tokens + output_tokens
    budget.cost_usd += (
        input_tokens * price.get("input", 0.0)
        + output_tokens * price.get("output", 0.0)
    ) / 1_000_000
