"""Exercise the real HTTP → file → ingestion → registry → receipt lifecycle offline."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from app.rag.ingestion import ingest_pipeline as pipeline
from app.rag.ingestion.checksum_store import _get_conn
from app.services.upload_receipts import receipt, record_upload


def ref(result):
    return {key: result[key] for key in ("document_id", "version_id")}


class BatchLifecycleTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.files = root / "raw"
        self.client = TestClient(app)
        self.enterContext(patch("app.rag.ingestion.checksum_store.DB_PATH", root / "state.db"))
        self.enterContext(patch("app.utils.file_utils.UPLOAD_DIR", self.files))
        self.enterContext(patch.object(settings, "qdrant_collection", "isolated"))
        self.enterContext(patch.object(pipeline, "UPLOAD_ROOT", self.files))
        self.enterContext(patch.object(pipeline, "find_indexed_documents_by_source", return_value=[]))
        self.enterContext(patch.object(pipeline, "delete_chunks_by_document_version", return_value=1))
        self.embed = self.enterContext(patch.object(
            pipeline, "embed_texts", side_effect=lambda texts, **kw: [[0.5] for _ in texts]))
        self.enterContext(patch.object(pipeline, "bulk_upsert_chunks", side_effect=lambda docs, *_: len(docs)))
        self.delete = self.enterContext(patch("app.services.document_service.delete_chunks_by_document_id", return_value=1))

    def upload(self, *pairs, **data):
        files = [("files", (name.split("/")[-1], body.encode())) for name, body in pairs]
        data.setdefault("relative_paths", [name for name, _ in pairs])
        response = self.client.post("/documents/upload-batch", files=files, data=data)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn(str(self.files), response.text)
        return response.json()

    def remove(self, *docs):
        response = self.client.post("/documents/delete-batch", json={"documents": [ref(d) for d in docs]})
        self.assertEqual(response.status_code, 200, response.text)
        return [r["status"] for r in response.json()["results"]]

    def test_nested_names_and_repeated_bytes(self):
        a = ("北区/会议/记录.md", "今天确认上线时间。")
        b = ("南区/会议/记录.md", a[1])
        first, second = self.upload(a, b)["results"]
        self.assertEqual(first["status"], "indexed")
        self.assertNotEqual(first["document_id"], second["document_id"])
        again = self.upload(a)["results"][0]
        self.assertEqual(again["status"], "up_to_date")
        self.assertTrue(receipt()["documents"][0]["unchanged"])
        self.assertEqual(self.embed.call_count, 2)
        self.assertEqual(self.remove(first), ["deleted"])
        self.assertEqual(len(list(self.files.iterdir())), 1)
        self.assertEqual(receipt()["unavailable"], 1)
        self.assertEqual(receipt()["documents"], [])

    def test_copy_and_replace_have_distinct_identity_rules(self):
        name, body = "项目/计划.txt", "安排周一上线。"
        original = self.upload((name, body))["results"][0]
        new = ("项目/计划 (2).txt", body)
        same = self.upload(new, copy_sources=[name])["results"][0]
        self.assertEqual(ref(same), ref(original))
        self.assertEqual(same["source"], name)
        self.assertEqual(len(list(self.files.iterdir())), 1)
        copy = self.upload((new[0], "改为周二。"), copy_sources=[name])["results"][0]
        self.assertNotEqual(original["document_id"], copy["document_id"])
        surprise = self.upload((name, "覆盖？"))["results"][0]
        self.assertEqual(surprise["code"], "conflict")
        updated = self.upload((name, "周四。"), expected_versions=[original["version_id"]])["results"][0]
        self.assertEqual(updated["document_id"], original["document_id"])
        self.assertNotEqual(updated["version_id"], original["version_id"])
        conflict = self.upload((name, "旧页面"), expected_versions=[original["version_id"]])["results"][0]
        self.assertEqual(conflict["code"], "conflict")
        self.assertEqual(sorted(p.read_text() for p in self.files.iterdir()), ["周四。", "改为周二。"])
        self.assertEqual(self.remove(original, copy), ["changed", "deleted"])
        self.delete.assert_called_once_with(copy["document_id"], "isolated")
        self.assertEqual(self.remove(updated, copy), ["deleted", "not_found"])

    def test_partial_failure_and_original_positions_across_requests(self):
        batch = str(uuid4())
        self.upload(("甲.md", "成功"), ("坏.pdf", "失败"), batch_id=batch, total=3)
        self.assertEqual(receipt()["pending"], 1)
        self.upload(("乙.md", "继续"), batch_id=batch, offset=2, total=3)
        result = receipt(batch)
        self.assertEqual(result["batch_id"], batch)
        self.assertEqual([f["position"] for f in result["documents"]], [1, 3])
        self.assertEqual([result[k] for k in ("submitted", "pending", "failed")], [3, 0, 1])
        self.assertNotIn("甲.md", str(self.receipt_rows()))
        self.upload(("新.pdf", "spoof"))
        self.assertEqual(receipt()["failed"], 1)
        self.assertFalse(receipt()["documents"])
        self.assertEqual(receipt(batch), result)
        with patch.object(settings, "qdrant_collection", "different"):
            self.assertIsNone(receipt())
            self.assertIsNone(receipt(batch))

    def receipt_rows(self):
        with _get_conn() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM upload_receipts")]

    def test_single_upload_conflict_and_failed_record_never_remove_a_valid_original(self):
        files = {"file": ("计划.md", "周二。".encode())}
        with patch("app.api.documents.record_upload", side_effect=RuntimeError):
            result = self.client.post("/documents/upload", files=files).json()
        self.assertIsNone(result["batch_id"])
        self.assertEqual(receipt()["documents"][0]["source"], "计划.md")
        self.assertTrue(receipt()["legacy"])
        response = self.client.post("/documents/upload", files={"file": ("计划.md", b"new")})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(receipt()["failed"], 1)
        self.assertEqual([p.read_text() for p in self.files.iterdir()], ["周二。"])

    def test_malformed_manifests_and_cross_directory_copy(self):
        files = {"files": ("x.md", b"test")}
        for data in ({"expected_versions": ["v1", "v2"]}, {"copy_sources": ["a.md", "b.md"]},
                     {"offset": 1}, {"total": 1, "offset": 1, "batch_id": str(uuid4())}):
            response = self.client.post("/documents/upload-batch", files=files, data=data)
            self.assertEqual(response.status_code, 400)
        self.assertEqual(self.upload(("x.md", "a"), copy_sources=["私有/x.md"])["results"][0]["status"], "error")
        self.embed.assert_not_called()

    def test_strict_delete_and_isolated_storage_failure(self):
        a, b = self.upload(("一.txt", "一"), ("二.txt", "二"))["results"]
        for docs in [[], [ref(a), ref(a)], [dict(ref(a), source="二.txt")], [{"source": "一.txt"}],
                     [dict(ref(a), version_id="")], [dict(ref(a), document_id=str(uuid4())) for _ in range(101)]]:
            self.assertEqual(self.client.post("/documents/delete-batch", json={"documents": docs}).status_code, 422)
        self.delete.assert_not_called()
        self.delete.side_effect = [RuntimeError("private diagnostic"), 1]
        self.assertEqual(self.remove(a, b), ["error", "deleted"])
        self.assertEqual([p.read_text() for p in self.files.iterdir()], ["一"])

    def test_never_overwrite_directory_import_or_remove_its_original(self):
        self.files.mkdir()
        external = self.files / "外部.md"
        external.write_text("来自本地扫描")
        record = pipeline.ingest_file_paths(
            file_paths=[str(external)], origin="directory", source_map={str(external): "外部.md"},
        )["documents"][0]
        self.assertIsNone(receipt())
        self.assertEqual(self.upload(("外部.md", "上传"))["results"][0]["code"], "conflict")
        self.assertEqual(self.remove(record), ["deleted"])
        self.assertEqual(external.read_text(), "来自本地扫描")

    def test_recorded_positions_cannot_be_overwritten(self):
        batch = str(uuid4())
        data = self.upload(("周一.txt", "一"), ("周二.txt", "二"), batch_id=batch, total=3)
        record_upload(data["results"], batch_id=batch, total=3)
        with self.assertRaises(ValueError):
            record_upload([data["results"][0]], batch_id=batch, total=3, offset=1)
        with self.assertRaises(ValueError):
            record_upload([data["results"][1]], batch_id=batch, total=20, offset=2)
        self.assertEqual(receipt()["pending"], 1)
        self.assertEqual([d["position"] for d in receipt()["documents"]], [1, 2])

    def test_max_receipts_and_list_metadata(self):
        result = self.upload(("本周.txt", "记录"))
        row = result["results"][0]
        listed = [{**ref(row), "source": row["source"], "legacy": False}]
        with patch("app.services.document_service.list_indexed_documents", return_value=listed):
            docs = self.client.get("/documents").json()
        self.assertEqual(docs, [{**ref(row), "source": row["source"], "origin": "upload"}])
        with patch("app.services.upload_receipts.KEEP_BATCHES", 2):
            record_upload([row])
            record_upload([row])
        self.assertIsNone(receipt(result["batch_id"]))
        self.assertEqual(len(self.receipt_rows()), 2)
