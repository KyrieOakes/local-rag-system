import json
import unittest
from unittest.mock import Mock, patch

from langchain_core.documents import Document

from app.core.config import settings
from app.rag.candidate_aggregator import aggregate_candidates
from app.rag.evidence_evaluator import evaluate
from app.rag.recovery_pipeline import resolve
from app.schemas.clarification import RecoveryQuery, RecoveryTask


def sample(*texts):
    q = RecoveryQuery(original_query="好像去年接口慢最后怎么处理的", target="怎么处理",
                      known_clues=["接口"], uncertain_clues=["去年"], exclusions=[])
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
