"""Offline contracts for paragraph answers and their original evidence."""
import json
import unittest
from unittest.mock import Mock, patch

from langchain_core.documents import Document

from app.rag.candidate_aggregator import aggregate_candidates
from app.rag.evidence_evaluator import evaluate
from app.rag.recovery_pipeline import resolve
from app.schemas.clarification import RecoveryQuery, RecoveryTask
from app.services import recent_uploads
from app.services.upload_intent import Request
from app.services.workspace import reading


class UploadProseTests(unittest.TestCase):
    def setUp(self):
        doc = dict(source="合唱团通知.md", document_id="choir", version_id="v1", position=4, unchanged=False)
        data = dict(batch_id="batch", documents=[doc], submitted=1, legacy=False, failed=0, pending=0, unavailable=0)
        self.receipt = self.enterContext(patch.object(recent_uploads, "receipt", return_value=data))
        self.device = self.enterContext(patch.object(reading, "on_device", return_value=True))
        self.versions = self.enterContext(patch.object(reading, "validate"))
        self.read = self.enterContext(patch.object(reading, "read_document"))
        self.model = self.enterContext(patch.object(reading, "structured"))
        self.pairs = [
            ("本次合唱团面向全体居民招募新成员。", "• 合唱团面向全体居民招募新成员。"),
            ("首次排练的时间是周三上午9:30。", "- 首次排练在周三上午9:30。"),
            ("参加排练的团员请带上自己的乐谱。", "● 团员要带上自己的乐谱。"),
            ("演出日期暂定在下个月。", "演出暂定在下个月。"),
        ]
        self.body("".join(q for q, _ in self.pairs))
        self.model.return_value = {"items": [dict(quote=q, answer=a) for q, a in self.pairs]}

    def body(self, text):
        self.read.return_value = (text.encode(), "text/plain", "source.txt", "v1")

    def answer(self, question, task="question", **kwargs):
        return recent_uploads.answer(Request(task, question, batch="batch", **kwargs))

    def test_pdf_reading_preserves_page_numbers_outside_the_form_task(self):
        text = "第 1 页\n" + self.pairs[0][0] + "\n第 2 页\n" + self.pairs[1][0]
        self.read.return_value = (text.encode(), "text/plain", "source.pdf.txt", "v1")
        reply = self.answer("合唱团招募和首次排练有什么安排？")
        self.assertEqual([s.page for s in reply.sources], [0, 1])

    def test_detailed_summary_keeps_independent_paragraphs_without_exposing_the_command(self):
        reply = self.answer("帮我详细概括《合唱团通知.md》，分几个方面介绍", "summary")
        self.assertTrue(reply.verified)
        self.assertEqual([s.claim_index for s in reply.sources], [0, 1, 2, 3])
        self.assertEqual([s.upload_position for s in reply.sources], [4] * 4)
        self.assertEqual([s.quote for s in reply.sources], [q for q, _ in self.pairs])
        paragraphs = reply.text.split("\n\n")
        self.assertEqual(len(paragraphs), 4)
        for ref, (_, expected) in zip(reply.sources, self.pairs):
            self.assertIn(expected.lstrip("•-● "), paragraphs[ref.claim_index])
            self.assertIn(ref.quote, ref.content)
            self.assertTrue(ref.evidence_id)
        self.assertNotRegex(reply.text, r"[•●]|(?m:^- )")
        self.model.assert_called_once()
        prompt, payload = self.model.call_args.args
        self.assertNotIn("产品", prompt + payload["任务"])
        self.assertNotIn("合唱团通知.md", str(payload))

    def test_broad_and_direct_questions_can_cover_more_than_two_aspects(self):
        for question in ("这篇主要讲了什么？", "招募、排练时间和乐谱分别有什么要求？"):
            with self.subTest(question=question):
                reply = self.answer(question)
                self.assertEqual([s.claim_index for s in reply.sources], [0, 1, 2])
                self.assertIn("周三上午9:30", reply.text)
                self.assertEqual(self.model.call_args.args[1]["问题"], question)
        brief = self.answer("用一句话概括", style="brief")
        self.assertEqual(len(brief.sources), 1)
        self.assertNotIn("排练", brief.text)

    def test_pinned_followup_retains_previous_question_without_using_it_as_evidence(self):
        result = reading.assist("choir", "v1", intent="question", question="那招募对象呢？", previous="在哪个礼堂排练？",
                                include_context=True)
        self.assertEqual(self.model.call_args.args[1]["上次问题"], "在哪个礼堂排练？")
        self.assertIn("全体居民", result["items"][0]["answer"])
        self.assertNotIn("礼堂", str(result["items"]))
        self.read.assert_called_once_with("choir", as_text=True, expected_version="v1")

    def test_copied_passage_gets_one_rewrite_using_only_its_own_literal_evidence(self):
        quote = "我们今天讨论合唱团的安排，首次排练的时间是周三上午9:30。"
        self.body(quote + "未引用的下一段。")
        question = "不要原话，首次排练何时开始？"
        self.model.side_effect = [
            {"items": [dict(quote=quote, answer=quote)]},
            {"answers": ["首次排练在周三上午9:30。"]},
        ]
        reply = self.answer(question)
        self.assertEqual(reply.text, "首次排练在周三上午9:30。")
        self.assertTrue(reply.verified)
        self.assertEqual(reply.sources[0].quote, quote)
        self.assertEqual(self.model.call_count, 2)
        self.assertEqual(self.model.call_args.args[1], {"问题": question, "材料": [quote]})
        self.assertEqual(self.versions.call_count, 3)

    def test_rewrite_cannot_change_weekday_time_or_supporting_quote(self):
        quote = "我们今天讨论合唱团的安排，首次排练的时间是周三上午9:30。"
        self.body(quote)
        for retry in [
            {"answers": ["首次排练在周四上午9:30。"]},
            {"answers": ["首次排练在周三上午9:35。"]},
            {"answers": ["首次排练在周三上午9:30。"], "quote": "其他材料"},
            {"answers": [quote]},
            TimeoutError(),
        ]:
            with self.subTest(retry=retry):
                self.model.reset_mock()
                self.model.side_effect = [{"items": [dict(quote=quote, answer=quote)]}, retry]
                reply = self.answer("首次排练在周四上午9:35吗？")
                self.assertFalse(reply.verified)
                self.assertIn("原文摘录", reply.text)
                self.assertIn(f"「{quote}」", reply.text)
                self.assertNotIn("周四", reply.text)
                self.assertNotIn("9:35", reply.text)
                self.assertEqual(self.model.call_count, 2)

    def test_verbatim_request_ignores_generated_text_and_never_rewrites(self):
        quote = "我们今天讨论合唱团的安排，首次排练的时间是周三上午9:30。"
        self.body(quote)
        self.model.return_value = {"items": [
            {"quote": quote, "answer": "周四上午9:35。"}, {"quote": "不存在的原文。"},
        ]}
        reply = self.answer("关于首次排练时间，原话是什么？")
        self.assertEqual(reply.text, f"「{quote}」")
        self.assertEqual(reply.sources[0].quote, quote)
        self.model.assert_called_once()

    def test_quoted_originals_are_never_forwarded_for_cross_file_synthesis(self):
        data = self.receipt.return_value
        data["documents"].append(dict(data["documents"][0], position=5, document_id="second", source="通知.txt"))
        data["submitted"] = 2
        quotes = {"choir": "首次排练在周三。\n\n请带乐谱。", "second": "另一场排练在周五。"}
        self.read.side_effect = lambda key, **kw: (quotes[key].encode(), "", "", "v1")
        self.model.side_effect = lambda prompt, data, **kw: {"items": [{"quote": data["材料"][0]}]}
        self.device.return_value = False
        reply = self.answer("分别给我原文，排练安排怎么说的？", allow_remote=True)
        self.assertEqual(self.model.call_count, 2)
        self.assertEqual([ref.upload_position for ref in reply.sources], [4, 5])
        self.assertEqual([ref.claim_index for ref in reply.sources], [0, 2])
        for ref in reply.sources:
            self.assertEqual(ref.quote, quotes[ref.document_id])
            self.assertIn(f"〔{ref.upload_position}〕「{ref.quote}」", reply.text)

    def test_unrelated_second_sentence_and_changed_times_are_rejected(self):
        quote = "首次排练在周三上午九点半。请带乐谱。"
        self.assertFalse(reading.supported_summary("首次排练在周三上午九点半。现场提供免费午餐。", quote))
        self.assertFalse(reading.supported_summary("首次排练在周三上午九点。", quote))
        self.assertFalse(reading.supported_summary("首次排练在周三下午九点半。", quote))
        self.assertTrue(reading.supported_summary("首次排练定在周三上午九点半。请带乐谱。", quote))


class MeetingProseTests(unittest.TestCase):
    def setUp(self):
        self.quotes = ["会议上说，汇报定在周三上午。", "预算为30万元。"]
        self.query = RecoveryQuery(original_query="详细说说周四汇报的时间和预算。", target="安排",
                                   known_clues=["汇报"], uncertain_clues=["周四"], exclusions=[])
        self.task = RecoveryTask(session_id="test", collection="qa", query=self.query)
        self.factory = self.enterContext(patch("app.rag.evidence_evaluator.get_llm", side_effect=AssertionError))

    def resolve(self, judge, rewrite=None):
        evidence = Document(page_content="".join(self.quotes) + "无关的后半段。", metadata={
            "group_id": "week", "group_type": "meeting", "source": "weekly.md",
        })
        result = aggregate_candidates([(evidence, 1)], self.query)
        answer = resolve(self.task, result, None, decide=lambda r: evaluate(r, judge, rewrite=rewrite))
        self.factory.assert_not_called()
        return answer

    def test_one_retry_can_rephrase_several_independent_quotes_without_moving_citations(self):
        draft = [dict(text=t, refs=[1], quotes=[q]) for t, q in zip(
            ["汇报定在周四上午。", "预算为30万元。"], self.quotes)]
        judge = Mock(return_value=json.dumps(dict(action="ANSWER", claims=draft)))
        rewrite = Mock(return_value=json.dumps({"texts": ["• 汇报定在周三上午。", "预算为30万元。"]}))
        out = self.resolve(judge, rewrite)
        judge.assert_called_once()
        rewrite.assert_called_once()
        self.assertEqual(json.loads(rewrite.call_args.args[0]), {"question": self.query.original_query, "quotes": self.quotes})
        self.assertEqual(out.answer, "汇报定在周三上午。\n\n预算为30万元。")
        self.assertEqual([c.claim_index for c in out.citations], [0, 1])
        self.assertEqual([c.quote for c in out.citations], self.quotes)

    def test_no_retry_can_borrow_a_fact_from_the_next_excerpt(self):
        judge = Mock(return_value=json.dumps({"action": "ANSWER", "claims": [
            dict(refs=[1], quotes=[q], text="预算为300万元。") for q in self.quotes]}))
        rewrite = Mock(return_value=json.dumps({"texts": ["预算为30万元。", "汇报定在周三上午。"]}))
        out = self.resolve(judge, rewrite)
        rewrite.assert_called_once()
        self.assertIn("原文摘录", out.answer)
        self.assertNotIn("300万元", out.answer)
        self.assertEqual([c.claim_index for c in out.citations], [None, None])
        for quote in self.quotes:
            self.assertIn(f"「{quote}」", out.answer)

    def test_a_long_verbatim_draft_gets_rewritten_except_on_literal_request(self):
        quote = "我们当时就是讨论汇报这个事情，汇报的时间定在周三上午。"
        self.quotes = [quote]
        judge = Mock(return_value=json.dumps(dict(action="ANSWER", claims=[dict(text=quote, quotes=[quote], refs=[1])])))
        rewrite = Mock(return_value='{"text":"汇报定在周三上午。"}')
        self.assertEqual(self.resolve(judge, rewrite).answer, "汇报定在周三上午。")
        rewrite.assert_called_once()
        self.query.original_query = "汇报时间的原话怎么说？"
        self.assertEqual(self.resolve(judge, rewrite).answer, f"「{quote}」")
        rewrite.assert_called_once()
