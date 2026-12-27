"""Deterministic failure classification from collected log text.

Classification is a transparent rule table, not a model output: every result
lists the signals that matched and the evidence IDs it was computed from.
Unknown is a first-class answer when no signature matches.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from cairn.claims import is_failure_evidence
from cairn.evidence import EvidenceCatalog

FailureCategory = Literal[
    "dependency",
    "test",
    "type_check",
    "build",
    "docker_environment",
    "deployment_config",
    "static_analysis",
    "flaky_network",
    "permissions",
    "cache",
    "resource_limit",
    "unknown",
]

# Order is the stable tie-break order. New categories are appended so existing
# ties keep their previous result.
CATEGORIES: tuple[str, ...] = (
    "dependency",
    "test",
    "type_check",
    "build",
    "docker_environment",
    "deployment_config",
    "static_analysis",
    "flaky_network",
    "permissions",
    "cache",
    "resource_limit",
)

CATEGORY_LABELS: dict[str, str] = {
    "dependency": "Dependency failure",
    "test": "Test failure",
    "type_check": "Type-checking failure",
    "build": "Build failure",
    "docker_environment": "Docker / environment failure",
    "deployment_config": "Deployment / configuration failure",
    "static_analysis": "Static analysis failure",
    "flaky_network": "Flaky / network failure",
    "permissions": "Permission / authentication failure",
    "cache": "Cache failure",
    "resource_limit": "Resource / concurrency limit",
    "unknown": "Unclassified failure",
}


def _c(pattern: str, flags: int = 0) -> re.Pattern[str]:
    return re.compile(pattern, flags)


# (category, weight, signal name, compiled regex). Weight reflects how strongly
# a line identifies the category; generic words are low weight, specific tool
# failures are high weight.
_RULES: tuple[tuple[str, int, str, re.Pattern[str]], ...] = (
    # Dependency
    ("dependency", 3, "pip resolution impossible",
     _c(r"ResolutionImpossible|Could not find a version that satisfies", re.I)),
    ("dependency", 3, "package not found",
     _c(r"No matching distribution found|Could not resolve all files", re.I)),
    ("dependency", 3, "npm ERESOLVE",
     _c(r"npm (?:ERR!|error) (?:code )?ERESOLVE|ERESOLVE", re.I)),
    ("dependency", 3, "unresolved dependency",
     _c(r"Could not resolve dependency|UNMET DEPENDENCY|Could not resolve [\"'][^\"']+[\"']",
        re.I)),
    ("dependency", 3, "missing go.sum entry", _c(r"missing go\.sum entry", re.I)),
    ("dependency", 3, "cargo version conflict",
     _c(r"failed to select a version|version solving failed", re.I)),
    ("dependency", 2, "missing module",
     _c(r"ModuleNotFoundError|No module named [\"']?[A-Za-z0-9_]", re.I)),
    ("dependency", 1, "import error", _c(r"ImportError:", re.I)),
    # Test
    ("test", 3, "pytest failed test lines",
     _c(r"^.*FAILED\s+(?:tests?/|\S+::\S+)", re.M)),
    ("test", 3, "pytest failure summary", _c(r"=+\s*\d+\s+failed.*=+", re.I)),
    ("test", 3, "jest failed suite",
     _c(r"Test Suites:.*failed|FAIL\s+\S+\.test\.[jt]sx?", re.I)),
    ("test", 3, "go test failure", _c(r"^--- FAIL:", re.M)),
    ("test", 2, "assertion error", _c(r"\bAssertionError\b|^E\s+assert\b", re.M)),
    ("test", 2, "pytest failures heading", _c(r"^=+ FAILURES =+$", re.M)),
    ("test", 2, "junit report failed tests",
     _c(r"^tests: \d+, failures: [1-9]\d*, errors: \d+", re.M)),
    ("test", 1, "junit report", _c(r"^JUnit XML report: ", re.M)),
    ("test", 2, "maven test failures",
     _c(r"Tests run:.*Failures: [1-9]|There are test failures", re.I)),
    ("test", 1, "pytest runner", _c(r"\bpytest\b", re.I)),
    # Type checking
    ("type_check", 3, "mypy error codes",
     _c(r"error:.*\[(?:assignment|arg-type|return-value|union-attr|misc|"
        r"attr-defined|name-defined|call-arg)\]")),
    ("type_check", 3, "mypy summary",
     _c(r"Found \d+ errors? in \d+ files? \(checked", re.I)),
    ("type_check", 3, "TypeScript compiler error", _c(r"\berror TS\d{4,6}:")),
    ("type_check", 2, "type checker error line", _c(r"\.(?:py|tsx?):\d+: error:")),
    ("type_check", 2, "incompatible types",
     _c(r"Incompatible types in assignment|incompatible type", re.I)),
    ("type_check", 1, "mypy/pyright runner",
     _c(r"\b(?:mypy|pyright|tsc --noEmit|type-?check)\b", re.I)),
    ("type_check", 7, "sarif type checker",
     _c(r"^tool: (?:mypy|pyright|tsc|typescript|pytype|pyre)\b"
        r"(?=[\s\S]*^results: [1-9]\d*)", re.M | re.I)),
    # Build
    ("build", 3, "rust compile error",
     _c(r"error: could not compile|error\[E\d{4}\]", re.I)),
    ("build", 3, "gradle/maven build failed",
     _c(r"BUILD FAILED|BUILD FAILURE|Compilation failed|Compilation failure|"
        r"Failed to execute goal|Execution failed for task", re.I)),
    ("build", 3, "webpack module build failed",
     _c(r"Module build failed|Module not found: Error", re.I)),
    ("build", 3, "msbuild error", _c(r"error MSB\d{4}|MSB\d{4}:")),
    ("build", 3, "cmake error", _c(r"CMake Error", re.I)),
    ("build", 2, "compile failure",
     _c(r"failed to compile|compilation terminated|make: \*\*\*", re.I)),
    ("build", 2, "linker error",
     _c(r"linker command failed|Undefined symbols for architecture", re.I)),
    ("build", 1, "syntax error", _c(r"\bSyntaxError\b")),
    ("build", 1, "build tool log", _c(r"^Build tool log: ", re.M)),
    # Static analysis (SARIF)
    ("static_analysis", 3, "sarif error results",
     _c(r"^results: \d+, errors: [1-9]\d*, warnings: \d+", re.M)),
    ("static_analysis", 2, "sarif warning results",
     _c(r"^results: \d+, errors: \d+, warnings: [1-9]\d*", re.M)),
    ("static_analysis", 2, "sarif findings",
     _c(r"^[1-9]\d*\. \[(?:error|warning)\] ", re.M)),
    ("static_analysis", 1, "sarif report", _c(r"^SARIF report: ", re.M)),
    # Docker / environment
    ("docker_environment", 3, "docker build failure",
     _c(r"failed to solve: |failed to solve with frontend|ERROR: failed to build|"
        r"executor failed running|failed to register layer|failed to compute cache key|"
        r"Cannot connect to the Docker daemon|toomanyrequests", re.I)),
    ("docker_environment", 1, "container build log",
     _c(r"^Container build log: ", re.M)),
    ("docker_environment", 3, "no space left on device",
     _c(r"no space left on device", re.I)),
    ("docker_environment", 3, "disk quota exceeded",
     _c(r"disk quota exceeded", re.I)),
    ("docker_environment", 2, "ENOSPC", _c(r"\bENOSPC\b")),
    ("docker_environment", 2, "docker pull/exec error",
     _c(r"manifest unknown|exec format error|unable to prepare context|"
        r"error pulling image", re.I)),
    ("docker_environment", 2, "OOM kill", _c(r"\bOOMKilled\b|out of memory", re.I)),
    ("docker_environment", 1, "docker tooling",
     _c(r"\bdocker (?:build|run|pull)\b|Dockerfile", re.I)),
    # Deployment / configuration
    ("deployment_config", 3, "kubernetes crash loop",
     _c(r"CrashLoopBackOff|CreateContainerConfigError", re.I)),
    ("deployment_config", 3, "image pull backoff", _c(r"ImagePullBackOff", re.I)),
    ("deployment_config", 3, "helm release error",
     _c(r"Error: (?:release|installation|upgrade) .*failed|UPGRADE FAILED", re.I)),
    ("deployment_config", 3, "missing configuration",
     _c(r"Missing required secret|environment variable [A-Z0-9_]+ is not set|"
        r"required config .* missing", re.I)),
    ("deployment_config", 3, "terraform error",
     _c(r"Error: .*(?:terraform|provider|resource)|Terraform apply failed", re.I)),
    ("deployment_config", 2, "deploy failure",
     _c(r"failed to deploy|deployment failed|rollout failed", re.I)),
    ("deployment_config", 2, "invalid config value",
     _c(r"Invalid value: .*|config error:", re.I)),
    ("deployment_config", 1, "deployment tooling",
     _c(r"\b(?:kubectl|helm|kustomize|ansible|cloudformation)\b", re.I)),
    # Flaky / network
    ("flaky_network", 3, "network timeout",
     _c(r"\bi/o timeout\b|\bETIMEDOUT\b|context deadline exceeded|operation timed out|"
        r"ReadTimeoutError|connect timeout", re.I)),
    ("flaky_network", 3, "connection reset or refused",
     _c(r"connection reset by peer|\bECONNRESET\b|connection refused|\bsocket hang up\b|"
        r"\bEPIPE\b|broken pipe", re.I)),
    ("flaky_network", 3, "DNS resolution failure",
     _c(r"could not resolve host|no such host|temporary failure in name resolution|"
        r"\bEAI_AGAIN\b|name or service not known|getaddrinfo failed", re.I)),
    ("flaky_network", 3, "curl transport error",
     _c(r"curl: \((?:6|7|28|35|52|56)\)", re.I)),
    ("flaky_network", 3, "HTTP gateway or rate-limit response",
     _c(r"\b(?:502 Bad Gateway|503 Service Unavailable|504 Gateway Timeout|"
        r"429 Too Many Requests)\b", re.I)),
    ("flaky_network", 2, "network or host unreachable",
     _c(r"network is unreachable|\bENETUNREACH\b|\bEHOSTUNREACH\b|no route to host", re.I)),
    ("flaky_network", 2, "TLS handshake timeout",
     _c(r"TLS handshake timeout|\bSSL_ERROR\b|SSL routines", re.I)),
    ("flaky_network", 2, "flaky retry detected",
     _c(r"\bflaky test\b|\bpassed on retry\b|failed on attempt \d+ and passed", re.I)),
    # Permissions / authentication
    ("permissions", 3, "GitHub token permission denied",
     _c(r"Resource not accessible by integration|Resource not accessible by personal access token|"
        r"Resource not accessible by GitHub App", re.I)),
    ("permissions", 3, "authentication failed",
     _c(r"Authentication failed|invalid username or password|Bad credentials|"
        r"\b401 Unauthorized\b|HTTP 401|could not read Username for ['\"]?https?://|"
        r"terminal prompts disabled", re.I)),
    ("permissions", 3, "access denied",
     _c(r"AccessDenied(?:Exception)?|Access Denied|not authorized to perform|"
        r"requested access to the resource is denied|Error: access denied", re.I)),
    ("permissions", 3, "SSH public key rejected",
     _c(r"Permission denied \(publickey", re.I)),
    ("permissions", 2, "forbidden",
     _c(r"\b403 Forbidden\b|HTTP 403\b|status(?: code)?:? 403\b", re.I)),
    ("permissions", 2, "insufficient permissions",
     _c(r"insufficient permissions|missing permissions|requires (?:the )?\w+ permission|"
        r"permission[^\n]{0,40}not granted", re.I)),
    ("permissions", 2, "permission denied", _c(r"\bPermission denied\b", re.I)),
    ("permissions", 2, "credential or token rejected",
     _c(r"npm (?:ERR!|error) (?:code )?(?:E401|EOTP|ENEEDAUTH)|\bEACCES\b|"
        r"\b(?:token|credentials?|session)\b[^\n]{0,30}\b(?:expired|revoked|invalid)\b|"
        r"expired token|invalid token", re.I)),
    # Cache
    ("cache", 3, "cache restore failure",
     _c(r"(?:Failed|Unable) to (?:restore|fetch|download|retrieve)[^\n]{0,20}cache|"
        r"Error (?:restoring|loading)[^\n]{0,20}cache|cache restore failed", re.I)),
    ("cache", 3, "cache save failure",
     _c(r"(?:Failed|Unable) to (?:save|upload|reserve|store|write)[^\n]{0,20}cache|"
        r"Unable to reserve cache|Error (?:saving|uploading)[^\n]{0,20}cache|"
        r"cache save failed", re.I)),
    ("cache", 3, "cache service error",
     _c(r"Cache service responded with \d+|"
        r"cache (?:service|backend|server) (?:unavailable|error|failed|timed out)|"
        r"cache (?:archive|entry) not found|cache backend returned \d+|"
        r"remote build cache[^\n]{0,40}(?:fail|error|\d{3})", re.I)),
    ("cache", 2, "corrupted cache archive",
     _c(r"corrupt(?:ed)? cache|cache (?:archive|entry|key)[^\n]{0,30}corrupt|"
        r"Unexpected EOF in archive", re.I)),
    ("cache", 2, "invalid cache key",
     _c(r"invalid cache key|cache key[^\n]{0,30}(?:invalid|missing)", re.I)),
    ("cache", 2, "build cache unavailable",
     _c(r"build cache is required|could not initialize[^\n]{0,30}cache|"
        r"failed to initialize (?:the )?build cache|"
        r"cache directory[^\n]{0,30}(?:unavailable|missing)", re.I)),
    ("cache", 1, "cache miss", _c(r"Cache not found for input keys?", re.I)),
    # Resource / concurrency limits
    ("resource_limit", 3, "concurrency limit",
     _c(r"concurrency[^\n]{0,80}(?:limit|exceeded|cancel)|exceeded[^\n]{0,40}concurren|"
        r"maximum[^\n]{0,40}concurren|higher priority waiting request for", re.I)),
    ("resource_limit", 3, "runner execution time limit",
     _c(r"exceeded the maximum execution time|"
        r"job[^\n]{0,60}(?:exceeded|reached)[^\n]{0,30}(?:time limit|maximum runtime)|"
        r"timeout-minutes[^\n]{0,30}exceeded", re.I)),
    ("resource_limit", 3, "JavaScript heap out of memory",
     _c(r"JavaScript heap out of memory|Reached heap limit|"
        r"FATAL ERROR:[^\n]*Allocation failed|FatalProcessOutOfMemory", re.I)),
    ("resource_limit", 3, "JVM heap out of memory",
     _c(r"OutOfMemoryError|Java heap space|GC overhead limit exceeded")),
    ("resource_limit", 3, "process limit",
     _c(r"fork: retry|pids limit|Cannot fork|"
        r"Resource temporarily unavailable[^\n]{0,40}(?:fork|thread|process)|"
        r"max(?:imum)? (?:user )?processes", re.I)),
    ("resource_limit", 3, "open file limit",
     _c(r"Too many open files|\bEMFILE\b|\bENFILE\b", re.I)),
    ("resource_limit", 3, "memory limit exceeded",
     _c(r"\bMemoryError\b|cgroup[^\n]{0,40}memory[^\n]{0,40}(?:limit|exceeded)|"
        r"Killed process \d+ \([^)]+\) total-vm", re.I)),
    ("resource_limit", 3, "runner capacity unavailable",
     _c(r"No runner matching the specified labels|no hosted parallelism has been purchased|"
        r"runner group[^\n]{0,40}(?:no|not)[^\n]{0,20}(?:available|found)|"
        r"waiting for a runner[^\n]{0,40}(?:cancel|timed out)", re.I)),
    ("resource_limit", 3, "memory allocation failure",
     _c(r"\bENOMEM\b|cannot allocate memory", re.I)),
)

MIN_CLASSIFY_SCORE = 2


class FailureClassification(BaseModel):
    """Deterministic, evidence-linked failure category."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    category: FailureCategory
    secondary_categories: list[FailureCategory] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)
    matched_signals: list[str] = Field(default_factory=list)
    explanation: str
    evidence_ids: list[str] = Field(default_factory=list)


def classify_failure(
    text: str, *, evidence_ids: Sequence[str] = ()
) -> FailureClassification:
    """Classify failure log text using the deterministic rule table."""
    sample = text if isinstance(text, str) else ""
    scores: dict[str, int] = {category: 0 for category in CATEGORIES}
    hits: dict[str, list[str]] = {category: [] for category in CATEGORIES}
    for category, weight, signal, pattern in _RULES:
        if pattern.search(sample):
            scores[category] += weight
            if signal not in hits[category]:
                hits[category].append(signal)

    top_score = max(scores.values()) if scores else 0
    if top_score < MIN_CLASSIFY_SCORE:
        return FailureClassification(
            category="unknown",
            secondary_categories=[],
            confidence=0.0,
            matched_signals=[],
            explanation=(
                "No deterministic failure signature matched the collected log text; "
                "the failure category is unknown."
            ),
            evidence_ids=list(evidence_ids),
        )

    # Stable tie-break: CATEGORIES order.
    top_category = max(CATEGORIES, key=lambda c: (scores[c], -CATEGORIES.index(c)))
    ordered = sorted(CATEGORIES, key=lambda c: (-scores[c], CATEGORIES.index(c)))
    secondary = [
        category
        for category in ordered
        if category != top_category
        and scores[category] >= max(MIN_CLASSIFY_SCORE, top_score - 1)
    ]
    margin = top_score - (scores[secondary[0]] if secondary else 0)
    confidence = min(
        0.95, round(0.45 + 0.08 * min(top_score, 5) + 0.03 * min(margin, 3), 2)
    )
    signals = [f"{top_category}: {hit}" for hit in hits[top_category]]
    tail = (
        "secondary signals: " + ", ".join(secondary) + "."
        if secondary
        else "no competing category reached the threshold."
    )
    explanation = (
        f"Matched {len(hits[top_category])} deterministic signal(s) for "
        f"{CATEGORY_LABELS[top_category]} (score {top_score}); {tail}"
    )
    return FailureClassification(
        category=top_category,  # type: ignore[arg-type]
        secondary_categories=secondary,  # type: ignore[arg-type]
        confidence=confidence,
        matched_signals=signals[:12],
        explanation=explanation,
        evidence_ids=list(evidence_ids),
    )


def classify_from_catalog(catalog: EvidenceCatalog) -> FailureClassification:
    """Classify using all usable failure-log evidence in the catalog."""
    texts: list[str] = []
    ids: list[str] = []
    for record in catalog.records:
        if is_failure_evidence(record) and record.collection_status in ("ok", "truncated"):
            content = catalog.content_for(record.evidence_id)
            if content:
                texts.append(content)
                ids.append(record.evidence_id)
    if not texts:
        return FailureClassification(
            category="unknown",
            secondary_categories=[],
            confidence=0.0,
            matched_signals=[],
            explanation=(
                "No usable failure log evidence was collected, so the failure "
                "cannot be classified deterministically."
            ),
            evidence_ids=[],
        )
    return classify_failure("\n".join(texts), evidence_ids=ids)


__all__ = [
    "CATEGORIES",
    "CATEGORY_LABELS",
    "FailureCategory",
    "FailureClassification",
    "classify_failure",
    "classify_from_catalog",
]
