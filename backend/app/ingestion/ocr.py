"""本机图片与 OCR。定位使用按 EXIF 正向显示、未做倾斜校正的原图。"""

from functools import lru_cache
from hashlib import file_digest
from importlib.metadata import version
from io import BytesIO
from math import isfinite
from pathlib import Path
from sys import prefix
from threading import Lock
from time import perf_counter

from PIL import Image, ImageOps

from .model import IngestionError, OCRLine, Parsed, Part, Recognition

MAX_PIXELS = 24_000_000
_MAX_SIDE = 12000
_WORK_SIDE = 2048
# 只缩小检测网络的输入，识别裁片与原图映射仍使用工作图。
DETECT_SIDE = 1024
_OCR_LOCK = Lock()

# rapidocr 的默认下载逻辑不用于本项目。固定包内模型及其 SHA-256，识别字典在 Rec 的 ONNX 元数据中。
_VERSION = "3.10.1"
_MODELS = {
    "Det": (
        "PP-OCRv6_det_small.onnx",
        "090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f",
    ),
    "Rec": (
        "PP-OCRv6_rec_small.onnx",
        "6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884",
    ),
    "Cls": (
        "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
        "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c",
    ),
}


def _model_paths(folder: Path) -> dict[str, str]:
    paths = {}
    for key, (name, digest) in _MODELS.items():
        path = folder / name
        if not path.is_file() or path.is_symlink():
            raise IngestionError("本机 OCR 模型缺失，请检查安装后重试。")
        with path.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != digest:
                raise IngestionError("本机 OCR 模型校验失败，请检查安装后重试。")
        paths[f"{key}.model_path"] = str(path)
    return paths


@lru_cache(maxsize=1)
def _engine():
    import cv2
    import rapidocr

    cv2.setNumThreads(1)
    folder = Path(rapidocr.__file__).resolve().parent / "models"
    if (
        not folder.resolve().is_relative_to(Path(prefix).resolve())
        or version("rapidocr") != _VERSION
    ):
        raise IngestionError("本机 OCR 引擎目录或版本不匹配，请检查安装后重试。")
    return rapidocr.RapidOCR(
        params={
            **_model_paths(folder),
            "Global.log_level": "critical",
            "Global.text_score": 0.0,
            "Det.limit_type": "max",
            "Det.limit_side_len": DETECT_SIDE,
            "Det.max_candidates": 512,
            "EngineConfig.onnxruntime.intra_op_num_threads": 2,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        }
    )


def _check_size(image: Image.Image):
    w, h = image.size
    if min(w, h) < 1 or max(w, h) > _MAX_SIDE or w * h > MAX_PIXELS:
        raise IngestionError("图片尺寸超限，请将长边缩至 12,000 像素以内且总像素不超过 2,400 万。")


def _rgb(image):
    if "A" in image.getbands() or "transparency" in image.info:
        rgba = image.convert("RGBA")
        canvas = Image.new("RGB", image.size, "white")
        canvas.paste(rgba, mask=rgba.getchannel("A"))
        return canvas
    return image.convert("RGB")


def _decode(raw: bytes):
    try:
        with Image.open(BytesIO(raw), formats=("PNG", "JPEG")) as im:
            _check_size(im)
            if getattr(im, "n_frames", 1) != 1:
                raise IngestionError("只支持单帧 PNG 或 JPEG 图片。")
            im.verify()
        with Image.open(BytesIO(raw), formats=("PNG", "JPEG")) as im:
            im.load()
            ImageOps.exif_transpose(im, in_place=True)
            result = _rgb(im)
            result.info.clear()
            return result
    except IngestionError:
        raise
    except (OSError, TypeError, ValueError, SyntaxError, EOFError, Image.DecompressionBombError):
        raise IngestionError("图片损坏或格式不支持，请上传有效的 PNG 或 JPEG 图片。") from None


def render_image(raw: bytes) -> bytes:
    with _decode(raw) as image, BytesIO() as buf:
        image.save(buf, format="PNG")
        return buf.getvalue()


def _angle(gray):
    """用接近水平或垂直的长线估计校正角，正数表示顺时针。"""
    import cv2
    import numpy as np

    h, w = gray.shape
    length = max(24, round(min(w, h) * 0.24))
    lines = cv2.HoughLinesP(
        cv2.Canny(gray, 50, 145),
        1,
        np.pi / 720,
        max(18, length // 3),
        minLineLength=length,
        maxLineGap=4,
    )
    if lines is None or not lines.size:
        return 0.0
    coords = lines.reshape(-1, 4).astype(np.float32)
    dx, dy = coords[:, 2] - coords[:, 0], coords[:, 3] - coords[:, 1]
    angles = (np.degrees(np.arctan2(dy, dx)) + 45) % 90 - 45
    angle = float(np.median(angles))
    support = np.hypot(dx, dy)[np.abs(angles - angle) < 1].sum()
    return -angle if 0.45 < abs(angle) < 20 and support > 0.5 * max(w, h) else 0.0


def _deskew(frame, angle):
    import cv2
    import numpy as np

    if not angle:
        return frame, np.eye(2, 3)
    h, w = frame.shape[:2]
    rotation = cv2.getRotationMatrix2D((w / 2, h / 2), -angle, 1)
    # 扩展画布保留边角。逆变换也必须包括平移，否则原图高亮会错位。
    size = np.ceil(np.abs(rotation[:, :2]) @ (w, h)).astype(int)
    rotation[:, 2] += (size - (w, h)) / 2
    aligned = cv2.warpAffine(
        frame, rotation, tuple(size), borderValue=(255, 255, 255), flags=cv2.INTER_CUBIC
    )
    return aligned, cv2.invertAffineTransform(rotation)


def _bbox(original, points):
    """对原图中的四边形按墨迹收紧边距。保留少量空间，避免截掉标点。"""
    import cv2
    import numpy as np

    height, width = original.shape
    x0, y0 = np.maximum(np.floor(points.min(axis=0)), 0).astype(int)
    x1, y1 = np.minimum(np.ceil(points.max(axis=0)), (width, height)).astype(int)
    if x0 >= x1 or y0 >= y1:
        raise IngestionError("识别框无法映射回原件，请检查图片。")
    crop = original[y0:y1, x0:x1]
    _, ink = cv2.threshold(crop, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    if cv2.countNonZero(ink) > ink.size / 2:
        ink = cv2.bitwise_not(ink)
    mask = np.zeros_like(ink)
    cv2.fillConvexPoly(mask, np.round(points - (x0, y0)).astype(np.int32), 255)
    left, top, w, h = cv2.boundingRect(cv2.bitwise_and(ink, mask))
    if w >= (x1 - x0) * 0.65 and h >= (y1 - y0) * 0.6:
        x0 += left
        y0 += top
        x1, y1 = x0 + w, y0 + h
    box = np.array([x0 - 2, y0 - 2, x1 + 2, y1 + 2]) / (width, height, width, height)
    return np.clip(box, 0, 1).round(6).tolist()


def _missed_line(gray, rectangles):
    """遮掉所有已识别行，再检测成行的未覆盖墨迹。过滤实心装饰线和大边框。"""
    import cv2
    import numpy as np

    _, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    if cv2.countNonZero(ink) > ink.size / 2:
        ink = cv2.bitwise_not(ink)
    for x, y, w, h in rectangles:
        gap = max(2, round(h * 0.15))
        cv2.rectangle(ink, (x - gap, y - gap), (x + w + gap, y + h + gap), 0, -1)
    typical = int(np.clip(np.median([r[3] for r in rectangles]), 12, 96))
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (max(9, int(0.4 * typical)), 3))
    grouped = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, kernel)
    # 表格、单据常有完整外框，保留嵌套在其中的行。
    for outline in cv2.findContours(grouped, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0]:
        x, y, w, h = cv2.boundingRect(outline)
        if max(7, 0.2 * typical) <= h <= 2 * typical and w >= max(2 * h, 0.8 * typical):
            density = cv2.countNonZero(ink[y : y + h, x : x + w]) / (w * h)
            if 0.06 < density < 0.65:
                return True
    return False


def _read(image):
    import cv2
    import numpy as np

    if max(image.size) > _WORK_SIDE:
        ratio = _WORK_SIDE / max(image.size)
        image = image.resize(
            tuple(max(1, round(n * ratio)) for n in image.size), Image.Resampling.LANCZOS
        )
    # 引擎会放大过短的边，限制极端长条图片的中间张量大小。
    if min(image.size) < 16:
        raise IngestionError("图片尺寸过窄，无法可靠识别，请裁切或分段后重试。")
    if image.mode != "RGB":
        image = _rgb(image)
    frame = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2BGR)
    original = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    result = Recognition(angle=_angle(original))
    aligned, inverse = _deskew(frame, result.angle)
    data = _engine()(aligned)
    if data.boxes is None or data.txts is None or not len(data.txts):
        result.review.append("图片未识别到可核验的文字，请检查清晰度和文字方向。")
        return result
    gray = cv2.cvtColor(aligned, cv2.COLOR_BGR2GRAY)
    rectangles = []
    blurred = False
    for text, box, score in zip(data.txts, data.boxes, data.scores, strict=True):
        points = np.asarray(box, dtype=np.float32)
        if (
            points.shape != (4, 2)
            or not np.isfinite(points).all()
            or not isfinite(score)
            or not 0 <= score <= 1
        ):
            raise IngestionError("本机 OCR 返回无效位置或置信度，请重试。")
        x, y, w, h = cv2.boundingRect(points)
        rectangles.append((x, y, w, h))
        region = gray[max(0, y) : y + h, max(0, x) : x + w]
        if not region.size or cv2.Laplacian(region, cv2.CV_32F).var() < 40:
            blurred = True
        mapped = cv2.transform(points[None], inverse).reshape(-1, 2)
        result.lines.append(OCRLine(text.strip(), _bbox(original, mapped), float(score)))
    if blurred:
        result.review.append("图片部分文字模糊，请核对数字、单位和否定词后重新上传清晰原件。")
    if any(line.confidence < 0.90 or not line.text for line in result.lines):
        result.review.append("部分文字识别置信度不足，请对照原件复核。")
    if _missed_line(gray, rectangles):
        result.review.append("图片可能有未识别的文字行，请核对原件。")
    return result


def recognize(image: Image.Image) -> Recognition:
    """识别整页或调用者裁出的区域。模型只初始化一次，单进程内同时只运行一次。"""
    started = perf_counter()
    try:
        _check_size(image)
        with _OCR_LOCK:
            result = _read(image)
    except IngestionError:
        raise
    except Exception:  # noqa: BLE001 - 隔离第三方引擎异常携带的路径和原始片段
        raise IngestionError("本机 OCR 服务不可用，请检查本地模型与依赖后重试。") from None
    result.elapsed_ms = (perf_counter() - started) * 1000
    return result


def parse_image(raw: bytes, *, hybrid: bool = True, layout: bool = True) -> Parsed:
    start = perf_counter()
    with _decode(raw) as image:
        result = Recognition()
        called = False
        if not hybrid:
            reason = "当前仅提取原生文字，独立图片需要本地 OCR。"
        elif all(hi - lo < 5 for lo, hi in image.getextrema()):
            reason = "图片为空白或对比度不足，请检查原件。"
        else:
            reason = "独立图片使用本地整页 OCR。"
            called = True
            result = recognize(image)
        page = {
            "page": 1,
            "route": "page_ocr" if called else "blank",
            "reason": reason,
            "layout": False,
            "ocr_calls": int(called),
            "ocr_ms": result.elapsed_ms,
            "elapsed_ms": (perf_counter() - start) * 1000,
            "angle": result.angle,
            "width": image.width,
            "height": image.height,
        }
    parts = [
        Part(
            line.text,
            "ocr",
            {"page": 1, "region": 1, "bbox": line.bbox},
            source="ocr",
            confidence=line.confidence,
        )
        for line in result.lines
        if line.text
    ]
    return Parsed(
        parts=parts,
        pages=[page],
        review=result.review if called else [reason],
        metrics={"ocr_model": f"RapidOCR-{_VERSION}/PP-OCRv6-small" if called else None},
    )
