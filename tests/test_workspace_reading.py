import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from langchain_core.documents import Document

from app.core.config import settings
from app.main import app
from app.services.document_reader import DocumentReadError
from app.services.rag_service import _build_sources
from app.services.workspace.reading import _locate, checked_items, passages, supported_summary


class ReadingTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(settings, "app_api_key", ""))
        self.client = TestClient(app)
        path = "app.services.workspace.reading."
        self.device = self.enterContext(patch(path + "on_device", return_value=True))
        self.read = self.enterContext(patch(path + "read_document"))
        self.validate = self.enterContext(patch(path + "validate"))
        self.generate = self.enterContext(patch(path + "structured"))
        self.ref = dict(document_id=str(uuid4()), version_id="snapshot")
        self.text = "📖 第一章\r\n评审否决了同步重试。\n工作组最终采用**异步队列**，按订单号做幂等校验。"
        self.read.return_value = (self.text.encode(), "text/markdown", "test.md", "snapshot")
        self.generate.return_value = {"items": [
            {"answer": "最终采用异步队列。", "quote": "工作组最终采用异步队列，按订单号做幂等校验。"}]}

    def post(self, **kwargs):
        return self.client.post("/workspace/read", json={**self.ref, **kwargs})

    def test_scope_excludes_neighbor_and_cites_exact_original_unicode(self):
        reply = self.post(intent="explain", selection="异步队列，按订单号")
        self.assertIn("no-store", reply.headers["cache-control"])
        data = reply.json()
        self.assertEqual((data["scope"], data["status"]), ("selection", "answered"))
        item, = data["items"]
        self.assertTrue(self.text.replace("\r\n", "\n")[item["offset"]:].startswith(item["quote"]))
        self.assertIn("**异步队列**", item["quote"])
        payload = self.generate.call_args.args[1]
        self.assertNotIn("同步重试", str(payload))
        self.read.assert_called_once_with(self.ref["document_id"], as_text=True, expected_version="snapshot")
        self.assertEqual(self.validate.call_count, 2)

    def test_repeated_selection_uses_requested_occurrence(self):
        text = "版本甲：已通过验收。\n\n版本乙：已通过验收。"
        windows, _, scope = passages(text, "explain", "", "已通过验收", 1)
        self.assertEqual(scope, "selection")
        self.assertTrue(windows[0].text.startswith("版本乙"))
        self.assertIsNone(_locate(text, "已通过验收", 2))

    def test_cannot_pass_a_fake_path_version_selection_or_question(self):
        for fields in [dict(intent="question", question="  "), dict(intent="explain"),
                       dict(intent="summary", source="/tmp/a.md"), dict(intent="unknown"),
                       dict(intent="explain", selection="超" * 1601), dict(intent="summary", occurrence=-1)]:
            self.assertEqual(self.post(**fields).status_code, 422)
        self.read.assert_not_called()
        self.assertEqual(self.post(intent="explain", selection="不存在的片段").status_code, 409)
        self.generate.assert_not_called()

    def test_outdated_result_and_offline_are_not_sent_as_answers(self):
        self.validate.side_effect = [None, DocumentReadError(409, "已更新")]
        self.assertEqual(self.post(intent="summary").status_code, 409)
        self.validate.side_effect = None
        self.generate.side_effect = TimeoutError("sensitive path")
        response = self.post(intent="summary")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("sensitive", response.text)

    def test_remote_requires_explicit_choice(self):
        self.device.return_value = False
        self.assertEqual(self.post(intent="summary").status_code, 403)
        self.generate.assert_not_called()
        self.assertEqual(self.post(intent="summary", allow_remote=True).status_code, 200)

    def test_model_cannot_quote_another_file_or_overstate_a_proposal(self):
        self.generate.return_value = {"items": [
            {"answer": "上线日期为2026年4月。", "quote": "上线日期为2026年4月。"},
            {"answer": "决定采用同步重试。", "quote": "评审否决了同步重试。"},
            {"answer": "工作组采用了3台服务器。", "quote": "工作组最终采用异步队列，按订单号做幂等校验。"},
            None]}
        data = self.post(intent="question", question="财务系统选了谁？").json()
        self.assertEqual((data["status"], data["items"]), ("insufficient", []))
        self.assertFalse(supported_summary("最终采用夜间批处理。", "建议采用夜间批处理。"))
        self.assertFalse(supported_summary("验收负责人是李真。", "验收负责人是沈墨。"))

    def test_long_document_only_accepts_quotes_from_selected_windows(self):
        text = "无关事项。" * 900 + "技术组决定改用银杏队列。" + "事项纪要。" * 1400
        windows, _, scope = passages(text, "question", "银杏队列")
        self.assertEqual(scope, "excerpts")
        self.assertLess(sum(len(p.text) for p in windows), 4300)
        self.assertIn("银杏队列", windows[0].text + "".join(p.text for p in windows))
        summary, _, _ = passages(text, "summary", "")
        self.assertEqual(summary[0].offset, 0)
        self.assertTrue(text.endswith(summary[-1].text))
        raw = {"items": [{"answer": "决定改用银杏队列。", "quote": "技术组决定改用银杏队列。"}]}
        self.assertFalse(checked_items(raw, summary[:1], ""))
        self.assertTrue(checked_items(raw, windows, ""))

    def test_ordinary_retrieval_carries_reader_identity(self):
        doc = Document(page_content="内容", metadata=self.ref)
        source, = _build_sources([(doc, .7)])
        for key, expected in self.ref.items():
            self.assertEqual(source.model_dump()[key], expected)
