"""逐页处理 PDF。PDFium 调用由进程内同一把锁串行化，OCR 和检查点在锁外执行。"""

import ctypes
import itertools
import math
import re
import threading
from collections.abc import Callable
from contextlib import closing, contextmanager
from io import BytesIO
from statistics import median
from time import perf_counter

import pypdfium2 as pdfium
from PIL import ImageChops, ImageDraw, ImageFilter
from pypdf import PdfReader
from pypdf.errors import PyPdfError
from pypdf.generic import IndirectObject

from ..config import MAX_ITEM
from .model import IngestionError, Parsed, Part, Recognition

_LOCK = threading.RLock()
_MAX_PAGES = 500
_MAX_PIXELS = 8_000_000
_MAX_IMAGE_PIXELS = 24_000_000
_MAX_CHARS = 100_000
_MAX_OBJECTS = 15_000
_MAX_REGIONS = 16
_BAD = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffd\ue000-\uf8ff]")
_FOLIO = re.compile(r"(?:第\s*)?\d+\s*(?:页|/\s*\d+)?")
_UNSAFE = {"/JS", "/JavaScript", "/AA", "/EmbeddedFiles", "/XFA", "/RichMediaContent"}
_ACTIONS = {"/Launch", "/JavaScript", "/ImportData", "/SubmitForm", "/GoToE", "/GoToR"}


def _ms(start):
    return round((perf_counter() - start) * 1000, 3)


def _guard(condition, message="PDF 结构损坏，请重新导出。"):
    if not condition:
        raise IngestionError(message)


@contextmanager
def _safe_pdf():
    """不回显第三方报错、文件名或原文。仅包住读取操作，不捕获调用方异常。"""
    try:
        yield
    except IngestionError:
        raise
    except (
        PyPdfError,
        RuntimeError,
        OSError,
        ValueError,
        ArithmeticError,
        TypeError,
        LookupError,
        AttributeError,
        AssertionError,
    ):
        raise IngestionError("无法读取 PDF，请检查文件是否损坏或加密。") from None


def _preflight(raw):
    """只检查结构和输入上限。未解密、未执行动作，不从元数据提取业务字段。"""
    _guard(isinstance(raw, bytes) and 0 < len(raw) <= MAX_ITEM, "PDF 文件为空或过大。")
    _guard(raw.startswith(b"%PDF-") and raw.rstrip().endswith(b"%%EOF"))
    with PdfReader(BytesIO(raw), strict=True) as reader:
        _guard(not reader.is_encrypted, "不支持加密 PDF，请先在本机解密。")
        root = reader.trailer["/Root"]
        count = int(root["/Pages"]["/Count"])
        _guard(0 < count <= _MAX_PAGES, f"PDF 页数必须在 1 至 {_MAX_PAGES} 之间。")
        queue, seen = [root], set()
        visited = 0
        while queue:
            visited += 1
            _guard(visited <= 250_000 and len(queue) < 250_000, "PDF 结构过于复杂，请拆分。")
            value = queue.pop()
            if isinstance(value, IndirectObject):
                key = (value.idnum, value.generation)
                if key in seen:
                    continue
                seen.add(key)
                value = value.get_object()
            if isinstance(value, dict):
                _guard(
                    not _UNSAFE.intersection(value)
                    and str(value.get("/S")) not in _ACTIONS
                    and str(value.get("/Type")) != "/EmbeddedFile"
                    and str(value.get("/Subtype")) not in {"/RichMedia", "/FileAttachment"},
                    "不支持含脚本、活动内容或嵌入附件的 PDF。",
                )
                if value.get("/Subtype") == "/Image":
                    _image_size(int(value["/Width"]), int(value["/Height"]))
                queue.extend(value.values())
            elif isinstance(value, list):
                queue.extend(value)
        _guard(len(reader.pages) == count)
    return count


def _image_size(w, h):
    _guard(
        0 < w <= 12000 and 0 < h <= 12000 and w * h <= _MAX_IMAGE_PIXELS,
        "PDF 内嵌图片过大或尺寸无效，请缩小后重新上传。",
    )


@contextmanager
def _open(raw):
    with _safe_pdf():
        count = _preflight(raw)
    with _LOCK, _safe_pdf():
        document = pdfium.PdfDocument(raw)
    try:
        with _LOCK, _safe_pdf():
            _guard(len(document) == count and not document.count_attachments())
        yield document, count
    finally:
        with _LOCK:
            document.close()


def _canvas(page):
    left, bottom, right, top = page.get_bbox()
    width, height = right - left, top - bottom
    _guard(
        0 < width <= 14400 and 0 < height <= 14400 and math.isfinite(left + bottom),
        "PDF 页面尺寸无效，请调整纸张大小。",
    )
    return left, top, width, height


def _bitmap(bitmap):
    # to_pil 可能共享 PDFium 的缓存。convert 产生独立 PIL 副本，之后才能释放原缓存。
    try:
        with bitmap.to_pil() as image:
            return image.convert("RGB")
    finally:
        bitmap.warn_on_close = False
        bitmap.close()


def _render(page, *, unrotate=False, max_side=3200):
    _, _, w, h = _canvas(page)
    scale = min(2, max_side / max(w, h), math.sqrt((_MAX_PIXELS - 10000) / (w * h)))
    rotation = (-page.get_rotation()) % 360 if unrotate else 0
    return _bitmap(page.render(scale=scale, rotation=rotation, may_draw_forms=False))


def render_page(raw: bytes, page: int) -> bytes:
    """页码从 1 开始。仅渲染所需页，预览与返回的定位框均使用显示方向。"""
    with _open(raw) as (document, count):
        _guard(type(page) is int and 1 <= page <= count, "PDF 页码超出范围。")
        with _LOCK, _safe_pdf(), closing(document[page - 1]) as current:
            image = _render(current)
    with image, BytesIO() as buffer:
        image.save(buffer, "PNG")
        return buffer.getvalue()


def _bounds(obj, canvas):
    # page object 的坐标相对所在的 Form XObject。逐层还原后再裁至可见 CropBox。
    matrix = pdfium.PdfMatrix()
    parent = obj.container
    while parent is not None:
        matrix = matrix.multiply(parent.get_matrix())
        parent = parent.container
    x, y, w, h = canvas
    left, bottom, right, top = matrix.on_rect(*obj.get_bounds())
    box = [(left - x) / w, (y - top) / h, (right - x) / w, (y - bottom) / h]
    _guard(all(math.isfinite(v) for v in box))
    return box


def _rotate(box, degrees):
    left, top, right, bottom = box
    for _ in range(degrees // 90):
        left, top, right, bottom = 1 - bottom, left, 1 - top, right
    return [left, top, right, bottom]


def _area(box):
    return max(0, box[2] - box[0]) * max(0, box[3] - box[1])


def _intersection(a, b):
    return _area([max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])])


def _union(boxes):
    return [f(b[i] for b in boxes) for i, f in enumerate((min, min, max, max))]


def _box(part):
    return part.locator["bbox"]


def _center(box):
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def _inside(region, box):
    x, y = _center(box)
    return region[0] <= x <= region[2] and region[1] <= y <= region[3]


def _same(text):
    return "".join(text.split()).casefold()


def _pixels(box, image):
    return (
        math.floor(box[0] * image.width),
        math.floor(box[1] * image.height),
        math.ceil(box[2] * image.width),
        math.ceil(box[3] * image.height),
    )


def _needs_pixel_check(obj):
    # 没有背景色和遮挡时，常规深色填充的电子文字无需先渲染页面。
    raw = pdfium.raw
    if (
        obj.container is not None
        or raw.FPDFTextObj_GetTextRenderMode(obj) != raw.FPDF_TEXTRENDERMODE_FILL
    ):
        return True
    rgba = [ctypes.c_uint() for _ in range(4)]
    if not raw.FPDFPageObj_GetFillColor(obj, *rgba):
        return True
    return min(c.value for c in rgba[:3]) > 225 or rgba[-1].value < 225


def _overpaint(order, box, paints):
    for z, b in paints:
        if z > order and _intersection(b, box):
            yield [max(box[0], b[0]), max(box[1], b[1]), min(box[2], b[2]), min(box[3], b[3])]


def _visible(page, entries, paints):
    """对有风险的文字层比较显示页与临时关闭文字后的像素，不把文字对象等同于可见证据。"""
    if not entries:
        return []
    if not paints and not any(_needs_pixel_check(obj) for _, obj, _ in entries):
        return [p for _, _, p in entries]
    _guard(len(entries) * len(paints) <= 5_000_000, "PDF 图层过于复杂，请拆分。")
    active = pdfium.raw.FPDFPageObj_SetIsActive
    # 此处操作的仅为锁内这次打开的页对象，原件不改写，离开前恢复显示状态。
    with _render(page, unrotate=True, max_side=1500) as before:
        try:
            for _, obj, _ in entries:
                _guard(active(obj, False))
            with _render(page, unrotate=True, max_side=1500) as background:
                delta = ImageChops.difference(before, background).convert("L")
        finally:
            for _, obj, _ in entries:
                _guard(active(obj, True))
    visible = []
    with delta:
        for order, _, part in entries:
            box = _box(part)
            if delta.crop(_pixels(box, delta)).getextrema()[1] < 8:
                continue
            # 后绘制的色块可能只遮住一行中的金额，此时整条证据都不可发布。
            masks = (
                hit
                for hit in _overpaint(order, box, paints)
                if hit[3] - hit[1] > 0.55 * (box[3] - box[1])
                and hit[2] - hit[0] > 0.4 * (box[2] - box[0]) / len(part.text)
            )
            if any(delta.crop(_pixels(hit, delta)).getextrema()[1] < 8 for hit in masks):
                continue
            visible.append(part)
    return visible


def _native(page, number):
    canvas = _canvas(page)
    entries, images, paths, paints = [], [], [], []
    raw = pdfium.raw
    bad = False
    with closing(page.get_textpage()) as layer:
        _guard(0 <= layer.count_chars() <= _MAX_CHARS, "PDF 单页文字过多，请拆分。")
        for i, obj in enumerate(page.get_objects(textpage=layer, max_depth=16), 1):
            _guard(i <= _MAX_OBJECTS and obj.level < 15, "PDF 单页对象过多或嵌套过深，请拆分。")
            whole = _bounds(obj, canvas)
            box = [min(1.0, max(0.0, v)) for v in whole]
            if not _area(box):
                continue
            clipped = any(abs(a - b) > 0.0001 for a, b in zip(whole, box, strict=True))
            clipped = clipped or raw.FPDFClipPath_CountPaths(raw.FPDFPageObj_GetClipPath(obj)) > 0
            if obj.type == pdfium.raw.FPDF_PAGEOBJ_TEXT:
                text = obj.extract().strip()
                mode = raw.FPDFTextObj_GetTextRenderMode(obj)
                if (
                    clipped
                    or _BAD.search(text)
                    or mode
                    in (
                        raw.FPDF_TEXTRENDERMODE_INVISIBLE,
                        raw.FPDF_TEXTRENDERMODE_CLIP,
                        raw.FPDF_TEXTRENDERMODE_UNKNOWN,
                    )
                ):
                    bad = True
                elif text:
                    entries.append((i, obj, Part(text, "paragraph", {"page": number, "bbox": box})))
            elif obj.type == pdfium.raw.FPDF_PAGEOBJ_IMAGE:
                _image_size(*obj.get_px_size())
                # 裁切后直接解码嵌入图会读到预览之外的文字。改用可见页上的裁片。
                masked = clipped or raw.FPDFPageObj_HasTransparency(obj)
                images.append((i, box, None if masked else obj))
                paints.append((i, box))
            elif obj.type == pdfium.raw.FPDF_PAGEOBJ_PATH:
                paths.append(box)
                fill, stroke = ctypes.c_int(), ctypes.c_int()
                if (
                    not raw.FPDFPath_GetDrawMode(obj, fill, stroke)
                    or fill.value != raw.FPDF_FILLMODE_NONE
                ):
                    paints.append((i, box))
    parts = _visible(page, entries, paints)
    # 上层图形覆盖区域之后不能再把原始像素直接交给 OCR。
    visible_images = [
        (box, None if any(_overpaint(i, box, paints)) else obj) for i, box, obj in images
    ]
    return parts, visible_images, paths, bad or len(parts) != len(entries)


def _body(part):
    _left, top, _right, bottom = _box(part)
    if (top > 0.88 or bottom < 0.09) and _FOLIO.fullmatch(part.text):
        return False
    return not re.fullmatch(
        r"(?:机密|保密|内部(?:资料|使用)?|水印|草稿|DRAFT|CONFIDENTIAL)", part.text, re.IGNORECASE
    )


def _covered(region, body):
    # 一处页码、标题或水印不能证明扫描正文已覆盖。至少两行有足够正文的同区文字。
    lines = [p for p in body if _inside(region, _box(p))]
    return (
        len({round(_center(_box(p))[1], 2) for p in lines}) >= 2
        and sum(len(_same(p.text)) for p in lines) >= 12
    )


def _residual(page, parts):
    """抹去已有文字框内的轮廓，检查其余区域是否仍有成片笔画。"""
    with _render(page, unrotate=True, max_side=1200) as image:
        edges = image.convert("L").filter(ImageFilter.FIND_EDGES)
    draw = ImageDraw.Draw(edges)
    draw.rectangle((0, 0, edges.width - 1, edges.height - 1), outline=0, width=3)
    for part in parts:
        left, top, right, bottom = _pixels(_box(part), edges)
        pad = max(3, round((bottom - top) * 0.35))
        draw.rectangle((left - pad, top - pad, right + pad, bottom + pad), fill=0)
    return edges


def _plan(page, parts, images, paths, bad):
    body = [p for p in parts if _body(p)]
    missing = []
    edges = None
    for box, obj in sorted(images, key=lambda item: -_area(item[0])):
        if _area(box) < 0.008 or obj is not None and min(obj.get_px_size()) < 20:
            continue
        if _covered(box, body):
            if edges is None:
                edges = _residual(page, parts)
            region = edges.crop(_pixels(box, edges))
            if sum(region.histogram()[64:]) < max(24, region.width * region.height * 0.00008):
                continue
        if any(_intersection(old, box) > 0.96 * _area(box) for old, _ in missing):
            continue
        missing.append((box, obj))
    if bad and not body or not body and not images and len(paths) > 25:
        return "page_ocr", [([0, 0, 1, 1], None)], "正文无可靠文字层"
    if missing and not body and sum(_area(box) for box, _ in missing) > 0.60:
        if len(missing) > 1:
            missing = [([0, 0, 1, 1], None)]
        return "page_ocr", missing, "扫描正文缺少对应文字层"
    if missing:
        return "region_ocr", missing, "仅图片区域缺少对应文字"
    if parts:
        return "native", [], "已有可用文字层"
    return "blank", [], "无可见正文"


def _pictures(page, regions):
    """优先复用像素，旋转、镜像或嵌套时改用所见页面裁片。每页控制总解码量。"""
    _guard(len(regions) <= _MAX_REGIONS, "PDF 单页待识别区域过多，请拆分。")
    pixels = 0
    rendered = None
    pictures = []
    try:
        for box, obj in regions:
            matrix = obj.get_matrix() if obj else None
            if (
                matrix
                and obj.container is None
                and not matrix.b
                and not matrix.c
                and matrix.a > 0
                and matrix.d > 0
            ):
                w, h = obj.get_px_size()
                pixels += w * h
                _guard(pixels <= _MAX_IMAGE_PIXELS, "PDF 单页图片总像素过多，请拆分。")
                image = _bitmap(obj.get_bitmap())
            else:
                if rendered is None:
                    rendered = _render(page, unrotate=True)
                rect = [round(v * rendered.size[i % 2]) for i, v in enumerate(box)]
                pixels += (rect[2] - rect[0]) * (rect[3] - rect[1])
                _guard(pixels <= _MAX_IMAGE_PIXELS, "PDF 单页图片总像素过多，请拆分。")
                image = rendered.crop(rect)
            if all(lo == hi for lo, hi in image.getextrema()):
                image.close()
                continue
            pictures.append((box, image))
        return pictures
    except Exception:
        for _, image in pictures:
            image.close()
        raise
    finally:
        if rendered is not None:
            rendered.close()


def _bands(items, box_of):
    """按垂直重叠归同行，同行从左到右。不能用完全相同的 y 值比较不同字号。"""
    rows = []
    anchor = None
    for item in sorted(items, key=lambda p: _center(box_of(p))[1]):
        box = box_of(item)
        if anchor is not None:
            overlap = min(box[3], anchor[3]) - max(box[1], anchor[1])
            height = box[3] - box[1]
            if overlap > 0.42 * min(height, anchor[3] - anchor[1]):
                rows[-1].append(item)
                # 先遇到高位引号时，让同一行的完整字框接替它，再判断低位逗号和句号。
                if height > anchor[3] - anchor[1]:
                    anchor = box
                continue
        rows.append([item])
        anchor = box
    for row in rows:
        row.sort(key=lambda p: box_of(p)[0])
    return rows


def _ruled_grids(paths):
    """整行、整列底色常与网格线并存。先独立查找端点吻合的横线与竖线。"""
    spans = {}
    horizontal = []
    for box in paths:
        width, height = box[2] - box[0], box[3] - box[1]
        if width < 0.009 and height > 0.04:
            span = (round(box[1], 3), round(box[3], 3))
            spans.setdefault(span, set()).add(_center(box)[0])
        elif height < 0.006 and width > 0.06:
            horizontal.append(box)
    for (top, bottom), positions in spans.items():
        if not 3 <= len(positions) <= 65:
            continue
        xs = sorted(positions)
        ys = sorted(
            {
                _center(h)[1]
                for h in horizontal
                if top - 0.001 <= _center(h)[1] <= bottom + 0.001
                and abs(h[0] - xs[0]) < 0.006
                and abs(h[2] - xs[-1]) < 0.006
            }
        )
        if (
            len(ys) >= 3
            and len(xs) * len(ys) <= 5000
            and abs(ys[0] - top) < 0.006
            and abs(ys[-1] - bottom) < 0.006
        ):
            yield [
                [[x, y, right, lower] for x, right in itertools.pairwise(xs)]
                for y, lower in itertools.pairwise(ys)
            ]


def _grids(paths):
    yield from _ruled_grids(paths)
    # 另一类 PDF 以独立矩形绘制每个单元格。
    rects = [b for b in paths if b[2] - b[0] > 0.018 and b[3] - b[1] > 0.006]
    grid = []
    for row in _bands(rects, lambda b: b):
        contiguous = len(row) >= 2 and all(
            abs(a[2] - b[0]) < 0.016 for a, b in itertools.pairwise(row)
        )
        if grid:
            last = grid[-1]
            if (
                not contiguous
                or len(row) != len(last)
                or abs(row[0][1] - last[0][3]) > 0.016
                or any(abs(a[0] - b[0]) > 0.012 for a, b in zip(row, last))
            ):
                if len(grid) > 1:
                    yield grid
                grid = []
        if contiguous:
            grid.append(row)
    if len(grid) > 1:
        yield grid


def _tables(parts, paths, number, review):
    remaining = parts
    rows = []
    for table, grid in enumerate(_grids(paths), 1):
        extent = _union([r[0] for r in grid] + [r[-1] for r in grid])
        contents = [p for p in remaining if _inside(extent, _box(p))]
        if not contents:
            continue
        _guard(len(contents) * len(grid) * len(grid[0]) <= 5_000_000, "PDF 表格过于复杂，请拆分。")
        consumed = set()
        for row, boxes in enumerate(grid, 1):
            cells, items = [], []
            for box in boxes:
                entries = [p for p in contents if _inside(box, _box(p)) and id(p) not in consumed]
                for p in entries:
                    if _intersection(box, _box(p)) < 0.75 * _area(_box(p)):
                        review.append(f"第 {number} 页表格文字跨格，请核对。")
                    consumed.add(id(p))
                cells.append(" ".join(p.text for band in _bands(entries, _box) for p in band))
                items.extend(entries)
            if not items:
                review.append(f"第 {number} 页表格存在未识别行，请核对。")
                continue
            locator = {
                "page": number,
                "bbox": _union(boxes),
                "table": table,
                "row": row,
                "cell_boxes": boxes,
            }
            scores = [p.confidence for p in items if p.source == "ocr"]
            rows.append(
                Part(
                    " | ".join(cells),
                    "table_row",
                    locator,
                    "ocr" if scores else "native",
                    min(scores) if scores else None,
                    cells=cells,
                )
            )
        remaining = [p for p in remaining if id(p) not in consumed]
    return remaining + rows, bool(rows)


def _paired(row):
    if len(row) != 2 or any(p.kind == "table_row" for p in row):
        return False
    left, right = map(_box, row)
    return left[0] < 0.45 and right[0] > 0.35 and right[0] - left[2] > 0.035


def _columns(rows):
    ordered = []
    changed = False
    i = 0
    while i < len(rows):
        stop = i + 1
        if _paired(rows[i]):
            while (
                stop < len(rows)
                and _paired(rows[stop])
                and all(abs(_box(a)[0] - _box(b)[0]) < 0.045 for a, b in zip(rows[i], rows[stop]))
            ):
                stop += 1
        if stop - i >= 2:
            changed = True
            for col in (0, 1):
                for row in rows[i:stop]:
                    part = row[col]
                    part.locator["column"] = col + 1
                    ordered.append(part)
        else:
            ordered.extend(rows[i])
        i = stop
    return ordered, changed


def _layout(parts, paths, number, review):
    parts, table = _tables(parts, paths, number, review)
    bands = _bands(parts, _box)
    for row in bands:
        # 同一行中的字体、字重变化常拆成多个对象。留足栏间空隙，避免串列。
        i = 1
        while i < len(row):
            prev, part = row[i - 1 : i + 1]
            a, b = _box(prev), _box(part)
            gap = b[0] - a[2]
            if (
                prev.source == part.source == "native"
                and prev.kind == part.kind == "paragraph"
                and -0.004 <= gap <= 0.012
            ):
                prev.text += (" " if gap > 0.003 else "") + part.text
                prev.locator["bbox"] = _union([a, b])
                row.pop(i)
            else:
                i += 1
    # 仅凭等距文本不足以恢复空格。连续多行至少三列对齐时，缺网格则让用户复核。
    for a, b in itertools.pairwise(bands):
        if (
            _paired(a)
            and _paired(b)
            and all(_box(p)[0] - _box(q)[0] > 0.06 for p, q in zip(a, b, strict=True))
        ):
            # 居中的字段名突然切换到齐左排列时可能是无框表，不能按双栏把上下行拆散。
            review.append(f"第 {number} 页疑似无框表格，暂保留各行顺序，请核对字段关系。")
            return [p for band in bands for p in band], table
        if (
            len(a) == len(b) >= 3
            and all(p.kind == "ocr" for p in a + b)
            and all(
                abs(_center(_box(p))[0] - _center(_box(q))[0]) < 0.045
                for p, q in zip(a, b, strict=True)
            )
        ):
            review.append(f"第 {number} 页疑似表格，未能可靠定位单元格，请核对。")
            break
    ordered, columns = _columns(bands)
    return ordered, table or columns


def _recognize(image) -> Recognition:
    from .ocr import recognize

    return recognize(image)


def _subbox(region, local):
    x, y, right, bottom = region
    a, b, c, d = local
    return [x + a * (right - x), y + b * (bottom - y), x + c * (right - x), y + d * (bottom - y)]


def _raster_cells(region, image):
    """网格由扫描像素单独检测，空格不依赖 OCR 文字。只在识别后的图片上运行。"""
    import cv2
    import numpy as np

    with image.convert("L") as thumbnail:
        thumbnail.thumbnail((1500, 1500))
        # 用局部边缘找浅色线框与深底表头的边界，避免整页阈值把表头识别成一个实心块。
        gray = np.asarray(thumbnail)
        edges = cv2.Canny(gray, 25, 65)
        _, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    # 粗黑线条的交点有时没有边缘，补试二值轮廓。按完整闭合网格择优，不重复识别文字。
    candidates = []
    for mask, dilate in ((edges, True), (ink, False)):
        grids = list(_grids(list(_cells(mask, dilate))))
        candidates.append([box for grid in grids for row in grid for box in row])
    for box in max(candidates, key=len):
        yield _subbox(region, box)


def _cells(ink, dilate):
    import cv2
    import numpy as np

    height, width = ink.shape
    horizontal = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((1, max(25, width // 25)), np.uint8))
    vertical = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((max(25, height // 40), 1), np.uint8))
    grid = horizontal | vertical
    if dilate:
        grid = cv2.dilate(grid, np.ones((3, 3), np.uint8))
    boundaries, hierarchy = cv2.findContours(grid, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    for i, contour in enumerate(boundaries):
        if hierarchy[0, i, 3] < 0:
            continue
        x, y, w, h = cv2.boundingRect(contour)
        if w > 0.02 * width and h > 0.007 * height and cv2.contourArea(contour) > 0.8 * w * h:
            yield [x / width, y / height, (x + w) / width, (y + h) / height]


def _ocr(pictures, parts, number, review):
    for region_id, (region, image) in enumerate(pictures, 1):
        result = _recognize(image)
        if result.review:
            review.extend(f"第 {number} 页图片：{hint}" for hint in result.review)
        elif not result.lines:
            review.append(f"第 {number} 页图片识别不完整，请核对文字和关键值。")
        for line in result.lines:
            a, b, c, d = line.bbox
            if (
                not 0 <= a < c <= 1
                or not 0 <= b < d <= 1
                or not 0 <= line.confidence <= 1
                or not line.text.strip()
                or _BAD.search(line.text)
            ):
                review.append(f"第 {number} 页识别框或文字不可用，请核对。")
                continue
            box = _subbox(region, line.bbox)
            overlaps = [
                p
                for p in parts
                if _intersection(box, _box(p)) > 0.55 * min(_area(box), _area(_box(p)))
            ]
            if overlaps:
                value = "".join(p.text for row in _bands(overlaps, _box) for p in row)
                if _same(value) != _same(line.text):
                    review.append(f"第 {number} 页同一区域识别结果有分歧，请核对原文。")
                continue
            parts.append(
                Part(
                    line.text.strip(),
                    "ocr",
                    {"page": number, "region": region_id, "bbox": box},
                    "ocr",
                    line.confidence,
                )
            )


def _page(document, number, hybrid, layout):
    start = perf_counter()
    review = []
    with _LOCK, _safe_pdf(), closing(document[number - 1]) as page:
        rotation = page.get_rotation()
        parts, images, paths, bad = _native(page, number)
        route, regions, reason = _plan(page, parts, images, paths, bad)
        pictures = _pictures(page, regions) if hybrid else []
        if regions and not pictures:
            route = "native" if parts else "blank"
            if hybrid:
                reason = "图片区域无色差"
            else:
                reason = "当前模式未启用图片识别"
                review.append(f"第 {number} 页含未识别图片，需启用 OCR。")
    native_ms = _ms(start)
    if bad:
        review.append(f"第 {number} 页存在不可见、被遮挡、裁切或乱码的文字，请核对。")
    before = perf_counter()
    try:
        _ocr(pictures, parts, number, review)
        ocr_ms = _ms(before) if pictures else 0.0
        before = perf_counter()
        if layout and pictures and not any(_grids(paths)):
            for region, image in pictures:
                paths.extend(_raster_cells(region, image))
    finally:
        for _, image in pictures:
            image.close()
    changed = False
    if layout:
        parts, changed = _layout(parts, paths, number, review)
    if parts:
        normal = (
            median(_box(p)[3] - _box(p)[1] for p in parts if p.kind != "table_row")
            if any(p.kind != "table_row" for p in parts)
            else 0
        )
        for i, p in enumerate(parts):
            box = _box(p)
            if p.kind == "paragraph" and box[3] - box[1] > 1.22 * normal:
                p.kind, p.level = "heading", 1 if i == 0 or box[3] - box[1] > 1.5 * normal else 2
            if rotation:
                p.locator["bbox"] = _rotate(box, rotation)
                if "cell_boxes" in p.locator:
                    p.locator["cell_boxes"] = [
                        _rotate(b, rotation) for b in p.locator["cell_boxes"]
                    ]
    layout_ms = _ms(before) if changed else 0.0
    info = {
        "page": number,
        "route": route,
        "reason": reason,
        "layout": changed,
        "ocr_calls": len(pictures),
        "ocr_ms": ocr_ms,
        "native_ms": native_ms,
        "layout_ms": layout_ms,
        "elapsed_ms": _ms(start),
        "cached": False,
    }
    return Parsed(parts=parts, pages=[info], review=list(dict.fromkeys(review)))


def _valid_cached(value, number):
    return (
        isinstance(value, Parsed)
        and not value.review
        and len(value.pages) == 1
        and value.pages[0].get("page") == number
        and (value.parts or value.pages[0].get("route") == "blank")
        and all(p.locator.get("page") == number for p in value.parts)
    )


def parse_pdf(
    raw: bytes,
    *,
    hybrid: bool = True,
    layout: bool = True,
    cached: dict[int, Parsed] | None = None,
    checkpoint: Callable[[int, Parsed], None] | None = None,
) -> Parsed:
    """缓存由调用者按文档版本与解析配置隔离，单页成功后才允许落盘。"""
    result = Parsed()
    start = perf_counter()
    with _open(raw) as (document, count):
        for number in range(1, count + 1):
            previous = (cached or {}).get(number)
            if _valid_cached(previous, number):
                page = Parsed(
                    parts=previous.parts,
                    pages=[
                        dict(
                            previous.pages[0],
                            cached=True,
                            native_ms=0.0,
                            ocr_ms=0.0,
                            layout_ms=0.0,
                            elapsed_ms=0.0,
                            ocr_calls=0,
                        )
                    ],
                )
            else:
                page = _page(document, number, hybrid, layout)
                if checkpoint is not None and not page.review:
                    checkpoint(number, page)
            result.parts.extend(page.parts)
            result.pages.extend(page.pages)
            result.review.extend(page.review)
            _guard(len(result.parts) <= 50_000, "PDF 文字块过多，请拆分。")
    result.metrics.update(
        page_count=count, cached_pages=sum(p["cached"] for p in result.pages), elapsed_ms=_ms(start)
    )
    return result
