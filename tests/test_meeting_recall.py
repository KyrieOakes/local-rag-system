"""Do not confuse a discussion of a topic with an attendee's meeting history."""
import json
import unittest
from unittest.mock import Mock, patch

from langchain_core.documents import Document

from app.core.config import settings
from app.rag.candidate_aggregator import aggregate_candidates
from app.rag.evidence_evaluator import evaluate
from app.rag.feedback import refine
from app.rag.query_processor import process_query
from app.rag.recovery_pipeline import resolve
from app.schemas.clarification import RecoveryQuery, RecoveryTask


class MeetingRecallTests(unittest.TestCase):
    def setUp(self):
        self.query = RecoveryQuery(
            original_query="我记得有场讨论人工智能的会议，具体讨论的是哪个行业的应用来着？",
            target="哪个行业", known_clues=["人工智能", "会议"], uncertain_clues=[], exclusions=[])
        self.task = RecoveryTask(session_id="example", collection="meetings", query=self.query)
        self.bad = json.dumps(dict(action="CLARIFY", refs=[1, 2], quotes=["虚构选项一", "虚构选项二"]))

    def candidates(self, *texts):
        return aggregate_candidates([
            (Document(page_content=text, metadata=dict(source=f"{i}.md", group_id=str(i),
                                                      group_type="meeting")), 1)
            for i, text in enumerate(texts)
        ], self.query)

    def test_broken_labels_produce_literal_choices_never_an_answer(self):
        result = self.candidates("嘉宾介绍，人工智能可以赋能教育。", "讨论人工智能与音乐创作。", "会议说到预算。")
        retry = Mock()
        outcome = resolve(self.task, result, None,
                          decide=lambda r: evaluate(r, lambda _: self.bad, rewrite=retry))
        self.assertEqual(outcome.actions, ["CLARIFY"])
        self.assertFalse(outcome.citations)
        options = outcome.task.pending.options
        self.assertEqual([o.label for o in options], ["人工智能可以赋能教育", "讨论人工智能与音乐创作"])
        self.assertNotIn("虚构", outcome.answer)
        for option in options:
            self.assertIn(option.label, option.evidence.content)
        retry.assert_not_called()
        chosen = refine(outcome.task, "2", "第二个")["task"]
        self.assertEqual(chosen.selected_group, "1")
        out = resolve(chosen, result, None, decide=lambda r: evaluate(r, lambda _: '{"action":"RETRIEVE_MORE"}'))
        self.assertEqual(out.actions, ["INSUFFICIENT"])
        self.assertIn(options[1].label, out.answer)

    def test_no_spurious_options_from_shared_words_or_missing_evidence(self):
        for result in [
            self.candidates("人工智能可以赋能教育。", "会议的预算。"),
            self.candidates("人工智能用于教学。", "人工智能用于教学。"),
            self.candidates("我们讨论人工智能的实践。"),
        ]:
            self.assertEqual(evaluate(result, lambda _: self.bad).reason, "invalid_citation")
        self.query.known_clues = ["会议"]
        result = self.candidates("会议今天开幕。", "会议已经结束了。")
        self.assertEqual(evaluate(result, lambda _: self.bad).reason, "invalid_citation")

    def test_valid_answer_and_explicit_no_evidence_are_preserved(self):
        result = self.candidates("人工智能可以赋能教育。", "讨论人工智能与音乐创作。")
        answer = dict(action="ANSWER", claims=[dict(text="人工智能可以赋能教育。", refs=[1],
                                                    quotes=["人工智能可以赋能教育。"])])
        self.assertEqual(evaluate(result, lambda _: json.dumps(answer)).reason, "grounded_answer")
        self.assertEqual(evaluate(result, lambda _: '{"action":"INSUFFICIENT"}').action, "INSUFFICIENT")

    def test_recent_meeting_query_asks_for_context_without_matching_recent_in_speech(self):
        with patch.object(settings, "memory_recovery_enabled", True), \
                patch.object(settings, "adaptive_clarification_enabled", True), \
                patch("app.rag.query_processor.get_llm") as llm:
            for question in ("我最近开了什么会来着", "最近我都参加了哪些会议？"):
                reply = process_query(question)
                self.assertFalse(reply["needs_rag"])
                self.assertIn("参会人", reply["direct_answer"])
            llm.assert_not_called()
            with patch("app.rag.query_processor._check_greeting", return_value={"sentinel":True}):
                for question in ("我最近开了什么支付会议？", "我上次会议提到的预算是多少？", "最近开了什么会员？"):
                    self.assertTrue(process_query(question)["sentinel"])
