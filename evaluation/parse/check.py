"""校验 parse-v1 冻结样本与结构标注，不执行被测应用。"""

import argparse
import codecs
import hashlib
import io
import json
import re
import sys
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from PIL import Image
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parent
FROZEN_LIST_SHA256 = "a2e793b3d79e35dc12637bd9561400c06181dcda5cd7104e27dc63b90d039b3f"
IMAGE_REF = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read_frozen(root):
    raw = (root / "sha256.json").read_bytes()
    require(hashlib.sha256(raw).hexdigest() == FROZEN_LIST_SHA256, "parse-v1 摘要清单已被修改")
    expected = json.loads(raw)
    paths = [root / "manifest.json"]
    for path in (root / "fixtures").rglob("*"):
        require(not path.is_symlink(), f"原件不能是链接 {path.name}")
        if path.is_file() and path.name != ".DS_Store":
            paths.append(path)
    actual = {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in paths
    }
    keys = actual.keys() | expected.keys()
    mismatch = sorted(k for k in keys if actual.get(k) != expected.get(k))
    require(not mismatch, f"冻结摘要不符，检查 {', '.join(mismatch)}")
    manifest = json.loads(paths[0].read_text(encoding="utf-8"))
    require(manifest["version"] == "parse-v1", "样本版本未知")
    cases = manifest["cases"]
    require([c["id"] for c in cases] == [f"PARSE-{i:02d}" for i in range(1, 13)], "场景缺失或乱序")
    files = [c["path"] for c in cases[:-1]]
    batch = cases[-1]
    files.extend(f"{batch['path']}/{name}" for name in batch["expect"]["files"])
    require(len(files) == len(set(files)) == 31, "原件数量或唯一性异常")
    require(set(files) == actual.keys() - {"manifest.json"}, "标注与原件路径不匹配")
    return cases


def markdown(path, spec):
    lines = path.read_text(encoding="utf-8").splitlines()
    code = spec["code"]
    start, end = code["lines"]
    heading_lines = [
        i for i, line in enumerate(lines, 1)
        if (i < start or i > end) and line.startswith("#")
    ]
    require([h["line"] for h in spec["headings"]] == heading_lines, "标题缺失或混入代码注释")
    for h in spec["headings"]:
        require(lines[h["line"] - 1] == "#" * h["level"] + " " + h["text"], "标题层级或行号错误")
    for item in spec["list"]:
        require(lines[item["line"] - 1] == "- " + item["text"], "列表行号错误")
    block = ["```" + code["language"], *code["text"].splitlines(), "```"]
    require(lines[start - 1:end] == block, "代码块位置或内容错误")
    p = spec["paragraph"]
    require(lines[p["line"] - 1] == p["text"], "末段行号错误")


def plaintext(path, spec):
    raw = path.read_bytes()
    require(raw.startswith(codecs.BOM_UTF8), "缺少 UTF-8 BOM")
    text = raw.decode(spec["encoding"])
    names = {"\r\n": "CRLF", "\n": "LF", "\r": "CR"}
    endings = [names[e] for e in re.findall(r"\r\n|\r|\n", text)]
    require(endings == spec["line_endings"], "混合换行符被改写")
    lines = text.splitlines()
    for p in spec["paragraphs"]:
        start, end = p["lines"]
        require(lines[start - 1:end] == p["text"].splitlines(), "段落或行号错误")
        require(start == 1 or lines[start - 2] == "", "缺少段落间空行")


def check_anchor(image, spec):
    """检查原图指定区域确实框住整行深色文字，不把像素判定当作 OCR 成绩。"""
    anchor = spec["anchor"]
    require(anchor["text"] in spec["text"], "定位文字未列入原文")
    box = anchor["bbox"]
    require(0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1, "定位框越界")
    corners = [round(v * dim) for v, dim in zip(box, image.size * 2)]
    dark = image.convert("L").point(lambda px: 255 if px < 120 else 0)
    window = [v + margin for v, margin in zip(corners, (-10, -10, 10, 10))]
    ink = dark.crop(window).getbbox()
    require(ink is not None, "定位框中没有文字")
    offsets = [v + window[i % 2] - corners[i] for i, v in enumerate(ink)]
    require(all(0 <= v <= 9 for v in offsets[:2] + [-x for x in offsets[2:]]), "定位框未贴合原文")


def pdf_page(page, spec):
    placements = []
    width, height = float(page.mediabox.width), float(page.mediabox.height)

    def locate(op, args, cm, tm):
        if op == b"Do":
            w, _, _, h, left, bottom = cm
            box = [left / width, 1 - (bottom + h) / height, (left + w) / width, 1 - bottom / height]
            placements.append([round(coord, 4) for coord in box])

    native = page.extract_text(visitor_operand_before=locate).splitlines()
    route = spec["route"]
    if route == "page_ocr":
        require(placements == [[0, 0, 1, 1]], "扫描图没有覆盖整页")
        require(native == ([spec["folio"]] if "folio" in spec else []), "扫描页文字层不符")
        if "anchor" in spec:
            check_anchor(page.images[0].image, spec)
    elif route == "region_ocr":
        start, end = spec["image"]["lines"]
        require(placements == [spec["image"]["bbox"]], "截图位置错误")
        require(native == spec["text"][:start - 1] + spec["text"][end:], "截图信息泄漏到原生文字层")
    elif route == "native":
        require(not placements and not len(page.images), "电子页意外包含图片")
        if "columns" in spec:
            interleaved = [s for row in zip(*spec["columns"], strict=True) for s in row]
            require(native == [spec["title"], *interleaved], "双栏交错文字流有误")
        elif "table" in spec:
            rows = spec["table"]
            cells = [s for row in rows for s in row if s]
            require(native == [spec["title"], *cells, spec["note"]], "表格内容与行列标注不符")
            total = Decimal(0)
            for _, qty, price, amount in rows[1:-1]:
                subtotal = Decimal(price.replace(",", "")) * int(qty)
                require(subtotal == Decimal(amount.replace(",", "")), "采购明细金额不符")
                total += subtotal
            require(total == Decimal(rows[-1][-1].replace(",", "")), "采购合计金额不符")
        else:
            require(native == spec["text"], "文字层内容与标注不符")
    else:
        raise ValueError(f"未知解析路径 {route}")


def pdf(path, spec):
    pages = PdfReader(path, strict=True).pages
    if "pages" in spec:
        require(len(pages) == len(spec["pages"]), "页数有误")
        for number, (page, meta) in enumerate(zip(pages, spec["pages"]), 1):
            require(number == meta["page"], "页序错误")
            pdf_page(page, meta)
    else:
        ids = spec["page_ids"]
        require(len(pages) == spec["page_count"] == len(ids) == len(set(ids)) == 100, "页数或编号有误")
        for number, (page, code) in enumerate(zip(pages, ids), 1):
            text = [s.format(page=number, id=code) for s in spec["page_text"]]
            require(page.extract_text().splitlines() == text, f"第 {number} 页编号或内容有误")


def word(path, spec):
    def text(elem):
        return "".join(t.text or "" for t in elem.findall(".//{*}t"))

    blocks = []
    with ZipFile(path) as doc:
        rels = ET.fromstring(doc.read("word/_rels/document.xml.rels"))
        targets = {r.attrib["Id"]: r.attrib["Target"] for r in rels}
        body = ET.fromstring(doc.read("word/document.xml")).find("{*}body")
        para = table = 0
        for node in body:
            kind = node.tag.split("}")[-1]
            if kind == "tbl":
                table += 1
                rows = [
                    [text(cell) for cell in row.findall("{*}tc")] for row in node.findall("{*}tr")
                ]
                blocks.append({"table": table, "type": "table", "rows": rows})
            elif kind == "p":
                para += 1
                style = node.find("{*}pPr/{*}pStyle")
                blip = node.find(".//{*}blip")
                if blip is not None:
                    ref = blip.attrib[IMAGE_REF]
                    with Image.open(io.BytesIO(doc.read("word/" + targets[ref]))) as shot:
                        require(shot.format == "PNG" and shot.size == (1200, 468), "截图不可用")
                        shot.verify()
                    require(not text(node), "截图文字不应出现在正文")
                    blocks.append({"paragraph": para, "type": "region_ocr"})
                elif style is not None and "Heading1" in style.attrib.values():
                    blocks.append(
                        {"paragraph": para, "type": "heading", "level": 1, "text": text(node)}
                    )
                else:
                    blocks.append({"paragraph": para, "type": "paragraph", "text": text(node)})
    expected = [dict(b) for b in spec["blocks"]]
    for block in expected:
        if block["type"] == "region_ocr":
            require(block.pop("text"), "缺少截图文字标注")
    require(blocks == expected, "段落、表格或嵌入截图顺序错误")


def picture(path, spec):
    with Image.open(path) as image:
        require(image.format == Image.registered_extensions()[path.suffix], "图片格式不符")
        require(list(image.size) == spec["size_px"], "图片像素尺寸错误")
        image.load()
        if "anchor" in spec:
            check_anchor(image, spec)
        else:
            require(all(t in "".join(spec["text"]) for t in spec["critical"]), "缺少复核关键值")
            require(spec["on_missing_line_or_unreliable_value"] == "needs_review", "缺少复核约束")


def batch(path, spec):
    failed = []
    for name, text in spec["files"].items():
        raw = (path / name).read_bytes()
        try:
            line = raw.decode("utf-8")
        except UnicodeDecodeError:
            require(text is None and b"\0" in raw, "损坏文件必须为含空字节的非法 UTF-8")
            failed.append(name)
        else:
            require(text is not None and line == text + "\n", f"批次原件内容错误 {name}")
    require(failed == spec["failed_files"] == ["08.txt"], "损坏文件有误")
    require(len(spec["files"]) - len(failed) == spec["completed_count"] == 19, "批次计数错误")
    require(spec["duplicate_imports_after_retry"] == 0, "重试去重断言缺失")


def validate(root=ROOT):
    cases = read_frozen(root)
    checks = [markdown, plaintext, pdf, pdf, pdf, pdf, pdf, word, picture, picture, pdf, batch]
    for i, (case, check) in enumerate(zip(cases, checks, strict=True), 1):
        require(case["milestone"] == ("M2" if i in (1, 2, 12) else "M5"), "接入阶段有误")
        try:
            check(root / case["path"], case["expect"])
        except ValueError as error:
            raise ValueError(f"{case['id']} · {error}") from error


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    try:
        validate()
    except (ValueError, TypeError, KeyError, IndexError, OSError) as error:
        sys.exit(f"解析样本校验失败，{error}")
    print("parse-v1 完整性通过，共 12 个场景、31 份原件。")
    print("仅检查冻结文件和结构标注，未运行应用解析器或 OCR，未产生业务成绩。")
