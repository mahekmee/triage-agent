"""Structured output: turn free text from the model into a validated object.

Production lesson: NEVER parse model output with a regex and hope. The model's
final answer is untrusted input. Validate it against a schema, and on failure,
retry — feeding the exact validation error back so the model can self-correct.

Schema validation is only half the contract. `verify.py` then checks every
evidence quote against the tool results the model actually observed.
"""

from __future__ import annotations

import json
import re
from typing import Annotated, Literal

from pydantic import BaseModel, Field, ValidationError

Severity = Literal["SEV1", "SEV2", "SEV3", "SEV4"]


class Evidence(BaseModel):
    """One grounded observation: a tool actually called and a verbatim quote."""

    source: str = Field(max_length=64, description="exact name of a tool you called")
    detail: str = Field(min_length=3, max_length=500, description="the specific observation")
    quote: str = Field(
        min_length=4,
        max_length=4000,
        description="exact substring copied from that tool's result, no paraphrase",
    )
    ref: str | None = Field(
        default=None,
        max_length=300,
        description="optional locator such as path:line or commit SHA",
    )


class CausalChange(BaseModel):
    """The repository change that caused the incident, when one is implicated."""

    commit: str = Field(
        min_length=7,
        max_length=40,
        description="git commit SHA (7-40 hex chars; checked by the verifier)",
    )
    path: str | None = Field(default=None, max_length=400, description="changed file path")
    symbol: str | None = Field(
        default=None, max_length=200, description="changed function/class/constant"
    )
    summary: str | None = Field(default=None, max_length=300, description="what changed")


class IncidentReport(BaseModel):
    """The terminal artifact of a triage run."""

    severity: Severity
    summary: str = Field(min_length=10, max_length=500)
    root_cause: str = Field(
        min_length=5, max_length=500, description="the single most likely cause, stated plainly"
    )
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: list[Evidence] = Field(min_length=1, max_length=50)
    suggested_fix: str = Field(min_length=5, max_length=500)
    causal_change: CausalChange | None = Field(
        default=None,
        description="the commit/file/symbol that caused the incident, when a code change did",
    )
    past_context: str | None = Field(
        default=None,
        max_length=2000,
        description="relevant prior incident filename and why it matches, or null",
    )
    uncertainties: list[Annotated[str, Field(min_length=3, max_length=400)]] = Field(
        default_factory=list,
        max_length=10,
        description=(
            "what remains unknown, unverified or untested after the investigation; "
            "empty list when nothing material is open"
        ),
    )


_JSON_BLOCK = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def extract_json(text: str) -> dict:
    """Pull a JSON object out of model prose.

    The model will wrap JSON in ```json fences, prefix it with 'Here is the
    report:', etc. Be permissive about the wrapper, strict about the schema.
    """
    if match := _JSON_BLOCK.search(text):
        return json.loads(match.group(1))
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        return json.loads(text[start : end + 1])
    raise ValueError("no JSON object found in model output")


def parse_report(text: str) -> tuple[IncidentReport | None, str | None]:
    """Return (report, error). Exactly one is non-None."""
    try:
        raw = extract_json(text)
    except (ValueError, json.JSONDecodeError, RecursionError) as exc:
        return None, f"could not parse JSON: {exc}"
    try:
        return IncidentReport.model_validate(raw), None
    except ValidationError as exc:
        return None, f"schema validation failed:\n{_compact_errors(exc)}"


def _compact_errors(exc: ValidationError) -> str:
    lines = []
    for err in exc.errors()[:8]:
        loc = ".".join(str(p) for p in err["loc"]) or "<root>"
        lines.append(f"  - {loc}: {err['msg']}")
    return "\n".join(lines)


RETRY_PROMPT = """Your previous response was not valid. Fix it and respond with
ONLY the JSON object.

Problem:
{error}

Required shape:
{shape}
"""


def retry_message(error: str) -> str:
    shape = json.dumps(IncidentReport.model_json_schema(), indent=2)
    return RETRY_PROMPT.format(error=error, shape=shape)
