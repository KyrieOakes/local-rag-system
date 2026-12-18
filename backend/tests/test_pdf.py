"""解析器不接触标注。测试端用已冻结的 PDF、独立预期及内存构造的反例。"""

import json
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader, PdfWriter

from backend.app.ingestion import pdf
from backend.app.ingestion.model import IngestionError, OCRLine, Part, Recognition

ROOT = Path(__file__).resolve().parents[2] / "evaluation" / "parse"
CASES = {
    r["id"]: r for r in json.loads((ROOT / "manifest.json").read_text(encoding="utf8"))["cases"]
}


def fixture(number):
    case = CASES[f"PARSE-{number:02d}"]
    return (ROOT / case["path"]).read_bytes(), case["expect"]


def _write(writer):
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _normal(text):
    return "".join(text.split())


def _valid(box):
    left, top, right, bottom = box
    return 0 <= left < right <= 1 and 0 <= top < bottom <= 1


def _forbid_ocr(_):
    pytest.fail("可靠文字层不应调用 OCR")


@pytest.mark.parametrize("number", [3, 11])
def test_native_pages_match_frozen_order_and_identifiers(number, monkeypatch):
    monkeypatch.setattr(pdf, "_recognize", _forbid_ocr)
    raw, expected = fixture(number)
    result = pdf.parse_pdf(raw)
    assert not result.review
    assert len(result.pages) == expected.get("page_count", 1)
    for i, page in enumerate(result.pages, 1):
        assert page["page"] == i and page["route"] == "native"
        assert not page["layout"] and not page["ocr_calls"]
        assert page["reason"] and page["elapsed_ms"] >= page["native_ms"] > 0
        ref = (
            expected["pages"][0]["text"]
            if number == 3
            else [
                line.format(page=i, id=expected["page_ids"][i - 1])
                for line in expected["page_text"]
            ]
        )
        parts = [p for p in result.parts if p.locator["page"] == i]
        assert [p.text for p in parts] == ref
        assert parts[0].kind == "heading" and parts[0].level == 1
        assert all(_valid(p.locator["bbox"]) and p.source == "native" for p in parts)


def test_columns_use_geometry_only_when_requested(monkeypatch):
    monkeypatch.setattr(pdf, "_recognize", _forbid_ocr)
    raw, expected = fixture(6)
    page = expected["pages"][0]
    left, right = page["columns"]
    basic = pdf.parse_pdf(raw, hybrid=False, layout=False)
    assert [p.text for p in basic.parts] == [page["title"]] + [
        s for pair in zip(left, right, strict=True) for s in pair
    ]
    assert not basic.pages[0]["layout"]
    result = pdf.parse_pdf(raw, hybrid=False)
    assert [p.text for p in result.parts] == [page["title"], *left, *right]
    assert [p.locator.get("column") for p in result.parts] == [None] + [1] * len(left) + [2] * len(
        right
    )
    assert result.pages[0]["layout"] and result.pages[0]["layout_ms"] > 0
    assert not result.review


def test_pdf_table_keeps_empty_cell_and_note(monkeypatch):
    monkeypatch.setattr(pdf, "_recognize", _forbid_ocr)
    raw, expected = fixture(7)
    page = expected["pages"][0]
    result = pdf.parse_pdf(raw)
    assert not result.review and result.pages[0]["layout"]
    title, *rows, note = result.parts
    assert title.text == page["title"] and note.text == page["note"]
    assert [p.cells for p in rows] == page["table"]
    for i, p in enumerate(rows, 1):
        assert p.kind == "table_row" and p.locator["table"] == 1 and p.locator["row"] == i
        assert len(p.locator["cell_boxes"]) == len(p.cells)
        assert all(_valid(box) for box in p.locator["cell_boxes"])


@pytest.mark.parametrize("number", [4, 5])
def test_real_scan_and_mixed_pdf(number):
    raw, expected = fixture(number)
    result = pdf.parse_pdf(raw)
    assert not result.review
    assert len(result.pages) == len(expected["pages"])
    for page, ref in zip(result.pages, expected["pages"], strict=True):
        assert page["page"] == ref["page"] and page["route"] == ref["route"]
        assert page["ocr_calls"] == int(ref["route"] != "native")
        parts = [p for p in result.parts if p.locator["page"] == page["page"]]
        lines = [*ref["text"]]
        if "folio" in ref:
            lines.append(ref["folio"])
            assert parts[-1].source == "native"
        assert [_normal(p.text) for p in parts] == [_normal(line) for line in lines]
        for p in parts:
            assert _valid(p.locator["bbox"])
            if p.source == "ocr":
                assert 0 < p.confidence <= 1 and page["ocr_ms"] > 0
        if "anchor" in ref:
            anchor = next(p for p in parts if _normal(p.text) == _normal(ref["anchor"]["text"]))
            assert anchor.locator["bbox"] == pytest.approx(ref["anchor"]["bbox"], abs=0.025)
        if "image" in ref:
            start, end = ref["image"]["lines"]
            x, y, right, bottom = ref["image"]["bbox"]
            for i, p in enumerate(parts, 1):
                if start <= i <= end:
                    assert p.source == "ocr"
                    a, b, c, d = p.locator["bbox"]
                    assert x <= a < c <= right and y <= b < d <= bottom
                else:
                    assert p.source == "native"


def test_no_ocr_mode_flags_omitted_regions_and_never_silently_publishes(monkeypatch):
    monkeypatch.setattr(pdf, "_recognize", _forbid_ocr)
    raw, _ = fixture(5)
    result = pdf.parse_pdf(raw, hybrid=False)
    assert len(result.pages) == 3 and not any(page["ocr_calls"] for page in result.pages)
    assert all(any(str(i) in hint for hint in result.review) for i in (2, 3))


def test_checkpoint_keeps_only_valid_pages_then_retries_missing_page(monkeypatch):
    raw, _ = fixture(5)
    cached, calls = {}, []

    def recognize(image):
        calls.append(image.size)
        if len(calls) == 1:
            return Recognition(review=["文字模糊"])
        return Recognition(lines=[OCRLine("已签收", [0.1, 0.2, 0.6, 0.3], 0.98)])

    monkeypatch.setattr(pdf, "_recognize", recognize)
    result = pdf.parse_pdf(raw, checkpoint=cached.__setitem__)
    assert set(cached) == {1, 3} and all(len(r.pages) == 1 for r in cached.values())
    assert any("2" in hint for hint in result.review)
    assert calls == [(1190, 1684), (1200, 468)]
    next_attempt = pdf.parse_pdf(raw, cached=cached, checkpoint=cached.__setitem__)
    assert set(cached) == {1, 2, 3} and not next_attempt.review
    assert [page["ocr_calls"] for page in next_attempt.pages] == [0, 1, 0]
    assert cached[3].pages[0]["ocr_calls"] == 1
    assert calls == [(1190, 1684), (1200, 468), (1190, 1684)]
    shot = next(p for p in next_attempt.parts if p.source == "ocr" and p.locator["page"] == 3)
    assert shot.locator["bbox"] == pytest.approx([0.18, 0.394, 0.58, 0.416], abs=0.001)

    def stop(*_):
        raise RuntimeError("已撤权")

    with pytest.raises(RuntimeError, match="已撤权"):
        pdf.parse_pdf(raw, checkpoint=stop)


def test_preview_respects_rotation_and_blank_page(monkeypatch):
    monkeypatch.setattr(pdf, "_recognize", _forbid_ocr)
    raw, _ = fixture(3)
    writer = PdfWriter()
    writer.add_page(PdfReader(BytesIO(raw)).pages[0].rotate(90))
    writer.add_blank_page(400, 600)
    changed = _write(writer)
    rendered = pdf.render_page(changed, 1)
    with Image.open(BytesIO(rendered)) as image:
        assert image.format == "PNG" and image.width > image.height
    first = pdf.parse_pdf(raw).parts[0]
    result = pdf.parse_pdf(changed)
    assert not result.review
    assert result.pages[1]["route"] == "blank" and not result.pages[1]["ocr_calls"]
    left, top, right, bottom = first.locator["bbox"]
    assert result.parts[0].locator["bbox"] == pytest.approx([1 - bottom, left, 1 - top, right])
    for index in [0, -1, 3, True]:
        with pytest.raises(IngestionError):
            pdf.render_page(changed, index)


def test_active_encrypted_broken_and_excessive_pdfs_are_rejected():
    raw, _ = fixture(3)
    inputs = [b"plain text", raw[:-50], raw[:150] + b"%%EOF"]
    for mode in ("password", "blank-password", "script", "attachment", "extreme"):
        writer = PdfWriter()
        writer.add_blank_page(30000 if mode == "extreme" else 500, 600)
        if mode in ("password", "blank-password"):
            writer.encrypt("TEST" if mode == "password" else "")
        if mode == "script":
            writer.add_js("/* TEST */")
        if mode == "attachment":
            writer.add_attachment("TEST", b"TEST")
        inputs.append(_write(writer))
    for payload in inputs:
        for action in (pdf.parse_pdf, lambda p: pdf.render_page(p, 1)):
            with pytest.raises(IngestionError) as err:
                action(payload)
            assert "TEST" not in str(err.value)


def test_concurrent_pdfium_parse_and_render():
    raw, _ = fixture(3)

    def run(index):
        if index % 2:
            return pdf.render_page(raw, 1).startswith(b"\x89PNG")
        return not pdf.parse_pdf(raw).review

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert all(pool.map(run, range(8)))


def test_scan_with_unrelated_overlaid_body_needs_ocr_and_review():
    # 电子联调记录与签收扫描件来自不同资料。两处信息重叠，不能用文字层覆盖下方图像。
    writer = PdfWriter()
    scan = writer.add_page(PdfReader(BytesIO(fixture(4)[0])).pages[0])
    scan.merge_page(PdfReader(BytesIO(fixture(3)[0])).pages[0])
    result = pdf.parse_pdf(_write(writer))
    assert result.pages[0]["route"] == "region_ocr" and result.pages[0]["ocr_calls"] == 1
    assert result.review and "分歧" in str(result.review)
    assert len([p for p in result.parts if p.source == "native"]) == 6
    assert any("签收31台" in p.text for p in result.parts if p.source == "ocr")


@pytest.mark.parametrize("text,conflict", [("第1页", False), ("第2页", True)])
def test_same_position_only_deduplicates_equal_text(monkeypatch, text, conflict):
    raw, _ = fixture(4)
    monkeypatch.setattr(
        pdf,
        "_recognize",
        lambda _: Recognition(
            lines=[
                OCRLine("重复", [0.1, 0.2, 0.3, 0.24], 0.98),
                OCRLine("重复", [0.1, 0.4, 0.3, 0.44], 0.98),
                OCRLine(text, [0.445, 0.945, 0.505, 0.96], 0.98),
            ]
        ),
    )
    result = pdf.parse_pdf(raw)
    assert bool(result.review) is conflict
    assert [p.text for p in result.parts] == ["重复", "重复", "第 1 页"]
    assert result.parts[-1].source == "native"


def test_scanned_table_recovers_grid_and_skips_blank_cell(monkeypatch):
    raw = BytesIO()
    with Image.new("RGB", (600, 450), "white") as image:
        draw = ImageDraw.Draw(image)
        for i in range(4):
            draw.line((60, 60 + i * 100, 540, 60 + i * 100), fill="black", width=3)
            draw.line((60 + i * 160, 60, 60 + i * 160, 360), fill="black", width=3)
        cells = [["A", "B", "C"], ["3", "4", "9"], ["3", "", "7"]]
        lines = []
        for row, values in enumerate(cells):
            for column, value in enumerate(values):
                if value:
                    x, y = 100 + 160 * column, 95 + 100 * row
                    draw.text((x, y), value, fill="black")
                    lines.append(
                        OCRLine(value, [x / 600, y / 450, (x + 10) / 600, (y + 20) / 450], 0.99)
                    )
        image.save(raw, format="PDF")
    monkeypatch.setattr(pdf, "_recognize", lambda _: Recognition(lines=lines))
    result = pdf.parse_pdf(raw.getvalue())
    assert not result.review and result.pages[0]["layout"]
    assert result.pages[0]["ocr_calls"] == 1 and result.pages[0]["route"] == "page_ocr"
    assert [p.cells for p in result.parts] == cells
    assert all(p.kind == "table_row" and p.source == "ocr" for p in result.parts)


def test_native_overprint_does_not_double_the_text():
    raw, expected = fixture(3)
    writer = PdfWriter()
    copy = writer.add_page(PdfReader(BytesIO(raw)).pages[0])
    copy.merge_page(PdfReader(BytesIO(raw)).pages[0])
    result = pdf.parse_pdf(_write(writer))
    assert not result.review
    assert [p.text for p in result.parts] == expected["pages"][0]["text"]


def test_cropped_page_does_not_ocr_outside_visible_region(monkeypatch):
    writer = PdfWriter()
    page = writer.add_page(PdfReader(BytesIO(fixture(4)[0])).pages[0])
    page.cropbox.upper_right = (200, 842)
    observed = []

    def read(image):
        observed.append(image.size)
        return Recognition([OCRLine("可见文字", [0.2, 0.1, 0.8, 0.2], 1.0)])

    monkeypatch.setattr(pdf, "_recognize", read)
    pdf.parse_pdf(_write(writer))
    assert observed == [(400, 1684)]


def test_ocr_review_reasons_remain_locatable(monkeypatch):
    raw, _ = fixture(4)
    monkeypatch.setattr(pdf, "_recognize", lambda _: Recognition(review=["图片模糊", "疑似漏行"]))
    result = pdf.parse_pdf(raw)
    assert all(
        any("第 1 页" in s and reason in s for s in result.review)
        for reason in ("图片模糊", "疑似漏行")
    )


def test_scanned_light_borders_and_dark_header_use_actual_ocr():
    """另存到内存，移除所有原生文字和路径，验证浅线、反色表头及真实 OCR。"""
    import unicodedata

    raw, expected = fixture(7)
    buffer = BytesIO()
    with Image.open(BytesIO(pdf.render_page(raw, 1))) as image:
        image.save(buffer, format="PDF", resolution=144, quality=95)
    result = pdf.parse_pdf(buffer.getvalue())
    assert not result.review
    assert result.pages[0]["route"] == "page_ocr" and result.pages[0]["layout"]
    assert result.pages[0]["ocr_calls"] == 1
    title, *rows, note = result.parts
    page = expected["pages"][0]
    assert title.text == page["title"] and note.text == page["note"]
    assert all(p.source == "ocr" and p.kind == "table_row" for p in rows)

    def normalize(values):
        return [[_normal(unicodedata.normalize("NFKC", cell)) for cell in row] for row in values]

    assert normalize([p.cells for p in rows]) == normalize(page["table"])


def test_unresolved_tabular_ocr_is_flagged_instead_of_forcing_cells(monkeypatch):
    raw, _ = fixture(4)
    lines = [
        OCRLine(str(i * 3 + j), [x, y, x + 0.07, y + 0.025], 0.99)
        for i, y in enumerate((0.15, 0.25, 0.35))
        for j, x in enumerate((0.1, 0.3, 0.5))
    ]
    monkeypatch.setattr(pdf, "_recognize", lambda _: Recognition(lines=lines))
    result = pdf.parse_pdf(raw)
    assert all(p.kind != "table_row" for p in result.parts)
    assert any("第 1 页" in s and "表格" in s for s in result.review)


def test_high_quote_and_low_separators_remain_on_one_line():
    # 较高的开引号先与正文相交，不能只以这个小框决定后续各标点归哪一行。
    def part(text, left, right, top=0.23, bottom=0.241):
        return Part(text, "paragraph", {"page": 1, "bbox": [left, top, right, bottom]})

    native = [
        part("“", 0.11, 0.116, 0.23, 0.233),
        part("甲", 0.117, 0.13),
        part("、", 0.132, 0.135, 0.238, 0.241),
        part("乙", 0.137, 0.15),
        part("、", 0.152, 0.155, 0.238, 0.241),
        part("丙", 0.157, 0.17),
        part("”", 0.172, 0.175, 0.23, 0.233),
        part("。", 0.177, 0.18, 0.238, 0.241),
        part("下一行", 0.11, 0.15, 0.25, 0.262),
    ]
    result, structural = pdf._layout(native, [], 1, [])
    assert not structural
    assert [_normal(p.text) for p in result] == ["“甲、乙、丙”。", "下一行"]


def _two_fields(ruled):
    from reportlab.pdfgen.canvas import Canvas

    output = BytesIO()
    canvas = Canvas(output, pagesize=(600, 800), invariant=1)
    canvas.setFont("Helvetica", 11)
    contents = [["Station", "Record"], ["N8", "Ready"], ["S5", "Waiting"], ["T7", "Review"]]
    for i, (left, right) in enumerate(contents):
        y = 590 - i * 30
        if ruled:
            canvas.setFillGray(0.87 if i % 2 == 0 else 1)
            canvas.rect(60, y - 15, 480, 30, fill=1, stroke=0)
            canvas.setFillGray(0)
        if not i:
            canvas.drawCentredString(160, y - 4, left)
            canvas.drawCentredString(400, y - 4, right)
        else:
            canvas.drawString(68, y - 4, left)
            canvas.drawString(268, y - 4, right)
    if ruled:
        for x in (60, 260, 540):
            canvas.line(x, 485, x, 605)
        for y in (485, 515, 545, 575, 605):
            canvas.line(60, y, 540, y)
    canvas.drawString(60, 420, "Keep the note below.")
    canvas.showPage()
    canvas.save()
    return output.getvalue(), contents


def test_two_column_grid_with_row_backgrounds_is_a_table(monkeypatch):
    monkeypatch.setattr(pdf, "_recognize", _forbid_ocr)
    raw, cells = _two_fields(True)
    result = pdf.parse_pdf(raw)
    assert not result.review
    *rows, note = result.parts
    assert [p.cells for p in rows] == cells
    assert all(p.kind == "table_row" and "column" not in p.locator for p in rows)
    assert note.text == "Keep the note below."


def test_ambiguous_borderless_fields_keep_row_order_and_require_review(monkeypatch):
    monkeypatch.setattr(pdf, "_recognize", _forbid_ocr)
    raw, cells = _two_fields(False)
    result = pdf.parse_pdf(raw)
    assert any("第 1 页" in hint and "表格" in hint for hint in result.review)
    assert [p.text for p in result.parts[:-1]] == [text for row in cells for text in row]


def test_ruled_table_with_shaded_columns_keeps_wrapped_text_in_its_cell():
    from reportlab.pdfgen.canvas import Canvas

    buffer = BytesIO()
    canvas = Canvas(buffer, pagesize=(600, 800), invariant=1)
    for x in (60, 300):
        canvas.setFillGray(0.9)
        canvas.rect(x, 500, 120, 100, fill=1, stroke=0)
    canvas.setFillGray(0)
    for x in (60, 180, 300, 420, 540):
        canvas.line(x, 500, x, 600)
    for y in (500, 560, 600):
        canvas.line(60, y, 540, y)
    for i, value in enumerate(("Kind", "Detail", "Count", "Unit")):
        canvas.drawString(70 + 120 * i, 575, value)
    canvas.drawString(70, 525, "N")
    canvas.drawString(190, 535, "First")
    canvas.drawString(190, 515, "Second")
    canvas.drawString(310, 525, "4")
    canvas.drawString(430, 525, "boxes")
    canvas.showPage()
    canvas.save()
    result = pdf.parse_pdf(buffer.getvalue())
    assert not result.review
    assert [p.cells for p in result.parts] == [
        ["Kind", "Detail", "Count", "Unit"],
        ["N", "First Second", "4", "boxes"],
    ]


def _layered(kind):
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen.canvas import Canvas

    output = BytesIO()
    page = Canvas(output, pagesize=(480, 640), invariant=1)
    page.setFont("Helvetica", 14)
    if kind in {"partial", "image_mask", "covered"}:
        image = Image.new("RGB", (960, 1280), "white")
        draw = ImageDraw.Draw(image)
        draw.text((80, 570), "TOTAL DUE 420 USD", fill="black", font=ImageFont.load_default(48))
        page.drawImage(ImageReader(image), 0, 0, 480, 640)
        if kind == "image_mask":
            page.setFillGray(0)
            page.rect(0, 315, 480, 55, fill=1, stroke=0)
        if kind == "covered":
            page.setFont("Helvetica", 24)
            page.drawString(40, 333, "TOTAL DUE 420 USD")
            page.setFont("Helvetica", 14)
    page.drawString(40, 578, "Team statement")
    if kind in {"partial", "covered"}:
        page.drawString(40, 542, "Date: 2026-12-12")
    elif kind == "invisible":
        text = page.beginText(40, 400)
        text.setTextRenderMode(3)
        text.textLine("BALANCE 12345")
        page.drawText(text)
    elif kind != "image_mask":
        if kind == "white":
            page.setFillGray(1)
        page.drawString(40, 400, "BALANCE 12345")
        if kind in {"masked", "masked_value"}:
            left = 35 if kind == "masked" else 106
            page.setFillGray(0)
            page.rect(left, 390, 200, 37, fill=1, stroke=0)
    page.showPage()
    page.save()
    return output.getvalue()


@pytest.mark.parametrize("kind", ["white", "invisible", "masked", "masked_value"])
def test_invisible_and_obscured_text_never_enters_projected_facts(kind, monkeypatch):
    from backend.app.ingestion.formats import PDF
    from backend.app.ingestion.projection import project

    monkeypatch.setattr(pdf, "_recognize", _forbid_ocr)
    checkpoints = {}
    result = pdf.parse_pdf(_layered(kind), checkpoint=checkpoints.__setitem__)
    blocks, payload = project(result, PDF)
    assert payload["quality"] == "needs_review" and not checkpoints
    assert [b.text for b in blocks] == ["Team statement"]
    assert "12345" not in json.dumps(payload)


def test_visible_title_and_date_do_not_exempt_uncovered_scanned_body(monkeypatch):
    seen = []

    def capture(image):
        assert image.crop((80, 565, 680, 630)).convert("L").getextrema()[0] < 32
        seen.append(image.size)
        return Recognition([OCRLine("TOTAL DUE 420 USD", [0.08, 0.44, 0.65, 0.50], 0.99)])

    monkeypatch.setattr(pdf, "_recognize", capture)
    result = pdf.parse_pdf(_layered("partial"))
    assert seen == [(960, 1280)]
    assert any(p.source == "ocr" and "420" in p.text for p in result.parts)
    assert result.pages[0]["ocr_calls"] == 1
    assert [p.text for p in result.parts if p.source == "native"] == [
        "Team statement",
        "Date: 2026-12-12",
    ]


def test_obscured_scan_never_passes_original_hidden_pixels_to_ocr(monkeypatch):
    def capture(image):
        assert image.crop((80, 565, 680, 630)).convert("L").getextrema() == (0, 0)
        return Recognition(review=["图片包含遮盖。"])

    monkeypatch.setattr(pdf, "_recognize", capture)
    result = pdf.parse_pdf(_layered("image_mask"))
    assert all("420" not in p.text for p in result.parts)


def test_scan_with_existing_body_text_layer_never_runs_ocr(monkeypatch):
    monkeypatch.setattr(pdf, "_recognize", _forbid_ocr)
    result = pdf.parse_pdf(_layered("covered"))
    assert not result.review and result.pages[0]["ocr_calls"] == 0
    assert sum("420" in part.text for part in result.parts) == 1
