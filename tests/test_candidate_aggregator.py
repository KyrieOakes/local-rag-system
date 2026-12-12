"""Phase 2 contracts independent of model and database availability."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from langchain_core.documents import Document
from langchain_core.runnables import RunnableLambda

from app.rag.candidate_aggregator import aggregate_candidates
from app.rag.query_processor import _parse_query_processing_response, process_query
from app.rag.reranker import CrossEncoderReranker, HybridFusionReranker, build_rerank_candidates
from app.services import rag_service as service
from evaluation.run_candidate_eval import summarize


def parse(**kwargs):
    raw = dict(needs_rag=True, intent="memory_recovery", target="怎么处理",
               known_clues=["缓存"], uncertain_clues=["去年"], exclusions=["对账"])
    return _parse_query_processing_response(
        json.dumps({**raw, **kwargs}), "好像去年提到缓存，不是对账，最后怎么处理的？"
    )


def doc(group, turn, content, chunk=0):
    return Document(
        page_content=content,
        metadata=dict(group_id=group, group_name=f"会议 {group}", group_type="meeting",
                      utterance=turn, document_id=f"doc-{group}", version_id="v1",
                      source=f"{group}.md", chunk_index=chunk),
    ), 0.1


class QueryUnderstandingTest(unittest.TestCase):
    def test_recovery_built_only_from_spans(self):
        result = parse(known_clues=["去年", "缓存", "缓存"], uncertain_clues=[],
                       rewritten_query="银行支付项目", group_id="fabricated")
        q = result["recovery"]
        self.assertEqual(q.target, "怎么处理")
        self.assertEqual(q.uncertain_clues, ["去年"])
        self.assertEqual(q.known_clues, ["缓存"])
        self.assertEqual(q.exclusions, ["对账"])
        self.assertEqual(result["rewritten_query"], "缓存 去年 怎么处理")
        self.assertNotIn("group_id", result)
        self.assertIn("不是对账", q.original_query)

    def test_filler_and_negation_never_become_positive_query_terms(self):
        result = parse(known_clues=["缓存", "对账"], uncertain_clues=["好像", "去年"], exclusions=[])
        self.assertEqual(result["recovery"].exclusions, ["对账"])
        self.assertEqual(result["rewritten_query"], "缓存 去年 怎么处理")

    def test_disabling_recovery_restores_standard_query_shape(self):
        with patch.object(service.settings, 'memory_recovery_enabled', False):
            self.assertIsNone(parse())
            self.assertEqual(parse(intent="fact_lookup")["intent"], "fact_lookup")
        response = service.QueryResponse(question="q", answer="a", sources=[],
                                         conversation_id="c", routing="rag")
        self.assertNotIn("recovery", response.model_dump())

    def test_reject_unsupported_or_malformed(self):
        for change in (dict(known_clues=["银行"]), dict(target="延期原因"), dict(known_clues="去年"),
                       dict(exclusions=["缓存"]), dict(needs_rag=False), dict(uncertain_clues=None),
                       dict(known_clues=[], uncertain_clues=[])):
            with self.subTest(change=change):
                self.assertIsNone(parse(**change))

    def test_spoofed_model_output_falls_back_to_original_question(self):
        answer = json.dumps(dict(needs_rag=True, intent="memory_recovery", target="怎么处理",
                                 known_clues=["伪造项目"], uncertain_clues=[], exclusions=[]))
        question = "之前那个问题怎么处理？"
        with patch("app.rag.query_processor.get_llm", return_value=RunnableLambda(lambda _: answer)) as get:
            result = process_query(question)
        get.assert_called_once()
        self.assertEqual(result, dict(intent="unknown", needs_rag=True, rewritten_query=question,
                                      direct_answer=None))

    def test_ordinary_routes_do_not_emit_clues(self):
        with patch("app.rag.query_processor.get_llm") as get:
            self.assertFalse(process_query("你好")["needs_rag"])
            get.assert_not_called()
        for intent in ("comparison", "summarization", "fact_lookup", "question_answering"):
            result = parse(intent=intent, rewritten_query="检索词")
            self.assertNotIn("recovery", result)
            self.assertEqual(result["rewritten_query"], "检索词")


class AggregationTest(unittest.TestCase):
    def setUp(self):
        self.query = parse()["recovery"]

    def test_duplicates_and_overlap_cannot_vote_twice(self):
        ranked = [
            doc("a", 1, "## 发言 1 · 说话人 1\n\n缓存命中率", 1),
            doc("a", 1, "缓存命中率不足，考虑扩容", 2),
            doc("a", 2, "## 发言 2 · 说话人 3\n\n缓存 命中率", 3),
            doc("b", 1, "缓存讨论", 4),
            doc("b", 2, "缓存预热", 5),
        ]
        result = aggregate_candidates(ranked, self.query)
        self.assertEqual(result, aggregate_candidates(ranked, self.query))
        b, a = result.candidates
        self.assertEqual([e.rank for e in b.evidence], [4, 5])
        self.assertAlmostEqual(b.rank_score, 1/14 + 1/15)
        self.assertEqual([e.rank for e in a.evidence], [1])
        self.assertEqual(a.evidence[0].content, ranked[0][0].page_content)
        self.assertEqual(aggregate_candidates(ranked, self.query, best_only=True).candidates[0], a)

    def test_long_meeting_cap_rank_and_conflicts(self):
        ranked = [doc('a', i, f'缓存第{i}次') for i in range(13)]
        ranked += [doc('b', 0, '去年对账环节没有使用缓存'), doc('c', 2, '缓存策略'), doc('d', 4, '缓存说明')]
        result = aggregate_candidates(ranked, self.query)
        self.assertEqual([c.group_id for c in result.candidates], ['a', 'b', 'c'])
        a, b, _ = result.candidates
        self.assertEqual(len(a.evidence), 3)
        self.assertEqual(b.conflicts, ['缓存', '对账'])
        self.assertEqual(b.matched_clues, ['去年'])
        self.assertEqual(b.evidence[0].rank, 14)
        self.assertEqual(b.group_name, '会议 b')

    def test_cjk_spoken_interruption_is_partial_and_needs_local_support(self):
        query = parse()["recovery"].model_copy(update={"known_clues": ["比特币的发明"]})
        result = aggregate_candidates([
            doc('a', 0, '比特币的这个发明者'), doc('b', 1, '比特率'),
            doc('c', 2, '比特' + '。' * 20 + '发明'),
        ], query)
        self.assertEqual([c.group_id for c in result.candidates], ["a"])
        self.assertEqual(result.candidates[0].partial_clues, ['比特币的发明'])
        self.assertEqual(result.candidates[0].matched_clues, [])

    def test_literal_support_within_group_keeps_stronger_semantic_quote(self):
        ranked = [doc('a', 1, '使用 Redis 缓解请求压力'), doc('a', 2, '缓存命中率')]
        candidate = aggregate_candidates(ranked, self.query).candidates[0]
        self.assertEqual([e.rank for e in candidate.evidence], [1, 2])
        self.assertEqual(candidate.matched_clues, ['缓存'])

    def test_only_grounded_candidates_take_slots(self):
        ranked = [doc("a", 1, "开会"), doc("a", 1, "去年讨论过缓存"),
                  doc("b", 2, "未采用缓存"), doc("c", 2, "对账"),
                  doc("d", 4, "没有相关信息")]
        result = aggregate_candidates(ranked, self.query)
        self.assertEqual([c.group_id for c in result.candidates], ["a"])
        self.assertEqual(result.candidates[0].evidence[0].rank, 2)
        self.assertEqual(result.candidates[0].matched_clues, ["缓存", "去年"])

    def test_empty_and_legacy_sources(self):
        self.assertEqual(aggregate_candidates([], self.query).candidates, [])
        ranked = [(Document(page_content='缓存', metadata={'file_path': f'{n}/same.md'}), 50-n)
                  for n in (1, 2)]
        result = aggregate_candidates(ranked, self.query)
        self.assertEqual(len({c.group_id for c in result.candidates}), 2)
        self.assertEqual(result.candidates[0].group_name, 'same.md')
        self.assertEqual(aggregate_candidates([doc("x", 1, " ")], self.query).candidates, [])

    def test_both_rerankers_can_order_entire_pool(self):
        pool = build_rerank_candidates([doc("a", 1, "unrelated"), doc("b", 3, "keyword")])
        model = Mock()
        model.predict.return_value = [0.1, 0.8]
        cross = CrossEncoderReranker()
        cross._model = model
        for reranker in (cross, HybridFusionReranker(alpha=0.1)):
            result = reranker.rerank("keyword", pool, 2, rank_all=True)
            self.assertEqual([d.metadata['group_id'] for d, _ in result], ['b', 'a'])
            self.assertEqual(reranker.rerank("keyword", pool, 2)[0][0].metadata['group_id'], 'a')

    def test_generation_and_candidate_limits_are_separate(self):
        with patch.object(service.settings, 'reranker_type', 'none'):
            plan = service.retrieval_plan(parse(), 2)
            self.assertEqual(plan.width, 20)
            self.assertFalse(plan.should_rerank(20))
            narrow, result = plan.finish([doc(g, 1, "缓存") for g in ('a','b','c')])
            self.assertEqual(len(narrow), 2)
            self.assertEqual(len(result.candidates), 3)
            self.assertEqual(service.retrieval_plan({}, 2).width, 2)


class EvaluationTest(unittest.TestCase):
    def test_group_recall_preserves_routing_miss_in_denominator(self):
        stats = summarize([
            dict(target_group="b", best_only=["a", "b"], aggregate=["b", "a"],
                 intent="memory_recovery", best_hit=True, group_hit=True, evidence_hit=False),
            dict(target_group="c", intent="unknown", group_loss="routing"),
        ])
        self.assertEqual(stats["total"], 2)
        self.assertEqual(stats["group_hit"], 1)
        self.assertEqual(stats["best_top1"], 0)
        self.assertEqual(stats["aggregate_top1"], 1)
        self.assertEqual(stats["evidence_hit"], 0)


class RecoveryServiceTest(unittest.IsolatedAsyncioTestCase):
    async def test_http_and_sse_share_candidates_but_sources_reflect_budget(self):
        pool = [doc('a', 1, '缓存'), doc('b', 1, '缓存说明'), doc('c', 1, '缓存方案')]

        async def stream(**kwargs):
            yield '文字'

        async def read_events():
            return [(event.splitlines()[0], json.loads(event.splitlines()[1][6:]))
                    async for event in service.query_rag_stream(question="缓存", top_k=2)]
        with (
            patch.object(service, 'process_query', return_value=parse()),
            patch.object(service, 'resolve_conversation_memory', return_value=object()),
            patch.object(service, 'prepare_routing_memory', return_value=SimpleNamespace(messages=[], summary='')),
            patch.object(service.settings, 'reranker_type', 'cross_encoder'),
            patch.object(service.settings, 'reranker_candidate_top_n', 10),
            patch.object(service.settings, 'reranker_final_top_k', 2),
            patch.object(service, 'retrieve_relevant_documents', return_value=pool) as search,
            patch.object(service, '_rerank_results', return_value=pool) as rerank,
            patch.object(service, 'prepare_generation_context', return_value=SimpleNamespace(
                documents=[pool[0][0]], history=[], summary='', included_document_count=1)) as budget,
            patch.object(service, 'generate_answer', return_value='文字'),
            patch.object(service, 'generate_answer_stream', stream),
            patch.object(service, '_persist_completed_exchange', return_value=True),
            patch.object(service, '_schedule_query_trace'),
        ):
            response = service.query_rag(question="缓存", top_k=2)
            events = await read_events()
        self.assertEqual([c.kwargs['top_k'] for c in search.call_args_list], [20, 20])
        self.assertEqual([c.args[2:] for c in rerank.call_args_list], [(3, True)]*2)
        self.assertEqual([len(c.kwargs['documents']) for c in budget.call_args_list], [2, 2])
        self.assertEqual(len(response.sources), 1)
        self.assertEqual(len(response.recovery.candidates), 3)
        self.assertEqual([v for k,v in events if k == 'event: recovery'], [response.recovery.model_dump()])
        self.assertEqual(dict(events)['event: sources'], [s.model_dump() for s in response.sources])
        self.assertEqual(events[-1][0], 'event: done')
