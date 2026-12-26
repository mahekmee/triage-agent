"""Normalized, immutable evidence catalog.

Every item collected for an investigation - a workflow run, a failed job, a
job log, a commit diff, a local failure log or a read-only tool result - gets
one deterministic ``ev_<12 hex>`` identifier derived from its source and
content hash. Records are frozen after collection, content larger than the
inline limit is stored once in a content-addressed ``BlobStore`` and referenced
by ``blob://<sha256>``, and the whole catalog serializes losslessly to JSON for
deterministic replay.

This module is deliberately dependency-free (stdlib only) and never calls a
model: collection is deterministic, investigation is LLM-assisted.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import tempfile
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal

COLLECTION_STATUSES = frozenset(
    {
        "ok",
        "missing",
        "expired",
        "error",
        "permission_denied",
        "rate_limited",
        "truncated",
    }
)
CollectionStatus = Literal[
    "ok", "missing", "expired", "error", "permission_denied", "rate_limited", "truncated"
]

EVIDENCE_ID_RE = re.compile(r"^ev_[0-9a-f]{12}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
BLOB_REF_RE = re.compile(r"^blob://([0-9a-f]{64})$")
_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")

MAX_INLINE_CHARS = 32_000
MAX_CONTENT_BYTES = 4 * 1024 * 1024
MAX_BLOB_BYTES = 16 * 1024 * 1024
MAX_EVIDENCE_ITEMS = 400
MAX_PROVENANCE_KEYS = 40
CATALOG_VERSION = 1


class EvidenceError(ValueError):
    """Invalid evidence record, catalog document or blob reference."""


class UnknownEvidenceError(EvidenceError):
    """A claim or caller referenced an evidence ID that is not in the catalog."""


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _truncate_inline(text: str, limit: int, reason: str) -> str:
    if len(text) <= limit:
        return text
    head = int(limit * 0.6)
    tail = max(0, limit - head)
    omitted = len(text) - head - tail
    marker = f"\n... [{omitted} chars omitted; {reason}] ...\n"
    return text[:head] + marker + (text[-tail:] if tail else "")


@dataclass(frozen=True)
class EvidenceRecord:
    """One immutable piece of collected evidence."""

    evidence_id: str
    source_type: str
    source_id: str
    timestamp: str | None
    repository: str | None
    commit_sha: str | None
    file_path: str | None
    content: str | None
    content_ref: str | None
    content_hash: str
    collection_status: CollectionStatus
    provenance: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        if not isinstance(self.provenance, Mapping):
            raise EvidenceError("evidence provenance must be a mapping")
        object.__setattr__(
            self, "provenance", MappingProxyType(dict(self.provenance))
        )
        if not EVIDENCE_ID_RE.match(self.evidence_id):
            raise EvidenceError(f"invalid evidence_id: {self.evidence_id!r}")
        if not isinstance(self.source_type, str) or not 1 <= len(self.source_type) <= 64:
            raise EvidenceError("source_type must be a short non-empty string")
        if not isinstance(self.source_id, str) or not 1 <= len(self.source_id) <= 300:
            raise EvidenceError("source_id must be a non-empty string (max 300 chars)")
        if self.collection_status not in COLLECTION_STATUSES:
            raise EvidenceError(f"unknown collection_status: {self.collection_status!r}")
        if self.content is not None and not isinstance(self.content, str):
            raise EvidenceError("content must be a string or null")
        if self.content is None and self.content_ref is None and self.collection_status == "ok":
            raise EvidenceError("an ok evidence record needs content or a content_ref")
        if self.content_ref is not None:
            if not isinstance(self.content_ref, str) or not self.content_ref:
                raise EvidenceError("content_ref must be a non-empty string or null")
            if len(self.content_ref) > 500:
                raise EvidenceError("content_ref is too long")
            if self.content_ref.startswith("blob://") and not BLOB_REF_RE.match(
                self.content_ref
            ):
                raise EvidenceError("malformed blob reference")
        if not SHA256_RE.match(self.content_hash):
            raise EvidenceError("content_hash must be a sha256 hex digest")
        if self.content_ref is None and self.collection_status != "truncated":
            expected_hash = _sha256((self.content or "").encode("utf-8"))
            if expected_hash != self.content_hash:
                raise EvidenceError("content does not match content_hash")
        if self.file_path is not None and (
            not isinstance(self.file_path, str)
            or len(self.file_path) > 500
            or "\x00" in self.file_path
        ):
            raise EvidenceError("file_path must be a short string without NUL")
        if self.commit_sha is not None and (
            not isinstance(self.commit_sha, str) or not _SHA_RE.match(self.commit_sha)
        ):
            raise EvidenceError("commit_sha must be a 7-40 hex commit SHA")
        if self.timestamp is not None and (
            not isinstance(self.timestamp, str) or len(self.timestamp) > 64
        ):
            raise EvidenceError("timestamp must be a short string or null")
        if self.repository is not None and (
            not isinstance(self.repository, str) or len(self.repository) > 200
        ):
            raise EvidenceError("repository must be a short string or null")
        for key, value in self.provenance.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise EvidenceError("provenance must map strings to strings")
            if len(key) > 64 or len(value) > 1000:
                raise EvidenceError("provenance key or value is too long")

    def to_dict(self) -> dict[str, Any]:
        return {
            "evidence_id": self.evidence_id,
            "source_type": self.source_type,
            "source_id": self.source_id,
            "timestamp": self.timestamp,
            "repository": self.repository,
            "commit_sha": self.commit_sha,
            "file_path": self.file_path,
            "content": self.content,
            "content_ref": self.content_ref,
            "content_hash": self.content_hash,
            "collection_status": self.collection_status,
            "provenance": dict(sorted(self.provenance.items())),
        }

    @classmethod
    def from_dict(cls, data: object) -> EvidenceRecord:
        if not isinstance(data, dict):
            raise EvidenceError("evidence record must be a JSON object")
        expected = {
            "evidence_id", "source_type", "source_id", "timestamp", "repository",
            "commit_sha", "file_path", "content", "content_ref", "content_hash",
            "collection_status", "provenance",
        }
        keys = set(data)
        if keys != expected:
            missing = sorted(expected - keys)
            extra = sorted(keys - expected)
            raise EvidenceError(
                f"evidence record keys mismatch (missing={missing}, extra={extra})"
            )
        provenance = data["provenance"]
        if not isinstance(provenance, dict):
            raise EvidenceError("evidence provenance must be an object")
        record = cls(
            evidence_id=data["evidence_id"],
            source_type=data["source_type"],
            source_id=data["source_id"],
            timestamp=data["timestamp"],
            repository=data["repository"],
            commit_sha=data["commit_sha"],
            file_path=data["file_path"],
            content=data["content"],
            content_ref=data["content_ref"],
            content_hash=data["content_hash"],
            collection_status=data["collection_status"],
            provenance=provenance,
        )
        if record.evidence_id != evidence_id_for(
            record.source_type,
            record.source_id,
            record.content_hash,
            record.collection_status,
        ):
            raise EvidenceError("evidence_id does not match its source and content hash")
        return record


def evidence_id_for(
    source_type: str, source_id: str, content_hash: str, collection_status: str
) -> str:
    """Deterministic evidence ID: stable across replays on any machine."""
    material = "\0".join(
        ("cairn-evidence-v1", source_type, source_id, content_hash, collection_status)
    )
    return "ev_" + _sha256(material.encode("utf-8"))[:12]


class BlobStore:
    """Content-addressed, symlink-safe store for evidence too large to inline."""

    def __init__(self, root: Path | str, *, max_bytes: int = MAX_BLOB_BYTES) -> None:
        root_path = Path(root).expanduser()
        if root_path.exists() and (root_path.is_symlink() or not root_path.is_dir()):
            raise EvidenceError(f"blob store root is not a regular directory: {root_path}")
        root_path.mkdir(parents=True, exist_ok=True)
        resolved = root_path.resolve()
        if resolved.is_symlink():
            raise EvidenceError("refusing symlinked blob store root")
        self.root = resolved
        self.max_bytes = max_bytes

    def path_for(self, ref: str) -> Path:
        if not isinstance(ref, str):
            raise EvidenceError("blob reference must be a string")
        match = BLOB_REF_RE.match(ref)
        if not match:
            raise EvidenceError(f"malformed blob reference: {ref!r}")
        target = self.root / f"{match.group(1)}.txt"
        if target.parent != self.root:
            raise EvidenceError("blob path escapes the blob store")
        if target.is_symlink():
            raise EvidenceError(f"refusing to follow a symlink in the blob store: {target.name}")
        if target.resolve().parent != self.root:
            raise EvidenceError("blob path escapes the blob store")
        return target

    def put(self, text: str) -> str:
        if not isinstance(text, str):
            raise EvidenceError("blob content must be text")
        raw = text.encode("utf-8")
        if len(raw) > self.max_bytes:
            raise EvidenceError(
                f"content is {len(raw)} bytes; blob store limit is {self.max_bytes}"
            )
        digest = _sha256(raw)
        ref = f"blob://{digest}"
        target = self.path_for(ref)
        if target.is_symlink():
            raise EvidenceError("refusing to write through a symlink in the blob store")
        if target.exists():
            if not target.is_file():
                raise EvidenceError(f"blob path is not a regular file: {target.name}")
            existing = target.read_bytes()
            if _sha256(existing) != digest:
                raise EvidenceError("existing blob does not match its content hash")
            return ref
        fd, tmp_name = tempfile.mkstemp(prefix=".blob-", dir=self.root)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(raw)
            os.replace(tmp_name, target)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
            raise
        return ref

    def get(self, ref: str) -> str:
        target = self.path_for(ref)
        if target.is_symlink():
            raise EvidenceError("refusing to read a symlink from the blob store")
        if not target.is_file():
            raise EvidenceError(f"blob not found: {ref}")
        if target.stat().st_size > self.max_bytes:
            raise EvidenceError(f"blob exceeds the size limit: {ref}")
        raw = target.read_bytes()
        match = BLOB_REF_RE.match(ref)
        assert match is not None
        if _sha256(raw) != match.group(1):
            raise EvidenceError(f"blob content does not match its reference: {ref}")
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise EvidenceError(f"blob is not UTF-8 text: {ref}") from exc


class EvidenceCatalog:
    """Append-only collection of immutable evidence records.

    Records can be added during collection only; once serialized for
    verification the catalog is a plain JSON snapshot that can be replayed
    deterministically without any network access.
    """

    def __init__(
        self,
        blob_store: BlobStore | None = None,
        *,
        max_inline_chars: int = MAX_INLINE_CHARS,
        max_content_bytes: int = MAX_CONTENT_BYTES,
        max_items: int = MAX_EVIDENCE_ITEMS,
    ) -> None:
        if max_inline_chars < 64:
            raise EvidenceError("max_inline_chars must be at least 64")
        self._blob_store = blob_store
        self.max_inline_chars = max_inline_chars
        self.max_content_bytes = max_content_bytes
        self.max_items = max_items
        self._records: list[EvidenceRecord] = []
        self._by_id: dict[str, EvidenceRecord] = {}

    @property
    def blob_store(self) -> BlobStore | None:
        return self._blob_store

    @property
    def records(self) -> tuple[EvidenceRecord, ...]:
        return tuple(self._records)

    def __len__(self) -> int:
        return len(self._records)

    def __iter__(self) -> Iterator[EvidenceRecord]:
        return iter(self._records)

    def has(self, evidence_id: str) -> bool:
        return evidence_id in self._by_id

    def get(self, evidence_id: str) -> EvidenceRecord | None:
        return self._by_id.get(evidence_id)

    def require(self, evidence_id: str) -> EvidenceRecord:
        record = self._by_id.get(evidence_id)
        if record is None:
            raise UnknownEvidenceError(f"unknown evidence ID: {evidence_id!r}")
        return record

    def add(
        self,
        *,
        source_type: str,
        source_id: str,
        content: str | None = None,
        collection_status: CollectionStatus = "ok",
        timestamp: str | None = None,
        repository: str | None = None,
        commit_sha: str | None = None,
        file_path: str | None = None,
        provenance: Mapping[str, Any] | None = None,
    ) -> EvidenceRecord:
        """Add one evidence item, returning the existing record on exact replay."""
        if collection_status not in COLLECTION_STATUSES:
            raise EvidenceError(f"unknown collection_status: {collection_status!r}")
        if content is not None and not isinstance(content, str):
            raise EvidenceError("content must be text or null")
        raw = (content or "").encode("utf-8")
        digest = _sha256(raw)
        prov: dict[str, str] = {}
        for key, value in (provenance or {}).items():
            if not isinstance(key, str) or len(key) > 64:
                raise EvidenceError("provenance keys must be short strings")
            prov[key] = str(value)[:1000]
        if len(prov) > MAX_PROVENANCE_KEYS:
            raise EvidenceError("too many provenance entries")
        if len(raw) > self.max_content_bytes:
            prov["original_size_bytes"] = str(len(raw))
            prov["catalog_size_capped"] = "true"
            raw_limit = raw[: self.max_content_bytes]
            content = raw_limit.decode("utf-8", errors="ignore")
            if collection_status == "ok":
                collection_status = "truncated"
        assert content is None or isinstance(content, str)
        content_ref: str | None = None
        if content is not None and len(content) > self.max_inline_chars:
            if self._blob_store is not None:
                content_ref = self._blob_store.put(content)
                prov.setdefault("full_content", "stored_as_blob")
                content = _truncate_inline(
                    content, self.max_inline_chars, "full content stored in content_ref"
                )
            else:
                content = _truncate_inline(
                    content, self.max_inline_chars, "no blob store configured"
                )
                prov["full_content"] = "not_stored"
                if collection_status == "ok":
                    collection_status = "truncated"
        evidence_id = evidence_id_for(source_type, source_id, digest, collection_status)
        existing = self._by_id.get(evidence_id)
        if existing is not None:
            return existing
        if len(self._records) >= self.max_items:
            raise EvidenceError(f"evidence catalog limit reached ({self.max_items} items)")
        record = EvidenceRecord(
            evidence_id=evidence_id,
            source_type=source_type,
            source_id=source_id,
            timestamp=timestamp,
            repository=repository,
            commit_sha=commit_sha,
            file_path=file_path,
            content=content,
            content_ref=content_ref,
            content_hash=digest,
            collection_status=collection_status,
            provenance=prov,
        )
        self._records.append(record)
        self._by_id[evidence_id] = record
        return record

    def content_for(self, evidence_id: str) -> str | None:
        """Full content when available (loads a blob), else the inline preview."""
        record = self.require(evidence_id)
        ref = record.content_ref
        if ref is not None and ref.startswith("blob://") and self._blob_store is not None:
            with contextlib.suppress(EvidenceError):
                return self._blob_store.get(ref)
        return record.content

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": CATALOG_VERSION,
            "records": [record.to_dict() for record in self._records],
        }

    def to_json(self, *, indent: int = 2) -> str:
        import json

        return json.dumps(self.to_dict(), indent=indent, sort_keys=False)

    @classmethod
    def from_dict(
        cls,
        payload: object,
        *,
        blob_store: BlobStore | None = None,
        max_inline_chars: int = MAX_INLINE_CHARS,
    ) -> EvidenceCatalog:
        if not isinstance(payload, dict) or payload.get("version") != CATALOG_VERSION:
            raise EvidenceError(
                f"unsupported evidence catalog document (expected version {CATALOG_VERSION})"
            )
        raw_records = payload.get("records")
        if not isinstance(raw_records, list):
            raise EvidenceError("evidence catalog 'records' must be a list")
        if len(raw_records) > MAX_EVIDENCE_ITEMS:
            raise EvidenceError("evidence catalog exceeds the record limit")
        catalog = cls(blob_store=blob_store, max_inline_chars=max_inline_chars)
        for item in raw_records:
            record = EvidenceRecord.from_dict(item)
            if record.evidence_id in catalog._by_id:
                raise EvidenceError(f"duplicate evidence_id in catalog: {record.evidence_id}")
            catalog._records.append(record)
            catalog._by_id[record.evidence_id] = record
        return catalog
