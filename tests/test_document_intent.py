"""Local document identity and follow-up boundaries, with no model or storage access."""
import unittest
from unittest.mock import patch

from app.schemas.clarification import DocumentRef
from app.services import document_catalog as catalog, document_intent as intent
from app.services.workspace import reading


class DocumentIntentTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(reading, "on_device", return_value=False))
        self.model = self.enterContext(patch.object(reading, "structured", side_effect=AssertionError))
        self.addCleanup(self.model.assert_not_called)
        self.resume = intent.start("我要填校招网申表，帮我把之前上传的简历信息按字段整理。", allow_remote=False)
        self.ref = DocumentRef(document_id="a", version_id="v1", source="甲简历.pdf")
        self.resume.documents = [self.ref]
        self.rows = [
            dict(self.ref.model_dump(), origin="upload"),
            dict(document_id="b", version_id="v2", source="展会/场地租赁合同.txt", origin="upload"),
        ]
        self.enterContext(patch.object(catalog.library, "registry", return_value=self.rows))
        self.enterContext(patch.object(catalog, "upload_order", side_effect=lambda _, versions: list(versions)))
        self.previews = self.enterContext(patch.object(catalog.library, "local_previews", side_effect=lambda rows: (
            {d["document_id"]: "姓名：甲。教育经历：虚构学校。工作经历：无。" for d in rows}, None)))

    def find(self, question):
        plan = intent.start(question, allow_remote=False)
        self.assertIsNotNone(plan)
        return catalog.candidates(plan, question)

    def test_new_contract_target_precedes_an_existing_resume(self):
        for question in [
            "再帮我提取一下之前上传的租赁合同里的甲乙方信息。",
            "接下来帮我按字段整理《展会/场地租赁合同.txt》中的甲乙方。",
        ]:
            with self.subTest(question=question):
                self.assertTrue(intent.changes_document(question, self.resume))
                self.assertIsNone(intent.continue_plan(question, self.resume, allow_remote=True))
                match = self.find(question)
                self.assertFalse(match.confirm)
                self.assertEqual([d.document_id for d in match.documents], ["b"])
        self.previews.assert_not_called()

    def test_missing_filename_cannot_select_a_different_or_shorter_match(self):
        for question in [
            "提取我之前上传的周林.pdf里的简历信息。",
            "请从乙甲简历.pdf中提取简历信息。",
            "请提取《其他/甲简历.pdf》中的简历信息。",
            "请从其他/甲简历.pdf中提取简历信息。",
            "请从《甲简历.pdf》和《未上传.pdf》提取简历信息。",
        ]:
            with self.subTest(question=question):
                result = self.find(question)
                self.assertFalse(result.documents)
                self.assertIn("文件名", result.reason)
        self.previews.assert_not_called()

    def test_same_basename_needs_confirmation_but_a_path_resolves_the_folder(self):
        self.rows.append(dict(document_id="c", version_id="v3", source="存档/甲简历.pdf", origin="upload"))
        named = self.find("请从甲简历.PDF中提取个人信息。")
        self.assertTrue(named.confirm)
        self.assertEqual([d.document_id for d in named.documents], ["a", "c"])
        exact = self.find("请从存档/甲简历.pdf中提取个人信息。")
        self.assertFalse(exact.confirm)
        self.assertEqual([d.document_id for d in exact.documents], ["c"])

    def test_school_or_phone_in_an_unrelated_question_does_not_reopen_the_resume(self):
        for question in ["学校的招聘会什么时候开始？", "那学校的开放日在哪办？", "我的手机为何充不上电？",
                         "专业课的考试在哪个教室？", "换个话题，怎么写一份简历？"]:
            with self.subTest(question=question):
                self.assertIsNone(intent.continue_plan(question, self.resume, allow_remote=True))
                self.assertIsNone(intent.start(question, allow_remote=True))

    def test_field_followups_stay_on_the_same_immutable_application(self):
        for question in ["学校和专业呢？", "手机号是多少？", "只需要实习经历。", "证书呢？",
                         "先只看“教育经历”。", "请列出「学校、专业」。", "还有我的学位和邮箱呢？"]:
            with self.subTest(question=question):
                plan = intent.continue_plan(question, self.resume, allow_remote=False)
                self.assertEqual((plan.operation, plan.objective), ("extract", "application"))
                self.assertEqual(plan.documents, [self.ref])
                self.assertEqual(plan.last_question, question)
        everything = intent.continue_plan("全部详细信息", plan, allow_remote=False)
        self.assertNotIn("邮箱", everything.last_question)
        self.assertEqual(everything.operation, "extract")

    def test_review_and_style_adjustments_keep_the_users_question(self):
        question = "用这份简历帮我分析适合什么岗位？"
        self.assertEqual(intent.start(question, allow_remote=False).operation, "question")
        plan = self.resume
        for question in (question, "这个项目我该怎么讲？"):
            plan = intent.continue_plan(question, plan, allow_remote=True)
            self.assertEqual(plan.operation, "question")
            self.assertEqual(plan.last_question, question)
            for turn, detailed in [("详细点", True), ("一句话", False), ("还是太简短了", True)]:
                plan = intent.continue_plan(turn, plan, allow_remote=False)
                self.assertEqual((plan.operation, plan.detail), ("question", detailed))
                self.assertEqual(plan.documents, [self.ref])
                self.assertEqual(plan.last_question, question + (" 请详细展开。" if detailed else " 请简短回答。"))

    def test_experience_questions_use_reading_instead_of_returning_every_field(self):
        initial = "根据这份简历，那个校园地图的实习具体做了什么？"
        self.assertEqual(intent.start(initial, allow_remote=False).operation, "question")
        plan = self.resume
        for question in [initial, "上面项目为什么这样设计？", "这段实习有哪些收获？", "校园地图项目是如何实现的？",
                         "给我分析一下这段项目经历。", "效果怎么样？"]:
            with self.subTest(question=question):
                plan = intent.continue_plan(question, plan, allow_remote=True)
                self.assertEqual((plan.operation, plan.last_question), ("question", question))
                self.assertEqual(plan.documents, [self.ref])

    def test_form_and_source_requests_take_precedence_over_a_question_inside_the_heading(self):
        for text in ["校招表格要求填实习具体做了什么，请按字段整理。", "只看项目经历里有关效果的栏目。",
                     "请把实习做了什么的原文列出来。", "抽取这段实习的主要收获。"]:
            with self.subTest(text=text):
                plan = intent.continue_plan(text, self.resume, allow_remote=True)
                self.assertEqual((plan.operation, plan.last_question), ("extract", text))
                self.assertEqual(plan.documents, [self.ref])

    def test_long_request_guard_scans_the_whole_question_locally(self):
        padding = "正文" * 9900
        for marker in ["只在本地", "之前上传的简历", "填校招信息", "按字段整理", "我的联系方式"]:
            self.assertTrue(intent.requires_private_scope(padding + marker))
        self.assertFalse(intent.requires_private_scope("解释这篇文章的观点。" + padding))

    def test_repeated_syllables_cannot_be_mistaken_for_a_style_instruction(self):
        for text in ("详细" + "讲" * 590 + "别的事情", "全部" + "详细" * 290 + "换一个话题"):
            self.assertFalse(intent._AGAIN.fullmatch(text))
            self.assertFalse(intent._ALL_AGAIN.fullmatch(text))
