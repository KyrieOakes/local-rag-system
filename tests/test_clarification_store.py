import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from langchain_core.documents import Document

from app.core.config import settings
from app.rag import conversation_store as cs
from app.rag.clarification_store import StaleChoice
from app.rag.feedback import resume
from app.schemas.clarification import Feedback, RecoveryQuery
from app.services import rag_service as service


class WelcomeTests(unittest.TestCase):
    def test_language(self):
        self.assertIn("你好", service.process_query("你好")["direct_answer"])
        self.assertIn("Hello", service.process_query("Hello")["direct_answer"])


class SessionTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'test.db'
        self.store = cs.ConversationStore(self.path)
        self.enterContext(patch.object(cs, "_store", self.store))
        for key, value in dict(adaptive_clarification_enabled=True, memory_recovery_enabled=True,
                               reranker_type='none').items():
            self.enterContext(patch.object(settings, key, value))
        self.enterContext(patch.object(service, "notify_memory_worker"))
        q = RecoveryQuery(original_query="接口慢怎么处理", target="怎么处理", known_clues=["接口"],
                          uncertain_clues=[], exclusions=[])
        self.route = self.enterContext(patch.object(service, "process_query", return_value=dict(
            needs_rag=True, intent="memory_recovery", rewritten_query="接口", recovery=q)))
        docs = [(Document(page_content=text, metadata=dict(group_id=g, source=g+'.md')), 1.0)
                for g, text in [('a', '支付接口使用缓存'), ('b', '对账接口分批查询')]]
        self.retrieve = self.enterContext(patch.object(service, "retrieve_relevant_documents", return_value=docs))
        self.model = self.enterContext(patch('app.rag.evidence_evaluator.get_llm'))
        self.reply("CLARIFY", [1, 2], ["支付接口", "对账接口"])

    def reply(self, action, refs, quotes):
        self.model.return_value.invoke.return_value.content = json.dumps(
            dict(action=action, refs=refs, quotes=quotes))

    def start(self, cid='one'):
        out = service.query_rag("接口慢怎么处理", conversation_id=cid)
        self.assertEqual(out.action, 'CLARIFY')
        self.assertFalse(out.sources)
        return Feedback(session_id=out.clarification.session_id, revision=1, option_id="2")

    def test_restart_then_choose(self):
        self.start()
        cs._store = cs.ConversationStore(self.path)
        history = cs._store.get_conversation("one")
        self.assertEqual(history['messages'][-1]['clarification']['options'][1]['group_id'], 'b')
        self.reply('ANSWER', [1], ['分批查询'])
        out = service.query_rag('第二个', conversation_id='one')
        self.assertEqual('b', self.retrieve.call_args.kwargs["group_id"])
        self.assertEqual([s.group_id for s in out.sources], ['b'])
        self.assertNotIn('clarification', cs._store.get_conversation("one")['messages'][1])
        self.assertEqual(1, self.route.call_count)

    def test_wrong_session_and_double_submission(self):
        fb = self.start()
        self.start('two')
        with self.assertRaises(StaleChoice):
            resume('two', '选择', fb)
        with self.assertRaises(StaleChoice):
            resume('one', '选择', fb.model_copy(update={'revision': 3}))
        self.reply('INSUFFICIENT', [], [])
        simultaneous = service._recover(resume('one', '选择', fb), 5)
        out = service.query_rag('选择', conversation_id='one', feedback=fb)
        self.assertEqual(out.action, 'INSUFFICIENT')
        with self.assertRaises(StaleChoice):
            service._commit_recovery(simultaneous, 'one', 'again', '选择')
        with self.assertRaises(StaleChoice):
            resume('one', '选择', fb)
        self.assertEqual(len(self.store.get_conversation('one')['messages']), 4)
        self.assertIsNotNone(self.store.pending_task('two'))

    def test_cancel_unsure_and_topic_change(self):
        for text, action in [('算了', 'CANCELLED'), ('记不清了', 'INSUFFICIENT')]:
            self.start()
            out = service.query_rag(text, conversation_id='one')
            self.assertFalse(out.sources)
            self.assertEqual(out.action, action)
            self.assertIsNone(self.store.pending_task('one'))
        self.start()
        self.assertIsNone(resume('one', '帮我总结财报', None))
        self.store.save_exchange('one', '你好', '您好')
        self.assertIsNone(self.store.pending_task('one'))

    def test_deleted_and_changed_index(self):
        fb = self.start()
        with patch.object(settings, 'qdrant_collection', 'other'):
            with self.assertRaises(StaleChoice):
                resume('one', '选择', fb)
        self.store.delete_conversation('one')
        with self.assertRaises(StaleChoice):
            resume('one', '选择', fb)

    def test_changed_version(self):
        for doc, _ in self.retrieve.return_value:
            doc.metadata.update(document_id='doc', version_id='old')
        with patch('app.rag.feedback.active_versions', return_value={'doc':'old'}):
            fb = self.start()
        with patch('app.rag.feedback.active_versions', return_value={'doc':'new'}):
            with self.assertRaises(StaleChoice):
                resume('one', '选择', fb)

    def test_hint_can_prompt_confirmation_without_selecting_a_group(self):
        self.start()
        out = service.query_rag("好像提到支付", conversation_id="one")
        self.assertIn("更接近「支付接口」", out.answer)
        self.assertIsNone(self.retrieve.call_args.kwargs["group_id"])
        self.assertEqual(out.clarification.remaining_clarifications, 0)
        self.assertIsNone(self.store.pending_task("one").selected_group)
        self.assertEqual(service.query_rag("好像是对账", conversation_id="one").action,
                         "INSUFFICIENT")

    def test_soft_clue_and_exclusion(self):
        self.start()
        task = resume('one', '好像提到 Redis', None)['task']
        self.assertIsNone(task.selected_group)
        self.assertIn('好像提到 Redis', task.query.uncertain_clues)
        service.query_rag('都不是', conversation_id='one')
        self.assertEqual(self.retrieve.call_args.kwargs['excluded_groups'], ('a', 'b'))

    async def events(self, cid, abort=False):
        result = {}
        async for event in service.query_rag_stream('接口慢怎么处理', conversation_id=cid):
            name, value = event.strip().splitlines()
            result[name[7:]] = json.loads(value[6:])
            if abort and name == 'event: token':
                break
        return result

    def test_sync_stream_parity_and_abort(self):
        self.start()
        events = asyncio.run(self.events('two'))
        self.assertEqual(events['done']['action'], 'CLARIFY')
        self.assertEqual(events['clarification'], self.store.pending_task('two').pending.model_dump())
        self.assertEqual(events['clarification']['options'],
                         self.store.pending_task('one').pending.model_dump()['options'])
        asyncio.run(self.events('three', True))
        self.assertIsNone(self.store.get_conversation('three'))

    def test_failed_save_no_buttons(self):
        with patch.object(self.store, 'save_exchange', return_value=False):
            events = asyncio.run(self.events('fail'))
        self.assertIn('error', events)
        self.assertNotIn('clarification', events)
        self.assertNotIn('done', events)

    def test_statement_and_citation_survive_sync_stream_and_history(self):
        self.model.return_value.invoke.return_value.content = json.dumps({
            "action": "ANSWER", "claims": [
                {"text": "支付接口使用缓存。", "refs": [1], "quotes": ["支付接口使用缓存"]}
            ]})
        sync = service.query_rag("接口慢怎么处理", conversation_id="one")
        self.assertEqual(sync.answer, "支付接口使用缓存。")
        self.assertEqual(sync.sources[0].claim_index, 0)
        self.assertEqual(sync.sources[0].quote, "支付接口使用缓存")
        stream = asyncio.run(self.events("two"))
        self.assertEqual(stream["sources"], [r.model_dump() for r in sync.sources])
        self.assertEqual(stream["done"]["action"], "ANSWER")
        self.assertEqual(self.model.return_value.invoke.call_count, 2)
        for cid in ("one", "two"):
            last = self.store.get_conversation(cid)["messages"][-1]
            self.assertEqual(last["content"], sync.answer)
            self.assertEqual(last["sources"], stream["sources"])
