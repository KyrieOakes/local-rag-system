"""Real two-page PDFs with synthetic data. No model or persistent user files."""
from hashlib import md5
from io import BytesIO
from pathlib import Path
import unittest

from pypdf import PdfWriter
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject

from app.services.document_reader import read_document
from app.services.upload_receipts import record_upload

if __package__:
    from . import test_recent_uploads as fixtures
else:
    import test_recent_uploads as fixtures


FIRST = ["基本信息", "姓名：示例同学", "邮箱：demo@example.invalid",
         "教育经历", "学校：星湾虚构大学", "专业：交通设计", "学历：本科",
         "学校：山海示范学院", "专业：城市规划", "学历：硕士"]
SECOND = ["实习经历", "实习单位：蓝谷设计室", "实习职责：绘制公共空间动线",
          "项目经历", "项目名称：校园地图", "项目职责：整理场馆坐标",
          "项目名称：夜间公交", "项目职责：标记换乘站点",
          "专业技能", "技能：手绘和制图"]
QUESTION = "我记得我之前上传了一个简历，你把我那，我现在需要去填一个那个校招信息，你把我相关信息全部列出来呢。"


def make_pdf(*pages):
    def obj(**items):
        return DictionaryObject({NameObject("/" + key): NameObject("/" + value) if isinstance(value, str)
                                 else value for key, value in items.items()})

    writer = PdfWriter()
    descendant = obj(Type="Font", Subtype="CIDFontType0", BaseFont="STSong-Light")
    font = obj(Type="Font", Subtype="Type0", BaseFont="STSong-Light", Encoding="UniGB-UCS2-H",
               DescendantFonts=ArrayObject([descendant]))
    for lines in pages:
        page = writer.add_blank_page(595, 842)
        if lines:
            page[NameObject("/Resources")] = obj(Font=obj(F1=font))
            stream = DecodedStreamObject()
            commands = " ".join(f"<{line.encode('utf-16be').hex()}> Tj T*" for line in lines)
            stream.set_data(f"BT /F1 14 Tf 38 755 Td 28 TL {commands} ET".encode("ascii"))
            page[NameObject("/Contents")] = writer._add_object(stream)
    with BytesIO() as buffer:
        writer.write(buffer)
        return buffer.getvalue()


def register_pdf(fx, *pages, name="示例同学.pdf"):
    doc = fx.doc(name)
    raw = make_pdf(*pages)
    Path(doc["stored_path"]).write_bytes(raw)
    doc["content_md5"] = md5(raw).hexdigest()
    fx.db.upsert_document({k: v for k, v in doc.items() if k != "status"})
    record_upload([doc])
    return doc


class FormPdfTest(unittest.TestCase):
    def setUp(self):
        self.fx = fixtures.UploadChatTest()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.fx.device.return_value = False

    def test_fill_correct_then_expand_across_pages(self):
        chosen = register_pdf(self.fx, FIRST, SECOND)
        record_upload([self.fx.doc("最新消息.md", "明天午餐提供水果。")])
        for question in (QUESTION, "不是，我是说你去找我之前给你发的那个简历，你把里面的相关信息列出来，我好直接去填表。",
                         "全部详细信息。"):
            answer = self.fx.ask(question)
            self.assertEqual(answer["action"], "ANSWER", answer["answer"])
            for expected in ("星湾虚构大学", "山海示范学院", "蓝谷设计室", "校园地图", "夜间公交", "手绘和制图"):
                self.assertIn(expected, answer["answer"])
            self.assertNotIn("•", answer["answer"])
            self.assertNotIn("午餐", answer["answer"])
            self.assertEqual({s["page"] for s in answer["sources"]}, {0, 1})
            for ref in answer["sources"]:
                self.assertEqual(ref["version_id"], chosen["version_id"])
                self.assertIn(ref["quote"], "\n".join([FIRST, SECOND][ref["page"]]))
                self.assertIn(ref["quote"], ref["content"])
                self.assertGreater(ref["claim_index"], 0)
        projects = self.fx.ask("只看项目经历。")
        self.assertEqual({src["page"] for src in projects["sources"]}, {1})
        self.assertNotIn("星湾虚构大学", projects["answer"])
        self.assertNotIn("蓝谷设计室", projects["answer"])
        self.assertIn("夜间公交", projects["answer"])
        self.fx.model.assert_not_called()

    def test_last_unreadable_page_is_not_silently_omitted(self):
        doc = register_pdf(self.fx, FIRST, [])
        answer = self.fx.ask(QUESTION)
        self.assertEqual(answer["action"], "PARTIAL")
        self.assertIn("第 2 页没有可读文字", answer["answer"])
        self.assertIn("山海示范学院", answer["answer"])
        self.assertEqual(self.fx.store.document_turn("chat").status, "PARTIAL")
        self.assertEqual(self.fx.ask("全部详细信息")["action"], "PARTIAL")
        # Existing previews are unchanged.
        self.assertNotIn("第 2 页", read_document(doc["document_id"], as_text=True)[0].decode())

    def test_section_and_ordinal_replies_refer_to_experiences_not_file_positions(self):
        register_pdf(self.fx, FIRST, SECOND)
        self.fx.ask(QUESTION)
        both = self.fx.ask("先看看项目经历。")
        self.assertIn("夜间公交", both["answer"])
        self.assertIn("校园地图", both["answer"])
        for text in ("第二个项目呢", "职责呢", "第二个项目的职责"):
            selected = self.fx.ask(text)
            self.assertIn("标记换乘站点", selected["answer"])
            self.assertNotIn("场馆坐标", selected["answer"])
            self.assertEqual({s["page"] for s in selected["sources"]}, {1})
        first = self.fx.ask("那第一个呢")
        self.assertIn("场馆坐标", first["answer"])
        self.assertNotIn("标记换乘站点", first["answer"])
        self.fx.model.assert_not_called()

    def test_other_form_uses_displayed_labels_in_short_questions(self):
        form = self.fx.doc("美术节报名表.txt", "联系邮箱：art@example.invalid\n报到地点：校园东门\n报名编号：A54")
        record_upload([form])
        intro = self.fx.ask("把我之前上传的《美术节报名表.txt》按字段整理出来。")
        self.assertIn("A54", intro["answer"])
        for q, expected, other in [("我想看邮箱", "art@example.invalid", "校园东门"),
                                   ("联系邮箱是多少？", "art@example.invalid", "校园东门"),
                                   ("报到地点在哪儿？", "校园东门", "art@example.invalid")]:
            reply = self.fx.ask(q)
            self.assertIn(expected, reply["answer"])
            self.assertNotIn(other, reply["answer"])
            self.assertNotIn("A54", reply["answer"])
        self.fx.model.assert_not_called()

    def test_interview_question_sends_only_the_selected_project_and_restores_page(self):
        register_pdf(self.fx, FIRST, SECOND)
        self.fx.ask(QUESTION)
        self.fx.ask("第二个项目呢")
        self.fx.model.side_effect = None
        self.fx.model.return_value = {"items": [
            {"quote": "项目职责：标记换乘站点", "answer": "负责标记换乘站点。"},
        ]}
        for text in ("这段经历面试怎么讲？", "详细展开", "那我的贡献呢？"):
            reply = self.fx.ask(text, allow_remote_fields=True)
            self.assertEqual(reply["routing"], "upload_form_answer", reply["answer"])
            if text == "详细展开":
                self.assertEqual(reply["action"], "PARTIAL")
                self.assertNotIn("负责标记换乘站点。", reply["answer"])
                self.assertIn("怎么做", reply["answer"])
            else:
                self.assertIn("负责标记换乘站点", reply["answer"])
            self.assertEqual({src["page"] for src in reply["sources"]}, {1})
            sent = str(self.fx.model.call_args.args[1])
            self.assertIn("标记换乘站点", sent)
            self.assertIn("夜间公交", sent)
            for unrelated in ["校园地图", "实习单位", "示例同学", "demo@example.invalid"]:
                self.assertNotIn(unrelated, sent)
                self.assertNotIn(unrelated, str([s["content"] for s in reply["sources"]]))

    def test_a_new_supported_detail_is_not_suppressed_when_expanding(self):
        register_pdf(self.fx, FIRST, SECOND)
        self.fx.ask(QUESTION)
        self.fx.ask("第二个项目呢")
        evidence = "项目名称：夜间公交\n项目职责：标记换乘站点"
        self.fx.model.side_effect = [
            {"items": [{"quote": evidence, "answer": "我参与了夜间公交项目。"}]},
            {"items": [{"quote": evidence, "answer": "我在夜间公交项目里负责标记换乘站点。"}]},
        ]
        self.fx.ask("这段经历面试怎么讲？", allow_remote_fields=True)
        reply = self.fx.ask("详细展开", allow_remote_fields=True)
        self.assertEqual(reply["action"], "ANSWER", reply["answer"])
        self.assertIn("标记换乘站点", reply["answer"])
        self.assertEqual(reply["sources"][0]["page"], 1)

    def test_rewording_the_same_two_fields_is_not_a_new_detail(self):
        register_pdf(self.fx, FIRST, SECOND)
        self.fx.ask(QUESTION)
        self.fx.ask("第二个项目呢")
        evidence = "项目名称：夜间公交\n项目职责：标记换乘站点"
        self.fx.model.side_effect = [
            {"items": [{"quote": evidence, "answer": "我在夜间公交项目里负责标记换乘站点。"}]},
            {"items": [{"quote": evidence, "answer": "我做过夜间公交项目。我的职责就是标记换乘站点。"}]},
        ]
        self.fx.ask("这段经历面试怎么讲？", allow_remote_fields=True)
        reply = self.fx.ask("详细展开", allow_remote_fields=True)
        self.assertEqual(reply["action"], "PARTIAL", reply["answer"])
        self.assertIn("怎么做", reply["answer"])
        self.assertEqual(reply["sources"][0]["quote"], evidence)

    def test_image_only_pdf_never_claims_verified_fields(self):
        register_pdf(self.fx, [], [], name="简历.pdf")
        ask = self.fx.ask(QUESTION)
        if ask["action"] == "CLARIFY":
            ask = self.fx.ask("是的")
        self.assertEqual(ask["action"], "INSUFFICIENT")
        self.assertIn("文字", ask["answer"])
        self.assertFalse(any(ref.get("quote") for ref in ask["sources"]))
        self.fx.model.assert_not_called()

    def test_internship_retry_uses_the_verified_sentence_and_never_a_different_activity(self):
        line = "为校园地图核查了三处入口，修正了两处错误标注。"
        register_pdf(self.fx, FIRST, ["实习经历", "实习单位：校园导览实验室", line, *SECOND[3:]])
        self.fx.ask(QUESTION)
        self.fx.model.side_effect = [
            {"items": [{"quote": line, "answer": "你核查了三处入口，修正了两处错误标注。资料没有写其他工作。"}]},
            {"answer": "实习时你核查了校园地图的三处入口，并修正了两处错误标注。"},
        ]
        question = "根据这份简历，那个校园地图的实习具体做了什么？"
        reply = self.fx.ask(question, allow_remote_fields=True)
        self.assertEqual(reply["action"], "ANSWER", reply["answer"])
        self.assertIn("三处入口", reply["answer"])
        self.assertEqual(reply["sources"][0]["page"], 1)
        self.assertEqual(reply["sources"][0]["quote"], line)
        self.assertEqual(self.fx.model.call_count, 2)
        self.assertEqual(self.fx.model.call_args.args[1], {"问题": question, "材料": [line]})
        for call in self.fx.model.call_args_list:
            for unrelated in ("夜间公交", "示例同学", "整理场馆坐标", "demo@example.invalid"):
                self.assertNotIn(unrelated, str(call.args[1]))
        self.fx.model.side_effect = None
        self.fx.model.return_value = {"items": [{
            "quote": line, "answer": "我核查了校园地图的三处入口，修正了两处错误标注。",
        }]}
        self.assertEqual(self.fx.ask("这段经历面试怎么讲？", allow_remote_fields=True)["action"], "ANSWER")
        next_payload = str(self.fx.model.call_args.args[1])
        self.assertIn("三处入口", next_payload)
        self.assertNotIn("整理场馆坐标", next_payload)
        self.assertNotIn("demo@example.invalid", next_payload)

    def test_unsupported_retry_never_becomes_a_resume_fact(self):
        register_pdf(self.fx, FIRST, SECOND)
        self.fx.ask(QUESTION)
        self.fx.model.side_effect = [
            {"items": [{"quote": "实习职责：绘制公共空间动线", "answer": "没有绘制公共空间动线。"}]},
            {"answer": "实习时绘制公共空间动线，提升效率 90%。"},
        ]
        reply = self.fx.ask("这份简历上的实习具体做了什么？", allow_remote_fields=True)
        self.assertEqual(reply["action"], "INSUFFICIENT")
        self.assertNotIn("90%", reply["answer"])
        self.assertEqual(self.fx.model.call_count, 2)
