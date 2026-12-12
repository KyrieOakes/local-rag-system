import json
import unittest
from unittest.mock import Mock, patch

from langchain_core.documents import Document

from app.core.config import settings
from app.rag.candidate_aggregator import aggregate_candidates
from app.rag.evidence_evaluator import evaluate
from app.rag.recovery_pipeline import resolve
from app.schemas.clarification import RecoveryQuery, RecoveryTask


def sample(*texts, clue='接口'):
    q = RecoveryQuery(original_query="好像去年接口慢最后怎么处理的", target="怎么处理",
                      known_clues=[clue], uncertain_clues=["去年"], exclusions=[])
    task = RecoveryTask(session_id="test", collection="c", query=q)
    hits = [(Document(page_content=t, metadata=dict(group_id=str(i), source=f"p{i}.md")), 1)
            for i, t in enumerate(texts)]
    return task, aggregate_candidates(hits, q)


def judge(action, refs=(), quotes=()):
    return lambda r: evaluate(r, lambda _: json.dumps(dict(action=action, refs=refs, quotes=quotes)))


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.task, self.result = sample("支付接口最终采用缓存", "对账接口改为分批查询")
        self.ask = judge("CLARIFY", [1, 2], ["支付接口", "对账接口"])

    def test_clarify_quotes_real_difference(self):
        out = resolve(self.task, self.result, None, decide=self.ask)
        self.assertEqual(out.actions, ["CLARIFY"])
        self.assertEqual(out.task.pending.remaining_clarifications, 1)
        self.assertEqual(out.citations, ())
        self.assertEqual(out.task.pending.options[1].group_id, "1")
        self.assertIsNone(self.task.pending)

    def test_headings_and_metadata_are_not_the_answer_to_a_content_question(self):
        quote = "# Dev Log — 上传\n- 日期 2026-12-12\n- 标签 接口"
        _, result = sample(quote)
        first = judge("ANSWER", [1], [quote])(result)
        self.assertEqual(first.reason, "metadata_only")
        self.assertFalse(first.citations)
        result.query.original_query = "这篇文档的开头原话是什么？"
        self.assertEqual(judge("ANSWER", [1], [quote])(result).reason, "requested_quote")

    def test_answer_and_proposal(self):
        answer = judge("ANSWER", [1], ["最终采用缓存"])
        out = resolve(self.task, self.result, None, decide=answer)
        self.assertEqual(out.answer, "「最终采用缓存」")
        task, result = sample("支付接口提议采用缓存，待定")
        out = resolve(task, result, None, decide=judge("ANSWER", [1], ["采用缓存"]))
        self.assertEqual(out.actions, ["INSUFFICIENT"])

    def test_reject_bad_ref_invented_date_and_cross_group_answer(self):
        for fn in [judge("ANSWER", [9], ["最终采用缓存"]),
                   judge("CLARIFY", [1, 2], ["五月", "对账接口"]),
                   judge("ANSWER", [1, 2], ["支付接口", "对账接口"]),
                   judge("CLARIFY", [1, 1], ["支付接口", "支付接口"])]:
            self.assertEqual(fn(self.result).action, "INSUFFICIENT")
        self.assertEqual(evaluate(self.result, lambda _: "bad").action, "INSUFFICIENT")

    def test_bounded_search(self):
        search = Mock(return_value=self.result)
        out = resolve(self.task, self.result, search, decide=judge("RETRIEVE_MORE"))
        self.assertEqual(out.actions, ["RETRIEVE_MORE", "INSUFFICIENT"])
        self.assertEqual(search.call_count, 1)
        self.assertNotIn("去年", search.call_args.args[0])

    def test_repeated_and_exhausted(self):
        first = resolve(self.task, self.result, None, decide=self.ask)
        repeat = resolve(first.task, self.result, None, decide=self.ask)
        self.assertEqual(repeat.task.status, "INSUFFICIENT")
        self.task.clarification_count = 2
        self.assertIsNone(resolve(self.task, self.result, None, decide=self.ask).task.pending)

    def test_output_budget_is_reserved_before_inference(self):
        with patch.object(settings, 'llm_context_window', 1024), \
                patch.object(settings, 'evidence_output_tokens', 1536):
            judge_fn = Mock()
            self.assertEqual(evaluate(self.result, judge_fn).reason, 'context_limit')
            judge_fn.assert_not_called()

    def test_empty_completion_does_not_generate_unverified_options(self):
        with patch.object(settings, 'evidence_output_tokens', 1536), \
                patch("app.rag.evidence_evaluator.get_llm") as factory:
            response = factory.return_value.invoke.return_value
            response.content = ''
            response.response_metadata = {'finish_reason':'length'}
            self.assertEqual(evaluate(self.result).action, 'INSUFFICIENT')
            factory.assert_called_once_with(max_tokens=1536)

    def test_selected_scope_cannot_mix(self):
        self.task.selected_group = '1'
        out = resolve(self.task, self.result, None, decide=judge("ANSWER", [1], ["分批查询"]))
        self.assertEqual([c.group_id for c in out.citations], ['1'])

    def answer(self, text, quote, question="接口采用什么方案", claim=None):
        task, result = sample(text, clue=quote[:2] if quote in text else text[:2])
        task.query.original_query = question
        result.query.original_query = question
        verdict = {"action": "ANSWER", "claims": [dict(text=claim, refs=[1], quotes=[quote])]}
        return resolve(task, result, None, decide=lambda r: evaluate(r, lambda _: json.dumps(verdict)))

    def test_plain_answer_keeps_verbatim_quote_separate(self):
        text = "当时这个接口呢，我们采用的是缓存方案。"
        out = self.answer(text, text, claim="接口采用的是缓存方案。")
        self.assertEqual(out.answer, "接口采用的是缓存方案。")
        self.assertEqual(out.citations[0].claim_index, 0)
        self.assertEqual(out.citations[0].quote, text)
        exact = self.answer(text, text, "会议上接口方案原话是什么？", "接口采用缓存方案。")
        self.assertEqual(exact.answer, f"「{text}」")
        self.assertIsNone(exact.citations[0].claim_index)

    def test_demonstrative_does_not_discard_a_verified_name(self):
        question = "我记得有人给投资组合取名字，叫什么来着？"
        quote = "我投资我现在做了一个组合，叫人民币全球投资。"
        claim = "那个投资组合叫“人民币全球投资”。"
        out = self.answer(quote, quote, question, claim)
        self.assertEqual(out.answer, claim)
        self.assertEqual(out.citations[0].quote, quote)
        self.assertEqual(out.citations[0].claim_index, 0)
        bad = self.answer(quote, quote, question, "那个投资组合叫“人民币环球投资”。")
        self.assertEqual(bad.answer, f"「{quote}」")

    def test_short_answer_retry_uses_only_question_and_one_verified_excerpt(self):
        quote = "接口二月开始实施。"
        task, result = sample("原文前半段。" + quote + "未引用的下文。")
        result.query.original_query = "我记得接口好像十月开始实施的，具体几月？"
        claim = dict(text="接口二月开始实施，不是十月。", refs=[1], quotes=[quote])
        judge = Mock(return_value=json.dumps(dict(action="ANSWER", claims=[claim])))
        rewrite = Mock(return_value='{"text":"接口二月开始实施。"}')
        out = resolve(task, result, None, decide=lambda r: evaluate(r, judge, rewrite=rewrite))
        judge.assert_called_once()
        rewrite.assert_called_once()
        self.assertEqual(json.loads(rewrite.call_args.args[0]),
                         {"question": result.query.original_query, "quote": quote})
        self.assertEqual(out.actions, ["ANSWER"])
        self.assertEqual(out.answer, "接口二月开始实施。")
        self.assertEqual(out.citations[0].claim_index, 0)
        self.assertEqual(out.citations[0].quote, quote)
        self.assertEqual(out.citations[0].evidence, result.candidates[0].evidence[0])

    def test_default_retry_uses_configured_model_once_and_a_distinct_prompt(self):
        quote = "接口采用缓存方案。"
        _, result = sample(quote)
        draft = dict(text="接口采用异步队列。", refs=[1], quotes=[quote])
        with patch("app.rag.evidence_evaluator.get_llm") as factory:
            invoke = factory.return_value.invoke
            invoke.side_effect = [
                Mock(content=json.dumps(dict(action="ANSWER", claims=[draft]))),
                Mock(content='{"text":"接口采用缓存方案。"}'),
            ]
            decision = evaluate(result)
        self.assertEqual(decision.reason, "grounded_answer")
        self.assertEqual(decision.statements, (quote,))
        first, second = invoke.call_args_list
        self.assertNotEqual(first.args[0][0].content, second.args[0][0].content)
        self.assertNotIn("异步队列", second.args[0][1].content)

    def test_retry_cannot_replace_sources_or_override_guard(self):
        for quote, rejected in [
            ("接口预算30万元。", '{"text":"接口预算300万元。"}'),
            ("接口未采用缓存。", '{"text":"接口采用缓存。"}'),
            ("接口的负责人是陈梅。", '{"text":"接口的负责人是宋明。"}'),
            ("接口采用缓存。", '{"text":"接口采用缓存。","refs":[2]}'),
            ("接口采用缓存。", 'bad json'),
            ("接口采用缓存。", TimeoutError()),
        ]:
            with self.subTest(rejected=rejected):
                _, result = sample(quote)
                result.query.original_query = "接口的情况？"
                reply = json.dumps(dict(action="ANSWER", refs=[1], quotes=[quote]))
                rewrite = Mock(side_effect=[rejected])
                d = evaluate(result, lambda _: reply, rewrite=rewrite)
                rewrite.assert_called_once()
                self.assertEqual(d.reason, "quote_fallback")
                self.assertEqual(d.statements, ())
                self.assertEqual(d.citations[0].quote, quote)
                self.assertIsNone(d.citations[0].claim_index)

    def test_retry_skips_valid_answers_requested_quotes_and_unsafe_inputs(self):
        quote = "接口最终采用缓存。"
        _, result = sample(quote)
        rewrite = Mock()
        for question, verdict, reason in [
            ("接口怎么处理？", dict(action="ANSWER", claims=[dict(
                text="那个接口最终采用缓存。", refs=[1], quotes=[quote])]), "grounded_answer"),
            ("接口处理的原话？", dict(action="ANSWER", refs=[1], quotes=[quote]), "requested_quote"),
            ("接口怎么处理？给我原文", dict(action="ANSWER", refs=[1], quotes=[quote]), "requested_quote"),
            ("接口怎么处理？", dict(action="ANSWER", refs=[1], quotes=["采用队列"]), "invalid_citation"),
            ("接口怎么处理？", dict(action="INSUFFICIENT"), "no_fact"),
            ("接口怎么处理？", dict(action="ANSWER", claims=[
                dict(text="", refs=[1], quotes=[quote]), dict(text="", refs=[1], quotes=["采用缓存"])
            ]), "quote_fallback"),
        ]:
            result.query.original_query = question
            d = evaluate(result, lambda _: json.dumps(verdict), rewrite=rewrite)
            self.assertEqual(d.reason, reason)
        rewrite.assert_not_called()

    def test_unsupported_statement_falls_back_without_leaking_generated_text(self):
        for evidence, claim in [
            ("接口预算是30万元。", "接口预算是300万元。"),
            ("接口将在三月上线。", "接口将在五月上线。"),
            ("接口的负责人是陈梅。", "接口的负责人是宋明。"),
            ("接口未采用缓存。", "采用缓存"),
            ("建议接口三月上线，尚未决定。", "接口已经确定三月上线。"),
            ("接口采用异步队列。", "接口采用异步队列。另有新结论。"),
            ("接口采用缓存。", ""),
            ("接口采用缓存。", "接口采用缓存。\n\n另一个结论"),
        ]:
            with self.subTest(claim=claim):
                out = self.answer(evidence, evidence, claim=claim)
                self.assertEqual(out.answer, f"「{evidence}」")
                self.assertIsNone(out.citations[0].claim_index)

    def test_invented_quote_and_cut_negation_never_get_extractive_fallback(self):
        for quote in ("已采用缓存", "采用缓存"):
            out = self.answer("接口并未采用缓存", quote, claim="接口采用缓存。")
            self.assertEqual(out.actions, ["INSUFFICIENT"])
            self.assertFalse(out.citations)

    def test_claims_require_unambiguous_complete_binding(self):
        first = dict(text="支付接口最终采用缓存。", refs=[1], quotes=["支付接口最终采用缓存"])
        second = dict(text="对账接口改为分批查询。", refs=[2], quotes=["对账接口改为分批查询"])
        for verdict in (
            dict(action="ANSWER", claims=[first, second]),
            dict(action="ANSWER", claims=[dict(first, refs=[])]),
            dict(action="ANSWER", claims=[dict(first, refs=[True])]),
            dict(action="ANSWER", claims=[dict(first, quotes=["采用别的方案"])]),
            dict(action="ANSWER", claims=[first], refs=[1], quotes=first["quotes"]),
            dict(action="CLARIFY", claims=[first]),
            dict(action="RETRIEVE_MORE", claims=[first]),
        ):
            result = evaluate(self.result, lambda _: json.dumps(verdict))
            self.assertEqual(result.action, "INSUFFICIENT")
            self.assertFalse(result.citations)

    def test_time_slot_fact_is_answered_without_copying_filler(self):
        text = "会上提到，影片选择的是暑期档，方便学生观影。"
        out = self.answer(text, text, "影片选的什么档期？", "影片选的是暑期档。")
        self.assertEqual(out.answer, "影片选的是暑期档。")
        self.assertEqual(out.citations[0].quote, text)
        bad = self.answer(text, text, "影片选的什么档期？", "影片选的是春节档。")
        self.assertEqual(bad.answer, f"「{text}」")

    def test_adjacent_supported_words_need_not_share_an_original_bigram(self):
        text = "我们希望鼓励学长能成为学生导师。"
        out = self.answer(text, text, "想鼓励学长担任什么？", "想鼓励学长成为学生导师。")
        self.assertEqual(out.answer, "想鼓励学长成为学生导师。")

    def test_clipped_proposals_are_not_decisions(self):
        for text in ("提议采用缓存", "未通过采用缓存", "采用缓存尚未确定"):
            out = self.answer(text, "采用缓存", claim="接口已确定采用缓存。")
            self.assertEqual(out.actions, ["INSUFFICIENT"])
