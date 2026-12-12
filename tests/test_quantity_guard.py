"""Offline checks for model paraphrases against literal, synthetic quotes."""
import unittest

from app.rag.answer_guard import quantity_comparison, supported_text
from app.services.workspace import reading


QUESTION = "根据这份简历，那个校园地图的实习具体做了什么？"
QUOTE = "为校园地图核查了三处入口，修正了两处错误标注。"


class QuantityGuardTests(unittest.TestCase):
    def test_literal_evidence_and_offsets_do_not_change_with_numeric_style(self):
        prefix = "实习经历\n单位：校园导览实验室\n"
        windows = [reading.Passage(100, prefix + QUOTE)]
        for answer in ("核查了3处入口，修正了2处错误标注。", "核查了３ 处入口，修正了２　处错误标注。"):
            with self.subTest(answer=answer):
                raw = {"items": [{"answer": answer, "quote": QUOTE}]}
                items = reading.checked_items(raw, windows, "")
                self.assertEqual([{"answer": answer, "quote": QUOTE, "offset": 100 + len(prefix)}], items)
                self.assertTrue(supported_text(answer, [QUOTE], QUESTION))
                raw["items"][0]["quote"] = QUOTE.replace("三处", "3处")
                self.assertEqual([], reading.checked_items(raw, windows, ""))

    def test_small_counts_work_in_both_directions(self):
        for han, digits in (("二", "2"), ("两", "2"), ("十", "10"), ("十二", "12"), ("九十九", "99")):
            with self.subTest(han=han):
                a, b = f"核查了{han}处入口。", f"核查了{digits}处入口。"
                self.assertTrue(reading.supported_summary(a, b))
                self.assertTrue(reading.supported_summary(b, a))

    def test_subsets_and_reordered_facts_keep_their_own_quantities(self):
        for answer in ("核查了3处入口。", "修正了二处错误标注。", "修正了2处标注错误，也核查了3处入口。",
                       "核查入口3处，修正错误标注2处。"):
            with self.subTest(answer=answer):
                self.assertTrue(reading.supported_summary(answer, QUOTE))

    def test_changed_repeated_swapped_and_invented_quantities_are_rejected(self):
        for quote in (QUOTE, QUOTE.replace("三", "3").replace("两", "2")):
            for answer in ("核查了2处入口，修正了3处错误标注。", "核查了两处入口，修正了三处错误标注。",
                           "核查了十处入口，修正了九处错误标注。", "核查了3处入口，修正了3处错误标注。",
                           "修正了三处错误标注。", "核查了3处入口，又核查了3处入口。", "核查了三次入口。",
                           "核查了三处入口，修正了两处错误标注，还做了五份报告。"):
                with self.subTest(quote=quote, answer=answer):
                    self.assertFalse(reading.supported_summary(answer, quote))
                    self.assertFalse(supported_text(answer, [quote], QUESTION))
        self.assertIsNone(quantity_comparison("核查了两处入口标注和三处出口标注。", "核查了三处入口标注和两处出口标注。"))

    def test_ordinal_range_and_approximation_are_not_exact_cardinal_values(self):
        for amount in ("第3处", "两至三处", "2 - 3 处", "２～３处", "约 三处", "大概三处", "约有三处", "至少三处", "三处以上"):
            with self.subTest(amount=amount):
                self.assertFalse(reading.supported_summary("核查了3处入口。", f"核查了{amount}入口。"))
        self.assertFalse(reading.supported_summary("核查了3处入口。", "核查了三处入口左右。"))
        self.assertTrue(reading.supported_summary("核查了至少3处入口。", "核查了至少三处入口。"))

    def test_number_alignment_does_not_override_time_money_or_modality(self):
        quote = "计划周三上午九点核查三处入口，预算为200万元。"
        for answer in ("计划周四上午九点核查3处入口。", "计划周三上午十点核查3处入口。",
                       "计划核查3处入口，预算为200亿元。", "已经完成了3处入口的核查。"):
            with self.subTest(answer=answer):
                self.assertFalse(reading.supported_summary(answer, quote))
        self.assertFalse(reading.supported_summary("核查了3处入口。", "没有核查三处入口。"))
        self.assertFalse(reading.supported_summary("未修正两处错误标注。", QUOTE))
        self.assertFalse(reading.supported_summary("修正了两处错误标注。", "未修正两处错误标注。"))

    def test_indefinite_article_does_not_require_a_number_in_the_source(self):
        for phrase in ("一份工作", "一个人", "一段实习"):
            with self.subTest(phrase=phrase):
                self.assertIsNotNone(quantity_comparison(phrase, QUOTE))
        self.assertIsNone(quantity_comparison("核对了一个人的信息。", "核对了三个人的信息。"))


if __name__ == "__main__":
    unittest.main()
