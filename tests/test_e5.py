"""解析评分不能把“打开成功”“被拦截”算作识别正确。"""

import copy

import pytest

from backend.app.ingestion.formats import media_type
from backend.app.ingestion.projection import parse_binary, project
from evaluation.e5 import cases, edits, grade
from evaluation.parse.check import ROOT


def test_edit_distance_counts_edits_not_string_similarity():
    assert edits("一二三四", "一五三") == 2
    assert edits("六", "一二三四六") == 4
    assert edits("", "甲乙") == 2
    assert edits("abc", "abc") == 0


def check(index):
    case = cases()[index]
    path = ROOT / case["path"]
    media = media_type(path.name)
    parsed = parse_binary(path.read_bytes(), media)
    return case, project(parsed, media)[1]


@pytest.mark.parametrize(
    "fault", ["duplicate", "skip", "swap", "amount", "blank", "bbox", "route", "row"]
)
def test_real_table_cannot_hide_errors(fault):
    case, result = check(7)
    assert grade(case, result, True)["passed"]
    parts = result["blocks"]
    if fault == "duplicate":
        parts.append(copy.deepcopy(parts[-1]))
    elif fault == "skip":
        parts.pop()
    elif fault == "swap":
        parts[1], parts[2] = parts[2], parts[1]
    elif fault == "amount":
        parts[4]["text"] = parts[4]["text"].replace("4,331", "4,331,000")
    elif fault == "blank":
        parts[4]["cells"].pop(2)
    elif fault == "bbox":
        parts[2]["locator"]["bbox"] = [0, 0, 0, 0]
    elif fault == "route":
        result["pages"][0]["ocr_calls"] = 1
    else:
        parts[2]["locator"]["row"] = 19
    bad = grade(case, result, True)
    assert bad["outcome"] == "错误放行" and not bad["passed"]


def test_blur_is_an_interception_not_successful_text():
    case = cases()[10]
    data = {"blocks": [], "review": ["缺少关键行"], "pages": []}
    assert not grade(case, data, True)["passed"]
    assert grade(case, data, False)["outcome"] == "拦截待复核"
    assert not grade(case, data, False)["correct"]
    case, result = check(9)
    assert grade(case, result, True)["passed"]
    result["blocks"][-1]["locator"]["bbox"] = [0, 0, 1, 1]
    assert not grade(case, result, True)["passed"]


@pytest.mark.parametrize(
    "fault", ["empty", "no_ocr", "missing_title", "wrong_box", "no_reason", "no_route"]
)
def test_review_gate_needs_a_real_recognition_attempt_and_original_locator(fault):
    case, result = check(10)
    assert grade(case, result, False)["passed"]
    if fault == "empty":
        result["blocks"] = []
    elif fault == "no_ocr":
        result["pages"][0]["ocr_calls"] = 0
    elif fault == "missing_title":
        result["blocks"][0]["text"] = "未知"
    elif fault == "wrong_box":
        result["blocks"][0]["locator"]["bbox"] = [1, 1, 1, 1]
    elif fault == "no_route":
        result["pages"] = []
    else:
        result["review"] = []
    assert not grade(case, result, False)["passed"]
