"""只读取 DOCX 正文及其内部图片。段落按 Word 的正文顺序计数，不把单元格算作段落。"""

import posixpath
import re
from contextlib import contextmanager
from io import BytesIO
from pathlib import PurePosixPath
from time import perf_counter
from urllib.parse import unquote
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile
from zlib import error as CompressionError

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException
from PIL import Image, ImageOps

from .model import IngestionError, Parsed, Part

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_BLIP = _A + "blip"
_IMAGE = "{urn:schemas-microsoft-com:vml}imagedata"
_TEXT = _W + "t"
_BREAK = {_W + "br": "\n", _W + "cr": "\n", _W + "tab": "\t", _W + "noBreakHyphen": "-"}
_HEAD = re.compile(r"(?:heading|标题)\s*([1-9])", re.IGNORECASE)
_MAX_XML = 12 * 1024**2
_MAX_PACKAGE = 64 * 1024**2
_MAX_IMAGE = 24_000_000


def _xml(package, name):
    if package.getinfo(name).file_size > _MAX_XML:
        raise IngestionError("Word 结构过大，请按章节拆分。")
    return ElementTree.fromstring(package.read(name), forbid_dtd=True)


def _visibility_guard(body, styles):
    """不把隐藏的文字、被裁去的像素当作正文。未实现 Word 排版时优先转复核。"""
    containers = [body]
    if styles is not None:
        containers.extend(styles.findall(_W + "docDefaults"))
        indexed = {s.get(_W + "styleId"): s for s in styles.findall(_W + "style")}
        used = {
            n.get(_W + "val")
            for n in body.iter()
            if n.tag in (_W + "pStyle", _W + "rStyle", _W + "tblStyle")
        }
        used.update(k for k, v in indexed.items() if v.get(_W + "default") in ("1", "true", "on"))
        while used:
            style = indexed.pop(used.pop(), None)
            if style is None:
                continue
            containers.append(style)
            base = style.find(_W + "basedOn")
            if base is not None:
                used.add(base.get(_W + "val"))
    for owner in containers:
        for node in owner.iter():
            if node.tag in (_W + "vanish", _W + "webHidden", _W + "specVanish") and (
                node.get(_W + "val", "1").lower() not in ("false", "0", "off")
            ):
                raise IngestionError("Word 含隐藏文字，请清除隐藏内容并另存后复核。")
            if node.tag == _W + "rPr":
                color = node.find(_W + "color")
                highlight = node.find(_W + "highlight")
                shade = node.find(_W + "shd")
                ink = color.get(_W + "val", "auto").lower() if color is not None else "auto"
                mark = highlight.get(_W + "val") if highlight is not None else None
                bg = shade.get(_W + "fill", "").lower() if shade is not None else ""
                if (
                    (mark == "black" and ink in ("auto", "000000"))
                    or (
                        ink == "ffffff"
                        and mark in (None, "none", "white")
                        and bg in ("", "auto", "ffffff")
                    )
                    or (ink == bg and ink not in ("auto", ""))
                ):
                    raise IngestionError("Word 文字与背景可能重合或被遮挡，请核对后另存。")
            if (
                node.tag == _A + "srcRect"
                and any(node.get(d, "0") not in ("0", "0%") for d in "ltrb")
            ) or (node.tag == _IMAGE and any(k.lower().startswith("crop") for k in node.attrib)):
                raise IngestionError("Word 含裁剪图片，请移除被裁剪的区域后重新上传。")


@contextmanager
def _open(raw):
    try:
        with ZipFile(BytesIO(raw)) as package:
            entries = package.infolist()
            if (
                len(entries) > 2048
                or len(set(package.namelist())) != len(entries)
                or sum(i.file_size for i in entries) > _MAX_PACKAGE
            ):
                raise IngestionError("Word 压缩包过大或包含重复项，请另存为标准 DOCX。")
            for item in entries:
                name = item.filename
                if (
                    name.startswith("/")
                    or "\\" in name
                    or ".." in PurePosixPath(name).parts
                    or item.flag_bits & 1
                    or item.compress_type not in (0, 8)
                    or name.lower().endswith(("vbaproject.bin", "vbadata.xml"))
                ):
                    raise IngestionError("无法读取加密、含宏或结构异常的 Word 文件。")
            types = _xml(package, "[Content_Types].xml")
            if not any(
                t.get("PartName") == "/word/document.xml"
                and t.get("ContentType")
                == "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
                for t in types
            ):
                raise IngestionError("请另存为不含宏的标准 DOCX 文件。")
            body = _xml(package, "word/document.xml").find(_W + "body")
            if body is None:
                raise IngestionError("未找到 Word 正文。")
            styles = (
                _xml(package, "word/styles.xml")
                if "word/styles.xml" in package.namelist()
                else None
            )
            _visibility_guard(body, styles)
            targets = {}
            rel_name = "word/_rels/document.xml.rels"
            if rel_name in package.namelist():
                for rel in _xml(package, rel_name):
                    if (
                        not rel.get("Type", "").endswith("/image")
                        or rel.get("TargetMode", "Internal") != "Internal"
                    ):
                        continue
                    path = posixpath.normpath(
                        posixpath.join("word", unquote(rel.get("Target", "")))
                    ).lstrip("/")
                    if path.startswith("word/media/") and path in package.namelist():
                        targets[rel.get("Id")] = path
            yield package, body, targets, styles
    except (
        BadZipFile,
        CompressionError,
        KeyError,
        RuntimeError,
        DefusedXmlException,
        ParseError,
        LookupError,
        OSError,
        EOFError,
        OverflowError,
    ) as exc:
        raise IngestionError("Word 原件损坏或结构不受支持，请检查后另存为 DOCX。") from exc


def _image(package, targets, node):
    ref = node.get(_R + "embed") or node.get(_R + "id")
    if not ref or ref not in targets:
        raise IngestionError("内嵌图片缺失或指向外部链接，请改为插入本地图片。")
    try:
        with Image.open(BytesIO(package.read(targets[ref])), formats=("PNG", "JPEG")) as img:
            if img.width * img.height > _MAX_IMAGE or getattr(img, "n_frames", 1) != 1:
                raise IngestionError("内嵌图片过大或包含多帧。")
            oriented = ImageOps.exif_transpose(img)
            if "A" in oriented.getbands() or "transparency" in oriented.info:
                rgba = oriented.convert("RGBA")
                white = Image.new("RGB", rgba.size, "white")
                white.paste(rgba, mask=rgba.getchannel("A"))
                return white
            return oriented.convert("RGB")
    except (Image.DecompressionBombError, OSError, ValueError) as exc:
        raise IngestionError("内嵌图片不可读，请替换为清晰的 PNG 或 JPG。") from exc


def _level(p, styles):
    style = p.find(f"{_W}pPr/{_W}pStyle")
    name = style.get(_W + "val", "") if style is not None else ""
    outline = p.find(f"{_W}pPr/{_W}outlineLvl")
    if outline is not None and outline.get(_W + "val", "") in list("012345678"):
        return int(outline.get(_W + "val")) + 1
    name = styles.get(name, name)
    if name.casefold() in ("title", "标题"):
        return 1
    title = _HEAD.fullmatch(name)
    return int(title[1]) if title else 0


def _content(p):
    """保留超链接的可见文字及一段内图文的穿插顺序，绝不跟随链接。"""
    pending = []
    for child in p.iter():
        if child.tag == _TEXT:
            pending.append(child.text or "")
        elif child.tag in _BREAK:
            pending.append(_BREAK[child.tag])
        elif child.tag in (_BLIP, _IMAGE):
            if value := "".join(pending).strip():
                yield value
            pending.clear()
            yield child
    if value := "".join(pending).strip():
        yield value


def _table(table, number, result):
    for index, row in enumerate(table.findall(_W + "tr"), 1):
        cells = []
        for cell in row.findall(_W + "tc"):
            if (
                cell.find(f"{_W}tcPr/{_W}gridSpan") is not None
                or cell.find(f"{_W}tcPr/{_W}vMerge") is not None
                or cell.find(f"{_W}tcPr/{_W}hMerge") is not None
                or cell.find(_W + "tbl") is not None
            ):
                result.review.append(f"表 {number} 含合并或嵌套单元格，请复核行列关系。")
            content = [v for p in cell.findall(_W + "p") for v in _content(p)]
            if any(not isinstance(v, str) for v in content):
                result.review.append(f"表 {number} 第 {index} 行含嵌入图片，需核对单元格。")
            cells.append(" ".join(v.replace("\n", " ") for v in content if isinstance(v, str)))
        if cells and any(cells):
            result.parts.append(
                Part(" | ".join(cells), "table_row", {"table": number, "row": index}, cells=cells)
            )
        elif cells:
            result.review.append(f"表 {number} 第 {index} 行为空，请核对表格。")


def _picture(pkg, targets, node, paragraph, result, hybrid):
    figures = result.metrics["figures"]
    number = len(figures) + 1
    if number > 128:
        raise IngestionError("内嵌图片过多，请将 Word 文件拆分后上传。")
    loc = {"paragraph": paragraph, "figure": number}
    detail = {**loc, "route": "skip", "ocr_calls": 0, "ocr_ms": 0.0}
    figures.append(detail)
    if not hybrid:
        detail["reason"] = "本轮仅提取原生文字"
        return
    try:
        image = _image(pkg, targets, node)
        with image:
            width, height = image.size
            detail["size_px"] = list(image.size)
            if max(width, height) <= 80 or min(width, height) < 10:
                detail["reason"] = "小图标或装饰线"
                return
            from .ocr import recognize

            detail.update(route="region_ocr", ocr_calls=1, reason="正文内嵌图片")
            found = recognize(image)
        detail.update(ocr_ms=found.elapsed_ms, angle=found.angle)
        for line in found.lines:
            result.parts.append(
                Part(line.text, "ocr", {**loc, "bbox": line.bbox}, "ocr", line.confidence)
            )
        if found.review or not found.lines:
            result.review.extend(
                f"第 {paragraph} 段图片：{s}" for s in found.review or ["未识别出可靠正文。"]
            )
    except IngestionError as exc:
        detail["reason"] = str(exc)
        result.review.append(f"第 {paragraph} 段图片：{exc}")


def parse_docx(raw: bytes, *, hybrid: bool = True, layout: bool = True) -> Parsed:
    start = perf_counter()
    result = Parsed(metrics={"figures": []})
    with _open(raw) as (package, body, targets, definitions):
        styles = {}
        if definitions is not None:
            for style in definitions.findall(_W + "style"):
                name = style.find(_W + "name")
                if name is not None:
                    styles[style.get(_W + "styleId")] = name.get(_W + "val", "")
        paragraph = table = 0
        if any(
            n.tag
            in {
                _W + "del",
                _W + "ins",
                _W + "txbxContent",
                _W + "altChunk",
                _W + "sdt",
                _W + "object",
            }
            for n in body.iter()
        ):
            result.review.append("正文含修订、控件或嵌入对象，请确认可见内容。")
        for node in body:
            if node.tag == _W + "tbl":
                table += 1
                _table(node, table, result)
            elif node.tag == _W + "p":
                paragraph += 1
                level = _level(node, styles)
                numbered = node.find(f"{_W}pPr/{_W}numPr") is not None
                kind = "heading" if level else "list_item" if numbered else "paragraph"
                for value in _content(node):
                    if isinstance(value, str):
                        result.parts.append(
                            Part(value, kind, {"paragraph": paragraph}, level=level)
                        )
                    else:
                        _picture(package, targets, value, paragraph, result, hybrid)
            elif node.tag not in (_W + "sectPr", _W + "bookmarkStart", _W + "bookmarkEnd"):
                result.review.append("Word 正文含未覆盖的结构，请核对原件。")
        if len(result.metrics["figures"]) != sum(n.tag in (_BLIP, _IMAGE) for n in body.iter()):
            result.review.append("有未定位的图片，请核对原件。")
    figures = result.metrics["figures"]
    total = (perf_counter() - start) * 1000
    ocr = sum(f["ocr_ms"] for f in figures)
    result.metrics.update(
        paragraphs=paragraph,
        tables=table,
        elapsed_ms=round(total, 3),
        ocr_ms=round(ocr, 3),
        ocr_calls=sum(f["ocr_calls"] for f in figures),
        native_ms=round(max(0, total - ocr), 3),
        layout_ms=0.0,
    )
    result.review = list(dict.fromkeys(result.review))
    return result


def render_figure(raw: bytes, page: int) -> bytes:
    with _open(raw) as (package, body, targets, _):
        for index, node in enumerate(
            (n for p in body if p.tag == _W + "p" for n in p.iter() if n.tag in (_BLIP, _IMAGE)), 1
        ):
            if index == page:
                with _image(package, targets, node) as img:
                    buf = BytesIO()
                    img.save(buf, format="PNG")
                    return buf.getvalue()
    raise IngestionError("该 Word 版本中找不到这张图片。")
