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

    def test_competing_groups_ask_before_a_valid_but_premature_answer(self):
        result = self.candidates("人工智能可以赋能教育。", "讨论人工智能与音乐创作。")
        would_answer = Mock(side_effect=AssertionError("a plausible first quote is not proof of identity"))
        out = resolve(self.task, result, None, decide=would_answer)
        self.assertEqual(out.actions, ["CLARIFY"])
        self.assertFalse(out.citations)
        self.assertEqual(len(out.task.pending.options), 2)
        would_answer.assert_not_called()
        chosen = refine(out.task, "2", "选音乐")["task"]
        decision = lambda r: evaluate(r, lambda _: json.dumps(dict(
            action="ANSWER", refs=[1], quotes=["讨论人工智能与音乐创作"])))
        answer = resolve(chosen, result, None, decide=decision)
        self.assertEqual(answer.actions, ["ANSWER"])
        self.assertEqual([r.group_id for r in answer.citations], ["1"])

    def test_scope_keeps_explicit_constraints_and_skips_comparisons(self):
        from app.rag.evidence_evaluator import scope_choice
        for sentence in ("我记得讨论人工智能和教育的会议，提到了什么？", "两场人工智能会议分别有哪些应用？"):
            self.query.original_query = sentence
            self.query.known_clues = ["人工智能", "教育"] if "教育" in sentence else ["人工智能"]
            self.assertIsNone(scope_choice(self.candidates("人工智能赋能教育。", "讨论人工智能与音乐创作。")))
        self.query.original_query = "人工智能的会议，我记得不是音乐，哪个行业？"
        self.query.exclusions = ["音乐"]
        self.assertIsNone(scope_choice(self.candidates("人工智能赋能教育。", "讨论人工智能与音乐创作。")))

    def test_bank_project_incomplete_recall_offers_distinct_literal_scenes(self):
        self.query.original_query = "我记得之前有个银行项目，接口最后怎么处理的？"
        self.query.known_clues = ["银行", "接口", "项目"]
        self.query.uncertain_clues = ["去年"]
        self.query.target = "怎么处理的"
        data = self.candidates("银行支付接口超时，后来增加缓存。", "银行对账接口处理慢，后来拆分批次。")
        for group in data.candidates:
            group.group_type = "project"
        out = resolve(self.task, data, None, decide=Mock(side_effect=AssertionError()))
        self.assertEqual(out.actions, ["CLARIFY"])
        self.assertIn("项目", out.answer)
        self.assertEqual([o.label for o in out.task.pending.options], ["银行支付接口超时", "银行对账接口处理慢"])

    def test_spoken_clue_can_be_a_short_literal_part_of_a_long_utterance(self):
        from app.rag.evidence_evaluator import scope_choice
        result = self.candidates("我们座谈时的讨论主题就是人工智能、边缘计算等技术正在日常生活里被广泛使用。",
                                 "我做康复设备方向。我们实验室研究人工智能的应用。")
        choice = scope_choice(result)
        self.assertEqual(choice.action, "CLARIFY")
        self.assertEqual([c.quote for c in choice.citations], ["人工智能、边缘计算", "康复设备方向"])
        for c in choice.citations:
            self.assertIn(c.quote, c.evidence.content)

    def test_passing_mentions_do_not_compete_with_an_actual_naming_event(self):
        from app.rag.evidence_evaluator import scope_choice
        self.query.original_query = "记得有个代号给测试平台取名字，叫啥来着？"
        self.query.known_clues = ["测试平台"]
        self.query.target = "叫啥"
        self.assertIsNone(scope_choice(self.candidates("测试平台取名晨曦。", "测试平台正在维护中。")))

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
