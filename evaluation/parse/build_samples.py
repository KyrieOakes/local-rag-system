"""在新目录生成候选原件。不会改写既有文件或重新计算冻结摘要。"""

import argparse
import io
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

ROOT = Path(__file__).resolve().parent
FONT = "/System/Library/Fonts/STHeiti Light.ttc"
WIDTH, HEIGHT = 595, 842
INK, TEAL = "#183046", "#0B6862"


def text_inputs(cases):
    md, _ = cases[1]
    md.write_text(
        "# 青禾项目开发日志\n\n## 12 月 12 日上传重试\n\n"
        "- 已支持单个文件重试。\n- 并发替换尚未测试。\n\n### 重试配置\n\n"
        "```python\n# 保留已成功的文件\nretry_limit = 3\n```\n\n"
        "## 12 月 13 日回访\n\n复测时只重传了失败的 2 份文件。\n",
        encoding="utf-8", newline="\n",
    )
    txt, _ = cases[2]
    txt.write_bytes((
        "青禾项目值班交接\r\n\n2026-12-12 已收到 15 台终端。\r"
        "其中 2 台尚未通电检测。\r\n\n次日只复核待检设备。\r\n"
    ).encode("utf-8-sig"))
    batch, expected = cases[12]
    batch.mkdir()
    for name, line in expected["files"].items():
        data = (line + "\n").encode() if line else b"\x00\x00\x00\xff\xfe\xc3\x00\x00\xfa\xe4"
        (batch / name).write_bytes(data)


def label(draw, xy, text, size, ink=INK):
    font = ImageFont.truetype(FONT, size=size, index=1)
    draw.text(xy, text, font=font, fill=ink, anchor="lt")


def screenshot(lines):
    image = Image.new("RGB", (1200, 468), "#F2F6F8")
    pen = ImageDraw.Draw(image)
    pen.rectangle((0, 0, 1200, 115), fill=INK)
    label(pen, (68, 32), lines[0], 49, "white")
    label(pen, (68, 172), lines[1], 52)
    label(pen, (68, 290), lines[2], 58, TEAL)
    return image


def scan(lines):
    image = Image.new("L", (1190, 1684), 249)
    pen = ImageDraw.Draw(image)
    pen.line((108, 244, 1082, 244), fill=100, width=3)
    for i, (y, size) in enumerate([(143, 60), (320, 40), (530, 45), (650, 45)]):
        label(pen, (114, y), lines[i], size, 35)
    pen.rectangle((86, 85, 1104, 1534), outline=192, width=2)
    return image.filter(ImageFilter.GaussianBlur(0.8))


def photo(path, expected, tilted):
    image = Image.new("RGB", expected["size_px"], "#D6DDDB")
    pen = ImageDraw.Draw(image)
    pen.rectangle((116, 85, 1284, 835), fill="#FFFEFB")
    pen.line((198, 285, 1202, 285), fill=TEAL, width=4)
    for i, y in enumerate((156, 352, 507, 647)):
        label(pen, (206, y), expected["text"][i], 68 if i == 0 else 54)
    if tilted:
        image.rotate(7, Image.Resampling.BICUBIC, fillcolor="#D6DDDB").save(path)
    else:
        blurred = image.filter(ImageFilter.GaussianBlur(3.2))
        lower = (0, 445, image.width, image.height)
        blurred.paste(image.crop(lower).filter(ImageFilter.GaussianBlur(5.4)), lower)
        blurred.save(path, quality=49)


def word(path, expected):
    doc = Document()
    doc.core_properties.author = "青禾项目组"
    doc.core_properties.last_modified_by = "青禾项目组"
    section = doc.sections[0]
    section.page_width, section.page_height = Inches(8.5), Inches(11)
    section.left_margin = section.right_margin = Inches(1)
    section.top_margin = section.bottom_margin = Inches(1)
    for style, size in (("Normal", 12), ("Heading 1", 18)):
        s = doc.styles[style]
        s.font.name, s.font.size = "Times New Roman", Pt(size)
        s.font.color.rgb = RGBColor(0, 0, 0)
        s.element.rPr.rFonts.attrib.pop(qn("w:eastAsiaTheme"), None)
        s.element.rPr.rFonts.set(qn("w:eastAsia"), "Heiti SC")
        s.paragraph_format.line_spacing = 1.1
        s.paragraph_format.space_after = Pt(7)
    for block in expected["blocks"]:
        if block["type"] == "heading":
            doc.add_heading(block["text"], level=1)
        elif block["type"] == "paragraph":
            doc.add_paragraph(block["text"])
        elif block["type"] == "table":
            table = doc.add_table(rows=0, cols=3)
            table.style = "Light Shading Accent 1"
            for r, cells in enumerate(block["rows"]):
                row = table.add_row()
                if not r:
                    row._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
                for c, value in enumerate(cells):
                    cell = row.cells[c]
                    cell.text = value
                    p = cell.paragraphs[0]
                    p.paragraph_format.space_before = Pt(5)
                    if c:
                        p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        elif block["type"] == "region_ocr":
            stream = io.BytesIO()
            screenshot(block["text"]).save(stream, "PNG")
            doc.add_picture(stream, width=Inches(6.5))
    for run in doc.element.body.iter(qn("w:r")):
        fonts = run.get_or_add_rPr().get_or_add_rFonts()
        fonts.set(qn("w:eastAsia"), "Heiti SC")
    stream = io.BytesIO()
    doc.save(stream)
    # 统一 ZIP 时间戳，保留 OOXML 的原始顺序、样式、图片与关联。
    with ZipFile(stream) as source, ZipFile(path, "x") as target:
        for name in source.namelist():
            target.writestr(ZipInfo(name), source.read(name), compress_type=ZIP_DEFLATED)


def line(canvas, text, x, y, size=14, ink=INK):
    if x + pdfmetrics.stringWidth(text, "Heiti", size) > WIDTH - 32:
        raise ValueError(f"文字超出页边界，检查 {text!r}")
    canvas.setFont("Heiti", size)
    canvas.setFillColor(ink)
    canvas.drawString(x, HEIGHT - y, text)


def heading(canvas, text):
    line(canvas, text, 54, 91, 25)
    canvas.setStrokeColor(TEAL)
    canvas.setLineWidth(1.5)
    canvas.line(54, HEIGHT - 113, WIDTH - 54, HEIGHT - 113)


def draw_table(canvas, page):
    heading(canvas, page["title"])
    for r, row in enumerate(page["table"]):
        for c, value in enumerate(row):
            x, y = 54 + 122 * c, 167 + 48 * r
            canvas.setStrokeColor("#B5C7CD")
            canvas.setFillColor(INK if not r else "#EFF5F5" if r == 3 else "white")
            canvas.rect(x, HEIGHT - y - 48, 122, 48, fill=1)
            left = x + 11 if not c else x + 110 - pdfmetrics.stringWidth(value, "Heiti", 13)
            line(canvas, value, left, y + 30, 13, "white" if not r else INK)
    line(canvas, page["note"], 54, 409)


def pdf_page(canvas, page):
    if "columns" in page:
        heading(canvas, page["title"])
        # 故意按视觉行交错写入文字流，预期顺序是先左栏、再右栏。
        for row, pair in enumerate(zip(*page["columns"], strict=True)):
            for x, value in zip((54, 316), pair):
                line(canvas, value, x, 181 + row * 43, 14 if row else 17, INK if row else TEAL)
    elif "table" in page:
        draw_table(canvas, page)
    elif page["route"] == "page_ocr":
        canvas.drawImage(ImageReader(scan(page["text"])), 0, 0, WIDTH, HEIGHT)
        if "folio" in page:
            line(canvas, page["folio"], 266, 806, 11)
    else:
        lines = page["text"]
        heading(canvas, lines[0])
        line(canvas, lines[1], 54, 150, 12, TEAL)
        if "image" in page:
            line(canvas, lines[2], 54, 220)
            shot = screenshot(lines[3:6])
            canvas.drawImage(
                ImageReader(shot), WIDTH * 0.1, HEIGHT * 0.43, WIDTH * 0.8, HEIGHT * 0.22
            )
            line(canvas, lines[6], 54, 543)
        else:
            for i, value in enumerate(lines[2:]):
                line(canvas, value, 54, 220 + 42 * i)


def pdf(path, expected):
    canvas = Canvas(str(path), pagesize=(WIDTH, HEIGHT), pageCompression=1, invariant=1)
    canvas.setAuthor("青禾项目组")
    if "pages" in expected:
        for page in expected["pages"]:
            pdf_page(canvas, page)
            canvas.showPage()
    else:
        for number in range(1, 101):
            heading(canvas, "青禾归档清册")
            line(canvas, f"归档编号 QH-{number:03d}", 54, 150, 14, TEAL)
            line(canvas, f"本页仅记录第 {number} 批的归档状态。", 54, 220)
            line(canvas, "归档完成，抽检尚未开始。", 54, 262)
            line(canvas, f"第 {number} 页", 266, 806, 11)
            canvas.showPage()
    canvas.save()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="必须指定一个尚不存在的目录")
    root = parser.parse_args().destination.resolve()
    if root.is_relative_to(ROOT / "fixtures"):
        parser.error("禁止在冻结样本目录生成文件")
    root.mkdir(parents=True, exist_ok=False)
    specs = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    cases = {int(c["id"][-2:]): (root / c["path"], c["expect"]) for c in specs["cases"]}
    (root / "fixtures").mkdir()
    text_inputs(cases)
    pdfmetrics.registerFont(TTFont("Heiti", FONT, subfontIndex=1))
    for number in (3, 4, 5, 6, 7, 11):
        pdf(*cases[number])
    word(*cases[8])
    photo(*cases[9], tilted=True)
    photo(*cases[10], tilted=False)
    print(f"候选原件已生成至 {root / 'fixtures'}，须独立复核后再建立新版本。")


if __name__ == "__main__":
    main()
