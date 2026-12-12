"""Exercise document tasks through ASGI, the real readers and two temporary SQLite stores."""
import json
import unittest
from unittest.mock import patch

from app.core.config import settings
from app.rag import context_manager
from app.rag.conversation_store import ConversationStore
from app.services import document_answer, rag_service
from app.services.upload_receipts import record_upload

if __package__:
    from . import test_recent_uploads as fixtures
else:
    import test_recent_uploads as fixtures


RESUME = """# 基本信息
姓名：澄小舟
邮箱：zhou@example.invalid
## 教育背景
毕业院校：云帆实验大学
专业：城市设计
学历：本科
毕业时间：2028年6月
## 实习经历
实习单位：纸鲸实验室
实习职责：核对展板插画
## 项目经历
项目名称：小岛导览系统
项目职责：整理多层地图
## 技能与证书
技能：铅笔速写"""
OTHER = """# 基本信息
姓名：桐小满
## 教育背景
毕业院校：星桥实验大学
专业：公共艺术
## 项目经历
项目名称：剧场灯光控制台"""
LUNCH = "午餐订了两份松茸面。"
REQUEST = "我之前给你上传过一份简历，现在要填校招网申表，麻烦把需要填的信息逐项列出来。"
CONTRACT = """# 展台租赁合同
合同编号：展字-015
甲方：蓝圆纸艺社
乙方：纸鲸工作室
合同金额：800元
签订日期：2026年9月8日"""


def feedback(card, option):
    return dict(session_id=card["session_id"], revision=card["revision"], option_id=option)


class DocumentTaskTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("Unexpected network access")))
        self.fx = fixtures.UploadChatTest()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.fx.device.return_value = False
        self.client = self.fx.client

    def upload(self, name="求职/澄小舟.md", body=RESUME):
        doc = self.fx.doc(name, body)
        return doc, record_upload([doc])

    def two_resumes(self):
        older, _ = self.upload("南湾/简历.md")
        newer, _ = self.upload("北岸/简历.md", OTHER)
        return newer, older

    def history(self, cid="chat"):
        response = self.client.get("/conversations/" + cid)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn(str(self.fx.root), response.text)
        self.assertNotIn("document_plan", response.text)
        return response.json()["messages"]

    def events(self, text, cid, **options):
        response = self.client.post("/rag/query/stream", json=dict(
            question=text, conversation_id=cid, **options))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.headers["content-type"].startswith("text/event-stream"))
        self.assertNotIn(str(self.fx.root), response.text)
        return [(event.removeprefix("event: "), json.loads(data.removeprefix("data: ")))
                for event, data in (block.splitlines() for block in response.text.strip().split("\n\n"))]

    def send(self, text, cid="chat", *, stream=False, **options):
        if stream:
            events = self.events(text, cid, **options)
            data = dict(events)
            self.assertNotIn("error", data)
            self.assertEqual([t for t, _ in events[-2:]], ["sources", "done"])
            reply = dict(**data["routing"], **data["done"], sources=data["sources"],
                         answer="".join(v for k, v in events if k == "token"),
                         clarification=data.get("clarification"))
            phases = [(v["phase"], v["state"]) for k, v in events if k == "status"]
            if reply["action"] == "CLARIFY":
                self.assertIn(("scope", "completed"), phases)
                self.assertFalse(any(p == "reading" for p, _ in phases))
            elif reply["routing"] in {"upload_form_fields", "upload_form_partial"}:
                self.assertIn(("reading", "running"), phases)
                self.assertIn(("reading", "completed"), phases)
        else:
            reply = self.fx.ask(text, cid, **options)
        self.assertEqual(reply["conversation_id"], cid)
        self.assertTrue(reply["conversation_persisted"])
        user, assistant = self.history(cid)[-2:]
        self.assertEqual((user["role"], user["content"]), ("user", text))
        self.assertEqual((assistant["role"], assistant["content"]), ("assistant", reply["answer"]))
        self.assertEqual(assistant["routing"], reply["routing"])
        self.assertEqual(assistant["sources"] or [], reply["sources"])
        self.assertEqual(assistant.get("clarification"), reply.get("clarification"))
        return reply

    def assertFields(self, reply, doc, body, selected=None):
        self.assertEqual((reply["action"], reply["routing"]), ("ANSWER", "upload_form_fields"))
        expected = selected or [line for line in body.splitlines() if "：" in line]
        self.assertCountEqual([s["quote"] for s in reply["sources"]], expected)
        paragraphs = reply["answer"].split("\n\n")
        self.assertEqual({s["claim_index"] for s in reply["sources"]}, set(range(1, len(paragraphs))))
        for ref in reply["sources"]:
            for key in ("document_id", "version_id", "source"):
                self.assertEqual(ref[key], doc[key])
            self.assertTrue(ref["evidence_id"])
            self.assertIn(ref["quote"], body)
            self.assertIn(ref["quote"], ref["content"])
            self.assertIn(ref["quote"].split("：", 1)[1], paragraphs[ref["claim_index"]])

    def assertStale(self, choice):
        before = self.history()
        payload = dict(question="就这份", conversation_id="chat", feedback=choice)
        self.assertEqual(self.client.post("/rag/query", json=payload).status_code, 409)
        events = self.events("就这份", "chat", feedback=choice)
        self.assertEqual([kind for kind, _ in events], ["error"])
        self.assertEqual(events[0][1]["phase"], "clarification")
        self.assertIn("失效", events[0][1]["message"])
        self.assertEqual(self.history(), before)

    def test_named_resume_outlives_receipt_and_follows_full_education_full_across_restart(self):
        with patch("app.services.upload_receipts.KEEP_BATCHES", 1):
            resume, _ = self.upload()
            self.upload("午餐.txt", LUNCH)
        self.assertFields(self.send(REQUEST), resume, RESUME)
        self.upload("其他/简历.md", OTHER)
        reopened = ConversationStore(self.fx.root / "messages.db")
        with patch("app.rag.conversation_store._store", reopened):
            full = self.send("能不能把所有的详细信息都给我列出来？", stream=True)
            self.assertFields(full, resume, RESUME)
            education = self.send("先只列一下教育经历，其他先别写。")
            self.assertFields(education, resume, RESUME, [
                "毕业院校：云帆实验大学", "专业：城市设计", "学历：本科", "毕业时间：2028年6月"])
            for unrelated in ("纸鲸实验室", "小岛导览系统", "铅笔速写", "zhou@example.invalid"):
                self.assertNotIn(unrelated, education["answer"])
            restored = self.send("还是把全部详细信息给我吧。", stream=True)
            self.assertFields(restored, resume, RESUME)
            self.assertEqual(reopened.document_turn("chat").document_plan.objective, "application")
            self.assertEqual(len(self.history()), 8)
            self.assertNotIn("午餐", str(self.history()))
            self.assertNotIn("星桥实验大学", str(self.history()))
        self.fx.model.assert_not_called()

    def test_ordinary_reading_keeps_operation_subject_and_scope_across_length_changes(self):
        original, _ = self.upload("巡展.txt", "负责人仍是小刘。")
        self.send("帮我总结刚上传的文件。", "summary", allow_remote_upload=True)
        self.send("我刚上传的文件里谁负责？", "fact", allow_remote_upload=True)
        self.upload("新文件.txt", LUNCH)
        self.fx.model.reset_mock()
        for cid, expected in (("summary", "upload_summary"), ("fact", "upload_question")):
            with self.subTest(cid=cid):
                expanded = self.send("请再详细点", cid, stream=True, allow_remote_upload=True)
                self.assertEqual(expanded["routing"], expected)
                self.assertEqual({s["document_id"] for s in expanded["sources"]}, {original["document_id"]})
                prompt, payload = self.fx.model.call_args.args
                self.assertIn("用户希望展开", prompt)
                self.assertNotIn("午餐", str(payload))
                if cid == "fact":
                    self.assertIn("谁负责", payload["问题"])
                shortened = self.send("一句话", cid, allow_remote_upload=True)
                self.assertEqual(shortened["routing"], expected)
                if cid == "fact":
                    self.assertIn("谁负责", self.fx.model.call_args.args[1]["问题"])
                self.assertIsNone(self.fx.store.document_turn(cid))
                self.fx.model.reset_mock()
                local = self.send("详细展开", cid, allow_remote_fields=True)
                self.assertEqual(local["routing"], expected)
                self.assertIn("尚未授权", local["answer"])
                self.fx.model.assert_not_called()
        self.send("只在本机处理，我刚上传的文件里谁负责？", "local", allow_remote_upload=True)
        offline = self.send("详细点", "local", allow_remote_upload=True, allow_remote_fields=True)
        self.assertEqual(offline["routing"], "upload_question")
        self.assertIn("尚未授权", offline["answer"])
        self.fx.model.assert_not_called()

    def test_legacy_form_history_still_uses_private_field_permission(self):
        resume, _ = self.upload()
        refs = self.send("我刚上传了什么？")["sources"]
        for i, followup in enumerate(("全部详细信息", "详细点", "再展开一下")):
            cid = f"old-form-{i}"
            self.assertTrue(self.fx.store.save_exchange(cid, REQUEST, "旧版回答", refs, "upload_question"))
            reply = self.send(followup, cid, allow_remote_upload=True)
            self.assertFields(reply, resume, RESUME)
            self.assertEqual(self.fx.store.document_turn(cid).document_plan.kind, "resume")
        self.fx.model.assert_not_called()

    def test_leading_then_does_not_bind_a_new_topic_to_the_last_document(self):
        self.upload()
        self.upload("巡展.txt", "负责人仍是小刘。")
        with (patch.object(rag_service, "resolve_conversation_memory", context_manager.resolve_conversation_memory),
              patch.object(settings, "context_tokenizer_encoding", "offline_multilingual"),
              patch.object(rag_service, "_schedule_query_trace"),
              patch.object(rag_service, "process_query", return_value={
                  "intent": "general", "needs_rag": False, "direct_answer": "普通回答。"
              }) as generic):
            for first in (REQUEST, "我刚上传的文件里谁负责？"):
                for question in ("那什么是混合检索？", "那么 2+3 是多少？", "那 Python 列表和元组有什么区别？"):
                    with self.subTest(first=first, question=question):
                        self.send(first, allow_remote_upload=True)
                        generic.reset_mock()
                        with patch.object(document_answer.reading, "assist", side_effect=AssertionError("旧文件被解读")):
                            reply = self.send(question, allow_remote_upload=True, allow_remote_fields=True)
                        self.assertEqual(reply["routing"], "direct")
                        self.assertFalse(reply["sources"])
                        self.assertIsNone(self.fx.store.document_turn("chat"))
                        generic.assert_called_once()
                        self.assertEqual(self.send("详细点", allow_remote_upload=True)["routing"], "direct")
        self.send(REQUEST)
        self.assertIn("云帆实验大学", self.send("那学校呢？")["answer"])
        self.send("我刚上传了什么？")
        self.assertEqual(self.send("那负责人呢？", allow_remote_upload=True)["routing"], "upload_question")

    def test_saved_card_click_and_typed_second_use_the_same_immutable_cross_batch_order(self):
        newer, older = self.two_resumes()
        with patch.object(document_answer, "read_document") as reader:
            waiting = self.send(REQUEST, stream=True)
            typed = self.send(REQUEST, "typed")
            reader.assert_not_called()
        for reply in (waiting, typed):
            self.assertEqual(reply["action"], "CLARIFY")
            self.assertFalse(reply["sources"])
            card = reply["clarification"]
            self.assertTrue(card["private_read"])
            self.assertFalse(card["allow_all"])
            self.assertEqual([(o["position"], o["label"]) for o in card["options"]],
                             [(1, newer["source"]), (2, older["source"])])
            self.assertNotIn("document_id", str(card))
        self.upload("第三份/简历.md", OTHER)
        with patch("app.rag.conversation_store._store", ConversationStore(self.fx.root / "messages.db")):
            self.assertTrue(all(chat["awaiting_choice"] for chat in self.client.get("/conversations").json()))
            card = self.history()[-1]["clarification"]
            self.assertEqual(card, waiting["clarification"])
            self.assertStale(feedback(typed["clarification"], "1"))
            choice = feedback(card, "1")
            self.assertFields(self.send("就这份", feedback=choice), newer, OTHER)
            self.assertFields(self.send("第二个", "typed", stream=True), older, RESUME)
            self.assertFalse(any(chat.get("awaiting_choice") for chat in self.client.get("/conversations").json()))
            self.assertFalse(any("clarification" in m for m in self.history()))
            self.assertStale(choice)
        self.fx.model.assert_not_called()

    def test_never_combine_profiles_and_expire_superseded_choice(self):
        newer, older = self.two_resumes()
        first = self.send(REQUEST)["clarification"]
        with patch.object(document_answer, "read_document") as reader:
            self.assertStale(feedback(first, "all"))
            again = self.send("都要，全都给我吧。", stream=True)
            self.assertEqual(again["action"], "CLARIFY")
            self.assertFalse(again["sources"])
            next_card = again["clarification"]
            self.assertEqual(next_card["revision"], first["revision"] + 1)
            self.assertEqual([o["label"] for o in next_card["options"]], [newer["source"], older["source"]])
            self.assertStale(feedback(first, "2"))
            reader.assert_not_called()
        self.assertFields(self.send("第二个"), older, RESUME)

    def test_tentative_choice_narrows_the_card_and_waits_for_confirmation(self):
        _, older = self.two_resumes()
        self.send(REQUEST)
        with patch.object(document_answer, "read_document") as reader:
            tentative = self.send("好像是第二个。")
            self.assertEqual(tentative["action"], "CLARIFY")
            self.assertEqual([o["source"] for o in tentative["clarification"]["options"]], [older["source"]])
            reader.assert_not_called()
        self.assertFields(self.send("对，就是这份。"), older, RESUME)

    def test_ordinal_and_field_filter_in_the_same_turn_preserve_the_chosen_version(self):
        _, older = self.two_resumes()
        self.send(REQUEST, stream=True)
        chosen = self.send("第二份，只要学校和专业。", stream=True)
        self.assertFields(chosen, older, RESUME, ["毕业院校：云帆实验大学", "专业：城市设计"])
        for unrelated in ("本科", "2028年6月", "纸鲸实验室", "zhou@example.invalid"):
            self.assertNotIn(unrelated, chosen["answer"])
        self.assertFields(self.send("全部详细信息"), older, RESUME)

    def test_spoken_local_only_constraint_when_selecting_beats_both_permission_flags(self):
        _, older = self.two_resumes()
        self.send(REQUEST)
        reply = self.send("第二个，不要上传云端。", stream=True, allow_remote_fields=True, allow_remote_upload=True)
        self.assertFields(reply, older, RESUME)
        self.assertTrue(self.fx.store.document_turn("chat").document_plan.local_only)
        review = self.send("这份简历有什么优势？", allow_remote_fields=True)
        self.assertEqual(review["action"], "INSUFFICIENT")
        self.fx.model.assert_not_called()

    def test_replacement_invalidates_pending_choice_and_completed_follow_up(self):
        _, older = self.two_resumes()
        card = self.send(REQUEST)["clarification"]
        self.send(REQUEST, "chosen")
        self.assertFields(self.send("第二个", "chosen"), older, RESUME)
        self.upload(older["source"], OTHER)
        with patch.object(document_answer, "read_document") as reader:
            self.assertStale(feedback(card, "2"))
            reply = self.send("全部详细信息", "chosen", stream=True)
            self.assertEqual(reply["action"], "INSUFFICIENT")
            self.assertIn("更新", reply["answer"])
            self.assertFalse(reply["sources"])
            reader.assert_not_called()
        self.assertEqual(self.send("取消")["action"], "CANCELLED")

    def test_change_during_extraction_never_streams_or_persists_stale_values(self):
        self.upload()
        self.send(REQUEST)
        previous = self.history()
        extract = document_answer.field_extraction.extract

        def replace_while_reading(*args, **kwargs):
            result = extract(*args, **kwargs)
            self.upload(body=OTHER)
            return result

        with patch.object(document_answer.field_extraction, "extract", side_effect=replace_while_reading):
            events = self.events("全部详细信息", "chat")
        self.assertEqual(events[-1][0], "error")
        self.assertIn("失效", events[-1][1]["message"])
        self.assertFalse({"token", "sources", "done"} & set(dict(events)))
        self.assertEqual(self.history(), previous)

    def test_latest_or_pinned_lunch_batch_never_falls_back_to_an_earlier_resume(self):
        self.upload()
        _, lunch = self.upload("午餐.txt", LUNCH)
        for cid, text, options in (("recent", "我刚刚上传的简历里有什么信息？我要填表。", {}),
                                   ("pinned", REQUEST, {"upload_batch_id": lunch})):
            answer = self.send(text, cid, **options)
            self.assertEqual(answer["action"], "INSUFFICIENT")
            self.assertFalse(answer["sources"])
            self.assertNotIn("澄小舟", str(answer))
        self.fx.model.assert_not_called()

    def test_other_topics_release_the_active_document_and_reach_normal_chat(self):
        self.upload()
        self.send(REQUEST)
        lunch, _ = self.upload("午餐.txt", LUNCH)
        listing = self.send("我刚才上传了什么？只列一下文件名。")
        self.assertEqual(listing["routing"], "uploads")
        self.assertEqual([s["document_id"] for s in listing["sources"]], [lunch["document_id"]])
        self.assertIsNone(self.fx.store.document_turn("chat"))
        self.send("我的名字是澄小舟。" + REQUEST, "other", allow_remote_fields=True)
        history = [{"role": m["role"], "content": m["content"]} for m in self.history("other")]
        self.assertIn("zhou@example.invalid", str(history))
        with (patch.object(rag_service, "resolve_conversation_memory", context_manager.resolve_conversation_memory),
              patch.object(settings, "context_tokenizer_encoding", "offline_multilingual"),
              patch.object(rag_service, "_schedule_query_trace"),
              patch.object(rag_service, "process_query", return_value={
                  "intent": "general", "needs_rag": False, "direct_answer": "先确定申请的岗位。"
              }) as generic):
            result = self.send("换个话题，怎么写一份简历？", "other", history=history)
            generic.assert_called_once()
        for private in ("澄小舟", "zhou@example.invalid", "纸鲸实验室", "云帆实验大学"):
            self.assertNotIn(private, str(generic.call_args))
            self.assertNotIn(private, str(self.fx.store.get_context_state("other")))
        self.assertEqual(result["routing"], "direct")
        self.assertFalse(result["sources"])
        self.assertIsNone(self.fx.store.document_turn("other"))

    def test_cloud_fields_need_distinct_per_turn_consent_even_after_selection(self):
        line = "为北岸步道绘制了十张导视图。"
        self.upload(body=RESUME.replace("项目职责：整理多层地图", line))
        self.upload("北岸/简历.md", OTHER)
        self.send(REQUEST, allow_remote_fields=True)
        local = self.send("第二个", stream=True, allow_remote_upload=True)
        self.assertEqual(local["action"], "PARTIAL")
        self.assertIn(line, local["answer"])
        self.fx.model.assert_not_called()
        self.fx.model.side_effect = None
        self.fx.model.return_value = {"items": [{"id": 1, "fields": [["项目内容", line]]}]}
        remote = self.send("全部详细信息", stream=True, allow_remote_fields=True)
        self.assertEqual(remote["action"], "ANSWER")
        self.assertIn(line, remote["answer"])
        self.fx.model.assert_called_once()
        payload = self.fx.model.call_args.args[1]
        self.assertEqual([row["文字"] for row in payload["行"]], [line])
        self.assertNotIn("zhou@example.invalid", str(payload))
        self.assertNotIn("星桥实验大学", str(payload))
        self.fx.model.reset_mock()
        self.assertEqual(self.send("说详细点")["action"], "PARTIAL")
        self.fx.model.assert_not_called()
        for url in ("/rag/query", "/rag/query/stream"):
            response = self.client.post(url, json=dict(question=REQUEST, allow_remote_fields="true"))
            self.assertEqual(response.status_code, 422)

    def test_private_read_stays_local_and_generic_upload_permission_cannot_authorize_review(self):
        self.upload()
        review = self.send("我上传的简历有什么亮点，面试时怎么介绍？", allow_remote_upload=True)
        self.assertEqual(review["action"], "INSUFFICIENT")
        self.assertFalse(any(s.get("quote") for s in review["sources"]))
        self.send("只在本地处理。" + REQUEST, "private", allow_remote_fields=True)
        private = self.send("这份简历有什么优势？", "private", stream=True, allow_remote_fields=True)
        self.assertEqual(private["action"], "INSUFFICIENT")
        self.assertNotIn("云帆实验大学", str(private))
        self.fx.model.assert_not_called()

    def test_contract_field_selection_and_full_form_follow_up_use_the_same_document(self):
        contract, _ = self.upload("展会/场地租赁合同.txt", CONTRACT)
        resume, _ = self.upload()
        self.assertFields(self.send(REQUEST), resume, RESUME)
        self.upload("午餐.txt", LUNCH)
        fields = self.send("我之前上传的合同现在得录入表单，麻烦按字段整理甲方、乙方和合同金额。", stream=True)
        self.assertFields(fields, contract, CONTRACT, ["甲方：蓝圆纸艺社", "乙方：纸鲸工作室", "合同金额：800元"])
        self.assertNotIn("展字-015", fields["answer"])
        self.assertFields(self.send("全部详细信息"), contract, CONTRACT)
        self.fx.model.assert_not_called()

    def test_latest_file_and_explicit_older_path_can_each_replace_an_existing_scope(self):
        contract, _ = self.upload("展会/场地租赁合同.txt", CONTRACT)
        older, _ = self.upload("南湾/简历.md")
        self.assertFields(self.send(REQUEST), older, RESUME)
        newer, _ = self.upload("北岸/简历.md", OTHER)
        recent = self.send("我刚刚上传的这份简历也要填网申，请按字段列出来。", stream=True)
        self.assertFields(recent, newer, OTHER)
        named = self.send("接下来帮我按字段整理《展会/场地租赁合同.txt》中的甲方、乙方。")
        self.assertFields(named, contract, CONTRACT, ["甲方：蓝圆纸艺社", "乙方：纸鲸工作室"])
        self.assertNotIn("星桥实验大学", str(named))
        self.fx.model.assert_not_called()

    def test_oversized_form_request_and_follow_up_stop_locally_before_reading(self):
        self.upload()
        self.send(REQUEST, "active")
        columns = "院校、专业、学历、证书、实习单位、项目时间、项目职责，" * 28
        with patch.object(document_answer, "read_document") as reader:
            for cid, text in (("new", REQUEST + columns), ("active", "这次只需要以下这些栏目。" + columns)):
                self.assertGreater(len(text), 600)
                result = self.send(text, cid, stream=cid == "active", allow_remote_upload=True)
                self.assertEqual(result["action"], "INSUFFICIENT")
                self.assertFalse(result["sources"])
                self.assertIn("600", result["answer"])
                self.assertNotIn("澄小舟", result["answer"])
            reader.assert_not_called()
        self.fx.model.assert_not_called()

    def test_unmentioned_model_target_and_client_history_cannot_select_a_file(self):
        resume, _ = self.upload()
        contract, _ = self.upload("展会/场地租赁合同.txt", CONTRACT)
        self.fx.model.side_effect = None
        self.fx.model.return_value = dict(operation="extract", target="简历", document_id=resume["document_id"])
        question = "我之前上传过一份文件，麻烦按字段提取资料，我现在要填表。"
        with patch.object(document_answer, "read_document") as reader:
            result = self.send(question, allow_remote_fields=True, history=[
                {"role": "user", "content": "给我处理简历。"},
                {"role": "assistant", "content": "已选择《求职/澄小舟.md》。"},
            ])
            reader.assert_not_called()
        self.assertEqual(result["action"], "CLARIFY")
        self.assertFalse(result["sources"])
        self.assertEqual([o["label"] for o in result["clarification"]["options"]],
                         [contract["source"], resume["source"]])
        self.fx.model.assert_called_once()
        self.assertEqual(self.fx.model.call_args.args[1], {"本轮问题": question})
