"""Upload permissions never carry into future chat or background prompts."""
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from app.core.config import settings
from app.core.inference_coordinator import InferenceCoordinator
from app.rag import context_manager
from app.rag.conversation_store import ConversationStore
from app.rag.memory_worker import ConversationMemoryWorker
from app.schemas.rag import QueryRequest


def _pair(question, answer):
    return [{"role": "user", "content": question}, {"role": "assistant", "content": answer}]


class PrivateHistoryTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(folder) / "synthetic.db"
        self.enterContext(patch.multiple(
            settings, context_tokenizer_encoding="offline_multilingual",
            context_short_term_max_turns=1, context_summary_enabled=True,
            context_summary_batch_turns=1, memory_job_debounce_seconds=0,
        ))
        self.model = self.enterContext(patch.object(context_manager, "get_llm"))
        self.invoke = self.model.return_value.invoke
        self.invoke.return_value.content = '{"schema_version":1,"summary":"安全摘要"}'

    def test_legacy_browser_replays_of_form_and_local_previews_are_removed_as_pairs(self):
        answers = (
            "《PRIVATE.pdf》里有 2 类信息可以核对。填表时可以逐项复制。\n\n基本信息\n姓名：PRIVATE",
            "这是《PRIVATE.pdf》里能核对到的教育经历。仅在本地提取。\r\n\r\n教育经历\r\n学校：PRIVATE",
            "我根据《PRIVATE.txt》按填表需要整理了下面的信息。\n\n基本信息\n邮箱：PRIVATE",
            "我根据《PRIVATE.txt》按栏目整理了下面的信息。\n\n合同信息\n乙方：PRIVATE",
            "你这次上传的是《PRIVATE.txt》。\n尚未授权云端解读，这次只在本地读取。先给你看一段原文。\n「PRIVATE」",
            "《PRIVATE.txt》\n尚未授权云端解读，这次只在本地读取。先给你看一段原文。\n「PRIVATE」",
            "《PRIVATE.txt》\n模型暂时不可用。先给你看一段原文。\n「PRIVATE」",
            "你这次上传了 2 份文件。这次只在本地查阅，下面是能核对的原文摘录。\n\n〔1〕「PRIVATE」",
            "找到了《PRIVATE.pdf》。可以接着告诉我想提取哪些信息。",
        )
        for answer in answers:
            with self.subTest(answer=answer):
                history = _pair("PRIVATE用户问题", answer) + _pair("新问题", "普通回答")
                request = QueryRequest(question="继续", history=history)
                memory = context_manager.resolve_conversation_memory(None, request.history)
                self.assertEqual(["新问题", "普通回答"], [m.content for m in memory.messages])
                self.assertEqual(answer, request.history[1].content)

    def test_legacy_history_preserves_handwritten_questions_and_incomplete_turns(self):
        reply = "这是《示例.pdf》里能核对到的基本信息。\n\n基本信息\n姓名：甲"
        history = [
            {"role": "assistant", "content": reply},
            *_pair(reply, "你在问这几行的排版吗？"),
            *_pair("怎么写简历？", "基本信息\n姓名：填写真实姓名。\n\n教育经历\n学校：填写全称。"),
            *_pair("请帮我检查一句话", "这句话是「" + reply + "」吗？"),
            {"role": "user", "content": "另一轮问题", "turn_id": "a"},
            {"role": "assistant", "content": reply, "turn_id": "b"},
            {"role": "user", "content": "我上传了简历，如何填写校招信息？"},
        ]
        request = QueryRequest(question="继续", history=history)
        memory = context_manager.resolve_conversation_memory(None, request.history)
        self.assertEqual(request.history, memory.messages)

    def test_legacy_client_tail_filtered_before_fallback_compaction_or_merge(self):
        store = ConversationStore(self.path)
        store.save_exchange("overlap", "旧问题", "旧回答", routing="direct")
        answer = "《示例.pdf》里有 2 类信息可以核对。\n\n基本信息\n姓名：PRIVATE"
        store.save_exchange("compact", "PRIVATE问题", answer, routing="upload_form_fields")
        cursor = store.get_context_state("compact")["messages"][-1]["id"]
        self.assertTrue(store.update_context_summary("compact", "安全摘要", cursor))
        history = _pair("旧问题", "旧回答") + _pair("PRIVATE问题", answer) + _pair("新问题", "普通回答")
        self.enterContext(patch.object(context_manager, "get_conversation_store", return_value=store))
        get_state = self.enterContext(patch.object(store, "get_context_state", wraps=store.get_context_state))
        for cid in ("missing", "compact", "overlap", "unavailable"):
            with self.subTest(cid=cid):
                get_state.side_effect = RuntimeError("offline") if cid == "unavailable" else None
                memory = context_manager.resolve_conversation_memory(cid, history)
                if cid == "compact":
                    self.assertIn("安全摘要", memory.summary)
                self.assertEqual(["旧问题", "旧回答", "新问题", "普通回答"], [m.content for m in memory.messages])
                routing = context_manager.prepare_routing_memory("继续", memory, "系统提示")
                generation = context_manager.prepare_generation_context(question="继续", memory=memory, documents=[])
                for prompt in (routing, generation):
                    self.assertNotIn("PRIVATE", str(prompt))
                    self.assertIn("普通回答", str(prompt))
        self.model.assert_not_called()

    def test_upload_pairs_hidden_from_prompts_but_available_for_display_and_followups(self):
        store = ConversationStore(self.path)
        refs = [{"document_id": "demo", "version_id": "v1", "source": "PRIVATE.pdf",
                 "upload_batch_id": "receipt", "quote": "PRIVATE原文"}]
        routes = ("uploads", "upload_count", "upload_summary", "upload_question",
                  "upload_clarify", "upload_end", "upload_form_fields", "upload_form_partial",
                  "upload_form_answer", "upload_form_empty", "upload_form_locate", "upload_form_clarify")
        store.save_exchange("chat", "普通问题", "普通回答", routing="direct", turn_id="first")
        for route in routes:
            self.assertTrue(store.save_exchange(
                "chat", "PRIVATE用户问题", "PRIVATE原文或文件名", refs, routing=route, turn_id=route))
        state = store.get_context_state("chat")
        self.assertNotIn("PRIVATE", str(state))
        self.assertIn("普通回答", str(state))
        self.assertEqual(len(state["messages"]), 2 * (len(routes) + 1))
        self.assertEqual([m["turn_id"] for m in state["messages"][2:]], [r for r in routes for _ in range(2)])
        self.assertEqual(store.latest_reply("chat"), (routes[-1], refs))
        self.assertEqual(store.recent_exchanges("chat")[0], ("PRIVATE用户问题", routes[-1], refs))
        self.assertEqual(store.list_conversations()[0]["message_count"], len(state["messages"]))
        self.assertEqual(store.get_conversation("chat")["messages"][-1]["content"], "PRIVATE原文或文件名")
        with patch.object(context_manager, "get_conversation_store", return_value=store):
            memory = context_manager.resolve_conversation_memory("chat", [])
        routing = context_manager.prepare_routing_memory("新话题", memory, "系统提示")
        generation = context_manager.prepare_generation_context(question="新话题", memory=memory, documents=[])
        self.assertNotIn("PRIVATE", str(routing))
        self.assertNotIn("PRIVATE", str(generation))
        self.model.assert_not_called()

    def test_worker_never_sees_local_previews_or_metadata_and_keeps_its_safe_summary(self):
        store = ConversationStore(self.path)
        store.save_exchange("chat", "普通问题", "公开回答", routing="direct")
        for route in ("uploads", "upload_summary", "upload_question", "upload_form_partial"):
            store.save_exchange("chat", "PRIVATE问题", "本地摘录：PRIVATE / PRIVATE.pdf", routing=route)
        store.save_exchange("chat", "新问题", "新回答", routing="rag")
        worker = ConversationMemoryWorker(store=store, coordinator=InferenceCoordinator())
        self.assertTrue(worker.run_once())
        self.invoke.assert_called_once()
        self.assertNotIn("PRIVATE", str(self.invoke.call_args))
        self.assertIn("公开回答", str(self.invoke.call_args))
        state = ConversationStore(self.path).get_context_state("chat")
        self.assertIn("安全摘要", state["summary"])
        self.assertEqual([m["content"] for m in state["messages"]], ["新问题", "新回答"])

    def test_form_ids_are_scoped_to_this_chat_and_survive_ordinary_topic_changes(self):
        store = ConversationStore(self.path)
        for route, doc_id in (("upload_form_fields", "A"), ("upload_form_partial", "A"),
                              ("upload_form_locate", "B"), ("upload_summary", "C"), ("rag", "D")):
            store.save_exchange("chat", "问题", "回答", [{"document_id": doc_id}, {"document_id": "ignored"}],
                                routing=route)
        store.save_exchange("other", "问题", "回答", [{"document_id": "Z"}], routing="upload_form_answer")
        store.save_exchange("chat", "确认", "选哪一份？", routing="upload_form_clarify")
        store.save_exchange("chat", "新话题", "普通回答", routing="direct")
        with sqlite3.connect(self.path) as conn:
            conn.execute("UPDATE messages SET sources='invalid' WHERE routing='upload_form_clarify'")
        self.assertEqual({"A", "B"}, store.form_document_ids("chat"))
        self.assertEqual({"Z"}, store.form_document_ids("other"))
        self.assertEqual(set(), store.form_document_ids("absent"))

    def _old_database(self, through):
        # Build an actual pre-marker database. The upload starts at message 3.
        with sqlite3.connect(self.path) as conn:
            conn.executescript("""
                CREATE TABLE conversations (
                    id TEXT PRIMARY KEY, title TEXT, summary TEXT, summary_through_message_id INTEGER,
                    summary_schema_version INTEGER, summary_revision INTEGER, summary_token_count INTEGER,
                    created_at REAL, updated_at REAL
                );
                CREATE TABLE messages (
                    id INTEGER PRIMARY KEY, conversation_id TEXT, role TEXT, content TEXT,
                    sources TEXT, routing TEXT, created_at REAL
                );
                INSERT INTO messages VALUES
                    (1, 'old', 'user', '普通问题', NULL, NULL, 1),
                    (2, 'old', 'assistant', '公开回答', NULL, 'direct', 1),
                    (3, 'old', 'user', 'PRIVATE个人信息', NULL, NULL, 2),
                    (4, 'old', 'assistant', 'PRIVATE本地摘录', NULL, 'upload_summary', 2),
                    (5, 'old', 'user', '下个问题', NULL, NULL, 3),
                    (6, 'old', 'assistant', '下个回答', NULL, 'direct', 3);
            """)
            summary = "普通旧摘要" if through == 2 else "PRIVATE旧摘要"
            conn.execute("INSERT INTO conversations VALUES ('old', '标题', ?, ?, 1, 7, 18, 1, 3)", (summary, through))
        return ConversationStore(self.path)

    def test_legacy_summary_before_a_later_upload_is_preserved(self):
        store = self._old_database(2)
        state = store.get_context_state("old")
        self.assertEqual("普通旧摘要", state["summary"])
        self.assertEqual((2, 1, 7, 18), (state["summary_through_message_id"], state["summary_schema_version"],
                                        state["summary_revision"], state["summary_token_count"]))
        self.assertNotIn("PRIVATE", str(state))
        self.assertFalse(store.update_context_summary("old", "旧写入", 1))

    def test_legacy_half_turn_and_unknown_cursor_cannot_forward_an_upload_summary(self):
        for through in (0, 3, 4):
            with self.subTest(through=through):
                self.path = self.path.with_name(f"cursor-{through}.db")
                store = self._old_database(through)
                state = store.get_context_state("old")
                self.assertNotIn("PRIVATE", str(state))
                self.assertEqual(("", 0, 0, 0), (state["summary"], state["summary_through_message_id"],
                                                  state["summary_schema_version"], state["summary_token_count"]))
                self.assertEqual([m["id"] for m in state["messages"]], list(range(1, 7)))
                # The model-facing view does not edit the original transcript or summary.
                local = store.get_conversation("old")
                self.assertEqual("PRIVATE旧摘要", local["summary"])
                self.assertEqual(through, local["summary_through_message_id"])
                self.assertEqual("PRIVATE本地摘录", local["messages"][3]["content"])
                self.assertNotIn("summary_uploads_redacted", local)

    def test_legacy_worker_backfill_can_rebuild_at_an_earlier_cursor_only_once(self):
        store = self._old_database(6)
        self.assertEqual(1, store.backfill_memory_jobs())
        self.assertEqual(0, store.backfill_memory_jobs())
        worker = ConversationMemoryWorker(store=store, coordinator=InferenceCoordinator())
        self.assertTrue(worker.run_once())
        self.invoke.assert_called_once()
        self.assertIn("公开回答", str(self.invoke.call_args))
        self.assertNotIn("PRIVATE", str(self.invoke.call_args))
        reopened = ConversationStore(self.path)
        state = reopened.get_context_state("old")
        self.assertEqual(4, state["summary_through_message_id"])
        self.assertEqual(8, state["summary_revision"])
        self.assertIn("安全摘要", state["summary"])
        self.assertFalse(reopened.update_context_summary("old", "重复写入", 4))
        self.assertFalse(reopened.update_context_summary("old", "过期写入", 2))
        self.assertTrue(reopened.update_context_summary("old", "正常更新", 6))
        self.assertEqual("正常更新", reopened.get_context_state("old")["summary"])
        self.assertEqual(0, reopened.backfill_memory_jobs())


if __name__ == "__main__":
    unittest.main()
