"""Registered document reading, preview formats and trust boundaries."""
from hashlib import md5
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

from fastapi.testclient import TestClient
from pypdf import PdfWriter

from app.core.config import settings
from app.main import app
from app.utils import file_utils


class DocumentReaderTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.path = self.root / "会议.md"
        self.path.write_text("## 发言 9\n\n原话。\n", encoding="utf-8")
        self.id = str(uuid4())
        self.url = f"/documents/{self.id}/content"
        self.fetch = self.enterContext(patch(
            "app.services.document_reader.ChecksumStore")).return_value.get_by_document_id
        self.register(self.path)

    def register(self, path):
        self.fetch.return_value = dict(
            document_id=self.id, source="目录/" + path.name, origin="directory",
            version_id="version", stored_path=str(path), scan_root=str(self.root),
            content_md5=md5(path.read_bytes()).hexdigest(),
        )

    def test_markdown_original_bytes_and_metadata(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, self.path.read_bytes())
        self.assertTrue(response.headers["content-type"].startswith("text/markdown"))
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertNotIn(str(self.root), response.headers["content-disposition"])
        self.fetch.assert_called_with(self.id, settings.qdrant_collection)

    def test_pdf_font_radicals_do_not_change_offsets(self):
        from app.services.document_reader import readable_pdf
        text = "新⽵⻔店 会议⽇期：2026年6⽉5⽇ 双⼈复核"
        decoded = readable_pdf(text)
        self.assertEqual(decoded, "新竹门店 会议日期：2026年6月5日 双人复核")
        self.assertEqual(len(text), len(decoded))

    def test_preview_refuses_to_rebind_an_old_citation_to_a_new_file(self):
        self.assertEqual(self.client.get(self.url + "?version_id=old").status_code, 409)
        response = self.client.get(self.url + "?version_id=version")
        self.assertEqual(response.headers["X-Document-Version"], "version")
        self.assertEqual(self.client.get(self.url).headers["X-Document-Version"], "version")

    def test_unknown_paths_and_legacy_rows_do_not_expose_files(self):
        self.assertEqual(self.client.get("/documents/name.md/content").status_code, 422)
        self.fetch.assert_not_called()
        self.fetch.return_value.update(version_id="")
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.fetch.return_value = None
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_api_key_required_before_registry_lookup(self):
        with patch.object(settings, "app_api_key", "test-only"):
            self.assertEqual(self.client.get(self.url).status_code, 401)
            self.fetch.assert_not_called()
            self.assertEqual(self.client.get(self.url, headers={"X-API-Key":"test-only"}).status_code, 200)

    def test_uploaded_text_is_scoped_to_upload_root(self):
        path = self.root / "uuid.txt"
        path.write_text("你好", encoding="utf-8")
        self.register(path)
        self.fetch.return_value.update(origin="upload", source="folder/原文.txt")
        self.assertEqual(self.client.get(self.url).status_code, 404)
        with patch.object(file_utils, "UPLOAD_DIR", self.root):
            self.assertEqual(self.client.get(self.url).text, "你好")

    def test_missing_file_outside_root_and_symlink_are_rejected(self):
        self.fetch.return_value.update(scan_root=str(self.root / "other"))
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.register(self.path)
        other = self.path.rename(self.root / "other.md")
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.path.symlink_to(other)
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_size_and_changes_before_or_during_read(self):
        with patch.object(settings, "upload_max_bytes", 4):
            self.assertEqual(self.client.get(self.url).status_code, 413)
        self.path.write_text("更新后内容")
        self.assertEqual(self.client.get(self.url).status_code, 409)
        self.register(self.path)
        self.fetch.side_effect = [self.fetch.return_value, dict(version_id="other")]
        self.assertEqual(self.client.get(self.url).status_code, 409)

    def test_docx_download_and_unicode_text(self):
        path = self.root / "简报.docx"
        with ZipFile(path, "w") as archive:
            archive.writestr("word/document.xml",
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:body><w:p><w:r><w:t>简报正文</w:t></w:r></w:p></w:body></w:document>')
        self.register(path)
        self.assertEqual(self.client.get(self.url).content, path.read_bytes())
        self.assertEqual(self.client.get(self.url + "?as_text=true").text, "简报正文")

    def test_pdf_download_and_empty_text_layer(self):
        path = self.root / "图纸.pdf"
        writer = PdfWriter()
        writer.add_blank_page(width=300, height=300)
        with path.open("wb") as stream:
            writer.write(stream)
        self.register(path)
        response = self.client.get(self.url)
        self.assertEqual(response.headers["content-type"], "application/pdf")
        self.assertEqual(response.content, path.read_bytes())
        self.assertEqual(self.client.get(self.url + "?as_text=true").status_code, 422)
