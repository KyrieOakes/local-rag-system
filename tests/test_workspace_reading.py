import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from langchain_core.documents import Document

from app.core.config import settings
from app.main import app
from app.services.document_reader import DocumentReadError
from app.services.rag_service import _build_sources
from app.services.workspace import model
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

    def test_summary_keeps_verified_points_and_repairs_only_the_rejected_prose(self):
        first = "导入前可以查看所有文件的路径。"
        second = "`POST /documents/delete-batch` 按版本逐项核对，单次最多 100 份。"
        third = "重试只处理未完成的文件。"
        text = "# 导入和删除\n\n" + "\n".join([first, second, third])
        self.read.return_value = (text.encode(), "text/markdown", "日志.md", "snapshot")
        self.generate.side_effect = [
            {"items": [{"quote": first, "answer": "可以在导入前查看文件路径。"},
                       {"quote": second, "answer": "单次最多 200 份。"},
                       {"quote": third, "answer": "只重试未完成的文件。"}]},
            {"answers": ["单次最多 100 份。"]},
        ]
        result = self.post(intent="summary").json()
        self.assertEqual(self.generate.call_count, 2)
        self.assertEqual(self.generate.call_args.args[1]["材料"], [second])
        self.assertNotIn("200", str(result))
        self.assertEqual([i["quote"] for i in result["items"]], [first, second, third])
        self.assertEqual(result["items"][1]["answer"], "单次最多 100 份。")
        for item in result["items"]:
            self.assertTrue(text[item["offset"]:].startswith(item["quote"]))

    def test_failed_paraphrase_cannot_reassign_evidence_or_erase_other_summary_points(self):
        quote = "评审否决了同步重试。"
        self.generate.side_effect = [
            {"items": [self.generate.return_value["items"][0],
                       {"answer": "评审同意同步重试。", "quote": quote},
                       {"answer": "系统已上线。", "quote": "系统已上线。"}]},
            {"answers": ["评审通过同步重试。"]},
        ]
        result = self.post(intent="summary").json()
        self.assertEqual(len(result["items"]), 2)
        self.assertEqual(result["items"][0]["answer"], "最终采用异步队列。")
        self.assertTrue(result["items"][1]["excerpt"])
        self.assertEqual(result["items"][1]["quote"], quote)
        self.assertNotRegex(str(result), "已上线|通过同步|同意同步")

    def test_summary_rechecks_version_before_correcting_a_truncated_response(self):
        self.generate.side_effect = model.StructuredOutputError("truncated")
        self.validate.side_effect = [None, DocumentReadError(409, "已更新")]
        self.assertEqual(self.post(intent="summary").status_code, 409)
        self.generate.assert_called_once()

    def test_incomplete_summary_has_one_retry_and_never_exposes_model_output(self):
        self.generate.side_effect = model.StructuredOutputError("private draft")
        response = self.post(intent="summary")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.generate.call_count, 2)
        self.assertIn("完整", response.json()["detail"])
        self.assertNotIn("private draft", response.text)


class StructuredModelTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.multiple(
            settings, app_api_key="", llm_provider="cloud", llm_model="local/UD-Q4_K_M",
            llm_base_url="http://127.0.0.1:8000/v1", llm_api_key="test", cloud_llm_model="cloud",
            cloud_llm_base_url="https://example.invalid", cloud_llm_api_key="test",
        ))
        self.client = self.enterContext(patch.object(model, "get_llm")).return_value
        self.client.bind.return_value = self.client

    def test_selected_splash_reader_reserves_output_for_json_and_recovers_from_length(self):
        text = "批量导入前可以核对每个文件的路径。"
        raw = {"items": [{"quote": text, "answer": "导入前可以核对文件路径。"}]}
        self.client.invoke.side_effect = [
            SimpleNamespace(content="", response_metadata={"finish_reason": "length"}),
            SimpleNamespace(content=json.dumps(raw), response_metadata={"finish_reason": "stop"}),
        ]
        with patch("app.services.workspace.reading.read_document",
                   return_value=(text.encode(), "text/markdown", "example.md", "v1")), patch(
                "app.services.workspace.reading.validate"), self.assertLogs(model.logger, level="WARNING") as logs:
            response = TestClient(app).post("/workspace/read", json={
                "provider": "local", "document_id": str(uuid4()), "version_id": "v1", "intent": "summary",
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["items"][0]["quote"], text)
        self.assertEqual(self.client.invoke.call_count, 2)
        self.assertEqual(self.client.bind.call_count, 2)
        self.client.bind.assert_called_with(reasoning_effort="none")
        self.assertIn("truncated", str(logs.output))
        self.assertNotIn(text, str(logs.output))

    def test_local_switch_does_not_affect_other_models_or_remote_gateways(self):
        self.client.invoke.return_value = SimpleNamespace(content='{"items":[]}')
        model.structured("test", {}, quick=True)
        with patch.multiple(settings, llm_provider="local", llm_model="different"):
            model.structured("test", {}, quick=True)
        with patch.multiple(settings, llm_provider="local", llm_base_url="https://example.invalid"):
            model.structured("test", {})
        self.client.bind.assert_not_called()

    def test_rejects_empty_malformed_non_object_and_truncated_json_without_logging_the_body(self):
        for content, finish, reason in [("", "stop", "empty"), ("private draft", "stop", "invalid_json"),
                                        ("[]", "stop", "expected_object"), ("{}", "length", "truncated")]:
            self.client.invoke.return_value = SimpleNamespace(content=content, response_metadata={"finish_reason": finish})
            with self.subTest(reason=reason), self.assertLogs(model.logger) as log:
                with self.assertRaisesRegex(model.StructuredOutputError, reason):
                    model.structured("private prompt", {"材料": "private body"})
                self.assertNotIn("private", str(log.output))
