"""Document library ordering, with only a temporary registry and an in-memory index."""
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from app.core.config import settings
from app.rag.ingestion import checksum_store
from app.services import document_service
from app.services.upload_receipts import KEEP_BATCHES, receipt, record_upload


class LibraryOrderTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(checksum_store, "DB_PATH", self.root / "state.db"))
        self.enterContext(patch.object(settings, "qdrant_collection", "library"))
        self.store = checksum_store.ChecksumStore()
        self.index = {}
        self.enterContext(patch.object(
            document_service, "list_indexed_documents",
            side_effect=lambda _: sorted(self.index.values(), key=lambda d: (d["source"], d["document_id"])),
        ))

    def add(self, key, path, *, version="v1", origin="upload", when="2026-01-01T00:00:00"):
        self.index[key] = {"document_id": key, "source": path, "chunks": 1, "legacy": False}
        self.store.activate_document({
            "collection_name": "library", "document_id": key, "identity_key": key,
            "source": path, "version_id": version, "origin": origin, "last_ingested_at": when,
            "stored_path": str(self.root / key), "content_md5": "test", "chunk_count": 1,
            "pipeline_fingerprint": "example", "scan_root": "",
        })
        return {"document_id": key, "version_id": version, "status": "indexed"}

    def ids(self):
        return [row["document_id"] for row in document_service.list_documents()]

    def order_rows(self):
        with checksum_store._get_conn() as conn:
            return {row["document_id"]: dict(row) for row in conn.execute("SELECT * FROM document_upload_order")}

    def migrate_existing_receipts(self):
        # Simulate the previous schema in the temporary database only.
        with checksum_store._get_conn() as conn:
            conn.execute("DROP TABLE document_upload_order")
        self.store = checksum_store.ChecksumStore()

    def test_interleaved_batches_use_successful_commit_order_and_manifest_positions(self):
        # Commit and index order deliberately differ from manifest order.
        third = self.add("third", "z/3.md")
        second = self.add("second", "a/记录.md")
        first = self.add("first", "z/记录.md")
        other = self.add("other", "0.md")
        record_upload([third], batch_id="split", offset=3, total=4)
        record_upload([other])
        self.assertEqual(self.ids(), ["other", "third", "second", "first"])
        record_upload([first, {"status": "error"}, second], batch_id="split", total=4)
        self.assertEqual(self.ids(), ["first", "second", "third", "other"])

    def test_unchanged_resubmission_moves_one_version_to_front_only_once(self):
        old = self.add("old", "z.md")
        newer = self.add("newer", "a.md")
        record_upload([old])
        record_upload([newer])
        self.assertEqual(self.ids(), ["newer", "old"])
        same = dict(old, status="up_to_date")
        record_upload([same, newer, same])
        self.assertEqual(self.ids(), ["old", "newer"])

    def test_reuploading_the_last_page_never_demotes_the_rest_of_the_batch(self):
        first = self.add("first", "z/一.txt")
        last = self.add("last", "a/二.txt")
        other = self.add("other", "0.md")
        record_upload([first], batch_id="split", total=2)
        record_upload([other])
        record_upload([last], batch_id="split", offset=1, total=2)
        self.assertEqual(self.ids(), ["first", "last", "other"])
        record_upload([dict(last, status="up_to_date")])
        self.assertEqual(self.ids(), ["last", "first", "other"])

    def test_concurrent_pages_and_idempotent_retry_keep_manifest_order(self):
        docs = [self.add(str(i), f"{8 - i}.md") for i in range(6)]

        def part(offset):
            record_upload(docs[offset:offset + 2], batch_id="split", offset=offset, total=len(docs))

        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(part, [4, 0, 2]))
        expected = [d["document_id"] for d in docs]
        self.assertEqual(self.ids(), expected)
        record_upload([self.add("later", "later.md")])
        part(0)
        self.assertEqual(self.ids(), ["later", *expected])

    def test_failed_page_stale_or_foreign_refs_do_not_promote_a_batch(self):
        first = self.add("old", "a.md")
        newer = self.add("newer", "z.md")
        directory = self.add("dir", "0.md", origin="directory")
        old_version = self.add("changed", "b.md")
        self.add("changed", "b.md", version="v2")
        record_upload([first], batch_id="partial", total=6)
        record_upload([newer])
        record_upload([dict(first, status="error"), directory, old_version,
                       {"status": "indexed"}, dict(first, document_id="missing")],
                      batch_id="partial", offset=1, total=6)
        with patch.object(settings, "qdrant_collection", "foreign"):
            record_upload([first])
        self.assertEqual(self.ids(), ["newer", "old", "changed", "dir"])
        docs = document_service.list_documents()
        self.assertEqual(docs[2]["version_id"], "v2")
        self.assertEqual(docs[3]["origin"], "directory")

    def test_untracked_uploads_fall_back_to_registry_time_then_stable_path_and_id(self):
        self.index["legacy"] = {"document_id": "legacy", "source": "0.md", "legacy": True}
        self.add("directory", "1.md", origin="directory", when="2030-01-01T00:00:00")
        self.add("second", "a.md")
        self.add("first", "a.md")
        old = self.add("old", "z.md", when="2026-01-02T00:00:00")
        recent = self.add("recent", "m.md")
        with patch("app.services.upload_receipts.KEEP_BATCHES", 1):
            record_upload([old])
            record_upload([recent])
        self.assertEqual(self.ids(), ["recent", "old", "first", "second", "legacy", "directory"])
        docs = document_service.list_documents()
        self.assertEqual(docs[-2], {"document_id": "legacy", "source": "0.md"})
        self.assertTrue(all("stored_path" not in doc and "last_ingested_at" not in doc for doc in docs))

    def test_same_second_uploads_remain_ordered_beyond_success_and_failure_retention(self):
        count = KEEP_BATCHES + 5
        docs = [self.add(f"doc{i}", f"名册/记录{i:03}.txt") for i in range(count)]
        batches = [record_upload([doc]) for doc in docs]
        newest_first = [doc["document_id"] for doc in reversed(docs)]
        self.assertIsNone(receipt(batches[0]))
        self.assertEqual(self.ids(), newest_first)
        same = dict(docs[0], status="up_to_date")
        record_upload([same, same])
        expected = [same["document_id"], *newest_first[:-1]]
        self.assertEqual(self.ids(), expected)
        for _ in range(KEEP_BATCHES):
            record_upload([{"status": "error"}])
        self.assertEqual(receipt()["failed"], 1)
        self.assertEqual(receipt()["documents"], [])
        self.assertIsNone(receipt(batches[-1]))
        self.assertEqual(self.ids(), expected)
        rows = self.order_rows()
        self.assertEqual(len(rows), count)
        self.assertNotIn("名册", str(rows))
        self.assertNotIn(str(self.root), str(rows))
        with checksum_store._get_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM upload_receipts").fetchone()[0], KEEP_BATCHES)

    def test_order_tracks_only_current_manual_versions_and_removes_deleted_rows(self):
        first, second = self.add("first", "first.md"), self.add("second", "second.md")
        directory = self.add("dir", "扫描.md", origin="directory")
        record_upload([first, second, directory, dict(first, document_id="absent")])
        self.assertEqual(set(self.order_rows()), {"first", "second"})
        updated = self.add("first", "first.md", version="v2")
        self.assertEqual(set(self.order_rows()), {"second"})
        record_upload([updated])
        record_upload([first])  # A delayed v1 result cannot restore the superseded rank.
        self.assertEqual(self.order_rows()["first"]["version_id"], "v2")
        self.assertEqual(self.ids(), ["first", "second", "dir"])
        self.store.delete_document("first", "library")
        self.store.delete(str(self.root / "second"), "library")
        self.assertEqual(self.order_rows(), {})
        self.add("first", "first.md", version="v2")
        self.store = checksum_store.ChecksumStore()
        self.assertEqual(self.order_rows(), {})  # Reopening the store must not replay stale receipts.

    def test_legacy_receipt_backfill_restores_interleaved_manifest_without_rewriting_history(self):
        first = self.add("first", "z/一.md")
        second = self.add("second", "a/二.md")
        other = self.add("other", "0.md")
        self.assertTrue(receipt()["legacy"])
        record_upload([second], batch_id="split", offset=2, total=3)
        record_upload([other])
        record_upload([first, {"status": "error"}], batch_id="split", total=3)
        before = receipt()
        self.migrate_existing_receipts()
        self.assertEqual(receipt(), before)
        self.assertEqual(self.ids(), ["first", "second", "other"])
        with patch("app.services.upload_receipts.KEEP_BATCHES", 1):
            record_upload([{"status": "error"}])
        self.assertIsNone(receipt("split"))
        self.assertEqual(self.ids(), ["first", "second", "other"])

    def test_unrecorded_uploads_can_overtake_only_strictly_earlier_receipts(self):
        a = self.add("a", "z.md")
        b = self.add("b", "y.md")
        with patch.object(checksum_store, "time") as clock:
            clock.strftime.return_value = "2026-01-01T12:00:10"
            record_upload([a])
            clock.strftime.return_value = "2026-01-01T12:00:20"
            record_upload([b])
            self.add("gap", "a.md", when="2026-01-01T12:00:15")
            self.add("tie", "b.md", when="2026-01-01T12:00:20")
            orphan = self.add("new", "c.md", when="2026-01-01T12:00:21")
            with patch("app.services.upload_receipts.record_upload_order", side_effect=RuntimeError):
                with self.assertRaises(RuntimeError):
                    record_upload([orphan])
            self.assertEqual(receipt()["documents"][0]["document_id"], "b")
            self.assertEqual(self.ids(), ["new", "b", "tie", "gap", "a"])
            clock.strftime.return_value = "2026-01-01T12:00:22"
            record_upload([dict(a, status="up_to_date")])
            self.assertEqual(self.ids(), ["a", "new", "b", "tie", "gap"])
            clock.strftime.return_value = "2026-01-01T12:00:00"
            record_upload([dict(b, status="up_to_date")])
            self.assertEqual(self.ids(), ["b", "a", "new", "tie", "gap"])

    def test_unmatched_index_rows_never_inherit_a_receipt_or_registry_version(self):
        older = self.add("old", "z.md")
        absent = self.add("absent", "a.md")
        del self.index["absent"]
        renamed = self.add("renamed", "b.md")
        self.index["renamed"]["source"] = "other.md"
        record_upload([older])
        record_upload([absent, renamed])
        docs = document_service.list_documents()
        self.assertEqual([d["document_id"] for d in docs], ["old", "renamed"])
        self.assertNotIn("version_id", docs[-1])

    def test_listing_never_seeds_history_and_damaged_pages_do_not_hide_files(self):
        first = self.add("first", "a.md")
        latest = self.add("latest", "z.md")
        self.assertEqual(self.ids(), ["first", "latest"])
        with checksum_store._get_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM upload_receipts").fetchone()[0], 0)
        record_upload([latest])
        for payload in ("bad json", "{}", "[[0], [0, [], null, false]]"):
            batch = record_upload([first])
            with checksum_store._get_conn() as conn:
                conn.execute("UPDATE upload_receipts SET refs=? WHERE batch_id=?", (payload, batch))
            self.assertEqual(self.ids(), ["first", "latest"])
            self.migrate_existing_receipts()
            self.assertEqual(self.ids(), ["latest", "first"])
