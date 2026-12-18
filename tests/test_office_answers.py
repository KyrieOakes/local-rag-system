"""只用合成坐标测试 M4 观测转换；不加载正式题目、原件或标注。"""

import json
from copy import deepcopy

import pytest

from tests.office_answers import convert, diagnose

REVERSE = {"external-v1": ("D1", "V1"), "external-v2": ("D2", "V2")}


def document(n):
    return {
        "document_id": f"external-d{n}",
        "version_id": f"external-v{n}",
        "build_id": f"external-build-{n}",
        "filename": "不保存文件名",
        "title": "不保存标题",
    }


def source(n, lo, hi, sid):
    return {
        **document(n),
        "id": sid,
        "quote": "秘" * (hi - lo),
        "locator": {"start_line": 2, "end_line": 2, "start_char": lo, "end_char": hi},
    }


def answer():
    return {
        "status": "answered",
        "operation": "overview",
        "message": "不保存消息",
        "scope": {"project": "不保存项目"},
        "documents": [document(1), document(2)],
        "matched_ids": ["external-d1", "external-d2"],
        "read_ids": ["external-d1", "external-d2"],
        "coverage": {"matched": 2, "read": 2, "supported": 1, "other": "不保存额外信息"},
        "warnings": ["不保存警告"],
        "sources": [
            source(1, 5, 15, "raw-a"),
            source(2, 2, 5, "raw-b"),
            source(1, 33, 38, "raw-c"),
        ],
        "claims": [
            {"id": "不保存标识", "text": "不保存正文", "source_ids": ["raw-a", "raw-c"]},
            {"text": "不保存问题", "source_ids": ["raw-a"]},
        ],
    }


def alt(doc, version, lo, hi):
    return {"doc_id": doc, "version_id": version, "start_char": lo, "end_char": hi}


def groups(*alternatives):
    return {
        "evidence_groups": [
            {"group_id": f"g{n}", "alternatives": list(items), "fact": "不可保存事实"}
            for n, items in enumerate(alternatives)
        ]
    }


def test_mapping_and_redaction_are_independent_of_content_and_labels():
    raw = answer()
    before = deepcopy(raw)
    obs, detail = convert(raw, REVERSE)
    assert raw == before
    assert obs == {
        "status": "ok",
        "action": "answer",
        "documents": [{"doc_id": "D1", "version_id": "V1"}, {"doc_id": "D2", "version_id": "V2"}],
    }
    assert detail["status"] == "answered" and detail["operation"] == "overview"
    assert detail["coverage"] == {"matched": 2, "read": 2, "supported": 1}
    assert [r["claim_index"] for r in detail["citations"]] == [1, 1, 2]
    assert len(detail["sources"]) == 3 and detail["warning_count"] == 1
    dump = json.dumps([obs, detail], ensure_ascii=False)
    for private in ("external-", "不保存", "raw-a", "秘", "review", "ranked"):
        assert private not in dump


@pytest.mark.parametrize(
    ("raw", "action"),
    [
        ({"status": "no_evidence", "operation": "topic"}, "abstain"),
        (
            {
                "status": "clarify",
                "operation": "topic",
                "clarification": {"options": [{"label": "保密"}]},
            },
            "clarify",
        ),
        ({"status": "answered", "operation": "catalog"}, "list"),
        ({"status": "partial", "operation": "catalog"}, "list"),
        ({"status": "partial", "operation": "topic"}, None),
        ({"status": "unavailable", "operation": "topic"}, None),
        ({"code": "scope_changed"}, None),
        ({"code": "forbidden", "message": "保密"}, "deny"),
        ({"status": "denied", "message": "保密"}, "deny"),
        ({"status": "denied", "matched_ids": ["unauthorized"]}, None),
        ({"status": "no_evidence", "task": "permission", "expected_action": "deny"}, "abstain"),
    ],
)
def test_only_observed_actions_count(raw, action):
    obs, detail = convert(raw, REVERSE)
    assert obs == ({"status": "failed"} if action is None else {"status": "ok", "action": action})
    assert "保密" not in json.dumps(detail, ensure_ascii=False)


def test_neither_ranked_candidates_nor_a_page_is_a_full_inventory():
    raw = answer()
    raw["operation"] = "topic"
    assert "documents" not in convert(raw, REVERSE)[0]
    raw.update(operation="catalog", status="partial", claims=[], sources=[])
    raw["coverage"]["matched"] = 50
    assert convert(raw, REVERSE)[0] == {"status": "ok", "action": "list"}
    raw.update(
        status="answered", documents=[], matched_ids=[], read_ids=[], coverage={"matched": 0}
    )
    assert convert(raw, REVERSE)[0]["documents"] == []


@pytest.mark.parametrize("corruption", ["version", "locator", "missing", "duplicate", "build"])
def test_unknown_or_inconsistent_sources_do_not_disclose_hidden_details(corruption):
    data = answer()
    if corruption == "version":
        data["sources"][0]["version_id"] = "不可见版本"
    elif corruption == "locator":
        data["sources"][0]["locator"]["end_char"] = False
    elif corruption == "missing":
        data["claims"][0]["source_ids"] = ["不可见引用"]
    elif corruption == "duplicate":
        data["sources"][0]["id"] = "raw-b"
    else:
        data["sources"][0]["build_id"] = "不可见构建"
    obs, detail = convert(data, REVERSE)
    assert obs == {"status": "failed"}
    assert detail["invalid_source"] and detail["citations"] == detail["sources"] == []
    assert "不可见" not in json.dumps(detail, ensure_ascii=False)


def test_groups_are_conjunctive_alternatives_disjunctive_duplicates_count_once():
    _, detail = convert(answer(), REVERSE)
    gold = groups(
        [alt("D2", "V2", 44, 49), alt("D1", "V1", 5, 15)],
        [alt("D1", "V1", 9, 11)],
        [alt("D2", "V2", 2, 5)],
    )
    diag = diagnose(detail, gold)
    assert (diag["groups"], diag["hit_groups"], diag["coverage"], diag["all_hit"]) == (
        3,
        2,
        2 / 3,
        False,
    )
    assert (diag["cited_spans"], diag["extra_spans"]) == (2, 1)
    assert (diag["source_spans"], diag["source_hit_groups"], diag["extra_source_spans"]) == (
        3,
        3,
        1,
    )
    assert diag["source_all_hit"] and diag["source_coverage"] == 1
    assert "review" not in diag and "不可保存" not in str(diag)


def test_coordinates_cannot_bridge_ranges_or_cross_versions_or_files():
    _, detail = convert(answer(), REVERSE)
    gold = groups(
        [alt("D1", "V1", 5, 38)],
        [alt("D1", "old", 6, 11)],
        [alt("D2", "V1", 6, 10)],
        [alt("D1", "V1", 14, 16)],
        [alt("D1", "V1", 1, 5)],
    )
    diag = diagnose(detail, gold)
    assert diag["coverage"] == 0 and diag["extra_spans"] == 2
    assert not diag["all_hit"] and not diag["source_all_hit"]


def test_empty_gold_not_measured_and_measured_zero_remain_distinct():
    _, answered = convert(answer(), REVERSE)
    assert diagnose(answered, groups())["coverage"] is None
    _, failed = convert({"status": "unavailable", "operation": "topic"}, REVERSE)
    _, missed = convert({"status": "no_evidence", "operation": "topic"}, REVERSE)
    gold = groups([alt("D1", "V1", 1, 3)])
    assert diagnose(failed, gold)["all_hit"] is None
    assert diagnose(missed, gold)["all_hit"] is False
    assert diagnose(missed, gold)["coverage"] == 0


def test_unavailable_preserves_observed_gaps_but_denied_reveals_no_counts():
    failure = {
        "status": "unavailable",
        "operation": "overview",
        "coverage": {"matched": 3, "failed": 2},
    }
    obs, detail = convert(failure, REVERSE)
    assert obs == {"status": "failed"} and not detail["measured"]
    assert detail["coverage"] == failure["coverage"] and not detail["documents_complete"]
    _, denied = convert({"code": "forbidden", "coverage": {"matched": 99}}, REVERSE)
    assert denied["coverage"] == {} and "99" not in json.dumps(denied)


def test_two_valid_alternative_spans_never_count_as_extras():
    raw = answer()
    raw["claims"] = [{"source_ids": ["raw-a", "raw-b"]}]
    _, detail = convert(raw, REVERSE)
    gold = groups([alt("D1", "V1", 5, 15), alt("D2", "V2", 2, 5)])
    metrics = diagnose(detail, gold)
    assert metrics["all_hit"] and metrics["hit_groups"] == 1
    assert metrics["cited_spans"] == 2 and metrics["extra_spans"] == 0


def test_malformed_reverse_and_empty_inventory_fail_closed():
    malformed = {**REVERSE, "external-v1": "AB"}
    assert convert(answer(), malformed)[0] == {"status": "failed"}
    assert convert({**answer(), "documents": []}, REVERSE)[0] == {"status": "failed"}
