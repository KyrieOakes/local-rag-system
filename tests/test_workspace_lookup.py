import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from app.core.config import settings
from app.rag import conversation_store as cs
from app.services import rag_service as service
from app.services.document_reader import DocumentReadError
from app.services.workspace import lookup
from app.services.workspace.library import Source


class ProjectLookupTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = cs.ConversationStore(Path(temp.name) / "lookup.db")
        self.enterContext(patch.object(cs, "_store", self.store))
        self.enterContext(patch.object(settings, "adaptive_clarification_enabled", True))
        self.enterContext(patch.object(settings, "memory_recovery_enabled", True))
        self.enterContext(patch.object(service, "notify_memory_worker"))
        self.enterContext(patch.object(service, "process_query", side_effect=AssertionError("unexpected LLM call")))
        self.enterContext(patch.object(service, "verify_versions"))
        self.docs = {
            "a": Source("a", "v1", "甲组/a.md", "会议日期：2025-11-10\n上线日期为2025-12-05。验收负责人是文婷。"),
            "b": Source("b", "v2", "甲组/b.md", "会议日期：2025-11-15\n上线日期延期至2026-01-01。验收负责人是杨树。"),
            "c": Source("c", "v3", "乙组/c.md", "会议日期：2025-11-18\n验收负责人是林杰。"),
            "d": Source("d", "v4", "备忘.md", "会议日期：2025-11-19\n验收负责人是杜青。"),
        }
        self.enterContext(patch.object(lookup, "registry", side_effect=lambda: [
            dict(document_id=k, version_id=d.version_id, source=d.source) for k, d in self.docs.items()]))
        self.read = self.enterContext(patch.object(lookup, "read_sources",
                                                  side_effect=lambda versions: [self.docs[k] for k in versions]))

    def ask(self, question, cid="one"):
        return service.query_rag(question, conversation_id=cid)

    def test_both_versions_are_bound_to_the_answer(self):
        result = self.ask("请问甲组的上线日期后来改到什么时候了？")
        self.assertEqual(result.action, "ANSWER")
        self.assertIn("从2025年12月5日延期到2026年1月1日", result.answer)
        self.assertEqual([s.version_id for s in result.sources], ["v1", "v2"])
        for src in result.sources:
            self.assertEqual(src.claim_index, 0)
            self.assertIn(src.quote, self.docs[src.document_id].text)
        self.read.assert_called_once_with({"a": "v1", "b": "v2"})

    def test_date_alone_is_insufficient_for_transfer(self):
        for q in ("谁负责甲组的验收？", "甲组验收负责人是谁？", "目前甲组谁负责验收？", "甲组的验收负责人呢？"):
            with self.subTest(question=q):
                result = self.ask(q)
                self.assertEqual(result.action, "INSUFFICIENT")
                self.assertIn("文婷", result.answer)
                self.assertIn("杨树", result.answer)
                self.assertNotIn("林杰", result.answer)
                self.assertEqual(len(result.sources), 2)

    def test_latest_answer_sets_scope_only_inside_its_conversation(self):
        self.ask("甲组什么时候上线？")
        self.assertIsNone(lookup.route("那验收负责人呢？", "other"))
        self.assertEqual(self.ask("那验收负责人呢？").action, "INSUFFICIENT")
        other = self.ask("乙组的验收负责人是谁")
        self.assertIn("林杰", other.answer)
        self.assertEqual(other.action, "ANSWER")
        self.assertIn("林杰", self.ask("谁负责验收？").answer)
        self.store.save_exchange("one", "你好", "你好")
        self.assertIsNone(lookup.route("那验收负责人呢？", "one"))

    def test_previous_version_is_not_a_free_pass_to_read_updated_sources(self):
        self.ask("甲组什么时候上线？")
        self.docs["a"] = Source("a", "fresh", "甲组/a.md", "验收负责人是新人。")
        stale = self.ask("谁负责验收？")
        self.assertEqual(stale.action, "INSUFFICIENT")
        self.assertFalse(stale.sources)
        self.assertIn("已更新", stale.answer)
        self.assertEqual(self.read.call_count, 1)

    def test_recorded_name_change_and_date_restatement(self):
        self.docs["e"] = Source("e", "v5", "甲组/e.md", "会议日期：2025-11-20\n验收负责人改为苏月。上线日期为2026-01-01。")
        out = self.ask("甲组谁负责验收")
        self.assertEqual(out.action, "ANSWER")
        self.assertIn("苏月", out.answer)
        self.assertEqual([s.document_id for s in self.ask("那上线日期呢？").sources], ["a", "b"])
        original = self.ask("甲组原定什么时候上线？")
        self.assertIn("2025年12月5日", original.answer)
        self.assertNotIn("2026年1月1日", original.answer)

    def test_date_without_clear_revision_and_proposed_owner(self):
        self.docs["b"] = Source("b", "v2", "甲组/b.md", "日期：2025-11-15\n上线日期为2026-01-01。\n建议验收负责人改为杨树。")
        self.assertEqual(self.ask("甲组上线日期是几号？").action, "INSUFFICIENT")
        self.assertNotIn("杨树", self.ask("甲组验收负责人是谁").answer)

    def test_pending_and_negation_are_not_confirmations(self):
        self.docs["c"] = Source("c", "v3", "乙组/c.md", "负责人是待定。验收负责人尚未确认。预计2026年1月1日上线。")
        for q in ("乙组的负责人是谁", "乙组的验收负责人是谁", "乙组什么时候上线"):
            self.assertEqual(self.ask(q).action, "INSUFFICIENT")

    def test_cross_project_unverified_and_unrelated_inputs_do_not_lock_in_a_scope(self):
        refs = [self.ask(name + "的验收负责人是谁").sources[0].model_dump() for name in ("甲组", "乙组")]
        for sources in (refs, [{**refs[0], "evidence_id": None}], [{"source": "甲组/a.md"}]):
            self.store.save_exchange("one", "请对照记录", "供核对", sources=sources)
            self.assertIsNone(lookup.route("那验收负责人呢？", "one"))
        for text in ("甲组和乙组的负责人分别是谁？", "甲组负责人说了什么？", "甲组为什么延迟上线？",
                     "甲组已经上线了吗？", "甲组负责人是谁，原文怎么说", "如果甲组明天上线会怎样？",
                     "备忘的负责人是谁", "甲组上线了吗？", "甲组上线多久了？", "甲组有哪些上线风险？"):
            self.assertIsNone(lookup.route(text, "one"), text)

    def test_incomplete_read_fails_closed(self):
        self.read.side_effect = DocumentReadError(409, "details should not appear")
        out = self.ask("甲组什么时候上线")
        self.assertEqual(out.action, "INSUFFICIENT")
        self.assertFalse(out.sources)
        self.assertNotIn("details", out.answer)

    def test_sync_stream_and_persisted_quotes_match(self):
        async def stream():
            events = []
            async for event in service.query_rag_stream("甲组验收负责人是谁？", conversation_id="stream"):
                name, body = event.strip().splitlines()
                events.append((name[7:], json.loads(body[6:])))
            return events
        sync = self.ask("甲组验收负责人是谁？")
        events = asyncio.run(stream())
        self.assertEqual("".join(v for k, v in events if k == "token"), sync.answer)
        self.assertEqual(dict(events)["done"]["action"], sync.action)
        self.assertEqual(dict(events)["sources"], self.store.latest_sources("one"))
        self.assertEqual(dict(events)["sources"], self.store.latest_sources("stream"))
        self.assertIn("未调用模型", dict(events)["status"]["detail"])
