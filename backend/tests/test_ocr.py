"""仅离线识别。冻结文件和标注只在测试中读取。"""

import json
import socket
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from time import sleep
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from PIL import Image, ImageDraw
from pypdf import PdfReader

from backend.app.ingestion import ocr
from backend.app.ingestion.model import IngestionError

ROOT = Path(__file__).resolve().parents[2] / "evaluation/parse"
CASES = {item["id"]: item for item in json.loads((ROOT / "manifest.json").read_text())["cases"]}


def _raw(case):
    return (ROOT / CASES[case]["path"]).read_bytes()


def _bytes(image, kind="PNG", **kwargs):
    buf = BytesIO()
    image.save(buf, format=kind, **kwargs)
    return buf.getvalue()


def _compact(text):
    return "".join(text.split())


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("解析原件不得联网或自动下载")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    from rapidocr.utils.download_file import DownloadFile

    monkeypatch.setattr(DownloadFile, "run", blocked)


@pytest.mark.parametrize("func", ["parse_image", "render_image"])
def test_input_guard_before_model(monkeypatch, func):
    monkeypatch.setattr(ocr, "_engine", lambda: pytest.fail("无效图片不应加载模型"))
    image = Image.new("RGB", (20, 10), "red")
    bad = [
        b"not an image: foreign content",
        _bytes(image, "GIF"),
        _bytes(image, "JPEG")[:-60],
        _bytes(image)[:32],
        _bytes(image, save_all=True, append_images=[Image.new("RGB", image.size, "blue")]),
    ]
    for data in bad:
        with pytest.raises(IngestionError) as err:
            getattr(ocr, func)(data)
        assert "foreign content" not in str(err.value)
    monkeypatch.setattr(ocr, "MAX_PIXELS", 100)
    with pytest.raises(IngestionError):
        getattr(ocr, func)(_bytes(image))


def test_exif_orientation_alpha_and_metadata():
    jpeg = Image.new("RGB", (110, 65), "white")
    exif = Image.Exif()
    exif[274] = 6
    exif[270] = "do-not-display"
    raw = _bytes(jpeg, "JPEG", exif=exif)
    encoded = ocr.render_image(raw)
    with Image.open(BytesIO(encoded)) as rendered:
        assert rendered.format == "PNG" and rendered.size == (65, 110)
        assert not rendered.getexif()
    transparent = Image.new("RGBA", (100, 45), (0, 0, 0, 0))
    with Image.open(BytesIO(ocr.render_image(_bytes(transparent)))) as rendered:
        assert rendered.getpixel((10, 10)) == (255, 255, 255)


def test_no_model_for_nonhybrid_blank_or_preview(monkeypatch):
    monkeypatch.setattr(ocr, "_engine", lambda: pytest.fail("不得触发模型"))
    for data, hybrid in [
        (_raw("PARSE-09"), False),
        (_bytes(Image.new("RGB", (256, 150), "white")), True),
    ]:
        parsed = ocr.parse_image(data, hybrid=hybrid)
        assert not parsed.parts and parsed.review
        assert parsed.pages[0]["route"] == "blank" and parsed.pages[0]["ocr_calls"] == 0
        assert ocr.render_image(data).startswith(b"\x89PNG")


def test_missing_recognition_model_is_not_downloaded(tmp_path):
    with pytest.raises(IngestionError, match="缺失"):
        ocr._model_paths(tmp_path)
    for name, _ in ocr._MODELS.values():
        (tmp_path / name).write_bytes(b"model was modified")
    with pytest.raises(IngestionError, match="校验失败"):
        ocr._model_paths(tmp_path)


def test_extreme_aspect_ratio_rejected_before_model(monkeypatch):
    monkeypatch.setattr(ocr, "_engine", lambda: pytest.fail("过窄图片不能送入 OCR"))
    with pytest.raises(IngestionError, match="尺寸"):
        ocr.recognize(Image.new("RGB", (12000, 4)))


def test_model_errors_are_redacted_and_invalid_results_rejected(monkeypatch):
    def broken(frame):
        raise RuntimeError("/path/to/private/content")

    image = Image.new("RGB", (240, 100))
    monkeypatch.setattr(ocr, "_engine", lambda: broken)
    with pytest.raises(IngestionError, match="OCR") as error:
        ocr.recognize(image)
    assert "private" not in str(error.value)
    mocked = SimpleNamespace(
        boxes=[[[10, 14], [150, 14], [150, 62], [10, 62]]],
        txts=["测试"],
        scores=[float("nan")],
    )
    monkeypatch.setattr(ocr, "_engine", lambda: lambda frame: mocked)
    with pytest.raises(IngestionError, match="置信度"):
        ocr.recognize(image)


def test_model_runs_serially_across_threads(monkeypatch):
    active = peak = 0

    def predict(frame):
        nonlocal active, peak
        active += 1
        peak = max(active, peak)
        sleep(0.02)
        active -= 1
        return SimpleNamespace(boxes=None, txts=None)

    monkeypatch.setattr(ocr, "_engine", lambda: predict)
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(ocr.recognize, [Image.new("RGB", (150, 50)) for _ in range(3)]))
    assert peak == 1 and all(result.review for result in results)


@pytest.mark.parametrize("border", [False, True])
def test_missing_line_or_low_confidence_is_not_silent(monkeypatch, border):
    image = Image.new("RGB", (600, 230), "white")
    draw = ImageDraw.Draw(image)
    if border:
        draw.rectangle((4, 4, 595, 225), outline="black", width=2)
    for top in (20, 145):
        for left in range(28, 380, 36):
            draw.rectangle((left, top, left + 24, top + 35), outline="black", width=4)
    mocked = SimpleNamespace(
        boxes=[[[20, 14], [395, 14], [395, 62], [20, 62]]],
        txts=["有效识别行"],
        scores=[0.99],
    )
    monkeypatch.setattr(ocr, "_engine", lambda: lambda frame: mocked)
    result = ocr.recognize(image)
    assert any("未识别" in item for item in result.review)
    mocked.scores = [0.51]
    review = ocr.recognize(image.crop((0, 0, 600, 80))).review
    assert any("置信度" in item for item in review)


@pytest.mark.parametrize(
    ("case", "page"), [("PARSE-04", 0), ("PARSE-05", 1), ("PARSE-05", 2), ("PARSE-08", 0)]
)
def test_real_embedded_pages(case, page):
    spec = CASES[case]["expect"]
    data = BytesIO(_raw(case))
    if case == "PARSE-08":
        with ZipFile(data) as docx:
            name = next(item for item in docx.namelist() if item.startswith("word/media/"))
            image = Image.open(BytesIO(docx.read(name))).convert("RGB")
        expected = next(b["text"] for b in spec["blocks"] if b["type"] == "region_ocr")
    else:
        pdf = PdfReader(data)
        image = pdf.pages[page].images[0].image.convert("RGB")
        ref = spec["pages"][page]
        expected = ref["text"]
        if "image" in ref:
            start, end = ref["image"]["lines"]
            expected = expected[start - 1 : end]
    result = ocr.recognize(image)
    assert not result.review
    assert [_compact(line.text) for line in result.lines] == list(map(_compact, expected))
    for line in result.lines:
        x1, y1, x2, y2 = line.bbox
        assert 0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1 and 0 <= line.confidence <= 1
    if case == "PARSE-04":
        assert result.lines[-1].bbox == pytest.approx(ref["anchor"]["bbox"], abs=0.015)


def test_deskew_projects_back_to_original_coordinates():
    expected = CASES["PARSE-09"]["expect"]
    parsed = ocr.parse_image(_raw("PARSE-09"))
    assert not parsed.review
    page = parsed.pages[0]
    assert page["route"] == "page_ocr" and page["ocr_calls"] == 1
    assert page["elapsed_ms"] >= page["ocr_ms"] > 0
    assert page["angle"] == pytest.approx(expected["deskew_clockwise_degrees"], abs=0.7)
    assert [_compact(part.text) for part in parsed.parts] == list(map(_compact, expected["text"]))
    for part in parsed.parts:
        assert part.kind == part.source == "ocr"
        assert part.locator["page"] == 1 and 0 < part.confidence <= 1
    assert parsed.parts[-1].locator["bbox"] == pytest.approx(expected["anchor"]["bbox"], abs=0.015)


def test_blurred_sheet_is_blocked_even_if_a_heading_is_readable():
    parsed = ocr.parse_image(_raw("PARSE-10"))
    assert parsed.parts[0].text == CASES["PARSE-10"]["expect"]["text"][0]
    assert any("模糊" in item for item in parsed.review) and parsed.pages[0]["ocr_calls"] == 1
    assert all("PARSE-" not in s for s in parsed.review)
