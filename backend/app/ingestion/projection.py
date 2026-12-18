"""把办公格式转为可寻址的文字和结构块。原图、行列、文字与原件摘要一起校验。"""

import json
import re
from dataclasses import asdict
from functools import lru_cache
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version

from ..text_index import Block
from .formats import DOCX, PARSER, PDF
from .model import IngestionError, Parsed


@lru_cache
def versions():
    def installed(n):
        try:
            return version(n)
        except PackageNotFoundError:
            return "missing"

    return {
        n: installed(n)
        for n in (
            "defusedxml",
            "pypdfium2",
            "Pillow",
            "rapidocr",
            "onnxruntime",
            "opencv-python-headless",
        )
    }


def fingerprint(build_id, content_hash, payload, *, page=0):
    # 将位置及阅读顺序也纳入摘要。相同内容的另一构建不能直接换入。
    source = [str(build_id), content_hash, PARSER, page, payload]
    data = json.dumps(
        source, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    )
    return sha256(data.encode()).hexdigest()


def valid_box(box):
    return (
        isinstance(box, (list, tuple))
        and len(box) == 4
        and all(type(v) in (float, int) for v in box)
        and 0 <= box[0] < box[2] <= 1
        and 0 <= box[1] < box[3] <= 1
    )


def _valid_part(part, media, n_pages):
    loc = part.locator
    if any(
        key in loc and (type(loc[key]) is not int or loc[key] < 1)
        for key in ("page", "table", "row", "paragraph", "figure", "column")
    ):
        return False
    if part.source not in ("native", "ocr") or (
        part.source == "ocr" and (part.confidence is None or not 0 <= part.confidence <= 1)
    ):
        return False
    if part.kind == "table_row":
        if not (loc.get("table") and loc.get("row") and part.cells):
            return False
        if media == PDF and (
            len(part.cells) != len(loc.get("cell_boxes", []))
            or not all(valid_box(b) for b in loc["cell_boxes"])
        ):
            return False
    if media == DOCX:
        return bool(loc.get("paragraph") or loc.get("table")) and (
            part.source == "native" or (loc.get("figure") and valid_box(loc.get("bbox")))
        )
    return 1 <= loc.get("page", 0) <= n_pages and valid_box(loc.get("bbox"))


def project(parsed: Parsed, media: str):
    """字符区间是解析文本中的 Unicode 码位范围。相邻块之间恰好一个换行符。"""
    if len(parsed.parts) > 50000 or sum(len(p.text) for p in parsed.parts) > 10 * 1024**2:
        raise IngestionError("解析正文超过处理上限，请拆分文档。")
    errors = list(parsed.review)
    n_pages = len(parsed.pages)
    if media != DOCX:
        if (
            not n_pages
            or [p["page"] for p in parsed.pages] != list(range(1, n_pages + 1))
            or parsed.metrics.get("page_count", n_pages) != n_pages
        ):
            errors.append("原件页数与解析记录不一致。")
        populated = {v.locator.get("page") for v in parsed.parts if v.text.strip()}
        for p in parsed.pages:
            if p["page"] not in populated and p["route"] != "blank":
                errors.append(f"第 {p['page']} 页缺少可定位的正文。")
    blocks = []
    entries = []
    titles = []
    head = {}
    start = 0
    line = 1
    for part in parsed.parts:
        if not part.text.strip() or "\x00" in part.text or "\ufffd" in part.text:
            errors.append("有空白或损坏的文字块。")
            continue
        if not _valid_part(part, media, n_pages):
            errors.append("存在缺失或无效的原文位置、表格或识别结果。")
            continue
        if part.kind == "heading":
            while titles and titles[-1][0] >= part.level:
                titles.pop()
            titles.append((part.level, part.text))
        entry = asdict(part)
        path = [t for _, t in titles]
        if part.kind == "table_row":
            # 表头只作为上下文索引，不拼进原句，也不生成伪造的重复行。
            key = (part.locator.get("page"), part.locator["table"])
            if part.locator["row"] == 1:
                head[key] = part
            elif key in head and len(head[key].cells) == len(part.cells):
                path.append(head[key].text)
                entry["locator"]["columns"] = list(head[key].cells)
        end = start + len(part.text)
        last = line + len(re.findall(r"\r\n?|\n", part.text))
        i = len(blocks) + 1
        blocks.append(
            Block(
                part.text,
                part.kind,
                line,
                last,
                start,
                end,
                tuple(path),
                part.level,
                "\n" if blocks else "",
                anchor=i,
            )
        )
        entries.append(
            dict(
                entry,
                ordinal=i,
                start_line=line,
                end_line=last,
                start_char=start,
                end_char=end,
                heading_path=path,
            )
        )
        start, line = end + 1, last + 1
    if not blocks:
        errors.append("没有可定位的正文。")
    metrics = {**parsed.metrics, "packages": versions(), "parser": PARSER}
    if parsed.pages:
        for field in ("native_ms", "layout_ms", "ocr_ms", "ocr_calls"):
            metrics.setdefault(field, round(sum(p.get(field, 0) for p in parsed.pages), 3))
    payload = {
        "blocks": entries,
        "pages": parsed.pages,
        "review": list(dict.fromkeys(errors)),
        "quality": "needs_review" if errors else "ok",
        "metrics": metrics,
    }
    if metrics.get("ocr_calls"):
        from .ocr import DETECT_SIDE

        metrics.update(
            ocr_model="RapidOCR-" + versions()["rapidocr"] + "/PP-OCRv6-small",
            det_limit_side=DETECT_SIDE,
        )
    return blocks, payload


def projected_text(payload):
    return "\n".join(p["text"] for p in payload["blocks"])


def origin(block):
    return {k: block[k] for k in ("locator", "source", "confidence")}


def parse_binary(raw, media, *, hybrid=True, layout=True, **kwargs):
    if media == DOCX:
        from .word import parse_docx

        return parse_docx(raw, hybrid=hybrid, layout=layout)
    if media == PDF:
        from .pdf import parse_pdf

        return parse_pdf(raw, hybrid=hybrid, layout=layout, **kwargs)
    from .ocr import parse_image

    return parse_image(raw, hybrid=hybrid, layout=layout)
