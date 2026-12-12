"""A later retrieval hit must not override a user's local document scope."""
import json
import unittest
from unittest.mock import patch

from langchain_core.documents import Document

from app.core.config import settings
from app.rag import context_manager, evidence_evaluator
from app.rag.chain import _build_chain_input
from app.schemas.clarification import RecoveryQuery
from app.services import rag_service
from app.services.upload_receipts import record_upload
from app.services.workspace import reading

if __package__:
    from . import test_recent_uploads as fixtures
else:
    import test_recent_uploads as fixtures


_TOPIC = "换个话题，帮我查一下缓存规则。"
_PUBLIC = "缓存规则是每天早晨七点刷新。"
_CONFLICT = {"allow_remote_upload": True, "allow_remote_fields": True}


class PrivateRetrievalTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("Unexpected network access")))
        self.fx = fixtures.UploadChatTest()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.fx.device.return_value = False
        self.enterContext(patch.multiple(
            settings, llm_provider="cloud", context_tokenizer_encoding="offline_multilingual",
            memory_recovery_enabled=True, adaptive_clarification_enabled=True, reranker_type="none"))
        self.enterContext(patch.object(rag_service, "resolve_conversation_memory",
                                       context_manager.resolve_conversation_memory))
        self.router = self.enterContext(patch.object(rag_service, "process_query", return_value={
            "needs_rag": True, "intent": "fact_lookup", "rewritten_query": "缓存规则"}))
        self.retrieve = self.enterContext(patch.object(rag_service, "retrieve_relevant_documents", return_value=[]))
        self.trace = self.enterContext(patch.object(rag_service, "_schedule_query_trace"))
        self.assist = self.enterContext(patch.object(reading, "assist"))
        self.judge = self.enterContext(patch.object(evidence_evaluator, "model_judge"))
        self.generated = []

        def answer(**kwargs):
            self.generated.append(_build_chain_input(**kwargs))
            return _PUBLIC

        async def stream(**kwargs):
            yield answer(**kwargs)

        self.enterContext(patch.object(rag_service, "generate_answer", answer))
        self.enterContext(patch.object(rag_service, "generate_answer_stream", stream))

    def _mixed_hits(self):
        # One unremarkable contract protected by prior selection, one resume
        # identifiable only by the full local preview, and a safe public hit.
        contract = self.fx.doc("场地合同.txt", "合同编号：PRIVATE-421\n用途：缓存项目")
        record_upload([contract])
        first = self.fx.ask("请只在本地按字段整理我上传的《场地合同.txt》。")
        self.assertIn("PRIVATE-421", first["answer"])
        self.assertEqual({contract["document_id"]}, self.fx.store.form_document_ids("chat"))
        profile = self.fx.doc("附件甲.txt", "姓名：陆禾\n教育经历\n云帆大学 本科\n项目经历\n缓存项目 PRIVATE-752")
        public = self.fx.doc("公开规则.txt", _PUBLIC)

        def hit(row, text):
            metadata = {k: row[k] for k in ("document_id", "version_id", "source")}
            return Document(page_content=text, metadata=metadata), 0.9

        self.retrieve.return_value = [hit(contract, "缓存项目 PRIVATE-421"), hit(profile, "缓存项目 PRIVATE-752"),
                                      hit(public, _PUBLIC)]
        return public["document_id"]

    def _stream(self, text, cid="chat", **options):
        response = self.fx.client.post("/rag/query/stream", json=dict(question=text, conversation_id=cid, **options))
        self.assertEqual(200, response.status_code)
        events = [(name.removeprefix("event: "), json.loads(data.removeprefix("data: ")))
                  for name, data in (block.splitlines() for block in response.text.strip().split("\n\n"))]
        self.assertNotIn("error", dict(events))
        self.assertEqual("done", events[-1][0])
        return events

    def _check_generation(self, result):
        self.assertEqual(1, len(self.generated))
        self.assertIn(_PUBLIC, self.generated[0]["context"])
        self.assertIn(_PUBLIC, str(result))
        self.retrieve.assert_called_once()
        self.router.assert_called_once()
        for payload in (self.generated, self.router.call_args, self.trace.call_args, result):
            self.assertNotRegex(str(payload), r"PRIVATE-|场地合同|附件甲")

    def test_sync_generation_keeps_public_hit_and_filters_private_sources(self):
        public = self._mixed_hits()
        result = self.fx.ask(_TOPIC)
        self.assertEqual([public], [s["document_id"] for s in result["sources"]])
        self._check_generation(result)

    def test_sse_filters_before_generation_and_before_emitting_sources(self):
        public = self._mixed_hits()
        events = self._stream(_TOPIC)
        self.assertEqual([public], [s["document_id"] for s in dict(events)["sources"]])
        self._check_generation(events)

    def test_recovery_filters_both_initial_and_followup_search_before_judging(self):
        public = self._mixed_hits()
        query = RecoveryQuery(original_query=_TOPIC, target="规则", known_clues=["缓存"],
                              uncertain_clues=[], exclusions=[])
        self.router.return_value.update(intent="memory_recovery", recovery=query)
        self.judge.side_effect = ['{"action":"RETRIEVE_MORE"}', '{"action":"INSUFFICIENT"}']
        result = self.fx.ask(_TOPIC)
        self.assertEqual(2, self.retrieve.call_count)
        self.assertEqual(2, self.judge.call_count)
        for call in self.judge.call_args_list:
            self.assertIn(_PUBLIC, call.args[0])
            self.assertNotIn("PRIVATE-", call.args[0])
        evidence = [e for group in result["recovery"]["candidates"] for e in group["evidence"]]
        self.assertEqual([public], [e["document_id"] for e in evidence])
        self.assertNotIn("PRIVATE-", str(result))
        self.assertFalse(self.generated)

    def _assert_local(self):
        for boundary in (self.router, self.retrieve, self.fx.model, self.assist, self.judge):
            boundary.assert_not_called()
        self.assertFalse(self.generated)

    def test_unresolved_local_request_never_falls_through_to_cloud_routing(self):
        for i, text in enumerate((
            "只在本地，帮我核对手机号和邮箱。", "不要外发，查一下我的姓名和手机号。",
            "只在本地读我的合同，甲方是谁？", "别发到云端，帮我写一份简历，电话 1111100000。",
            "姓名王某，电子邮箱 demo@example.invalid，只用本地给我列个清单。",
            "仅本地，告诉我简历里的电话。" + "甲" * 610,
        )):
            with self.subTest(text=text[:25]):
                result = self._stream(text, str(i), **_CONFLICT) if i % 2 else self.fx.ask(text, str(i), **_CONFLICT)
                self.assertIn("upload_form_end", str(result))
                self._assert_local()

    def test_spoken_local_restrictions_override_both_remote_flags_even_on_readable_resume(self):
        resume = self.fx.doc("简历.txt", "姓名：方禾\n教育经历\n云帆大学 本科\n项目经历\n参与缓存项目 PRIVATE-911。")
        record_upload([resume])
        for i, wording in enumerate(("用本地模型", "不能发到云端", "禁止发送给云端模型", "不允许发到云端")):
            with self.subTest(wording=wording):
                result = self.fx.ask(f"{wording}，请把我的简历信息全部列出来。", str(i), **_CONFLICT)
                self.assertIn("PRIVATE-911", result["answer"])
                self.assertTrue(result["routing"].startswith("upload_form"))
                self._assert_local()


if __name__ == "__main__":
    unittest.main()
