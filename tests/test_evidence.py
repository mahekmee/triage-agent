"""Normalized evidence catalog tests: immutable records, stable IDs, blobs, replay."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from cairn.evidence import (
    BlobStore,
    EvidenceCatalog,
    EvidenceError,
    EvidenceRecord,
    UnknownEvidenceError,
    evidence_id_for,
)


def test_evidence_id_is_deterministic_and_content_addressed() -> None:
    catalog = EvidenceCatalog()
    first = catalog.add(
        source_type="local_log",
        source_id="failure.log",
        content="ERROR failed to write: no space left on device\n",
        timestamp="2026-10-17T02:16:05Z",
        repository="acme/app",
        commit_sha="4fd97a5d6db7508393d68da8b9da757e7249acf5",
    )
    assert first.evidence_id == evidence_id_for(
        "local_log", "failure.log", first.content_hash, "ok"
    )
    assert first.evidence_id.startswith("ev_") and len(first.evidence_id) == 15
    assert first.collection_status == "ok"
    assert first.content is not None and "no space left" in first.content
    assert first.provenance == {}

    # Exact replay returns the same record instead of duplicating it.
    again = catalog.add(
        source_type="local_log",
        source_id="failure.log",
        content="ERROR failed to write: no space left on device\n",
        timestamp="2026-10-17T02:16:05Z",
    )
    assert again is first
    assert len(catalog) == 1

    # Same source, different content => different ID.
    other = catalog.add(
        source_type="local_log",
        source_id="failure.log",
        content="ERROR timeout\n",
    )
    assert other.evidence_id != first.evidence_id
    assert len(catalog) == 2


def test_evidence_records_are_immutable() -> None:
    catalog = EvidenceCatalog()
    record = catalog.add(
        source_type="local_log",
        source_id="a.log",
        content="line",
        provenance={"collector": "test"},
    )
    with pytest.raises(AttributeError):
        record.content = "tampered"  # type: ignore[misc]
    with pytest.raises(TypeError):
        record.provenance["collector"] = "changed"  # type: ignore[index]


def test_ok_record_requires_content_and_status_is_validated() -> None:
    catalog = EvidenceCatalog()
    with pytest.raises(EvidenceError, match="needs content"):
        catalog.add(source_type="local_log", source_id="a.log", content=None)
    with pytest.raises(EvidenceError, match="unknown collection_status"):
        catalog.add(
            source_type="local_log",
            source_id="a.log",
            content="x",
            collection_status="made_up",  # type: ignore[arg-type]
        )
    missing = catalog.add(
        source_type="github_log",
        source_id="run/1/job/2",
        content=None,
        collection_status="expired",
        provenance={"reason": "410 Gone"},
    )
    assert missing.content is None
    assert missing.collection_status == "expired"


def test_large_content_is_stored_once_in_blob_store(tmp_path: Path) -> None:
    store = BlobStore(tmp_path / "blobs")
    catalog = EvidenceCatalog(store, max_inline_chars=256)
    big = "2026-10-17T02:16:05Z ERROR " + ("x" * 5000) + "\nTAIL-MARKER\n"
    record = catalog.add(
        source_type="github_log",
        source_id="run/1/job/2",
        content=big,
        provenance={"job": "test"},
    )
    assert record.content is not None and len(record.content) <= 400
    assert "omitted" in record.content
    assert record.content_ref is not None and record.content_ref.startswith("blob://")
    blob_files = list((tmp_path / "blobs").iterdir())
    assert len(blob_files) == 1
    # The full text is still available for quote verification and is not duplicated.
    assert catalog.content_for(record.evidence_id) == big
    assert len(record.content_hash) == 64


def test_large_content_without_blob_store_is_truncated_and_flagged() -> None:
    catalog = EvidenceCatalog(max_inline_chars=128)
    text = "HEAD\n" + ("y" * 1000) + "\nTAIL\n"
    record = catalog.add(source_type="local_log", source_id="big.log", content=text)
    assert record.collection_status == "truncated"
    assert record.content_ref is None
    assert record.content is not None and "omitted" in record.content
    assert "HEAD" in record.content and "TAIL" in record.content
    assert record.provenance["full_content"] == "not_stored"


def test_catalog_serialization_round_trips_deterministically(tmp_path: Path) -> None:
    store = BlobStore(tmp_path / "blobs")
    catalog = EvidenceCatalog(store, max_inline_chars=100)
    a = catalog.add(
        source_type="github_run",
        source_id="run/123",
        content='{"conclusion":"failure"}',
        timestamp="2026-10-17T02:20:00Z",
        repository="acme/app",
        commit_sha="4fd97a5d6db7508393d68da8b9da757e7249acf5",
    )
    b = catalog.add(
        source_type="github_log",
        source_id="run/123/job/456",
        content="ERROR " + ("z" * 500),
        provenance={"job": "test"},
    )
    payload = catalog.to_dict()
    replayed = EvidenceCatalog.from_dict(payload, blob_store=store)
    assert replayed.to_dict() == payload
    assert replayed.to_json() == catalog.to_json()
    assert replayed.require(a.evidence_id) == a
    assert replayed.require(b.evidence_id) == b
    assert replayed.content_for(b.evidence_id) == "ERROR " + ("z" * 500)


def test_catalog_from_dict_rejects_tampering(tmp_path: Path) -> None:
    catalog = EvidenceCatalog()
    catalog.add(source_type="local_log", source_id="a.log", content="original")
    payload = catalog.to_dict()
    payload["records"][0]["content"] = "tampered"
    with pytest.raises(EvidenceError, match="does not match content_hash"):
        EvidenceCatalog.from_dict(payload)
    with pytest.raises(EvidenceError, match="unsupported evidence catalog"):
        EvidenceCatalog.from_dict({"version": 99, "records": []})
    with pytest.raises(EvidenceError, match="records"):
        EvidenceCatalog.from_dict({"version": 1, "records": "nope"})


def test_require_unknown_evidence_raises_typed_error() -> None:
    catalog = EvidenceCatalog()
    with pytest.raises(UnknownEvidenceError):
        catalog.require("ev_000000000000")
    assert not catalog.has("ev_000000000000")


def test_blob_store_rejects_traversal_and_symlinks(tmp_path: Path) -> None:
    store = BlobStore(tmp_path / "blobs")
    with pytest.raises(EvidenceError, match="malformed blob"):
        store.get("blob://../outside")
    with pytest.raises(EvidenceError, match="blob not found"):
        store.get("blob://" + "a" * 64)
    ref = store.put("content")
    assert store.get(ref) == "content"

    target = tmp_path / "outside.txt"
    target.write_text("secret", encoding="utf-8")
    link = tmp_path / "blobs" / f"{'b' * 64}.txt"
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError) as exc:  # pragma: no cover - host policy
        pytest.skip(f"symlinks unavailable on this host: {exc}")
    with pytest.raises(EvidenceError, match="symlink"):
        store.get(f"blob://{'b' * 64}")


def test_blob_store_caps_blob_size(tmp_path: Path) -> None:
    store = BlobStore(tmp_path / "blobs", max_bytes=8)
    with pytest.raises(EvidenceError, match="limit"):
        store.put("123456789")


def test_record_from_dict_validates_shape() -> None:
    with pytest.raises(EvidenceError, match="must be a JSON object"):
        EvidenceRecord.from_dict([])
    with pytest.raises(EvidenceError, match="keys mismatch"):
        EvidenceRecord.from_dict({"evidence_id": "ev_000000000000"})


def test_evidence_catalog_limit_is_enforced() -> None:
    catalog = EvidenceCatalog(max_items=2)
    catalog.add(source_type="local_log", source_id="a", content="one")
    catalog.add(source_type="local_log", source_id="b", content="two")
    with pytest.raises(EvidenceError, match="limit reached"):
        catalog.add(source_type="local_log", source_id="c", content="three")
