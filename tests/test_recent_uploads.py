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
        if "可选文件" in data:
            return {"action": "other", "positions": []}
        if "要点" in data:
            return {"overview": "", "order": [item["编号"] for item in data["要点"]]}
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

    def log_batch(self, mixed=False):
        rows = [
            ("DevLog-2026-12-12-多文件向量并发实测.md", "向量并发设为三路，避免排队。"),
            ("DevLog-2026-12-12-批量导入与版本化删除.md", "重名文件默认保留两份。"),
            ("DevLog-2026-12-12-最近上传问答与原文总结.md", "按上传顺序查找相应的文件。"),
            ("DevLog-2026-12-12-按项目找回历史对话.md", "对话旁边可以查看项目名称。"),
            ("DevLog-2026-12-12-项目对照与回归.md", "通过两次选择对照核实结果。"),
        ]
        if mixed:
            rows.insert(1, ("无关报销单.md", "只有报销单才有的隐私信息。"))
        return record_upload([self.doc(name, text) for name, text in rows])

    def test_first_turn_spoken_plural_request_uses_all_current_devlogs(self):
        batch = self.log_batch(mixed=True)
        for question in [
            "最近这几个开发日志啊，我有点忘了，开发日志都大概写了些什么东西，麻烦你列举一下。",
            "列一下我最近那几篇 Dev Logs 都讲了啥。",
            "这几篇研发日志分别写的什么？",
            "我写的那些开发日志，麻烦一篇一篇帮我捋一遍。",
        ]:
            with self.subTest(question=question):
                self.model.reset_mock()
                result = self.ask(question, uuid4().hex)
                self.assertEqual(result["routing"], "upload_summary")
                self.assertIn("5 份", result["answer"])
                self.assertNotIn("无关报销", str(result))
                self.assertNotIn("隐私信息", str(self.model.call_args_list))
                self.assertEqual([r["upload_position"] for r in result["sources"]], [1, 3, 4, 5, 6])
                for ref in result["sources"]:
                    self.assertEqual(ref["upload_batch_id"], batch)
                    self.assertIn(ref["quote"], result["answer"].split("\n\n")[ref["claim_index"]])

    def test_dated_work_recap_finds_the_log_batch_before_meeting_retrieval(self):
        batch = self.log_batch(mixed=True)
        record_upload([self.doc("DevLog-2026-12-13-第二天.md", "不应阅读这一天的内容。")])
        question = "我记得我12月12号好像搞了很多开发，大概都干了些啥呀？"
        with patch.object(reading, "read_document") as read:
            result = self.ask(question, allow_remote_upload=True)
            read.assert_not_called()
            self.model.assert_not_called()
        self.assertEqual(result["routing"], "upload_clarify")
        self.assertIn("12月12日", result["answer"])
        self.assertIn("一起看", result["answer"])
        card = result["clarification"]
        self.assertTrue(card["allow_all"])
        self.assertEqual([o["position"] for o in card["options"]], [1, 3, 4, 5, 6])
        saved = self.client.get("/conversations/chat").json()["messages"][-1]
        self.assertEqual(saved["clarification"], card)
        reply = self.ask("这几份都看", feedback=dict(session_id=card["session_id"],
                                                  revision=card["revision"], option_id="all"))
        self.assertEqual(reply["routing"], "upload_summary")
        self.assertEqual([s["upload_position"] for s in reply["sources"]], [1, 3, 4, 5, 6])
        self.assertEqual({s["upload_batch_id"] for s in reply["sources"]}, {batch})
        self.assertNotIn("不应阅读", str(self.model.call_args_list))
        self.assertNotIn("隐私信息", str(self.model.call_args_list))

    def test_dated_recap_confirmation_uses_only_chosen_log_and_fresh_permission(self):
        self.log_batch()
        self.device.return_value = False
        for allow in (False, True):
            cid = uuid4().hex
            question = "我十二月十二号做了哪些开发？"
            card = self.ask(question, cid, allow_remote_upload=True)["clarification"]
            self.assertEqual(len(card["options"]), 5)
            self.model.assert_not_called()
            reply = self.ask("批量导入与版本化删除", cid, allow_remote_upload=allow)
            self.assertEqual(reply["routing"], "upload_summary")
            self.assertEqual({s["upload_position"] for s in reply["sources"]}, {2})
            self.assertEqual(self.model.call_count, int(allow))
            self.assertIn("重名文件", reply["answer"])

    def test_month_count_labels_filename_date_and_never_reads_a_body(self):
        self.log_batch(mixed=True)
        latest = record_upload([self.doc("DevLog-2026-11-12-上月.md")])
        for prompt, route in (("最近我12月份有上传了几个日志？", "upload_count"),
                              ("2026年12月12日的开发日志只列文件名", "uploads")):
            result = self.ask(prompt, uuid4().hex, allow_remote_upload=True)
            self.assertEqual(result["routing"], route)
            self.assertIn("较早", result["answer"])
            self.assertIn("文件名日期", result["answer"])
            self.assertIn("5 份", result["answer"])
            self.assertEqual(len(result["sources"]), 5)
            self.assertFalse(any(s.get("quote") for s in result["sources"]))
            if route == "upload_count":
                self.assertIn("无法据此确认实际上传时间", result["answer"])
            pinned = self.ask(prompt, uuid4().hex, upload_batch_id=latest)
            self.assertFalse(pinned["sources"])
            self.assertIn("没找到", pinned["answer"])
        self.model.assert_not_called()

    def test_explicit_dates_cannot_expand_to_other_days_or_an_invalid_range(self):
        record_upload([self.doc("DevLog-2025-12-12-早期.md"), self.doc("开发日志-2026年12月12日-文档.md"),
                       self.doc("开发日志-2026-12-13-索引.md"), self.doc("开发日志-无日期.md")])
        result = self.ask("我2026-12-12写的开发日志有几份？")
        self.assertEqual([s["upload_position"] for s in result["sources"]], [2])
        for day in ("2026年12月14日", "12月32日", "12月12日和12月13日"):
            reply = self.ask("我" + day + "的开发日志分别写了什么？", uuid4().hex)
            self.assertFalse(reply["sources"])
            self.assertEqual(reply["routing"], "upload_end")
        self.model.assert_not_called()

    def test_date_alone_is_not_authority_for_devlog_recall(self):
        self.log_batch()
        for question in ["12月12日我参加了开发会议，都做了什么？", "我12月12号的开发计划包括哪些？",
                         "12月12号银行项目的研发都做了啥？", "我12月12号做了什么？",
                         "我12月13号做了哪些开发？", "如何开发日志系统？"]:
            with self.subTest(question=question):
                self.assertIsNone(recent_uploads.route(question, "fresh"))
        self.model.assert_not_called()

    def test_ambiguous_document_waits_then_reads_only_chosen_version(self):
        batch = self.log_batch()
        result = self.ask("我记得之前写过一篇关于上传的开发日志，主要写了什么来着？")
        self.assertEqual(result["action"], "CLARIFY")
        task = result["clarification"]
        self.assertEqual(task["kind"], "documents")
        self.assertEqual([o["position"] for o in task["options"]], [2, 3])
        self.assertFalse(result["sources"])
        self.assertFalse(any("材料" in c.args[1] for c in self.model.call_args_list))
        record_upload([self.doc("开发日志-新版本.md", "不能读这一批的内容。")])
        chosen = dict(session_id=task["session_id"], revision=task["revision"], option_id="2")
        answer = self.ask("这个", feedback=chosen)
        self.assertEqual(answer["routing"], "upload_summary")
        self.assertEqual({r["upload_position"] for r in answer["sources"]}, {3})
        self.assertEqual(answer["sources"][0]["upload_batch_id"], batch)
        self.assertIn("上传顺序", answer["answer"])
        self.assertNotIn("重名", answer["answer"])
        replay = self.client.post("/rag/query", json=dict(question="又点了一次", conversation_id="chat", feedback=chosen))
        self.assertEqual(replay.status_code, 409)

    def test_document_selection_restores_through_http_and_sse_then_rejects_replay(self):
        self.log_batch()
        self.device.return_value = False
        url = "/rag/query/stream"
        body = dict(question="之前有一篇提到上传的开发日志，主要写了什么？", conversation_id="chat")
        response = self.client.post(url, json=body)
        self.assertEqual(response.status_code, 200)
        events = [(t[7:], json.loads(d[6:])) for t, d in (
            block.splitlines() for block in response.text.strip().split("\n\n"))]
        self.assertEqual(dict(events)["done"]["action"], "CLARIFY")
        self.assertFalse(any(s["phase"] == "reading" for k, s in events if k == "status"))
        self.assertTrue(any(s["phase"] == "scope" for k, s in events if k == "status"))
        selection = dict(events)["clarification"]
        self.assertEqual([d["position"] for d in selection["options"]], [2, 3])
        self.assertTrue(self.client.get("/conversations").json()[0]["awaiting_choice"])
        history = self.client.get("/conversations/chat")
        self.assertEqual(history.status_code, 200, history.text)
        self.assertEqual(history.json()["messages"][-1]["clarification"], selection)
        self.assertNotIn("fingerprint", history.text)
        self.model.assert_not_called()
        second = {"session_id": selection["session_id"], "revision": selection["revision"], "option_id": "2"}
        request = dict(question="第二个", conversation_id="chat", feedback=second, allow_remote_upload=True)
        answer = self.client.post(url, json=request).text
        self.assertIn('"upload_position": 3', answer)
        self.assertNotIn('"upload_position": 2', answer)
        self.assertNotIn('"action": "CLARIFY"', answer)
        self.assertNotIn("clarification", self.client.get("/conversations/chat").text)
        stale = self.client.post(url, json=request)
        self.assertIn("event: error", stale.text)
        self.assertNotIn("event: token", stale.text)
        self.assertEqual(self.model.call_count, 1)

    def test_pending_file_accepts_topic_or_number_or_all_keeps_filtered_scope(self):
        self.log_batch(mixed=True)
        self.device.return_value = False
        for word, positions in (("第二个", [4]), ("导入那篇", [3]), ("这几份都看", [3, 4])):
            with self.subTest(word=word):
                cid = uuid4().hex
                result = self.ask("我记得之前有篇关于上传的开发日志，写了什么来着？", cid)
                self.assertEqual(result["action"], "CLARIFY")
                got = self.ask(word, cid, allow_remote_upload=True)
                self.assertEqual([s["upload_position"] for s in got["sources"]], positions)
                count = self.ask("就这几个呢", cid)
                self.assertEqual(count["routing"], "upload_count")
                self.assertEqual(count["sources"][0]["upload_scope"], positions)
                self.assertEqual([s["upload_position"] for s in self.ask(
                    "所以我主要提升了什么", cid, allow_remote_upload=True)["sources"]], positions)
                self.assertNotIn("隐私信息", str(self.model.call_args_list))

    def test_metadata_only_list_and_count_never_read_content(self):
        self.log_batch(mixed=True)
        count = self.ask("最近的开发日志有几份？", allow_remote_upload=True)
        self.assertEqual(count["routing"], "upload_count")
        self.assertEqual(count["sources"][0]["upload_scope"], [1, 3, 4, 5, 6])
        files = self.ask("最近这几篇开发日志只列文件名", allow_remote_upload=True)
        self.assertEqual(files["routing"], "uploads")
        self.assertEqual(files["sources"][0]["upload_scope"], [1, 3, 4, 5, 6])
        self.model.assert_not_called()

    def test_pending_cloud_permission_is_not_carried_forward_or_overridden(self):
        self.log_batch()
        self.device.return_value = False
        for first, second in ((True, False), (False, True)):
            question = ("" if first else "只在本地，") + "我记得有一篇关于项目的开发日志，写的什么来着？"
            cid = uuid4().hex
            result = self.ask(question, cid, allow_remote_upload=first)
            task = result["clarification"]
            self.assertEqual([d["position"] for d in task["options"]], [4, 5])
            self.model.reset_mock()
            answer = self.ask("第二个", cid, allow_remote_upload=second)
            self.assertIn("只在本地", answer["answer"])
            self.model.assert_not_called()

    def test_local_excerpt_avoids_date_hashtags_and_interrupted_questions(self):
        self.device.return_value = False
        record_upload([
            self.doc("开发日志-甲.md", "# 标题\n2026-02-01 · 标签甲、标签乙\n“还有啥？我忘了。”旧面板会漏掉文件。现在可以导入整个目录。"),
            self.doc("开发日志-乙.md", "# 标题\n2026-03-04　#某标签 #工作台\n- 日期 2026-01-01\n这次把入口放在侧栏里。"),
        ])
        result = self.ask("我最近的开发日志分别写了什么？")
        self.assertEqual(result["answer"].count("只在本地"), 1)
        self.assertEqual([s["quote"] for s in result["sources"]], ["现在可以导入整个目录。", "这次把入口放在侧栏里。"])

    def test_broader_document_words_still_exclude_a_non_development_file(self):
        self.log_batch(mixed=True)
        for question in ("最近那几个开发相关的文档，分别说的啥", "我上传的开发日志大概写了什么",
                         "我之前那几个日志是关于什么的", "我开发日志里面都提到了什么，帮忙一条一条列出来"):
            with self.subTest(question=question):
                result = self.ask(question, uuid4().hex)
                self.assertEqual(result["routing"], "upload_summary")
                self.assertEqual([s["upload_position"] for s in result["sources"]], [1, 3, 4, 5, 6])
        self.assertNotIn("隐私信息", str(self.model.call_args_list))

    def test_older_matching_batch_requires_confirmation_and_never_substitutes_for_pinned_upload(self):
        first = self.log_batch()
        latest = record_upload([self.doc("差旅报销单.md", "不是开发内容。")])
        self.device.return_value = False
        result = self.ask("最近这几篇开发日志分别写的什么？")
        self.assertEqual(result["action"], "CLARIFY")
        self.assertIn("更早", result["answer"])
        self.assertFalse(result["sources"])
        self.assertEqual(len(result["clarification"]["options"]), 5)
        picked = self.ask("这几份都看")
        self.assertEqual({r["upload_batch_id"] for r in picked["sources"]}, {first})
        self.assertEqual(len(picked["sources"]), 5)
        self.model.assert_not_called()
        for args in ({"upload_batch_id": latest}, {}):
            answer = self.ask("刚才上传的开发日志写了什么？", uuid4().hex, **args)
            self.assertFalse(answer["sources"])
            self.assertNotIn("不是开发内容", answer["answer"])
            self.assertIn("没找到", answer["answer"])

    def test_waiting_choice_rejects_replaced_versions_and_other_conversation(self):
        self.log_batch()
        self.device.return_value = False
        result = self.ask("上次那篇开发日志写了啥？")
        pending = result["clarification"]
        feedback = dict(session_id=pending["session_id"], revision=pending["revision"], option_id="2")
        self.doc("DevLog-2026-12-12-批量导入与版本化删除.md", "已经换了版本，禁止带入。")
        for cid in ("other", "chat"):
            r = self.client.post("/rag/query", json=dict(question="第二个", feedback=feedback,
                                                        conversation_id=cid, allow_remote_upload=True))
            self.assertEqual(r.status_code, 409)
        self.model.assert_not_called()
        self.assertEqual(self.ask("取消")["action"], "CANCELLED")

    def test_another_hint_narrows_a_pending_set_then_old_buttons_expire(self):
        self.log_batch()
        self.device.return_value = False
        first = self.ask("上次那篇开发日志写的什么？")["clarification"]
        self.assertEqual(len(first["options"]), 5)
        second = self.ask("应该是跟项目有关的")["clarification"]
        self.assertEqual(second["session_id"], first["session_id"])
        self.assertEqual([o["position"] for o in second["options"]], [4, 5])
        self.assertEqual(second["revision"], 2)
        stale = dict(session_id=first["session_id"], revision=1, option_id="2")
        self.assertEqual(self.client.post("/rag/query", json=dict(
            question="第二个", conversation_id="chat", feedback=stale)).status_code, 409)
        self.assertEqual(self.ask("历史对话那篇")["sources"][0]["upload_position"], 4)
        self.model.assert_not_called()

    def test_ambiguous_all_and_none_never_follow_an_invented_model_scope(self):
        self.log_batch(mixed=True)
        self.model.side_effect = None
        self.model.return_value = {"task": "summary", "scope": "many", "clues": ["报销", "并发"], "positions": [2]}
        reply = self.ask("我记得有一篇关于上传的开发日志，写了什么？")
        self.assertEqual(reply["action"], "CLARIFY")
        self.assertEqual([o["position"] for o in reply["clarification"]["options"]], [3, 4])
        self.assertEqual(set(self.model.call_args.args[1]), {"本轮问题"})
        end = self.ask("都不是")
        self.assertEqual(end["action"], "CANCELLED")
        self.assertFalse(end["sources"])
        self.model.assert_called_once()

    def test_pronoun_reference_can_ask_again_inside_an_older_filtered_receipt(self):
        first = self.log_batch(mixed=True)
        self.ask("我最近这几篇开发日志分别讲了什么？")
        record_upload([self.doc("材料.md", "新材料不属于上一次对话。")])
        self.device.return_value = False
        reply = self.ask("那篇关于上传的主要讲了什么来着？")
        self.assertEqual(reply["action"], "CLARIFY")
        self.assertEqual([o["position"] for o in reply["clarification"]["options"]], [3, 4])
        chosen = self.ask("第二个")
        self.assertEqual(chosen["sources"][0]["upload_batch_id"], first)
        self.assertEqual(chosen["sources"][0]["upload_position"], 4)
        self.model.reset_mock()
        self.assertEqual(self.ask("这份文档说的啥")["sources"][0]["upload_position"], 4)
        self.model.assert_not_called()

    def test_model_unsure_action_stops_before_opening_any_document(self):
        self.log_batch(mixed=True)
        self.device.return_value = False
        self.ask("最近的开发日志只列文件名")
        self.model.side_effect = None
        self.model.return_value = {"action": "clarify", "positions": [1]}
        with patch("app.services.recent_uploads.read_document") as read:
            result = self.ask("我说的中间那个怎么样了", allow_remote_upload=True)
            self.assertEqual(result["action"], "CLARIFY")
            self.assertEqual([o["position"] for o in result["clarification"]["options"]], [1, 3, 4, 5, 6])
            self.assertFalse(result["sources"])
            read.assert_not_called()
        self.model.assert_called_once()
        self.assertNotIn("报销", str(self.model.call_args))

    def test_tentative_topic_with_one_match_gets_confirmation_not_an_automatic_read(self):
        self.log_batch()
        self.device.return_value = False
        first = self.ask("关于上传的那篇开发日志主要写了啥？")
        self.assertEqual(len(first["clarification"]["options"]), 2)
        hint = self.ask("好像是批量导入的那篇", allow_remote_upload=True)
        self.assertEqual(hint["action"], "CLARIFY")
        self.assertFalse(hint["clarification"]["allow_all"])
        self.assertEqual([o["position"] for o in hint["clarification"]["options"]], [2])
        self.model.assert_not_called()
        answer = self.ask("对，就是这个", allow_remote_upload=True)
        self.assertEqual(answer["sources"][0]["upload_position"], 2)

    def test_negative_or_tentative_file_replies_narrow_without_reading(self):
        self.log_batch(mixed=True)
        self.device.return_value = False
        for text in ("不是导入那个", "不是第一个", "好像是第二个"):
            with self.subTest(text=text):
                cid = uuid4().hex
                self.ask("那篇讲上传的开发日志写了啥", cid)
                with patch("app.services.recent_uploads.read_document") as read:
                    result = self.ask(text, cid, allow_remote_upload=True)
                    self.assertEqual(result["action"], "CLARIFY")
                    self.assertEqual([o["position"] for o in result["clarification"]["options"]], [4])
                    self.assertFalse(result["sources"])
                    read.assert_not_called()
                self.assertEqual(self.ask("对，就是这个", cid)["sources"][0]["upload_position"], 4)
        self.model.assert_not_called()

    def test_positive_correction_and_ordinal_with_question_use_original_card_numbers(self):
        self.log_batch(mixed=True)
        self.device.return_value = False
        for text, route in (("不是第一个，是第二个", "upload_summary"),
                            ("不是批量那篇，是写问答的那篇", "upload_summary"),
                            ("最近上传问答那篇", "upload_summary"),
                            ("第二个，具体怎么做的？", "upload_question")):
            with self.subTest(text=text):
                cid = uuid4().hex
                self.ask("那篇讲上传的开发日志写了啥", cid)
                result = self.ask(text, cid, allow_remote_upload=True)
                self.assertEqual(result["routing"], route)
                self.assertEqual([s["upload_position"] for s in result["sources"]], [4])
                self.assertNotIn("重名文件", str(self.model.call_args))

    def test_one_tentative_match_is_confirmed_and_unambiguous_clues_are_readable(self):
        self.log_batch()
        self.device.return_value = False
        proposal = self.ask("好像写过一篇关于向量并发的开发日志，主要写了什么？")
        self.assertEqual(proposal["action"], "CLARIFY")
        self.assertEqual(len(proposal["clarification"]["options"]), 1)
        self.assertIn("向量并发", proposal["answer"])
        self.assertNotIn("量并、", proposal["answer"])
        self.model.assert_not_called()
        self.assertEqual(self.ask("对", allow_remote_upload=True)["action"], "ANSWER")
        direct = self.ask("那篇和向量并发有关的开发日志具体讲了什么？", "fresh", allow_remote_upload=True)
        self.assertEqual(direct["action"], "ANSWER")
        self.assertEqual(direct["sources"][0]["upload_scope"], [1])

    def test_choosing_a_file_does_not_verify_a_missing_fact(self):
        self.log_batch()
        self.device.return_value = False
        with patch.object(reading, "assist", return_value={"items": [], "scope": "full"}):
            for cid, stream in (("sync", False), ("stream", True)):
                result = self.ask("关于上传的那篇开发日志里谁负责这个功能？", cid)
                self.assertEqual(result["action"], "CLARIFY")
                if stream:
                    response = self.client.post("/rag/query/stream", json=dict(
                        question="第二个", conversation_id=cid, allow_remote_upload=True))
                    self.assertIn('"action": "INSUFFICIENT"', response.text)
                    self.assertIn("依据不足", response.text)
                    self.assertNotIn('"action": "ANSWER"', response.text)
                else:
                    answer = self.ask("第二个", cid, allow_remote_upload=True)
                    self.assertEqual(answer["action"], "INSUFFICIENT")
                    self.assertIn("没有找到能核实", answer["answer"])
                    self.assertFalse(any(s.get("quote") for s in answer["sources"]))
                self.assertIsNone(self.store.pending_task(cid))

    def test_explicit_project_and_non_document_queries_are_not_intercepted(self):
        self.log_batch()
        for q in ("我最近开了什么会", "记得有个银行接口项目，最后怎么处理的？", "开发日志一般应该怎么写？",
                  "最近开发有哪些新技术？", "帮我写几篇开发日志", "如何开发日志系统？",
                  "我之前好像写了一个日志采集的项目，后来有什么提升", "这个日志平台有哪些问题",
                  "这几个项目有什么区别", "换个话题，介绍开发日志", "全库搜索最近的开发日志写了什么",
                  "最近几部电影讲了什么", "总结一下我们刚才的聊天"):
            with self.subTest(q=q):
                self.assertIsNone(recent_uploads.route(q, "fresh"))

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

    def test_large_batch_uses_all_valid_sources_even_when_list_is_compact(self):
        record_upload([self.doc(f"第{i}组/周报.txt", f"文档编为第{i}组。") for i in range(1, 15)])
        listing = self.ask("刚刚传了什么")
        self.assertIn("14 份", listing["answer"])
        self.assertEqual(len(listing["sources"]), recent_uploads.MAX_LIST)
        self.model.assert_not_called()
        full = self.ask("总结一下")
        self.assertEqual([s["upload_position"] for s in full["sources"]], list(range(1, 15)))
        self.model.reset_mock()
        subset = self.ask("总结第 2 到 4 份")
        self.assertEqual([s["upload_position"] for s in subset["sources"]], [2, 3, 4])
        self.assertEqual(self.model.call_count, 4)  # three readings, one synthesis
        last = self.ask("总结第十四份")
        self.assertEqual(last["sources"][0]["upload_position"], 14)

    def make_batch(self, n=5):
        samples = [self.doc(f"简报/第{i}期.md", f"团队改进了第{i}组的文档处理。外部验证尚未完成。")
                   for i in range(1, n + 1)]
        return record_upload(samples)

    def test_screenshot_flow_keeps_all_five_across_count_reload_and_follow_up(self):
        batch = self.make_batch()
        first = self.ask("我刚才上传了什么？帮我总结一下。")
        self.assertEqual(first["routing"], "upload_summary")
        self.assertIn("5 份", first["answer"])
        self.assertNotIn("最多", first["answer"])
        self.assertEqual(len(first["sources"]), 5)
        for i, ref in enumerate(first["sources"], 1):
            self.assertIn(f"第{i}组", first["answer"])
            self.assertIn(f"第{i}期.md", first["answer"])
            self.assertIn(f"第{i}组", first["answer"].split("\n\n")[ref["claim_index"]])
        self.model.reset_mock()
        record_upload([self.doc("更新的无关项目.md", "该项目负责人是小刘。")])
        with patch.object(recent_uploads, "read_document") as read, patch.object(reading, "read_document") as assist:
            count = self.ask("就这几个呢")
            self.assertEqual(count["routing"], "upload_count")
            self.assertIn("5 份", count["answer"])
            self.assertNotIn("21", count["answer"])
            read.assert_not_called()
            assist.assert_not_called()
            self.model.assert_not_called()
        with patch("app.rag.conversation_store._store", ConversationStore(self.root / "messages.db")):
            question = "所以我主要提升了什么"
            answer = self.ask(question, force_rag=True, history=[{"role": "user", "content": "总结另一批。"}])
            self.assertEqual(answer["routing"], "upload_question")
            self.assertEqual({s["upload_batch_id"] for s in answer["sources"]}, {batch})
            self.assertEqual(len(answer["sources"]), 5)
            self.assertNotIn("小刘", str(self.model.call_args_list))
            self.assertEqual([c.args[1]["问题"] for c in self.model.call_args_list], [question] * 6)
            self.assertNotIn("外部验证", str(self.model.call_args.args[1]))
            self.assertEqual(len(self.model.call_args.args[1]["要点"]), 5)

    def test_old_blocked_summary_and_scoped_legacy_detours_can_resume(self):
        batch = self.make_batch()
        old = self.ask("刚才上传了什么？")
        self.store.save_exchange("old", QUESTION, "一次最多能解读 4 份。", old["sources"], "uploads")
        self.assertEqual(self.ask("就这几个呢", "old")["routing"], "upload_summary")
        self.store.save_exchange("legacy", QUESTION, "旧清单", old["sources"], "uploads")
        for question in ["就这几个呢", "所以我主要提升了什么"]:
            self.store.save_exchange("legacy", question, "旧检索输出", [{"source": "其他.md"}], "rag")
        record_upload([self.doc("其他.md", "无关项目内容。")])
        result = self.ask("帮我总结一下我做了哪些改进", "legacy")
        self.assertEqual(result["routing"], "upload_question")
        self.assertEqual({s["upload_batch_id"] for s in result["sources"]}, {batch})
        self.assertEqual(len(result["sources"]), 5)
        self.assertNotIn("无关项目", result["answer"])
        self.store.save_exchange("legacy", "银行接口为什么超时", "换了主题", [], "rag")
        self.assertIsNone(recent_uploads.route("所以我主要提升了什么", "legacy"))

    def test_variations_and_scope_boundaries(self):
        self.make_batch()
        self.ask("刚才上传了哪些文档")
        for q in ["就这几个吗", "只有这些吗？", "一共几份", "就这五份吗", "还有其他文件吗"]:
            with self.subTest(q=q):
                self.assertEqual(self.ask(q)["routing"], "upload_count")
        self.model.assert_not_called()
        for q in ["所以我主要提升了什么", "主要改进了哪些方面？", "这几份有什么共同点", "这次我都做了什么",
                  "我刚才上传的这些资料有哪些亮点？", "这些文档中的风险有哪些", "这几个文件有什么不同"]:
            with self.subTest(q=q):
                self.assertEqual(recent_uploads.route(q, "chat").task, "question")
        for q in ["那这几份各自讲了什么", "帮我总结这几个文件", "这几个一起总结一下", "这批都讲了什么"]:
            with self.subTest(q=q):
                self.assertEqual(recent_uploads.route(q, "chat").task, "summary")
        for q in ["总结一下昨天的会议", "总结一下我们的对话", "明天的天气怎么样", "这个项目什么时候上线",
                  "我昨天做了什么", "我如何提升我的英语水平", "如何提升上传速度", "换个话题，我主要提升了什么"]:
            with self.subTest(q=q):
                self.assertIsNone(recent_uploads.route(q, "chat"))
        self.assertIsNone(recent_uploads.route("所以我主要提升了什么", "fresh"))

    def test_verified_subset_does_not_expand_on_followup(self):
        self.make_batch()
        self.ask("我刚上传的第 2 到 4 份请总结一下")
        selected = self.ask("所以我主要提升了什么？")
        self.assertEqual([s["upload_position"] for s in selected["sources"]], [2, 3, 4])
        whole = self.ask("那这批全部总结一下。")
        self.assertEqual(len(whole["sources"]), 5)
        self.assertEqual(len(self.ask("请总结第 1 到 5 份")["sources"]), 5)
        self.assertEqual(self.ask("第 5 份讲了什么")["sources"][0]["upload_position"], 5)

    def test_followup_fresh_opt_in_required_after_count(self):
        self.make_batch()
        self.device.return_value = False
        self.ask("我刚上传了什么？")
        self.ask("只有这几份吗", allow_remote_upload=True)
        self.model.assert_not_called()
        preview = self.ask("所以我主要提升了什么")
        self.assertIn("只在本地", preview["answer"])
        self.model.assert_not_called()
        preview = self.ask("只在本地总结这几份", allow_remote_upload=True)
        self.assertIn("只在本地", preview["answer"])
        self.model.assert_not_called()

    def test_remaining_page_stays_on_receipt_and_never_restarts(self):
        batch = self.make_batch(26)
        first = self.ask(QUESTION)
        self.assertEqual(len(first["sources"]), 24)
        self.assertTrue(first["sources"][0]["upload_has_more"])
        self.assertIn("还有 2 份", first["answer"])
        record_upload([self.doc("更新.md")])
        tail = self.ask("继续")
        self.assertEqual([s["upload_position"] for s in tail["sources"]], [25, 26])
        self.assertEqual({s["upload_batch_id"] for s in tail["sources"]}, {batch})
        self.assertNotIn("还有", tail["answer"])
        self.model.reset_mock()
        self.assertEqual(self.ask("继续")["routing"], "upload_count")
        self.model.assert_not_called()

    def test_explanations_require_their_own_evidence_and_reduction_is_optional(self):
        self.make_batch()
        def model(prompt, data, **kw):
            if "要点" in data:
                return {"overview": "整个上传速度显著提升了90%。", "order": [2, 4, 4, 99]}
            if "第2组" in data["材料"][0]:
                return {"items": [{"answer": "第二组提升了90%。", "quote": "另一个项目的句子。"}]}
            return self.generate(prompt, data)
        self.model.side_effect = model
        result = self.ask("我上传的这批材料有哪些改进？")
        self.assertNotIn("90%", result["answer"])
        self.assertNotIn("第2组", str(self.model.call_args.args[1]))
        missing = next(ref for ref in result["sources"] if ref["upload_position"] == 2)
        self.assertFalse(missing.get("quote"))
        self.assertEqual(len(result["sources"]), 5)
        self.assertIn("第 2 份", result["answer"])
        self.assertIn("第5组", result["answer"])

    def test_version_change_at_synthesis_discards_the_entire_draft(self):
        self.make_batch()
        def model(prompt, data, **kw):
            if "要点" in data:
                self.doc("简报/第3期.md", "新版本不应出现。")
                return {"overview": "表现良好"}
            return self.generate(prompt, data)
        self.model.side_effect = model
        result = self.ask(QUESTION)
        self.assertIn("变化", result["answer"])
        self.assertFalse(result["sources"])
        self.assertNotIn("第1组", str(result))

    def test_stream_progress_and_source_order_are_real(self):
        self.make_batch()
        response = self.client.post("/rag/query/stream", json={"question": QUESTION, "conversation_id": "stream"})
        events = [(t[7:], json.loads(v[6:])) for t, v in
                  (part.splitlines() for part in response.text.strip().split("\n\n"))]
        steps = [e["metadata"]["completed_files"] for k, e in events if k == "status"
                 and "completed_files" in e.get("metadata", {})]
        self.assertEqual(steps, list(range(6)))
        self.assertEqual(dict(events)["routing"]["routing"], "upload_summary")
        self.assertEqual(len(dict(events)["sources"]), 5)
        self.assertEqual(self.ask("就这几个呢", "stream")["routing"], "upload_count")

    def test_unique_title_then_implicit_why_needs_no_global_search_or_classifier(self):
        record_upload([self.doc("研发/队列基准记录.md", "本机选择 `WORKERS=7`，避免排队。"),
                       self.doc("研发/页面调整.md", "工具栏支持显示项目名。")])
        self.ask("刚才上传了什么")
        for text in ["那个队列最后选的是七还是八", "为什么不是8"]:
            result = self.ask(text)
            self.assertEqual(result["routing"], "upload_question")
            self.assertEqual([s["upload_position"] for s in result["sources"]], [1])
        self.assertEqual(self.model.call_count, 2)
        self.assertTrue(all("材料" in call.args[1] for call in self.model.call_args_list))

    def test_numeric_choices_and_generalization_have_tight_boundaries(self):
        quote = "本机选择 `WORKERS=7`、`SIZE=32`。"
        self.assertTrue(reading.supported_summary("是7。", quote))
        for false_number in ["是8。", "是32。", "是7人。"]:
            self.assertFalse(reading.supported_summary(false_number, quote))
        for non_choice in ["可以考虑选择 7。", "在 7 和 8 之间还未确认。", "建议选用 7。", "不采用 7。"]:
            self.assertFalse(reading.supported_summary("是7。", non_choice))
        limit = "两次样本无法估计总体表现。"
        self.assertTrue(reading.supported_summary("不能，两次样本无法估计总体表现。", limit))
        self.assertFalse(reading.supported_summary("两次样本能估计总体表现。", limit))
        self.assertFalse(reading.supported_summary("测试选对两次，说明整体更准。", "测试选对两次。"))

    def test_ordinal_selects_a_document_not_a_numbered_paragraph(self):
        self.make_batch()
        self.ask("最近上传了什么")
        result = self.ask("第 4 份解决的啥")
        self.assertEqual(result["sources"][0]["upload_position"], 4)
        self.assertEqual(self.model.call_args.args[1]["问题"], "解决的啥")
        result = self.ask("那第 2 份里，版本变了怎么办")
        self.assertEqual(result["sources"][0]["upload_position"], 2)
        self.assertEqual(self.model.call_args.args[1]["问题"], "版本变了怎么办")

    def test_explicit_summary_section_prioritized_over_engineering_appendix(self):
        focus = "先展示多个目标文件的路径，给使用者一次核对和调整的机会，避免错误覆盖。"
        body = "# 批量处理\n\n## 概览与背景\n\n" + focus + "\n\n## 附录\n\n另一项单元测试通过。"
        spans = [reading.Passage(0, body)]
        self.assertEqual(reading._highlights(spans), focus)
        self.assertEqual(reading._highlights([reading.Passage(0, "不是 Markdown。")]), "")

    def test_ambiguous_followup_model_only_selects_from_the_receipt(self):
        self.make_batch()
        self.ask("刚才上传了什么")
        self.device.return_value = False
        self.model.side_effect = None
        self.model.return_value = {"action": "question", "positions": [99]}
        blocked = self.ask("我这一天忙活啥了", allow_remote_upload=True,
                           history=[{"role": "assistant", "content": "其他批次的保密资料"}])
        self.assertEqual(blocked["routing"], "uploads")
        self.model.assert_called_once()
        self.assertNotIn("团队改进", str(self.model.call_args))
        self.assertNotIn("保密资料", str(self.model.call_args))
        self.model.reset_mock()
        self.model.side_effect = [{"action": "question", "positions": [3]}, {
            "items": [{"answer": "团队改进了第3组的文档处理。", "quote": "团队改进了第3组的文档处理。"}]
        }]
        scoped = self.ask("我说的中间那个小组怎么样了", allow_remote_upload=True)
        self.assertEqual({s["upload_position"] for s in scoped["sources"]}, {3})
        self.assertEqual(self.model.call_count, 2)
        self.assertNotIn("第2组", str(self.model.call_args))

    def test_unapproved_cloud_and_local_only_never_invoke_semantic_classifier(self):
        self.make_batch()
        self.device.return_value = False
        self.ask("这次上传了什么？")
        result = self.ask("只在本地看看我做了什么", allow_remote_upload=True)
        self.assertIn("只在本地", result["answer"])
        self.model.assert_not_called()

    def test_unsupported_first_answer_does_not_leave_unrelated_detail_in_its_place(self):
        record_upload([self.doc("备选方案.md", "本机选择 `WORKERS=7`。附录提到了打印。")])
        self.ask("最近上传了什么")
        self.model.side_effect = [
            {"items": [{"answer": "选了8。", "quote": "本机选择 `WORKERS=7`。"},
                       {"answer": "附录提到了打印。", "quote": "附录提到了打印。"}]},
            {"items": [{"answer": "是7。", "quote": "本机选择 `WORKERS=7`。"}]},
        ]
        result = self.ask("第 1 份里为什么要选这个值")
        self.assertEqual(result["answer"], "是7。")
        self.assertEqual(self.model.call_count, 2)
        self.assertIn("校对", self.model.call_args.args[1])

    def test_controlled_reordering_separates_validation_and_cannot_drop_any_file(self):
        docs = [self.doc("实测.md", "本机实测耗时很接近。"), self.doc("表格.md", "表格显示来源。"),
                self.doc("筛选.md", "筛选支持项目名。")]
        record_upload(docs)
        self.ask("我刚上传了哪些？")
        def model(prompt, data, **kw):
            if "要点" in data:
                return {"order": [2, 1, 3], "checks": [1], "overview": "表格显示来源，筛选支持项目名。"}
            return self.generate(prompt, data)
        self.model.side_effect = model
        answer = self.ask("所以我主要提升了什么")
        self.assertEqual([s["upload_position"] for s in answer["sources"]], [2, 3, 1])
        self.assertIn("验证与取舍", answer["answer"])
        for ref in answer["sources"]:
            part = answer["answer"].split("\n\n")[ref["claim_index"]]
            self.assertIn(ref["quote"], part)
        self.assertIn("本机实测", self.ask("第一份讲了什么")["answer"])

    def test_current_rules_take_precedence_over_a_shared_keyword_in_background(self):
        record_upload([self.doc("历史.md", "旧版会显示同名文件的问题。"),
                       self.doc("现状.md", "重名文件按版本分别保留。")])
        self.ask("刚才传了什么")
        query = self.ask("重名怎么办？")
        self.assertIn("按版本分别保留", query["answer"])
        self.assertNotIn("旧版", query["answer"])
        self.assertEqual([s["upload_position"] for s in query["sources"] if s.get("quote")], [2])
        self.assertIn("旧版", self.ask("以前重名怎么办？")["answer"])

    def test_broad_followup_samples_the_end_of_a_long_document(self):
        body = "改进了用户体验。" * 1700 + "结尾这个月完成了验收。"
        record_upload([self.doc("月报.md", body)])
        self.ask("我刚才上传什么？")
        self.ask("我主要改进了什么？")
        windows = self.model.call_args.args[1]["材料"]
        self.assertIn("完成了验收。", windows[-1])
        self.assertLessEqual(sum(map(len, windows)), 4300)

    def test_shared_issue_keeps_both_contexts_then_narrows_the_object(self):
        record_upload([self.doc("资料管理.md", "导入文件时先检查路径，重名默认保留。"),
                       self.doc("历史.md", "对话同名时，侧栏显示项目名。")])
        self.ask("刚才传了什么")
        generic = self.ask("这里提到的重名会怎么样？")
        self.assertIn("默认保留", generic["answer"])
        self.assertIn("显示项目名", generic["answer"])
        files = self.ask("那如果是文件呢？")
        self.assertEqual([s["upload_position"] for s in files["sources"] if s.get("quote")], [1])
        self.assertNotIn("显示项目名", files["answer"])
        chats = self.ask("那如果是对话呢？")
        self.assertEqual([s["upload_position"] for s in chats["sources"] if s.get("quote")], [2])
        self.assertNotIn("默认保留", chats["answer"])
        self.assertEqual(len(self.ask("所以我主要提升了什么")["sources"]), 2)
        self.assertIsNone(recent_uploads.route("换个话题，文件重名是怎么回事", "chat"))

    def test_pivot_reuses_only_a_verified_topic_and_stays_in_the_batch(self):
        record_upload([self.doc("月报.md", "甲区预算为900元。乙区预算待定。")])
        self.ask("我刚才上传了什么")
        self.ask("这份资料中甲区预算是多少？")
        record_upload([self.doc("其他.md", "这是另一个部门。")])
        q = recent_uploads.route("那如果是乙区呢", "chat")
        self.assertIn("乙区", q.question)
        self.assertIn("预算", q.question)
        self.assertNotIn("甲区", q.question)
        self.assertNotIn("900", q.question)
        self.assertEqual(self.ask("那如果是乙区呢")["sources"][0]["source"], "月报.md")

    def test_previous_possibility_does_not_invalidate_an_explicit_replacement(self):
        current = "现在会提前显示处理结果，重名默认保留。"
        text = "旧版本的文件可能被替换。" + current
        windows = [reading.Passage(0, text)]
        def check(answer, quote=text):
            raw = {"items": [{"quote": quote, "answer": answer}]}
            return reading._upload_items(raw, windows, "", True)
        result = check("重名默认保留。")
        self.assertEqual(result[0]["quote"], current)
        self.assertEqual(result[0]["offset"], text.index(current))
        self.assertFalse(check("重名文件被替换。"))
        self.assertFalse(check("现在会提前显示处理结果。", "伪造的可能性。" + current))
        pending = "以前可能改版。现在还在考虑是否保留同名文件。"
        self.assertFalse(reading._upload_items({"items": [{"quote": pending, "answer": "现在保留同名文件。"}]},
                                               [reading.Passage(0, pending)], "", False))

    def test_no_conclusion_cannot_turn_into_a_negative_result(self):
        quote = "数据接近，不能声称显著加快了处理。"
        self.assertFalse(reading.supported_summary("数据接近，处理没有明显加快。", quote))
        self.assertTrue(reading.supported_summary("数据接近，不能声称显著加快。", quote))

    def test_user_facing_outcome_can_answer_a_conditional_followup(self):
        outcome = "文档已更新，原有选择已过期。请刷新列表。"
        raw = json.dumps({"error": outcome, "status": "changed"}, ensure_ascii=False)
        text = "删除时先核对版本。示例响应如下。\n" + raw
        record_upload([self.doc("操作指南.md", text)])
        self.ask("我刚传了什么")
        self.model.side_effect = [
            {"items": [{"answer": "新版会返回changed。", "quote": "删除时先核对版本。"}]},
            {"items": [{"answer": "原有选择已过期，需要刷新列表。", "quote": outcome}]},
        ]
        result = self.ask("第1份里，如果删之前文件被别人改了呢？")
        self.assertEqual(result["sources"][0]["quote"], outcome)
        self.assertIn("刷新列表", result["answer"])
        self.assertNotIn("changed", result["answer"])
        self.assertIn([outcome], self.model.call_args.args[1].values())
        self.assertEqual(reading._outcomes("如果密码忘了怎么办？", [reading.Passage(0, text)]), [])

    def test_polarity_retry_only_sees_the_literal_message_and_cannot_switch_results(self):
        msg = "文件已更新，已保留新版。请刷新列表后再选。"
        text = json.dumps({"error": msg}, ensure_ascii=False) + "\n另外一个操作保留原版。"
        record_upload([self.doc("说明.md", text)])
        self.ask("我刚才上传了什么")
        bad = {"items": [{"quote": msg, "answer": "不能直接删除，已保留新版。"}]}
        self.model.side_effect = [bad, {"answer": "已保留新版，请刷新列表后再选。"}]
        reply = self.ask("第1个，版本变了还能直接删吗？")
        self.assertEqual(self.model.call_args.args[1], {"材料": [msg]})
        self.assertIn("已保留新版", reply["answer"])
        self.assertNotIn("不能直接删除", reply["answer"])
        self.model.side_effect = [bad, {"quote": "另外一个操作保留原版。", "answer": "另外一个操作保留原版。"}]
        reply = self.ask("第1个，版本变了还能直接删吗？")
        self.assertNotIn("保留原版", reply["answer"])
        self.assertFalse(reply["sources"][0].get("quote"))

    def test_ordinal_yes_no_question_is_not_a_request_for_a_summary(self):
        self.make_batch()
        self.ask("我刚才传了什么")
        for prompt in ["第2个，版本变了还能直接删吗？", "第二份，能不能重试", "第2篇允许修改吗"]:
            request = recent_uploads.route(prompt, "chat")
            self.assertEqual((request.task, request.positions), ("question", (2,)))
        self.assertEqual(recent_uploads.route("第2个呢", "chat").task, "summary")
        self.assertEqual(recent_uploads.route("总结第2个可以吗", "chat").task, "summary")

    def test_outage_preview_skips_headings_and_metadata(self):
        record_upload([self.doc("日志.md", "# 测试记录的标题\n- 日期 2026 年\n- 标签 验证与数据\n这是有实际内容的一句话。")])
        self.device.return_value = False
        result = self.ask(QUESTION)
        self.assertEqual(result["sources"][0]["quote"], "这是有实际内容的一句话。")
        self.model.assert_not_called()

    def test_cancelled_batch_submits_no_subsequent_files_or_digest(self):
        from threading import Event
        self.make_batch()
        request = recent_uploads.route(QUESTION, "stopped")
        stop = Event()
        def progress(done, total):
            if done == 1:
                stop.set()
        response = recent_uploads.answer(request, progress=progress, cancelled=stop)
        self.assertFalse(response.sources)
        self.assertEqual(self.model.call_count, 1)
        self.assertIn("已停止", response.text)

    def test_offline_read_does_not_send_a_digest_or_filenames_even_for_a_large_batch(self):
        self.make_batch()
        self.device.return_value = False
        result = self.ask("在本地概括这批刚上传的东西，不要外发", allow_remote_upload=True)
        self.assertIn("只在本地", result["answer"])
        self.assertEqual(len(result["sources"]), 5)
        self.model.assert_not_called()

    def test_one_sentence_and_recommendation_cite_only_what_is_shown(self):
        self.make_batch()
        self.ask("我刚上传了什么")
        brief = self.ask("这批用一句话概括")
        self.assertEqual(brief["answer"].count("。"), 1)
        self.assertNotIn("本次文件", brief["answer"])
        self.assertEqual(len(brief["sources"]), 5)
        pick = self.ask("如果是去面试，最值得讲的是什么？")
        self.assertEqual(pick["routing"], "upload_question")
        chosen, = [s for s in pick["sources"] if s["content"]]
        self.assertIn(chosen["quote"], pick["answer"])
        self.model.reset_mock()
        shorter = self.ask("那用一句话讲呢？")
        self.assertIn(chosen["quote"], shorter["answer"])
        self.assertEqual({s["document_id"] for s in shorter["sources"]}, {chosen["document_id"]})
        self.model.assert_called_once()
        self.assertEqual(len(self.ask("这批全部一起讲讲")["sources"]), 5)

    def test_count_correction_does_not_repeat_a_wrong_guess(self):
        self.make_batch()
        self.ask("刚才上传了哪些？")
        for question in ["就这六份吗", "总共6份吗？", "只有五个吗？"]:
            result = self.ask(question)
            self.assertEqual(result["routing"], "upload_count")
            self.assertEqual(result["answer"], "这次上传一共 5 份。")
        self.model.assert_not_called()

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
        first_payload, second_payload, combined = [str(call.args[1]) for call in self.model.call_args_list]
        self.assertNotIn("采购时间", combined)
        self.assertNotIn("材料", combined)
        self.assertIn("要点", combined)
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
