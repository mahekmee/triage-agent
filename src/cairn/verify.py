"""Grounding verifier: the model's report is checked against what tools saw.

Schema validation (output.py) proves a report is well-formed. This module
proves it is true to the transcript:

  1. Every `source` is a tool that was actually called successfully.
  2. Every `quote` is a verbatim substring of that tool's result.
  3. A `causal_change` names a commit/path/symbol actually returned by a code
     tool, is backed by at least one code-tool evidence item, and - when a
     repository is supplied - is structurally true in git: the commit exists,
     it changed the named path, and the symbol occurs there with token
     boundaries.
  4. A `past_context` citation names an incident note supplied to the model.

Failures are returned as plain strings so the loop can feed them back to the
model and retry before giving up.
"""

from __future__ import annotations

import re
from pathlib import Path

from cairn.codeintel import (
    GitError,
    changed_paths,
    commit_exists,
    has_symbol,
    normalize_relpath,
    read_at_commit,
    show_change,
)
from cairn.output import IncidentReport

TRANSCRIPT_VERSION = 1

CODE_TOOLS = frozenset({"search_code", "recent_changes", "show_change", "pickaxe", "blame"})
_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
_ROOT_COMMIT_RE = re.compile(r"\b(?:commit|sha)\s+`?([0-9a-fA-F]{7,40})`?", re.IGNORECASE)
_FULL_SHA_RE = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{40}(?![0-9a-fA-F])")
_ALNUM_RE = re.compile(r"[0-9A-Za-z]")
_LINE_REF_RE = re.compile(r":\d+$")


def _preview(text: str, limit: int = 70) -> str:
    one_line = " ".join(text.split())
    return one_line if len(one_line) <= limit else one_line[:limit] + "..."


def _ref_grounded(ref: str, outputs: list[str]) -> bool:
    """A cited path:line or commit ref must appear in that tool's real output."""
    candidate = ref.strip()
    if not candidate:
        return True
    path_part = _LINE_REF_RE.sub("", candidate)
    for out in outputs:
        if candidate in out:
            return True
        if path_part and path_part != candidate and path_part in out:
            return True
    return False


def _commit_grounded(commit: str, text: str) -> bool:
    """Match a commit prefix at the start of a hex token (never mid-SHA)."""
    prefix = commit.strip().lower()[:7]
    return bool(
        re.search(r"(?<![0-9a-f])" + re.escape(prefix), text.lower())
    )


def _has_symbol(symbol: str, text: str) -> bool:
    return bool(
        re.search(
            r"(?<![A-Za-z0-9_])" + re.escape(symbol) + r"(?![A-Za-z0-9_])", text
        )
    )


def _root_cause_names_commit(sha: str, change) -> bool:
    if change is None:
        return False
    cited = sha.strip().lower()
    named = change.commit.strip().lower()
    return named.startswith(cited) or cited.startswith(named)


def build_transcript(
    task: str,
    tool_outputs: dict[str, list[str]],
    known_memories: tuple[str, ...] | list[str] = (),
) -> dict:
    """Serialize the evidence a verifier run needs: successful outputs + memories."""
    return {
        "version": TRANSCRIPT_VERSION,
        "task": task,
        "tool_outputs": {
            name: [str(text) for text in tool_outputs[name]]
            for name in sorted(tool_outputs)
        },
        "known_memories": [str(name) for name in known_memories],
    }


def parse_transcript(payload: object) -> tuple[str, dict[str, list[str]], tuple[str, ...]]:
    """Validate a saved transcript; raise ValueError with a user-facing reason."""
    if not isinstance(payload, dict):
        raise ValueError("transcript must be a JSON object")
    version = payload.get("version")
    if type(version) is not int or version != TRANSCRIPT_VERSION:
        raise ValueError(f"unsupported transcript version: {version!r}")
    task = payload.get("task", "")
    if not isinstance(task, str):
        raise ValueError("transcript.task must be a string")
    raw_outputs = payload.get("tool_outputs")
    if not isinstance(raw_outputs, dict):
        raise ValueError(
            "transcript.tool_outputs must be an object of tool name -> list of outputs"
        )
    outputs: dict[str, list[str]] = {}
    for name, values in raw_outputs.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("transcript.tool_outputs keys must be tool names")
        if not isinstance(values, list) or not all(isinstance(item, str) for item in values):
            raise ValueError(
                f"transcript.tool_outputs[{name!r}] must be a list of strings"
            )
        outputs[name] = list(values)
    raw_known = payload.get("known_memories", [])
    if not isinstance(raw_known, list) or not all(isinstance(item, str) for item in raw_known):
        raise ValueError("transcript.known_memories must be a list of strings")
    return task, outputs, tuple(raw_known)


def _structural_change_errors(change, repo: Path) -> list[str]:
    """Check a causal change against the repository itself, not just the transcript."""
    errors: list[str] = []
    commit = change.commit.strip()
    short = commit[:7]
    try:
        if not commit_exists(repo, commit):
            return [f"causal_change.commit {short} does not exist in repository {repo}"]
        paths = changed_paths(repo, commit)
        if not paths:
            errors.append(
                f"causal_change.commit {short} does not change any file in the repository"
            )
        if change.path:
            rel = normalize_relpath(change.path)
            if rel not in paths:
                shown = ", ".join(paths[:6])
                if len(paths) > 6:
                    shown += f", +{len(paths) - 6} more"
                errors.append(
                    f"causal_change: commit {short} did not change {rel} in the "
                    f"repository (changed: {shown or 'none'})"
                )
            elif change.symbol:
                content = read_at_commit(repo, commit, rel)
                if not has_symbol(change.symbol, content):
                    errors.append(
                        f"causal_change.symbol {change.symbol!r} is not a "
                        f"token-boundary symbol in {rel} at {short}"
                    )
        elif change.symbol:
            diff = show_change(repo, commit)
            if not has_symbol(change.symbol, diff):
                errors.append(
                    f"causal_change.symbol {change.symbol!r} is not a "
                    f"token-boundary symbol in commit {short}'s diff"
                )
    except GitError as exc:
        errors.append(f"causal_change: could not verify against repository: {exc}")
    return errors


def verify_report(
    report: IncidentReport,
    tool_outputs: dict[str, list[str]],
    known_memories: tuple[str, ...] = (),
    *,
    repo: Path | str | None = None,
) -> list[str]:
    """Return a list of grounding errors; empty means the report is grounded."""
    errors: list[str] = []

    for index, ev in enumerate(report.evidence):
        outputs = tool_outputs.get(ev.source, [])
        if not outputs:
            called = ", ".join(sorted(tool_outputs)) or "(none)"
            errors.append(
                f"evidence[{index}].source '{ev.source}' was not called successfully; "
                f"called tools: {called}"
            )
            continue
        quote = ev.quote.strip()
        if len(quote) < 4 or not _ALNUM_RE.search(quote):
            errors.append(
                f"evidence[{index}].quote is too short or has no verifiable content"
            )
            continue
        if not any(quote in out for out in outputs):
            errors.append(
                f"evidence[{index}].quote is not a verbatim substring of any "
                f"{ev.source} result: {_preview(ev.quote)!r}. Copy an exact snippet "
                "from the tool output in the conversation."
            )
            continue
        if ev.ref and not _ref_grounded(ev.ref, outputs):
            errors.append(
                f"evidence[{index}].ref {ev.ref!r} does not appear in any "
                f"{ev.source} result"
            )

    code_outputs = [
        (name, text)
        for name in sorted(CODE_TOOLS)
        for text in tool_outputs.get(name, [])
    ]

    change = report.causal_change
    if change is not None:
        if not _SHA_RE.match(change.commit.strip()):
            errors.append(
                f"causal_change.commit must be a 7-40 char hex SHA, got {change.commit!r}"
            )
        if not any(ev.source in CODE_TOOLS for ev in report.evidence):
            errors.append(
                "causal_change requires at least one evidence item whose source is a "
                f"code tool ({', '.join(sorted(CODE_TOOLS))})"
            )
        if not code_outputs:
            errors.append(
                "causal_change requires a code tool result; call recent_changes, "
                "show_change, pickaxe, blame or search_code first"
            )
        else:
            commit = change.commit.strip().lower()
            needle = commit[:7]
            matching = [
                (name, text)
                for name, text in code_outputs
                if _commit_grounded(commit, text)
                and (not change.path or change.path in text)
            ]
            if not matching:
                detail = f"commit {needle}"
                if change.path:
                    detail += f" and path {change.path!r}"
                errors.append(
                    f"causal_change: no code tool result contains {detail}. "
                    "Use a commit and path actually printed by the code tools."
                )
            elif change.symbol and not any(
                _has_symbol(change.symbol, text) for _, text in matching
            ):
                errors.append(
                    f"causal_change.symbol {change.symbol!r} does not appear in the "
                    "code tool output for that commit; omit it or quote a real symbol"
                )
        if repo is not None and _SHA_RE.match(change.commit.strip()):
            errors.extend(_structural_change_errors(change, Path(repo).expanduser()))

    root_cause = report.root_cause
    for sha in _ROOT_COMMIT_RE.findall(root_cause):
        if not _root_cause_names_commit(sha, change):
            errors.append(
                f"root_cause references commit {sha} but causal_change does not name it"
            )
    for sha in _FULL_SHA_RE.findall(root_cause):
        if not _root_cause_names_commit(sha, change):
            errors.append(
                f"root_cause references commit {sha} but causal_change does not name it"
            )

    past = (report.past_context or "").strip()
    if past:
        if not known_memories:
            errors.append("past_context is set but no prior incident note was supplied")
        elif not any(name in past for name in known_memories):
            errors.append(
                "past_context must cite an incident note that was supplied; known: "
                + ", ".join(known_memories)
            )

    return errors
