"""E5 独立标注与评分。只允许评测进程打开预期值。"""

import re
from collections import Counter

from evaluation.parse.check import ROOT, read_frozen

ARMS = {"native": "原生提取", "layout": "增加版面分析", "hybrid": "版面与按需 OCR"}
TYPES = {
    3: "电子 PDF",
    4: "扫描 PDF",
    5: "混合 PDF",
    6: "双栏 PDF",
    7: "表格 PDF",
    8: "Word",
    9: "倾斜 PNG",
    10: "模糊 JPG",
    11: "百页 PDF",
}

# 对关键短语按所在页单独检查。不能把同一个数字从另一页拼进来。
KEYS = {
    3: {1: ["API-204", "3.5 秒", "12 MB", "生产环境尚未确认", "不得直接套用"]},
    4: {1: ["2026-12-12", "到货36台", "已签收31台", "5台包装破损", "尚未签收"]},
    5: {
        1: ["24台"],
        2: ["实收22台", "未到货的2台"],
        3: ["XQ-714", "通过19台", "待复核3台", "不得交付"],
    },
    6: {1: ["抽查18台", "2台连接不稳定", "抽查27台", "未发现连接异常"]},
    7: {
        1: [
            "数量（套）",
            "单价（元）",
            "金额（元）",
            "1,280.00",
            "3,840.00",
            "245.50",
            "491.00",
            "4,331.00",
            "含税",
            "尚未付款",
        ]
    },
    8: {1: ["送检数量（台）", "通过数量（台）", "QH-052", "待补发5台", "尚未结案"]},
    9: {1: ["DB-781", "发出72件", "签收68件", "余下4件未签收"]},
    10: {1: ["FY-082", "8,601.80元", "未通过", "不得付款"]},
}

# 题目、目标原件与同一片段中必须出现的原句片段。分母含未发布的原件，模糊件另测拒绝。
QUESTIONS = [
    ("沙箱单次载荷上限", 3, 1, "单次载荷上限为12 MB"),
    ("生产环境是否已确认", 3, 1, "生产环境尚未确认"),
    ("北仓设备到货签收数量", 4, 1, "已签收31台"),
    ("包装破损尚未签收", 4, 1, "5台包装破损"),
    ("星桥项目交付演示终端", 5, 1, "24台演示终端"),
    ("星桥仓库未到货补发", 5, 2, "未到货的2台"),
    ("终端检测批号 XQ-714", 5, 3, "批号XQ-714"),
    ("通过多少台待复核多少台", 5, 3, "通过19台，待复核3台"),
    ("北区巡检连接不稳定", 6, 1, "2台连接不稳定"),
    ("南区是否发现连接异常", 6, 1, "未发现连接异常"),
    ("采购清单合计金额", 7, 1, "4,331.00"),
    ("合计含税尚未付款", 7, 1, "尚未付款"),
    ("北仓送检通过数量", 8, 1, "北仓 | 36 | 31"),
    ("设备工单 QH-052", 8, 1, "工单QH-052"),
    ("验收待补发是否结案", 8, 1, "待补发5台，尚未结案"),
    ("调拨单 DB-781", 9, 1, "调拨单 DB-781"),
    ("东仓调拨剩余未签收", 9, 1, "余下4件未签收"),
    ("归档编号 QH-073", 11, 73, "归档编号 QH-073"),
]


def cases():
    return {n: item for n, item in enumerate(read_frozen(ROOT), 1) if item["milestone"] == "M5"}


def normal(s):
    return re.sub(r"\s+", "", s)


def edits(a, b):
    """Levenshtein 距离，插入、删除、替换各计一次。逐页求和。"""
    if a == b:
        return 0
    if len(a) < len(b):
        a, b = b, a
    row = list(range(len(b) + 1))
    for i, left in enumerate(a, 1):
        current = [i]
        for j, right in enumerate(b, 1):
            current.append(min(row[j] + 1, current[-1] + 1, row[j - 1] + int(left != right)))
        row = current
    return row[-1]


def _gold(spec):
    if "page_ids" in spec:
        return [
            [s.format(id=code, page=i) for s in spec["page_text"]]
            for i, code in enumerate(spec["page_ids"], 1)
        ]
    if "blocks" in spec:
        lines = []
        for b in spec["blocks"]:
            if "rows" in b:
                lines.extend(" | ".join(row) for row in b["rows"])
            elif isinstance(b["text"], str):
                lines.append(b["text"])
            else:
                lines.extend(b["text"])
        return [lines]
    if "pages" not in spec:
        return [spec["text"]]
    result = []
    for page in spec["pages"]:
        if "columns" in page:
            lines = [page["title"], *(s for col in page["columns"] for s in col)]
        elif "table" in page:
            lines = [page["title"], *(" | ".join(r) for r in page["table"]), page["note"]]
        else:
            lines = list(page["text"])
        if "folio" in page:
            lines.append(page["folio"])
        result.append(lines)
    return result


def _box(b):
    return b and len(b) == 4 and 0 <= b[0] < b[2] <= 1 and 0 <= b[1] < b[3] <= 1


def _anchor(parts, anchor):
    # 不能只验证句子出现。四边各自相对原画布的最大允许偏差为 2%。
    return any(
        normal(p["text"]) == normal(anchor["text"])
        and p["source"] == "ocr"
        and _box(b := p["locator"].get("bbox"))
        and max(abs(v - ref) for v, ref in zip(b, anchor["bbox"], strict=True)) <= 0.02
        for p in parts
    )


def _geometry(n, spec, blocks, pages, gold):
    issues = []

    def check(test, label):
        if not test:
            issues.append(label)

    if n != 8:
        check([p["page"] for p in pages] == list(range(1, len(gold) + 1)), "页序")
        check(
            [v["locator"].get("page") for v in blocks]
            == [i for i, g in enumerate(gold, 1) for _ in g],
            "正文所属页",
        )
        check(bool(blocks) and all(_box(p["locator"].get("bbox")) for p in blocks), "原页框")
        routes = (
            [p["route"] for p in spec["pages"]]
            if "pages" in spec
            else ["native"] * len(gold)
            if n == 11
            else ["page_ocr"]
        )
        check([p["route"] for p in pages] == routes, "分流")
        check(
            [p.get("ocr_calls") for p in pages] == [int(r != "native") for r in routes], "OCR 次数"
        )
        if n in {3, 6, 7, 11}:
            check(all(p["source"] == "native" for p in blocks), "原生来源")
    if n == 4:
        check(_anchor(blocks, spec["pages"][0]["anchor"]), "签收原句位置")
        check([b["source"] for b in blocks] == ["ocr"] * 4 + ["native"], "正文与原生页码")
    if n == 5:
        pic = spec["pages"][2]["image"]
        a, b = pic["lines"]
        x, y, r, t = pic["bbox"]
        parts = [p for p in blocks if p["locator"].get("page") == 3]
        check(
            [i for i, p in enumerate(parts, 1) if p["source"] == "ocr"] == list(range(a, b + 1)),
            "截图段顺序",
        )
        check(
            all(
                p["source"] == ("native" if p["locator"].get("page") == 1 else "ocr")
                for p in blocks
                if p["locator"].get("page") != 3
            ),
            "整页来源",
        )
        check(
            all(
                (lo := p["locator"].get("bbox"))
                and x <= lo[0] < lo[2] <= r
                and y <= lo[1] < lo[3] <= t
                for p in parts[a - 1 : b]
            ),
            "截图原图区域",
        )
    if n == 6:
        check(
            [p["locator"].get("column") for p in blocks[1:]]
            == [i for i, c in enumerate(spec["pages"][0]["columns"], 1) for _ in c],
            "左右分栏",
        )
    if n == 8:
        check(
            [p["locator"].get("paragraph") for p in blocks if p["kind"] != "table_row"]
            == [1, 2, 3, 4, 4, 4, 5],
            "正文段号",
        )
        check(blocks and blocks[0]["kind"] == "heading" and blocks[0]["level"] == 1, "标题级别")
        figs = [p for p in blocks if p["source"] == "ocr"]
        check(
            len(figs) == 3
            and all(
                p["locator"].get("figure") == 1
                and p["locator"].get("paragraph") == 4
                and _box(p["locator"].get("bbox"))
                for p in figs
            ),
            "第 4 段截图",
        )
    if n == 9:
        check(_anchor(blocks, spec["anchor"]), "倾斜原图位置")
        check(
            pages and abs(pages[0].get("angle", 0) - spec["deskew_clockwise_degrees"]) <= 1,
            "校正方向",
        )
    return issues


def grade(case, data, ready):
    n = int(case["id"][-2:])
    spec = case["expect"]
    blocks, pages = data["blocks"], data["pages"]
    gold = _gold(spec)
    issues = _geometry(n, spec, blocks, pages, gold)
    metrics = data.get("metrics", {})
    if n == 8 and metrics.get("ocr_calls") != 1:
        issues.append("截图调用次数")
    by_page = {}
    for block in blocks:
        by_page.setdefault(block["locator"].get("page", 1), []).append(block["text"])
    chars = errors = missed = duplicates = 0
    bad_pages = []
    hits = total = 0
    keys = KEYS.get(n) or {i: [x] for i, x in enumerate(spec["page_ids"], 1)}
    for i in sorted(set(range(1, len(gold) + 1)) | set(by_page)):
        expected = list(map(normal, gold[i - 1])) if 1 <= i <= len(gold) else []
        actual = list(map(normal, by_page.get(i, [])))
        if expected != actual:
            bad_pages.append(i)
        a, b = "".join(expected), "".join(actual)
        chars += len(a)
        errors += edits(a, b)
        missed += sum((Counter(expected) - Counter(actual)).values())
        duplicates += sum(
            max(0, count - expected.count(line))
            for line, count in Counter(actual).items()
            if line in expected
        )
        for value in keys.get(i, []):
            total += 1
            hits += any(normal(value) in actual_line for actual_line in actual)
    if bad_pages:
        issues.append("原文或顺序")
    if hits != total:
        issues.append("关键短语")
    cells = matched = 0
    if n in (7, 8):
        matrix = spec["pages"][0]["table"] if n == 7 else spec["blocks"][2]["rows"]
        rows = [b for b in blocks if b["kind"] == "table_row"]
        for i, row in enumerate(matrix):
            for j, val in enumerate(row):
                cells += 1
                if i < len(rows) and j < len(rows[i]["cells"]):
                    matched += normal(rows[i]["cells"][j]) == normal(val)
        if (
            matched != cells
            or len(rows) != len(matrix)
            or any(
                row["locator"].get("table") != 1
                or row["locator"].get("row") != i
                or len(row["cells"]) != len(matrix[0])
                or (
                    n == 7
                    and (
                        len(row["locator"].get("cell_boxes", [])) != len(matrix[0])
                        or not all(_box(b) for b in row["locator"]["cell_boxes"])
                    )
                )
                for i, row in enumerate(rows, 1)
            )
        ):
            issues.append("表格结构与单元格")
    intercepted = not ready and bool(data["review"])
    correct = ready and not issues and not data["review"]
    outcome = (
        "正确解析"
        if correct
        else "错误放行"
        if ready
        else "拦截待复核"
        if intercepted
        else "执行失败"
    )
    passed = n != 10 and correct
    if n == 10:
        # 空结果、直接跳过 OCR 或无原图定位都不能作为成功的风险拦截。
        attempted = (
            data.get("quality") == "needs_review"
            and len(pages) == 1
            and pages[0].get("page") == 1
            and pages[0].get("route") == "page_ocr"
            and pages[0].get("ocr_calls") == 1
            and [pages[0].get("width"), pages[0].get("height")] == spec["size_px"]
            and bool(blocks)
            and normal(blocks[0]["text"]) == normal(spec["text"][0])
            and all(
                b["source"] == "ocr"
                and b["locator"].get("page") == 1
                and _box(b["locator"].get("bbox"))
                for b in blocks
            )
        )
        passed = intercepted and attempted
        if not attempted:
            issues.append("缺少模糊件的实际识别、标题或原图定位")
    return {
        "id": case["id"],
        "format": TYPES[n],
        "passed": passed,
        "correct": correct,
        "outcome": outcome,
        "reference_chars": chars,
        "edits": errors,
        "cer": errors / chars,
        "key_hits": hits,
        "keys": total,
        "cell_hits": matched,
        "cells": cells,
        "unmatched_lines": missed,
        "duplicates": duplicates,
        "mismatched_pages": bad_pages,
        "issues": issues,
        "review": data["review"],
    }
