"""Small local upload receipts. Never retrieve 'recent' from vector similarity or file mtime."""
from __future__ import annotations

import json
from uuid import uuid4

from app.core.config import settings
from app.rag.ingestion.checksum_store import ChecksumStore, _get_conn, record_upload_order

KEEP_BATCHES = 32


def _write(conn, collection, batch, part, total, results):
    # Neither text nor filenames are duplicated here. A deleted version
    # cannot be rediscovered by reading an old receipt.
    refs = [
        [i, r["document_id"], r["version_id"], r.get("status") == "up_to_date"]
        for i, r in enumerate(results)
        if r.get("status") in ("indexed", "up_to_date") and r.get("document_id") and r.get("version_id")
    ]
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    parts = conn.execute(
        "SELECT part, submitted, result_count, refs FROM upload_receipts WHERE collection_name=? AND batch_id=?",
        (collection, batch),
    ).fetchall()
    for existing in parts:
        start = existing["part"]
        if existing["submitted"] != total:
            raise ValueError("inconsistent batch size")
        if start == part and existing["result_count"] == len(results) and json.loads(existing["refs"]) == refs:
            return
        if start < part + len(results) and part < start + existing["result_count"]:
            raise ValueError("overlapping receipt pages")
    inserted = conn.execute("""
        INSERT INTO upload_receipts (collection_name, batch_id, part, submitted, result_count, refs)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (collection, batch, part, total, len(results), json.dumps(refs)))
    record_upload_order(conn, collection, batch, inserted.lastrowid, part, refs)
    conn.execute("""
        DELETE FROM upload_receipts WHERE collection_name = ? AND batch_id NOT IN (
            SELECT batch_id FROM upload_receipts WHERE collection_name = ?
            GROUP BY batch_id ORDER BY MAX(seq) DESC LIMIT ?
        )
    """, (collection, collection, KEEP_BATCHES))


def record_upload(results, *, batch_id=None, offset=0, total=None):
    """One click can produce several bounded HTTP submissions."""
    collection = settings.qdrant_collection
    batch = str(batch_id or uuid4())
    ChecksumStore()
    with _get_conn() as conn:
        _write(conn, collection, batch, offset, total or len(results), results)
    return batch


def upload_order(collection: str, active_versions: dict[str, str]) -> list[str]:
    """Rank live batches independently of the 32 receipts kept for chat."""
    if not active_versions:
        return []
    ranks = {}
    observed = ""
    with _get_conn() as conn:
        rows = conn.execute("""
            SELECT d.document_id, d.version_id, u.seq, u.position, u.observed_at,
                   CASE WHEN u.seq IS NULL AND d.last_ingested_at=strftime('%Y-%m-%dT%H:%M:%S',d.last_ingested_at)
                        THEN d.last_ingested_at END AS fallback
            FROM document_registry d LEFT JOIN document_upload_order u
              ON d.collection_name=u.collection_name AND d.document_id=u.document_id AND d.version_id=u.version_id
            WHERE d.collection_name=? AND d.origin='upload' AND d.version_id<>''
            ORDER BY u.seq
        """, (collection,))
        for row in rows:
            key = row["document_id"]
            if active_versions.get(key) != row["version_id"]:
                continue
            if row["seq"] is None:
                # Only a strictly later ingestion can overtake a known batch.
                # Same-second unknowns retain stable registry order after it.
                ranks[key] = (row["fallback"] or "", 0, 0)
                continue
            # The sequence stays authoritative even if the clock moves back.
            observed = max(observed, row["observed_at"])
            ranks[key] = (observed, row["seq"], -row["position"])
    return sorted(active_versions, key=lambda key: ranks.get(key, ("", 0, 0)), reverse=True)


def _find_or_seed(conn, collection):
    latest = conn.execute(
        "SELECT batch_id FROM upload_receipts WHERE collection_name=? ORDER BY seq DESC LIMIT 1",
        (collection,),
    ).fetchone()
    if latest:
        return latest[0]
    # Upgrade once from the last manually indexed second. The old registry
    # did not store a user batch id; ties are disclosed instead of guessed.
    rows = conn.execute("""
        SELECT document_id, version_id, last_ingested_at FROM document_registry
        WHERE collection_name=? AND origin='upload' AND version_id <> ''
        ORDER BY last_ingested_at DESC, source, document_id
    """, (collection,)).fetchall()
    if not rows:
        return None
    batch = "legacy-" + uuid4().hex
    tied = [dict(r, status="indexed") for r in rows if r["last_ingested_at"] == rows[0]["last_ingested_at"]]
    _write(conn, collection, batch, 0, len(tied), tied)
    return batch


def receipt(batch_id=None):
    """Resolve the latest or one pinned batch. Never substitute older surviving files."""
    collection = settings.qdrant_collection
    ChecksumStore()
    with _get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE" if batch_id is None else "BEGIN")
        batch = batch_id or _find_or_seed(conn, collection)
        if not batch:
            return None
        parts = conn.execute("""
            SELECT part, submitted, result_count, refs FROM upload_receipts
            WHERE collection_name=? AND batch_id=? ORDER BY part
        """, (collection, batch)).fetchall()
        if not parts:
            return None
        refs = [(p["part"] + i, key, version, same)
                for p in parts for i, key, version, same in json.loads(p["refs"])]
        seen = sum(p["result_count"] for p in parts)
        total = max(seen, max(p["submitted"] for p in parts))
        current = {}
        ids = sorted({key for _, key, _, _ in refs})
        for offset in range(0, len(ids), 400):
            keys = ids[offset:offset + 400]
            slots = ",".join("?" for _ in keys)
            for row in conn.execute(
                "SELECT document_id, version_id, source FROM document_registry "
                f"WHERE collection_name=? AND origin='upload' AND document_id IN ({slots})",
                [collection, *keys],
            ):
                current[row["document_id"]] = dict(row)
        documents, used = [], set()
        unavailable = 0
        for pos, key, version, same in refs:
            doc = current.get(key)
            if not doc or doc["version_id"] != version:
                unavailable += 1
                continue
            if key not in used:
                documents.append({**doc, "position": pos + 1, "unchanged": same})
                used.add(key)
        return {"batch_id": batch, "documents": documents, "submitted": total,
                "failed": seen - len(refs), "pending": total - seen, "unavailable": unavailable,
                "legacy": batch.startswith("legacy-")}


def previous_match(current_batch, matches):
    """Return at most one earlier, still active batch for local confirmation.

    This is explicitly separate from receipt(): an upload command must never
    silently substitute an earlier batch. Only metadata is inspected here.
    """
    collection = settings.qdrant_collection
    with _get_conn() as conn:
        rows = conn.execute("""
            SELECT batch_id, refs FROM upload_receipts
            WHERE collection_name=? AND batch_id<>? ORDER BY seq DESC
        """, (collection, current_batch)).fetchall()
        if not rows:
            return None
        matching = {(row["document_id"], row["version_id"]) for row in conn.execute("""
            SELECT source, document_id, version_id FROM document_registry
            WHERE collection_name=? AND origin='upload'
        """, (collection,)) if matches(row["source"])}
    for row in rows:
        if any((key, version) in matching for _, key, version, _ in json.loads(row["refs"])):
            return receipt(row["batch_id"])
    return None
