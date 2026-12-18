"""只读固定 Bank RAG 1.0.0，先划分候选题组，再本地验收 PDF。全程没有查询或调参。"""

import argparse
import json
import re
import socket
import unicodedata
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha1, sha256
from importlib.metadata import version
from io import BytesIO
from itertools import pairwise
from pathlib import Path
from time import perf_counter
from unittest.mock import patch
from zipfile import ZipFile

from defusedxml.ElementTree import fromstring
from PIL import Image
from pypdf import PdfReader
from pypdfium2 import PdfDocument

from backend.app.ingestion.formats import CHUNKER, PARSER, PDF
from backend.app.ingestion.projection import versions
from backend.app.models import load_embedding
from backend.testing import live_server
from backend.worker import run_once
from tests.m1 import Upload, authenticated, directory
from tests.m2 import send

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "data/external/bank-rag-benchmark/raw/bank-rag-benchmark-1.0.0.zip"
INVENTORY = ROOT / "evaluation/bank_inventory.json"
ZIP_SHA = "f771c4018b3f81b20c1406244a1f189d3d645d624af398849b3d70c8dc00899e"
INVENTORY_SHA = "f51c502027e2cc6e0d35a85e88bfac8aecba345984f63c558af5948f28cafd14"
COMMIT = "228f44edf12daf51b84015fa30210fd842fa167c"
SPLIT_SHA = "ac071060d3cc1cf9c73db4590c0a284209feee83791d63d8f438a77987bab680"
CLOCK = "2026-12-16T12:00:00+08:00"

# 依据 M2 固定清单的主题、版本、补充通知和相似业务文件归族。共用规则只审计，不合并主题。
COMMON = {21, 26, 27, 30}
FAMILIES = (
    (*range(1, 9), 22, 24, 28),
    (*range(9, 14), 23, 29),
    (14, 15, 16),
    (17, 18, 19, 25),
    (20, 31),
    (32,),
    *(tuple(range(n, n + 4)) for n in range(33, 101, 4)),
)
FAMILY = {doc: group[0] for group in FAMILIES for doc in group}
HOLDOUT = {33, 41, 49, 57, 65, 73, 81, 89}


def _require(valid, message):
    if not valid:
        raise ValueError(message)


def _ids(numbers):
    return [f"A{n:02}" for n in sorted(numbers)]


def _rows(raw):
    """题表留在评测器。只解析 A、B、F 三列引用的共享字符串。"""
    with ZipFile(BytesIO(raw)) as book:
        _require(book.testzip() is None, "工作簿校验失败")
        sheet = fromstring(book.read("xl/workbook.xml")).find("{*}sheets/{*}sheet")
        _require(sheet.get("name") == "测试案例", "工作表错误")
        xml = fromstring(book.read("xl/worksheets/sheet1.xml"))
        refs = [
            {
                c.get("r")[0]: int(c.findtext("{*}v"))
                for c in row.findall("{*}c")
                if re.fullmatch(r"[ABF]\d+", c.get("r"))
            }
            for row in xml.findall("{*}sheetData/{*}row")
        ]
        needed = {idx for row in refs for idx in row.values()}
        table = fromstring(book.read("xl/sharedStrings.xml"))
        strings = {idx: "".join(s.itertext()) for idx, s in enumerate(table) if idx in needed}
    rows = []
    for entry in refs[1:]:
        key, category, targets = (strings[entry[col]] for col in "ABF")
        docs = {int(n) for n in re.findall(r"A(\d{2,3})", targets)}
        rows.append((key, category, docs))
    return rows


def split(rows):
    buckets = {"dev": [], "candidate_holdout": []}
    seen = set()
    for key, category, docs in rows:
        _require(
            re.fullmatch(r"(BF|SIM|VER|MH|LR)-\d{3}", key) and key not in seen, "案例编号无效或重复"
        )
        seen.add(key)
        _require(docs and docs <= FAMILY.keys() | COMMON, "目标文档映射无效")
        families = {FAMILY[n] for n in docs - COMMON}
        _require(not families & HOLDOUT or families <= HOLDOUT, "题目跨越开发和保留主题")
        part = "candidate_holdout" if families & HOLDOUT else "dev"
        buckets[part].append((key, category, docs, families))
    result = {
        "human_verified": False,
        "families": {f"A{g[0]:02}": _ids(g) for g in FAMILIES},
        "common": _ids(COMMON),
        "reserved_families": _ids(HOLDOUT),
    }
    for part, values in buckets.items():
        links = Counter(n for _, _, docs, _ in values for n in docs)
        result[part] = {
            "ids": sorted(v[0] for v in values),
            "categories": dict(Counter(v[1] for v in values)),
            "only_common": sum(not v[3] for v in values),
            "common_links": {f"A{n:02}": links[n] for n in sorted(COMMON)},
            "documents": _ids(links),
            "families": _ids({n for v in values for n in v[3]}),
        }
    for field in ("documents", "families"):
        result[f"shared_{field}"] = sorted(
            set(result["dev"][field]) & set(result["candidate_holdout"][field])
        )
    _require(
        not result["shared_families"] and set(result["shared_documents"]) <= set(_ids(COMMON)),
        "业务族或具体业务文档跨组",
    )
    return result


@dataclass
class Document:
    key: str
    upload: Upload
    reference: list[str]


def load_source(archive=ARCHIVE, inventory=INVENTORY):
    metadata = inventory.read_bytes()
    _require(sha256(metadata).hexdigest() == INVENTORY_SHA, "固定清单摘要不符")
    inv = json.loads(metadata)
    raw = archive.read_bytes()
    _require(sha256(raw).hexdigest() == ZIP_SHA == inv["archive_sha256"], "ZIP 摘要不符")
    docs = []
    prefix = ARCHIVE.stem + "/"
    with ZipFile(BytesIO(raw)) as bundle:
        names = [f.filename for f in bundle.infolist() if not f.is_dir()]
        _require(
            bundle.comment.decode() == COMMIT == inv["commit"]
            and len(names) == 104
            and set(names) == {prefix + n for n in inv["files"]},
            "ZIP 目录与清单不一致",
        )
        for name, item in inv["files"].items():
            data = bundle.read(prefix + name)
            git = sha1(f"blob {len(data)}\0".encode() + data, usedforsecurity=False).hexdigest()
            _require(
                len(data) == item["size"]
                and sha256(data).hexdigest() == item["sha256"]
                and git == item["git_blob_sha1"],
                "成员与固定清单不符",
            )
            if name.endswith(".xlsx"):
                rows = _rows(data)
            if name.startswith("documents/"):
                _require(name.endswith(".pdf") and data.startswith(b"%PDF-"), "文档类型异常")
                filename = Path(name).name
                # 默认指令顺序会把页脚放在正文前。采用独立版面提取器的视觉顺序作诊断。
                pages = [
                    p.extract_text(extraction_mode="layout") for p in PdfReader(BytesIO(data)).pages
                ]
                _require(len(pages) == item["pages"], "PDF 页数不符")
                docs.append(Document(filename.split("_")[0], Upload(filename, data), pages))
    _require(
        len(docs) == 100
        and {d.key for d in docs} == set(_ids(range(1, 101)))
        and sum(len(d.reference) for d in docs) == 265,
        "PDF 总数或页数不符",
    )
    _require(
        len(rows) == 450
        and Counter(v[1] for v in rows) == inv["groups"]
        and sum(len(v[2]) for v in rows) == 1104,
        "工作簿分布或关联数量异常",
    )
    return sorted(docs, key=lambda d: int(d.key[1:])), split(rows)


def preview(response, version_id, build_id):
    headers = response.headers
    if (
        response.status_code != 200
        or headers.get("content-type") != "image/png"
        or headers.get("X-Document-Version") != version_id
        or not build_id
        or headers.get("X-Build-Id") != build_id
    ):
        return "invalid"
    try:
        with Image.open(BytesIO(response.content), formats=("PNG",)) as image:
            return "white" if image.convert("L").getextrema()[0] == 255 else "ink"
    except (OSError, ValueError, SyntaxError):
        return "invalid"


def _normalize(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


def _comparison(source, actual):
    if source == actual:
        return "equal"
    if Counter(source) != Counter(actual):
        return "characters"
    if list(filter(str.isalnum, source)) == list(filter(str.isalnum, actual)):
        return "symbol_order"
    return "content_order"


def _valid_row(row):
    cells = row.get("cells", [])
    loc = row["locator"]
    boxes = loc.get("cell_boxes", [])
    return bool(
        cells
        and len(boxes) == len(cells)
        and row["text"] == " | ".join(cells)
        and loc.get("table")
        and loc.get("row")
        and all(len(b) == 4 and 0 <= b[0] < b[2] <= 1 and 0 <= b[1] < b[3] <= 1 for b in boxes)
    )


def _row_differences(reference, blocks):
    """只标记所有差异都在各自表格行内且该行字符计数完全相同的页面。"""
    offset = 0
    found = []
    for block in blocks:
        table = block["kind"] == "table_row"
        actual = _normalize("".join(block["cells"]) if table else block["text"])
        fragment = reference[offset : offset + len(actual)]
        offset += len(actual)
        if fragment != actual:
            if not table or Counter(fragment) != Counter(actual):
                return []
            loc = block["locator"]
            found.append([loc["table"], loc["row"]])
    return found if offset == len(reference) else []


def _cell_differences(rows, textpage, width, height):
    """直接按坐标回读固定语料的未旋转页，以表、行、列号记录差异。"""
    differences = []
    for row in rows:
        loc = row["locator"]
        for col, (box, value) in enumerate(zip(loc["cell_boxes"], row["cells"], strict=True), 1):
            x0, y0, x1, y1 = box
            actual = textpage.get_text_bounded(
                x0 * width, (1 - y1) * height, x1 * width, (1 - y0) * height
            )
            if _normalize(actual) != _normalize(value):
                differences.append([loc["table"], loc["row"], col])
    return differences


def _covered(text, blocks, chunks):
    if not blocks or not chunks:
        return False
    for items in (blocks, chunks):
        if any(a["end_char"] > b["start_char"] for a, b in pairwise(items)):
            return False
    for item in blocks + chunks:
        box = item["locator"].get("bbox", [])
        a, b = item["start_char"], item["end_char"]
        if not (
            len(box) == 4
            and 0 <= box[0] < box[2] <= 1
            and 0 <= box[1] < box[3] <= 1
            and 0 <= a < b <= len(text)
            and text[a:b] == item["text"]
        ):
            return False
    for chunk in chunks:
        if not any(
            b["start_char"] <= chunk["start_char"] < chunk["end_char"] <= b["end_char"]
            and b["locator"] == chunk["locator"]
            for b in blocks
        ):
            return False

    def joined(items):
        return "".join("".join(i["text"].split()) for i in items)

    characters = joined(blocks)
    return bool(characters) and characters == joined(chunks)


def page(number, reference, parsed, chunks, *, published, image, raw=None):
    info = next((p for p in parsed.get("pages", []) if p["page"] == number), {})
    blocks = [b for b in parsed.get("blocks", []) if b.get("locator", {}).get("page") == number]
    indexed = [c for c in chunks if c.get("locator", {}).get("page") == number]
    original_text = _normalize(reference)
    display = _normalize("".join(b["text"] for b in blocks))
    rows = [b for b in blocks if b["kind"] == "table_row"]
    valid = all(_valid_row(row) for row in rows)
    # 保留展示层差异。另按实际单元格拼接，不删除正文中原本存在的竖线。
    parsed_text = _normalize(
        "".join(
            "".join(b["cells"]) if valid and b["kind"] == "table_row" else b["text"] for b in blocks
        )
    )
    source, actual = Counter(original_text), Counter(parsed_text)
    checked, differences = 0, []
    if valid and raw and rows:
        with (
            closing(PdfDocument(raw)) as doc,
            closing(doc[number - 1]) as sheet,
            closing(sheet.get_textpage()) as textpage,
        ):
            _require(not sheet.get_rotation(), "独立回读仅覆盖当前固定语料的无旋转页")
            differences = _cell_differences(rows, textpage, *sheet.get_size())
            checked = sum(len(row["cells"]) for row in rows)
    route = info.get("route")
    if route not in ("native", "blank", "region_ocr", "page_ocr"):
        route = "unknown"
    return {
        "page": number,
        "route": route,
        "layout": bool(info.get("layout")),
        "ocr_calls": info.get("ocr_calls", 0),
        "parse_ms": info.get("elapsed_ms"),
        "blocks": len(blocks),
        "table_rows": len(rows),
        "table_cells": sum(len(row.get("cells", [])) for row in rows),
        "table_separators": len(display) - len(parsed_text),
        "cell_checks": checked,
        "cell_differences": differences,
        "within_rows": _row_differences(original_text, blocks) if valid and rows else [],
        "comparison_display": _comparison(original_text, display),
        "chunks": len(indexed),
        "image": image,
        "reference_chars": source.total(),
        "parsed_chars": actual.total(),
        "missing_chars": (source - actual).total(),
        "extra_chars": (actual - source).total(),
        "sequence_equal": parsed_text == original_text,
        "comparison": _comparison(original_text, parsed_text),
        "blank_verified": route == "blank"
        and image == "white"
        and not (source or blocks or indexed),
        "locatable": published
        and valid
        and not differences
        and image == "ink"
        and route not in ("blank", "unknown")
        and _covered(parsed.get("text", ""), blocks, indexed),
    }


def _reasons(messages):
    # 不保存上游报错或文档片段。按固定类别计数。
    labels = (
        "表格文字跨格",
        "未识别行",
        "单元格",
        "乱码",
        "同一区域识别结果有分歧",
        "图片识别不完整",
        "模糊",
        "置信度",
        "识别框",
        "原文位置",
        "可定位的正文",
        "页数",
        "损坏",
        "加密",
        "大小",
        "超限",
        "不完整",
        "解析组件",
    )
    return sorted({next((s for s in labels if s in m), "其他处理异常") for m in messages if m})


def _inspect(client, doc, item):
    row = {
        "id": doc.key,
        "original_pages": len(doc.reference),
        "status": "upload_failed",
        "original_verified": False,
        "issues": [],
        "pages": [],
        "reasons": [],
    }
    if item["status"] != "received":
        row["issues"].append("upload_failed")
        return row
    version_id = item["version_id"]
    params = {"version_id": version_id}
    url = f"documents/{item['document_id']}"
    original = client.get(f"{url}/content", params=params)
    row["original_verified"] = (
        original.is_success
        and original.content == doc.upload.content
        and original.headers.get("X-Document-Version") == version_id
    )
    issues = row["issues"]
    if not row["original_verified"]:
        issues.append("original_mismatch")
    response = client.get(f"{url}/index", params=params)
    index = response.json() if response.is_success else {}
    status = index.get("index_status", "index_unavailable")
    row["status"] = status
    chunks = index.get("chunks", [])
    if (
        index.get("version_id") != version_id
        or index.get("processing_mode") != "local"
        or len(chunks) != index.get("chunk_count")
    ):
        issues.append("index_mismatch")
    if status == "ready":
        params["build_id"] = index.get("active_build_id")
        if not params["build_id"] or index.get("active_version_id") != version_id:
            issues.append("active_version_mismatch")
    elif chunks or index.get("active_build_id") or index.get("active_version_id"):
        issues.append("unpublished_index_visible")
    result = client.get(f"{url}/parsed", params=params)
    parsed = result.json() if result.is_success else {}
    build = parsed.get("build_id")
    if (
        not build
        or parsed.get("version_id") != version_id
        or parsed.get("document_id") != item["document_id"]
        or (
            status == "ready"
            and (
                build != params.get("build_id")
                or parsed.get("quality") != "ok"
                or parsed.get("review")
            )
        )
    ):
        issues.append("projection_unavailable_or_mismatch")
    numbers = list(range(1, len(doc.reference) + 1))
    if [p.get("page") for p in parsed.get("pages", [])] != numbers:
        issues.append("page_count_or_order")
    if any(
        b.get("locator", {}).get("page") not in numbers for b in parsed.get("blocks", []) + chunks
    ):
        issues.append("out_of_range_page")
    row["reasons"] = _reasons(parsed.get("review", []) or [index.get("index_error")])
    ready = status == "ready" and not issues
    for number, ref in enumerate(doc.reference, 1):
        response = client.get(f"{url}/pages/{number}", params=params)
        image = preview(response, version_id, build)
        check = page(
            number, ref, parsed, chunks, published=ready, image=image, raw=doc.upload.content
        )
        row["pages"].append(check)
        if ready and not (check["locatable"] or check["blank_verified"]):
            issues.append(f"unlocated_page_{number}")
    return row


def _elapsed(start):
    return round((perf_counter() - start) * 1000, 2)


def _collect(docs):
    times = {}
    connector = socket.socket.connect

    def local(sock, address):
        if not isinstance(address, tuple) or address[0] not in {"127.0.0.1", "::1"}:
            raise RuntimeError("拒绝外部连接")
        return connector(sock, address)

    embedding = load_embedding({})
    _require(not embedding.configured, "评测必须禁用云端向量")
    with (
        patch.object(socket.socket, "connect", local),
        live_server(embedding=embedding) as server,
        authenticated(server) as client,
    ):
        server.set_time(CLOCK)
        _require(not directory(client), "评测环境非空")
        started = perf_counter()
        items = send(client, [d.upload for d in docs], mode="local")
        times["upload"] = _elapsed(started)
        started = perf_counter()
        for _ in range(len(docs) + 1):
            if not run_once(server.settings, embedding):
                break
        else:
            raise RuntimeError("入库任务未收敛")
        times["worker"] = _elapsed(started)
        started = perf_counter()
        rows = [_inspect(client, d, item) for d, item in zip(docs, items, strict=True)]
        times["verify"] = _elapsed(started)
        with server.connect() as conn:
            usage = conn.execute("SELECT count(*) FROM model_usage").fetchone()[0]
            records = conn.execute("""
                SELECT v.content_hash, v.media_type, b.processing_mode
                FROM document_versions v JOIN index_builds b ON v.id=b.version_id
            """).fetchall()
        expected = [
            (sha256(d.upload.content).hexdigest(), PDF, "local")
            for d, i in zip(docs, items, strict=True)
            if i["status"] == "received"
        ]
        _require(
            sorted(records) == sorted(expected)
            and len(directory(client)) == len(records)
            and usage == 0,
            "导入范围或模型账本不符",
        )
    return rows, times, usage


def totals(rows):
    pages = [p for d in rows for p in d["pages"]]
    return {
        "documents": len(rows),
        "status": dict(Counter(d["status"] for d in rows)),
        "originals_verified": sum(d["original_verified"] for d in rows),
        "original_pages": sum(d["original_pages"] for d in rows),
        "pages_checked": len(pages),
        "images_verified": sum(p["image"] != "invalid" for p in pages),
        "locatable": sum(p["locatable"] for p in pages),
        "blank_verified": sum(p["blank_verified"] for p in pages),
        "routes": dict(Counter(p["route"] for p in pages)),
        "layout_pages": sum(p["layout"] for p in pages),
        "ocr_calls": sum(p["ocr_calls"] for p in pages),
        "table_rows": sum(p["table_rows"] for p in pages),
        "table_cells": sum(p["table_cells"] for p in pages),
        "table_separators": sum(p["table_separators"] for p in pages),
        "cell_checks": sum(p["cell_checks"] for p in pages),
        "cell_differences": sum(len(p["cell_differences"]) for p in pages),
        "within_row_pages": sum(bool(p["within_rows"]) for p in pages),
        "within_rows": sum(len(p["within_rows"]) for p in pages),
        "comparison_display": dict(Counter(p["comparison_display"] for p in pages)),
        "reference_chars": sum(p["reference_chars"] for p in pages),
        "missing_chars": sum(p["missing_chars"] for p in pages),
        "extra_chars": sum(p["extra_chars"] for p in pages),
        "character_differences": sum(bool(p["missing_chars"] or p["extra_chars"]) for p in pages),
        "comparison": dict(Counter(p["comparison"] for p in pages)),
        "sequence_differences": [
            f"{d['id']}/{p['page']}" for d in rows for p in d["pages"] if not p["sequence_equal"]
        ],
        "flagged": [d["id"] for d in rows if d["issues"] or d["status"] != "ready"],
        "blank_or_empty": [
            f"{d['id']}/{p['page']}"
            for d in rows
            for p in d["pages"]
            if p["route"] == "blank" or not p["reference_chars"] or not p["parsed_chars"]
        ],
    }


def _write(path, data):
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    path.write_text(raw, encoding="utf-8")
    return sha256(raw.encode()).hexdigest()


def run(out):
    out.mkdir(parents=True, exist_ok=False)
    started = perf_counter()
    docs, groups = load_source()
    split_hash = _write(out / "split.json", groups)
    _require(split_hash == SPLIT_SHA, "预注册分组发生变化")
    prep = _elapsed(started)
    rows, times, usage = _collect(docs)
    counts = totals(rows)
    result = {
        "clock": CLOCK,
        "commit": COMMIT,
        "archive_sha256": ZIP_SHA,
        "inventory_sha256": INVENTORY_SHA,
        "split_sha256": split_hash,
        "evaluator_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "pdf_parser_sha256": sha256(
            (ROOT / "backend/app/ingestion/pdf.py").read_bytes()
        ).hexdigest(),
        "reference_method": "pypdf layout / NFKC / ignore whitespace",
        "packages": {**versions(), "pypdf": version("pypdf")},
        "parser": PARSER,
        "chunker": CHUNKER,
        "mode": "local",
        "model_http_calls": usage,
        "questions_executed": 0,
        "timings_ms": {"prepare": prep, **times, "total": _elapsed(started)},
        "totals": counts,
        "documents": rows,
    }
    _write(out / "results.json", result)
    (out / "summary.md").write_text(summary(result, groups), encoding="utf-8")
    return 1 if counts["flagged"] else 0


def summary(result, groups):
    counts, times = result["totals"], result["timings_ms"]
    dev, hold = groups["dev"], groups["candidate_holdout"]
    status, routes = counts["status"], counts["routes"]
    lines = [
        "# M5 · Bank RAG Benchmark 1.0.0 独立 PDF 验收",
        "",
        (
            f"固定时钟 {CLOCK}。一次真实本机 HTTP 上传，在全新隔离测试库由 Worker 处理。"
            f"已核实 ZIP、M2 清单及 104 个文件摘要。模型 HTTP 调用 {result['model_http_calls']} 次，"
            "未提交题目，未做检索、回答、调参或语义正确性判定。"
        ),
        "",
        "## 导入和原文定位",
        "",
        (
            f"- 原件逐字节回读一致 {counts['originals_verified']}/100。"
            f"已发布 {status.get('ready', 0)} 份，待复核 {status.get('needs_review', 0)} 份，"
            f"其他状态 {100 - status.get('ready', 0) - status.get('needs_review', 0)} 份。"
        ),
        (
            f"- 同版本、同构建的 PNG 页图可访问 {counts['images_verified']}/265 页。"
            f"已发布且有可核对文字区间、页码和归一化框 {counts['locatable']}/265 页。"
            f"另核实纯白空页 {counts['blank_verified']} 页，空白或缺字页见机器记录。"
        ),
        (
            f"- 原生 {routes.get('native', 0)} 页，局部 OCR {routes.get('region_ocr', 0)} 页，"
            f"整页 OCR {routes.get('page_ocr', 0)} 页，空白分流 {routes.get('blank', 0)} 页。"
            f"版面重建 {counts['layout_pages']} 页，结构化表格 {counts['table_rows']} 行，"
            f"{counts['table_cells']} 个单元格，"
            f"本地 OCR 调用 {counts['ocr_calls']} 次。"
        ),
        (
            f"- pypdf layout 版面提取共 {counts['reference_chars']} 字。逐页 NFKC 规范化、忽略空白。"
            f"保留展示用的 {counts['table_separators']} 个表格分隔符时，"
            f"序列相同 {counts['comparison_display'].get('equal', 0)} 页。改按单元格原文拼接后按字符计数，"
            f"有差异 {counts['character_differences']} 页，少 {counts['missing_chars']} 字，"
            f"多 {counts['extra_chars']} 字。直接按字符序列比对，有差异 "
            f"{len(counts['sequence_differences'])} 页。"
            f"其中仅符号位置不同 {counts['comparison'].get('symbol_order', 0)} 页，"
            f"字符数一致但文字或数字顺序不同 {counts['comparison'].get('content_order', 0)} 页。"
            f"所有差异局限于单行内部的页面有 {counts['within_row_pages']} 页，"
            f"涉及 {counts['within_rows']} 个表格行。"
        ),
        (
            f"- 经 PDFium 按单元格坐标重新读取 {counts['cell_checks']} 格，"
            f"与应用单元格文本不一致 {counts['cell_differences']} 格。"
            "此项与应用共用底层 PDF 引擎，仅核实框内文字。"
            "pypdf 独立提取和坐标回读均不能替代人工核对表格关系与业务含义。"
        ),
        (
            f"- 总耗时 {times['total']} ms，含准备校验 {times['prepare']} ms、上传 {times['upload']} ms、"
            f"Worker {times['worker']} ms、回读核对 {times['verify']} ms。"
        ),
        "",
        f"入库或定位异常 {len(counts['flagged'])} 份。逐页差异另列于 [results.json](results.json)。",
    ]
    for row in result["documents"]:
        if row["id"] in counts["flagged"]:
            details = "、".join(row["issues"] + row["reasons"])
            lines.append(f"- {row['id']}　{row['status']}　{details}")
    lines.extend(
        [
            "",
            "## 预先固定的候选分组",
            "",
            (
                "仅评测器读取题表 A/B/F 列。上传前按具体业务及新旧版本、补充规则、相似文件合并主题。"
                "A33、41、49、57、65、73、81、89 起连续四份为一族，八族整体留出。"
                "A21、A26、A27、A30 为跨业务通用规则，只有通用规则的题放开发组。"
            ),
            "",
            (
                f"- 开发 {len(dev['ids'])} 题，候选保留 {len(hold['ids'])} 题。"
                f"具体业务族交集 {len(groups['shared_families'])} 个，"
                f"实际共用文档为 {'、'.join(groups['shared_documents'])}。"
                f"仅关联通用规则 {dev['only_common']} 题。"
            ),
            (
                "- 全部基础事实题均在开发组。保留组集中在后段业务族，相似文档、版本更新、多跳检索、"
                "逻辑推理与边界各 24 题。分布偏差和跨题近重复仍需人工核对，不能作为正式盲测。"
            ),
            f"- [候选分组](split.json) SHA-256 为 `{result['split_sha256']}`。",
            "",
            "## 来源与复现",
            "",
            (
                f"上海交通大学苏州人工智能研究院、上交致微（苏州）信息技术有限公司联合发布的 "
                f"[Bank RAG Benchmark](https://github.com/sjtu-suzhou-ai-zhiwei-tech/bank-rag-benchmark/tree/{COMMIT})，"
                "[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/deed.zh-hans)。"
                "原件保留不变，本项目新增本地解析检查和候选分组，仅用于测试。"
            ),
            "",
            (
                f"ZIP SHA-256 为 `{ZIP_SHA}`。在 localrag 中执行 "
                "`python -m tests.run_bank_m5 --output <新目录>`，结束后回收测试原件和隔离库。"
            ),
            "",
        ]
    )
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        return run(args.output)
    except FileExistsError:
        parser.exit(2, "输出目录已存在，请改用新目录。\n")
    except Exception as error:  # noqa: BLE001 - 不转发带原文或凭证的第三方错误
        parser.exit(
            2,
            f"外部集验收未完成，请检查固定数据与隔离测试服务。异常类型 {type(error).__name__}。\n",
        )


if __name__ == "__main__":
    raise SystemExit(main())
