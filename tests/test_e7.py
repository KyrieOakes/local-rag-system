"""E7 只测离线评分、分母、计量和脱敏，不创建数据库或发起请求。"""

import json
from collections import Counter

import pytest

from evaluation import e7


def result(action, ids, elapsed=10):
    return {"decision": {"action": action, "ids": ids}, "elapsed_ms": elapsed, "error": None}


def test_frozen_cases_keep_grading_material_out_of_input(tmp_path):
    cases = e7.cases()
    assert Counter(c["category"] for c in cases) == {k: 2 for k in e7.CATEGORIES}
    for c in cases:
        rows = e7.candidates(c)
        assert [r["quote"] for r in rows] == [q for _, q in c["lines"]]
        assert all(set(r) == {"document_id", "version_id", "title", "quote"} for r in rows)
        assert all(1 <= i <= len(rows) for group in c["groups"] for i in group)
    changed = tmp_path / "other.json"
    changed.write_text(json.dumps(cases))
    with pytest.raises(ValueError, match="摘要"):
        e7.cases(changed)


def test_wrong_side_is_independent_of_line_order_and_comparisons_are_not_conflicts():
    cases = e7.cases()
    for c in cases[12:14]:
        for side, i in c["sides"].items():
            scored = e7.grade(c, result("answer", [i]))
            assert scored["wrong_side"] == side
            assert scored["missed_clarification"] and scored["false_accept"]
            assert scored["supported"] == 0 and scored["claims"] == 1
        assert e7.grade(c, result("clarify", [2, 1]))["pass"]
    assert e7.grade(cases[15], result("answer", [1, 2]))["pass"]
    assert e7.grade(cases[15], result("clarify", [2, 1]))["false_clarify"]


def test_unsupported_extras_and_unanswered_parts_are_not_credited():
    cases = e7.cases()
    wrong = e7.grade(cases[3], result("answer", [1, 2]))
    assert wrong["missing"] == [[3]] and wrong["extra"] == [2]
    assert wrong["supported"] == 1 and wrong["claims"] == 2 and not wrong["pass"]
    assert e7.grade(cases[3], result("abstain", []))["false_refusal"]
    assert e7.grade(cases[5], result("answer", [2]))["false_accept"]
    assert e7.grade(cases[2], result("abstain", []))["pass"]
    assert e7.grade(cases[2], result("answer", [1]))["false_accept"]
    for ids in ([1, 1], [0], [True], [8], []):
        with pytest.raises(ValueError):
            e7.grade(cases[0], result("answer", ids))


def test_failures_are_not_refusals_or_improvements_and_human_review_stays_open():
    fixtures = e7.cases()
    raw = {}
    for c in fixtures:
        correct = result(c["target"], [group[0] for group in c["groups"]])
        raw[c["id"]] = {mode: correct for mode in e7.MODES}
    failed = {"decision": None, "error": "chat_timeout", "elapsed_ms": 3000}
    raw["E7-13"] = dict.fromkeys(e7.MODES, failed)
    raw["E7-01"]["selective"] = failed
    raw["E7-02"]["rules"] = result("abstain", [])
    raw["E7-03"]["basic"] = result("answer", [2])
    scores = e7.score(fixtures, raw)
    arm = scores["strategies"]["selective"]
    assert arm["failure_ids"] == ["E7-01", "E7-13"]
    assert arm["clarification"] == [1, 2] and arm["false_refusal"] == 0
    assert arm["p95_ms"] == 10 and arm["failed_p95_ms"] == 3000
    assert arm["paired"]["improved"] == ["E7-03"]
    assert arm["paired"]["unpaired"] == ["E7-01", "E7-13"]
    assert scores["strategies"]["rules"]["paired"]["regressed"] == ["E7-02"]
    review = e7.manual(fixtures, raw)
    assert review.count("待签核") == 48 and "模拟" not in review
    from tests.office_judge import totals

    usage = {mode: totals([]) for mode in (*e7.MODES, "actual")}
    rendered = e7.summary(dict(scores, usage=dict(usage, issues=[]), elapsed_ms=10), 4)
    assert "人工语义支持率待签核" in rendered
    assert "执行失败 E7-01、E7-13" in rendered and "退步 E7-02" in rendered
    del raw["E7-02"]["rules"]
    with pytest.raises(ValueError):
        e7.score(fixtures, raw)


def test_review_usage_is_incremental_and_failures_remain_unpriced():
    from tests.run_e7 import STAGE, audit_usage

    first = {
        "run_id": f"{STAGE}-E7-01",
        "operation": "judge_evidence",
        "provider": "deepseek",
        "scope": "evaluation",
        "model": "deepseek-flash",
        "attempt": 1,
        "profile": "initial",
        "item_count": 2,
        "status": "success",
        "total_tokens": 30,
        "input_tokens": 20,
        "output_tokens": 10,
        "input_rate": 2,
        "output_rate": 8,
        "cached_tokens": 0,
        "cache_rate": 0.04,
        "price_version": "example",
        "estimated_cny": 0.00012,
        "actual_cny": None,
    }
    failed = dict(
        first,
        operation="judge_review",
        status="failed",
        profile="extra",
        input_tokens=None,
        output_tokens=None,
        total_tokens=None,
        estimated_cny=None,
    )
    basic = result("answer", [2])
    extra = {"requested": True, "error": "chat_timeout", "decision": None}
    raw = {"E7-01": {"basic": basic, "rules": basic, "selective": extra}}
    profiles = {"judge_evidence": "initial", "judge_review": "extra"}
    args = e7.cases()[:1], raw, profiles
    usage = audit_usage(*args, [first, failed])
    assert usage["actual"]["calls"] == 2 and usage["actual"]["failures"] == 1
    assert usage["actual"]["known_cny"] == 0.00012 and usage["actual"]["unpriced"] == 1
    assert usage["actual"]["charged_cny"] is None and not usage["issues"]
    assert usage["rules"]["calls"] == 0 and usage["selective"]["missing_tokens"] == 1
    for events in (
        [first],
        [first, first, failed],
        [first, dict(failed, profile="wrong")],
        [dict(first, run_id="M7-E7-01"), failed],
    ):
        assert audit_usage(*args, events)["issues"]


def test_offline_review_failure_never_falls_back_to_the_initial_answer():
    from backend.app.chat import ChatError
    from tests.run_e7 import _review

    case = e7.cases()[0]
    frozen = result("answer", [2])
    seen = []

    def fail(operation, payload):
        seen.append((operation, payload))
        raise ChatError("chat_timeout", "应当脱敏")

    job = (case["id"], case["question"], "topic", e7.candidates(case), fail)
    rules = _review(job, "rules", frozen)
    assert rules["error"] is None and not rules["requested"] and not seen
    failed = _review(job, "selective", frozen)
    assert len(seen) == 1 and seen[0][0] == "judge_review"
    assert seen[0][1]["initial"] == frozen["decision"]
    assert failed["decision"] is None and failed["error"] == "chat_timeout"
    assert failed["requested"] and "应当脱敏" not in str(failed)
    assert frozen == result("answer", [2])
    never_called = _review(job, "selective", dict(frozen, decision=None, error="invalid_response"))
    assert (
        len(seen) == 1 and not never_called["requested"] and never_called["failed_at"] == "initial"
    )
