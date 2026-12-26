"""Scrub secrets from untrusted text before it is stored, reported or shown to a model.

Collection happens before the model sees anything: GitHub tokens, cloud keys,
authorization headers and password/token assignments are replaced with stable
placeholders. Scrubbing is deterministic and never raises on odd input.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

REDACTED = "[REDACTED]"

# Order matters: multi-line private keys, prefixed provider tokens, then
# generic headers/assignments and URL credentials.
_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
            re.DOTALL,
        ),
        "[REDACTED_PRIVATE_KEY]",
    ),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{16,}\b"), REDACTED),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{16,}\b"), REDACTED),
    (re.compile(r"\bsk-ant-[A-Za-z0-9_-]{10,}\b"), REDACTED),
    (re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9]{20,}\b"), REDACTED),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"), REDACTED),
    (
        re.compile(r"(?i)\b(Authorization\s*:\s*(?:Bearer|token|Basic))\s+[A-Za-z0-9._~+/=-]{8,}"),
        r"\1 [REDACTED]",
    ),
    (re.compile(r"(?i)\b(Bearer)\s+[A-Za-z0-9._~+/=-]{12,}"), r"\1 [REDACTED]"),
    (
        re.compile(r"(?i)\b([A-Z0-9_]*(?:TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|APIKEY|PRIVATE_KEY)"
                   r"[A-Z0-9_]*)\s*[=:]\s*['\"]?([^\s'\",;]{6,})"),
        r"\1=[REDACTED]",
    ),
    (
        re.compile(r"(?i)\b([a-z0-9_]*(?:token|secret|password|api_key))\s*[=:]\s*"
                   r"['\"]?([^\s'\",;]{8,})"),
        r"\1=[REDACTED]",
    ),
    (re.compile(r"(https?://)([^/\s:@]+):([^/\s@]+)@"), r"\1[REDACTED]@"),
)

_GITHUB_TOKEN_RE = re.compile(
    r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{16,}\b|\bgithub_pat_[A-Za-z0-9_]{16,}\b"
)


def scrub_text(text: str, extra_secrets: Iterable[str] = ()) -> tuple[str, int]:
    """Return ``(scrubbed_text, redaction_count)``.

    ``extra_secrets`` are exact values (for example the active GitHub token)
    removed wherever they occur, even if they do not match a known pattern.
    Values shorter than 6 characters are ignored to avoid mangling prose.
    """
    if not isinstance(text, str):
        text = str(text)
    redactions = 0
    scrubbed = text
    for secret in sorted({s for s in extra_secrets if isinstance(s, str) and len(s) >= 6},
                         key=len, reverse=True):
        if secret in scrubbed:
            redactions += scrubbed.count(secret)
            scrubbed = scrubbed.replace(secret, REDACTED)
    for pattern, replacement in _PATTERNS:
        scrubbed, count = pattern.subn(replacement, scrubbed)
        redactions += count
    return scrubbed, redactions


def contains_secret(text: str) -> bool:
    """True when ``scrub_text`` would redact something."""
    if not isinstance(text, str):
        return False
    return bool(_GITHUB_TOKEN_RE.search(text)) or scrub_text(text)[1] > 0


def redact_url(text: str) -> str:
    """Scrub any token-like material from a URL used in an error message."""
    return scrub_text(text)[0]
