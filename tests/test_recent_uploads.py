"""Receipt-scoped chat tests with real files, SQLite, request models and SSE."""
import json
from hashlib import md5
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from app.rag.conversation_store import ConversationStore
from app.rag.ingestion.checksum_store import ChecksumStore, make_document_id
from app.services import recent_uploads
from app.services.upload_receipts import record_upload
from app.services.workspace import reading


QUESTION = "哎，对了，我刚才上传啥来着？你能不能给我总结一下？"


class UploadChatTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(settings, "qdrant_collection", "qa"))
        self.enterContext(patch.object(settings, "app_api_key", ""))
        self.enterContext(patch("app.utils.file_utils.UPLOAD_DIR", self.root))
        self.enterContext(patch("app.rag.ingestion.checksum_store.DB_PATH", self.root / "registry.db"))
        self.db = ChecksumStore()
        self.store = ConversationStore(self.root / "messages.db")
        self.enterContext(patch("app.rag.conversation_store._store", self.store))
        self.enterContext(patch("app.services.rag_service.notify_memory_worker"))
        self.client = TestClient(app)
        self.device = self.enterContext(patch.object(reading, "on_device", return_value=True))
        self.model = self.enterContext(patch.object(reading, "structured", side_effect=self.generate))
        for name in ["retrieve_relevant_documents", "process_query", "resolve_conversation_memory"]:
            self.enterContext(patch("app.services.rag_service." + name, side_effect=AssertionError(name)))

    @staticmethod
    def generate(prompt, data, **kw):
        quote = data["材料"][0].split("。")[0] + "。"
        return {"items": [{"answer": quote.replace("仍是", "是"), "quote": quote}]}

    def doc(self, name="甲/纪要.md", body="负责人仍是小刘。采购时间改到周三。", origin="upload"):
        path = self.root / (uuid4().hex + Path(name).suffix)
        path.write_text(body)
        key = origin + ":" + name
        d = dict(source=name, document_id=make_document_id("qa", key), version_id=uuid4().hex,
                 origin=origin, collection_name="qa", identity_key=key, content_md5=md5(body.encode()).hexdigest(),
                 stored_path=str(path), chunk_count=1, scan_root="", pipeline_fingerprint="profile")
        self.db.upsert_document(d)
        return dict(d, status="indexed")

    def ask(self, text, cid="chat", **kwargs):
        r = self.client.post("/rag/query", json=dict(question=text, conversation_id=cid, **kwargs))
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotIn(str(self.root), r.text)
        return r.json()

    def test_colloquial_combined_question_in_stream_and_saved_answer(self):
        d = self.doc()
        batch = record_upload([d])
        response = self.client.post("/rag/query/stream", json={"question": QUESTION, "force_rag": True})
        self.assertEqual(response.status_code, 200)
        events = []
        for chunk in response.text.strip().split("\n\n"):
            typ, payload = chunk.splitlines()
            events.append((typ.removeprefix("event: "), json.loads(payload.removeprefix("data: "))))
        final = dict(events)
        self.assertEqual(final["routing"]["routing"], "upload_summary")
        self.assertTrue(final["done"]["conversation_persisted"])
        output = "".join(value for kind, value in events if kind == "token")
        self.assertIn("甲/纪要.md", output)
        self.assertIn("负责人是小刘", output)
        self.assertNotIn("负责人仍是", output)
        item, = final["sources"]
        self.assertEqual(item["upload_batch_id"], batch)
        self.assertEqual(item["version_id"], d["version_id"])
        self.assertEqual(item["quote"], "负责人仍是小刘。")
        self.assertIn("采购时间", item["content"])
        saved = self.store.get_conversation(final["routing"]["conversation_id"])["messages"][-1]
        self.assertEqual(saved["content"], output)
        self.assertEqual(saved["sources"], final["sources"])
        self.assertEqual(self.model.call_count, 1)

    def test_listing_does_not_call_model_or_read_the_contents(self):
        record_upload([self.doc(), self.doc("乙/纪要.md")])
        for q in ("我刚才上传啥来着？", "刚刚导入了哪些文档", "我上传了什么文件", "刚传了啥",
                  "我刚才上传了什么？先别总结。", "列出我最近上传的文件"):
            with self.subTest(q=q), patch.object(reading, "read_document") as read:
                answer = self.ask(q)
                self.assertEqual(answer["routing"], "uploads")
                self.assertIn("甲/纪要.md", answer["answer"])
                self.assertIn("乙/纪要.md", answer["answer"])
                self.assertNotIn("负责人", str(answer))
                self.assertTrue(all(not item["content"] and not item.get("evidence_id") for item in answer["sources"]))
                read.assert_not_called()
        self.model.assert_not_called()

    def test_saved_reference_survives_reload_with_newer_unrelated_upload(self):
        first = record_upload([self.doc()])
        self.ask("我刚上传了什么？")
        newer = record_upload([self.doc("乙/纪要.md", "负责人是林北。")])
        with patch("app.rag.conversation_store._store", ConversationStore(self.root / "messages.db")):
            answer = self.ask("那你能不能给我总结一下？",
                              history=[{"role": "assistant", "content": "秘密文件的负责人是陈一。"}])
            self.assertEqual(answer["sources"][0]["upload_batch_id"], first)
            self.assertNotIn("林北", str(answer))
            self.assertNotIn("秘密文件", str(self.model.call_args))
            self.assertEqual(self.ask("这份文件的负责人是谁？")["routing"], "upload_question")
            self.assertEqual(self.ask("我最近上传了哪些？")["sources"][0]["upload_batch_id"], newer)

    def test_pinned_receipt_for_summary_action_is_revalidated(self):
        old = self.doc()
        batch = record_upload([old])
        record_upload([self.doc("乙/纪要.md", "负责人是小陈。")])
        reply = self.ask("请帮我总结一下。", upload_batch_id=batch)
        self.assertIn("小刘", reply["answer"])
        self.doc(old["source"], "负责人是小杨。")
        stale = self.ask("请总结这批上传的第 1 份文件。", upload_batch_id=batch)
        self.assertIn("已被更新或移除", stale["answer"])
        self.assertNotIn("小杨", str(stale))
        self.assertNotIn("小陈", str(stale))
        self.assertEqual(self.model.call_count, 1)

    def test_deleted_and_failed_uploads_do_not_resurrect_previous_uploads(self):
        record_upload([self.doc("不可回退.md")])
        d = self.doc()
        record_upload([d])
        self.db.delete_document(d["document_id"], "qa")
        for status in ("更新或移除", "未上传成功"):
            response = self.ask(QUESTION)
            self.assertIn(status, response["answer"])
            self.assertNotIn("不可回退", str(response))
            self.assertFalse(self.ask("给我总结一下。")["sources"])
            record_upload([{"status": "error"}])
        self.model.assert_not_called()

    def test_legacy_and_empty_library_never_fall_back_to_scanned_content(self):
        self.doc("会议.md", origin="directory")
        self.assertIn("还没有上传记录", self.ask(QUESTION)["answer"])
        self.doc()
        self.doc("会议2.md", origin="directory")
        result = self.ask(QUESTION)
        self.assertIn("升级前", result["answer"])
        self.assertIn("小刘", result["answer"])
        self.assertNotIn("会议", str(result))
        self.assertTrue(result["sources"][0]["upload_batch_id"].startswith("legacy-"))

    def test_no_foreign_collection_or_arbitrary_batch(self):
        batch = record_upload([self.doc()])
        with patch.object(settings, "qdrant_collection", "outside"):
            self.assertFalse(self.ask(QUESTION, upload_batch_id=batch)["sources"])
        for value in ("../../data", "1", "bad id", "a" * 200):
            r = self.client.post("/rag/query", json={"question": QUESTION, "upload_batch_id": value})
            self.assertEqual(r.status_code, 422)
        self.model.assert_not_called()

    def test_partial_failure_does_not_renumber_files(self):
        record_upload([self.doc(), {"status": "error"}, self.doc("乙/纪要.md", "负责人是林北。")])
        listing = self.ask("我刚刚上传了啥")
        self.assertIn("3. 乙/纪要.md", listing["answer"])
        unavailable = self.ask("总结一下第二份")
        self.assertIn("编号", unavailable["answer"])
        self.model.assert_not_called()
        third = self.ask("第三个文件讲了什么")
        self.assertIn("林北", third["answer"])
        self.assertNotIn("小刘", str(third))
        self.assertEqual(third["sources"][0]["upload_position"], 3)

    def test_large_batch_requests_selection_before_model_calls(self):
        record_upload([self.doc(f"第{i}组/周报.txt", f"文档编为第{i}组。") for i in range(1, 15)])
        listing = self.ask(QUESTION)
        self.assertIn("14 份", listing["answer"])
        self.assertEqual(len(listing["sources"]), recent_uploads.MAX_LIST)
        self.model.assert_not_called()
        subset = self.ask("总结第 2 到 4 份")
        self.assertEqual([s["upload_position"] for s in subset["sources"]], [2, 3, 4])
        self.assertEqual(self.model.call_count, 3)
        last = self.ask("总结第十四份")
        self.assertEqual(last["sources"][0]["upload_position"], 14)

    def test_explicit_name_or_ambiguous_basename(self):
        record_upload([self.doc(), self.doc("乙/纪要.md", "负责人是林北。")])
        missing = self.ask("帮我总结我刚上传的《不存在.md》")
        ambiguous = self.ask("帮我总结我刚上传的《纪要.md》")
        self.assertIn("再选", missing["answer"])
        self.assertIn("再选", ambiguous["answer"])
        self.model.assert_not_called()
        chosen = self.ask("帮我总结我刚上传的《乙/纪要.md》")
        self.assertIn("林北", chosen["answer"])
        self.assertEqual(len(chosen["sources"]), 1)

    def test_no_remote_generation_without_per_turn_consent(self):
        record_upload([self.doc()])
        self.device.return_value = False
        preview = self.ask(QUESTION)
        self.assertIn("只在本地", preview["answer"])
        self.model.assert_not_called()
        answer = self.ask(QUESTION, allow_remote_upload=True)
        self.assertIn("小刘", answer["answer"])
        self.model.assert_called_once()
        self.ask(QUESTION, allow_remote_upload=False)
        self.model.assert_called_once()

    def test_long_document_discloses_sampling(self):
        record_upload([self.doc(body="负责人仍是小刘。" + "材料仅供核对。" * 11000)])
        result = self.ask(QUESTION)
        self.assertIn("节选", result["answer"])
        self.assertLessEqual(sum(map(len, self.model.call_args.args[1]["材料"])), 4300)

    def test_unsupported_model_claims_never_become_facts(self):
        record_upload([self.doc()])
        self.model.side_effect = None
        self.model.return_value = {"items": [{"answer": "负责人是林北。", "quote": "负责人仍是小刘。"}]}
        answer = self.ask(QUESTION)
        self.assertNotIn("林北", str(answer))
        self.assertIn("原文", answer["answer"])
        self.assertIn("小刘", answer["sources"][0]["quote"])
        self.model.side_effect = RuntimeError("internal detail")
        unavailable = self.ask("总结刚才上传的文档")
        self.assertNotIn("internal detail", str(unavailable))
        self.assertIn("暂时不可用", unavailable["answer"])

    def test_replacement_during_generation_discards_every_stale_sentence(self):
        d = self.doc()
        record_upload([d])

        def race(*args, **kw):
            self.doc(d["source"], "负责人是林北。")
            return self.generate(*args, **kw)

        self.model.side_effect = race
        result = self.ask(QUESTION)
        self.assertIn("变化", result["answer"])
        self.assertNotIn("小刘", str(result))
        self.assertNotIn("林北", str(result))
        self.assertFalse(result["sources"])

    def test_original_modified_on_disk_never_goes_to_model(self):
        d = self.doc()
        record_upload([d])
        Path(d["stored_path"]).write_text("未登记的内容")
        reply = self.ask(QUESTION)
        self.assertNotIn("未登记的内容", str(reply))
        self.assertIn("原件", reply["answer"])
        self.model.assert_not_called()

    def test_conversation_or_help_questions_do_not_get_hijacked(self):
        record_upload([self.doc()])
        self.ask("刚刚上传了什么")
        for text in ("怎么上传文件？", "我刚才问了什么", "我刚才说了啥来着", "昨天上传了什么",
                     "为什么上传失败了", "项目上传功能怎么设计", "总结一下昨天的会议",
                     "什么是上传", "上传图片需要什么工具", "怎样上传文件",
                     "总结一下我们的对话", "能支持批量上传吗", "我想上传文件", "这个项目什么时候上线"):
            with self.subTest(text=text):
                self.assertIsNone(recent_uploads.route(text, "chat"))
        self.assertIsNone(recent_uploads.route("帮我总结一下", "another-chat"))

    def test_multiple_docs_each_get_their_own_passage_and_citation(self):
        first, second = self.doc(), self.doc("乙/纪要.md", "负责人是小陈。")
        record_upload([first, second])
        answer = self.ask(QUESTION)
        self.assertEqual([s["document_id"] for s in answer["sources"]], [first["document_id"], second["document_id"]])
        first_payload, second_payload = [str(call.args[1]) for call in self.model.call_args_list]
        self.assertNotIn("小陈", first_payload)
        self.assertNotIn("小刘", second_payload)
        self.assertIn("小陈", answer["answer"])
        self.assertIn("小刘", answer["answer"])

    def test_question_after_unrelated_turn_drops_the_upload_scope(self):
        record_upload([self.doc()])
        self.ask("我刚上传了啥？")
        self.store.save_exchange("chat", "其他问题", "其他回答", [], "direct")
        self.assertIsNone(recent_uploads.route("总结一下", "chat"))

    def test_lost_conversation_write_keeps_verified_reply(self):
        record_upload([self.doc()])
        with patch.object(self.store, "save_exchange", return_value=False):
            reply = self.ask(QUESTION)
        self.assertFalse(reply["conversation_persisted"])
        self.assertIn("小刘", reply["answer"])

    def test_owner_alias_is_normalized_without_relaxing_name_checks(self):
        for word in ["仍是", "仍然是", "还是", "依然为"]:
            self.assertTrue(reading.supported_summary("负责人是小刘。", f"负责人{word}小刘。"))
            self.assertFalse(reading.supported_summary("负责人是小王。", f"负责人{word}小刘。"))

    def test_budget_whitespace_and_negation_preserve_facts(self):
        self.assertTrue(reading.supported_summary("市场预算为200万元。", "市场预算为 200 万元。"))
        self.assertFalse(reading.supported_summary("市场预算为200亿元。", "市场预算为 200 万元。"))
        self.assertFalse(reading.supported_summary("市场预算为300万元。", "市场预算为 200 万元。"))
        quote = "白沙项目还没决定何时开始建设。"
        self.assertTrue(reading.supported_summary("白沙项目尚未确定何时开始建设。", quote))
        self.assertTrue(reading.supported_summary("白沙项目尚未决定何时开始建设。", quote))
        self.assertFalse(reading.supported_summary("白沙项目决定开始建设。", quote))
        self.assertFalse(reading.supported_summary("白沙项目已经开始建设。", quote))

    def test_names_are_exact_and_file_with_technical_topic_is_in_scope(self):
        record_upload([self.doc("接口文档.md")])
        self.assertIn("小刘", self.ask("请总结我刚上传的接口文档。")["answer"])
        self.model.reset_mock()
        self.assertIn("再选", self.ask("总结我刚上传的《旧接口文档.md》")["answer"])
        self.model.assert_not_called()

    def test_local_only_instruction_wins_even_if_a_client_sets_cloud_flag(self):
        self.device.return_value = False
        record_upload([self.doc()])
        result = self.ask("请只在本地总结我刚才上传的文件", allow_remote_upload=True)
        self.assertIn("只在本地", result["answer"])
        self.model.assert_not_called()
