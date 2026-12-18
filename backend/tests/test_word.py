from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
from docx import Document
from PIL import Image

from backend.app.ingestion.model import IngestionError
from backend.app.ingestion.word import parse_docx, render_figure

SAMPLE = Path("evaluation/parse/fixtures/PARSE-08.docx")


def save(doc):
    data = BytesIO()
    doc.save(data)
    return data.getvalue()


def test_word_keeps_table_in_document_order_and_figure_in_parent():
    raw = SAMPLE.read_bytes()
    parsed = parse_docx(raw, hybrid=False)
    assert [p.kind for p in parsed.parts] == ["heading", "paragraph"] + ["table_row"] * 3 + [
        "paragraph",
        "paragraph",
    ]
    assert parsed.parts[0].level == 1
    assert parsed.parts[3].cells == ["北仓", "36", "31"]
    assert parsed.parts[3].locator["table"] == 1 and parsed.parts[3].locator["row"] == 2
    assert parsed.parts[-1].locator["paragraph"] == 5
    assert parsed.metrics["figures"][0]["paragraph"] == 4
    assert parsed.metrics["ocr_calls"] == 0
    assert render_figure(raw, 1).startswith(b"\x89PNG")
    for missing in (-1, 0, 2):
        with pytest.raises(IngestionError):
            render_figure(raw, missing)


def test_word_does_not_treat_tiny_logo_as_text_or_swap_paragraph_order():
    data = BytesIO()
    Image.new("RGB", (28, 28), "blue").save(data, "PNG")
    doc = Document()
    doc.add_picture(data)
    doc.add_paragraph("完成内部复核。")
    result = parse_docx(save(doc))
    assert not result.review
    assert result.parts[0].locator["paragraph"] == 2
    assert result.metrics["ocr_calls"] == 0


def test_word_incomplete_layout_requires_review():
    doc = Document()
    doc.add_heading("采购", 2)
    t = doc.add_table(rows=2, cols=2)
    t.cell(0, 0).merge(t.cell(1, 0)).text = "待定义的合并区域"
    t.cell(1, 1).text = "不得付款"
    result = parse_docx(save(doc))
    assert result.review and "合并" in str(result.review)


@pytest.mark.parametrize(
    "key,value",
    [
        ("../escape", b"never"),
        ("word/vbaProject.bin", b"bad"),
        ("word/document.xml", b'<!DOCTYPE doc [<!ENTITY one "obj">]><doc>&one;</doc>'),
    ],
)
def test_word_rejects_untrusted_packages(key, value):
    output = BytesIO()
    with ZipFile(SAMPLE) as z, ZipFile(output, "w") as dest:
        for name in z.namelist():
            if name != key:
                dest.writestr(name, z.read(name))
        dest.writestr(key, value)
    with pytest.raises(IngestionError):
        parse_docx(output.getvalue())


@pytest.mark.parametrize(
    ("q", "intent"),
    [
        ("零配件验收数量", "topic"),
        ("这份报销清单的合计金额是多少", "topic"),
        ("统计项目通过数量", "topic"),
        ("统计文档数量", "catalog"),
        ("这批一共有几份采购清单", "catalog"),
        ("档案的文件清单", "catalog"),
        ("列出上传的工作日志", "catalog"),
    ],
)
def test_document_count_is_distinct_from_business_values(q, intent):
    from datetime import date
    from uuid import uuid4

    from backend.app.query_plan import Question, parse

    request = Question(space_id="team_a", question=q, scope={"batch_id": uuid4()})
    assert parse(request, date(2026, 12, 16)).operation == intent


def test_table_header_supplies_unit_for_cells_but_does_not_invent_a_unit():
    from backend.app.query_evidence import relevant

    source = {
        "title": "差旅报销",
        "quote": "合计 | 5 | 466.15",
        "locator": {"table": 1, "row": 3, "columns": ["项目", "件数", "金额（元）"]},
    }
    text = {**source, "locator": {}}
    assert relevant([source, text], "报销清单合计金额") == [source]
    assert relevant([source], "报销总计多少台") == []


@pytest.mark.parametrize("restriction", ["page", "region", "conflict", "hidden", "column"])
def test_ocr_identifier_cannot_cross_image_record_or_restricted_chunks(restriction):
    from backend.app.query_evidence import _ocr_ranges

    blocks = []
    chunks = []
    for i, text in enumerate(["工单 WK-51", "待检查 2 件。", "信息已发送。"], 1):
        blocks.append(
            {
                "kind": "ocr",
                "source": "ocr",
                "ordinal": i,
                "text": text,
                "locator": {"page": 1, "region": 1, "bbox": [0.1, i / 5, 0.7, i / 5 + 0.07]},
            }
        )
        chunks.append({"ordinal": i, "block_ordinal": i, "body": text})
    if restriction == "conflict":
        blocks[-1]["text"] = "另有 GH-87"
    elif restriction == "hidden":
        del chunks[1]
    else:
        blocks[1]["locator"][restriction] = 2
    assert not _ocr_ranges(blocks, chunks, {1}, {"WK-51"})


def test_table_projection_does_not_contaminate_source_or_another_projection():
    from backend.app.ingestion.formats import DOCX
    from backend.app.ingestion.projection import project

    parsed = parse_docx(SAMPLE.read_bytes(), hybrid=False)
    _, doc = project(parsed, DOCX)
    assert doc["blocks"][3]["locator"]["columns"] == parsed.parts[2].cells
    assert "columns" not in parsed.parts[3].locator
    doc["blocks"][3]["locator"]["columns"][0] = "已编辑"
    assert project(parsed, DOCX)[1]["blocks"][3]["locator"]["columns"][0] == "库区"


def test_plain_word_can_still_be_projected_if_optional_ocr_is_unavailable(monkeypatch):
    from importlib.metadata import PackageNotFoundError

    from backend.app.ingestion import projection
    from backend.app.ingestion.formats import DOCX

    real = projection.version

    def absent(name):
        if name == "rapidocr":
            raise PackageNotFoundError(name)
        return real(name)

    doc = Document()
    doc.add_paragraph("这份资料只有文字。")
    parsed = parse_docx(save(doc))
    monkeypatch.setattr(projection, "version", absent)
    projection.versions.cache_clear()
    try:
        _, data = projection.project(parsed, DOCX)
        assert data["quality"] == "ok"
        assert data["metrics"]["packages"]["rapidocr"] == "missing"
    finally:
        projection.versions.cache_clear()


@pytest.mark.parametrize("mode", ["direct", "inherited", "table", "crop", "same_color"])
def test_invisible_or_cropped_word_content_cannot_reach_ocr_or_projection(mode, monkeypatch):
    from docx.enum.style import WD_STYLE_TYPE
    from docx.enum.text import WD_COLOR_INDEX
    from docx.shared import RGBColor

    from backend.app.ingestion import ocr

    calls = []
    monkeypatch.setattr(ocr, "recognize", lambda image: calls.append(True))
    doc = Document()
    doc.add_paragraph("已公开部分")
    if mode == "crop":
        from docx.oxml import OxmlElement

        buf = BytesIO()
        Image.new("RGB", (220, 100), "white").save(buf, "PNG")
        doc.add_picture(buf)
        rect = OxmlElement("a:srcRect")
        rect.set("r", "45000")
        doc._element.xpath("//pic:blipFill")[0].insert(1, rect)
    elif mode == "inherited":
        base = doc.styles.add_style("HiddenParent", WD_STYLE_TYPE.PARAGRAPH)
        base.font.hidden = True
        child = doc.styles.add_style("Child", WD_STYLE_TYPE.PARAGRAPH)
        child.base_style = base
        doc.add_paragraph("不可披露", style=child)
    else:
        p = doc.add_table(1, 1).cell(0, 0).paragraphs[0] if mode == "table" else doc.add_paragraph()
        run = p.add_run("不可披露")
        if mode == "same_color":
            run.font.color.rgb = RGBColor(0, 0, 0)
            run.font.highlight_color = WD_COLOR_INDEX.BLACK
        else:
            run.font.hidden = True
    data = save(doc)
    with pytest.raises(IngestionError, match="隐藏|裁剪|遮挡"):
        parse_docx(data)
    assert calls == []
    if mode == "crop":
        with pytest.raises(IngestionError, match="裁剪"):
            render_figure(data, 1)


def test_unused_hidden_style_and_visible_false_do_not_block_normal_document():
    from docx.enum.style import WD_STYLE_TYPE

    doc = Document()
    doc.styles.add_style("Unused", WD_STYLE_TYPE.CHARACTER).font.hidden = True
    doc.add_paragraph().add_run("正常").font.hidden = False
    parsed = parse_docx(save(doc))
    assert not parsed.review and parsed.parts[0].text == "正常"


def test_office_headers_and_common_negations_are_not_claims_for_other_rows():
    from backend.app.query_evidence import relevant

    def row(text, number):
        return {
            "title": "分站验收记录",
            "document_id": "abc",
            "source": "native",
            "quote": text,
            "locator": {"table": 1, "row": number, "columns": ["分站", "入库数量（盒）"]},
        }

    west = row("西站 | 11", 2)
    east = row("东站 | 29", 3)
    summary = row("合计 | 40", 4)
    assert relevant([west, east, summary], "西站入库数量") == [west]
    assert relevant([west, east, summary], "分站合计入库数量") == [summary]
    assert relevant([west, east, summary], "各分站入库数量") == [west, east, summary]
    same_topic = {
        "title": "整改跟踪",
        "quote": "质检尚未通过。",
        "source": "native",
        "locator": {"page": 1},
        "document_id": "a",
    }
    detail = {**same_topic, "quote": "入口改造尚未验收。", "locator": {"page": 2}}
    unrelated = {**same_topic, "quote": "各项工作照常进行。", "locator": {"page": 3}}
    assert relevant([same_topic, detail, unrelated], "整改入口改造尚未验收") == [detail]


def test_office_table_does_not_suppress_other_tables_or_a_second_selected_row():
    from backend.app.query_evidence import relevant

    a = {
        "title": "工时",
        "quote": "甲组 | 33",
        "document_id": "1",
        "source": "native",
        "locator": {"page": 1, "table": 1, "row": 2, "columns": ["组别", "审批工时"]},
    }
    b = {**a, "quote": "乙组 | 31"}
    c = {**a, "quote": "丙组 | 19"}
    other = {**c, "document_id": "2"}
    assert relevant([a, b, c, other], "甲组乙组审批工时") == [a, b, other]


def test_office_direct_phrase_filter_keeps_different_scheduling_language():
    from backend.app.query_evidence import relevant

    a = {"title": "会前安排", "quote": "原定周日投产。", "source": "native", "document_id": "a"}
    b = {"title": "讨论稿", "quote": "建议延期至下周二。", "source": "ocr", "document_id": "b"}
    assert relevant([a, b], "哪天投产") == [a, b]
