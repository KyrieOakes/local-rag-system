"""二次核验使用相同候选，决策不得注入新编号或改写证据。"""

import json

import pytest

from backend.app.judge import FOLLOWUP, PROMPTS, REVIEW, Judgment, parse_decision
from backend.app.semantic_review import review


def quotes(*texts):
    return [{"document_id": str(i), "title": "摘录", "quote": text} for i, text in enumerate(texts)]


@pytest.mark.parametrize("operation", [FOLLOWUP, REVIEW])
def test_m7_json_object_examples_obey_strict_protocol(operation):
    examples = [line for line in PROMPTS[operation].splitlines() if line.startswith("{")]
    assert examples
    for line in examples:
        parse_decision(json.loads(line), operation, 1)


def test_review_checks_only_risk_and_never_expands_input():
    rows = quotes("第一批订单已经交付。", "第二批订单计划于周二交付。")
    initial = Judgment(action="answer", ids=[1])
    seen = []

    def second(payload):
        seen.append(payload)
        return Judgment(action="partial", ids=[2])

    result, meta = review("第二批订单是否已交付？", "topic", rows, initial, "selective", second)
    assert meta["requested"] and result.ids == [2] and meta["flags"]
    assert seen[0]["initial"] == initial.model_dump()
    assert [p[1] for d in seen[0]["documents"] for p in d["lines"]] == [r["quote"] for r in rows]
    result, meta = review(
        "接待地点在哪？", "topic", quotes("接待地点在一楼。"), initial, "selective", second
    )
    assert not meta["requested"] and len(seen) == 1 and result == initial
    with pytest.raises(ValueError):
        review(
            "上线完成了吗？",
            "topic",
            rows,
            initial,
            "selective",
            lambda _: Judgment(action="answer", ids=[3]),
        )


def test_review_can_replace_a_rate_and_recover_a_missing_measurement_in_one_pass():
    rows = quotes("甲线每小时产出 80 件。", "乙线昨日产出 420 件。", "丙线昨日产出 390 件。")
    initial = Judgment(action="answer", ids=[1, 2])
    calls = []

    def second(payload):
        calls.append(payload)
        return Judgment(action="partial", ids=[2, 3])

    result, meta = review(
        "甲、乙、丙三条线昨天各产出多少件？", "topic", rows, initial, "selective", second
    )
    assert meta["requested"] and len(calls) == 1
    assert calls[0]["initial"] == initial.model_dump()
    assert [d["lines"] for d in calls[0]["documents"]] == [
        [[i, row["quote"]]] for i, row in enumerate(rows, 1)
    ]
    assert result == Judgment(action="partial", ids=[2, 3])


def test_schedule_guard_cannot_expand_selection_with_a_different_environment():
    rows = quotes("生产环境计划周三发布。", "测试环境计划周一发布。")
    initial = Judgment(action="answer", ids=[1])
    result, meta = review("生产环境哪天发布？", "topic", rows, initial, "rules", pytest.fail)
    assert not meta["requested"] and result == initial


def test_review_preserves_unresolved_conflict_after_dropping_out_of_scope_addition():
    rows = quotes("生产环境建议周三发布。", "测试环境计划周一发布。", "生产环境建议周五发布。")
    initial = Judgment(action="answer", ids=[1])
    result, _ = review(
        "生产环境最终哪天发布？",
        "topic",
        rows,
        initial,
        "selective",
        lambda _: Judgment(action="clarify", ids=[1, 2, 3]),
    )
    assert result == Judgment(action="clarify", ids=[1, 3])


def test_rule_guard_does_not_promote_suggestions_or_mix_units():
    initial = Judgment(action="answer", ids=[1])

    def unexpected(_):
        raise AssertionError("基础路径和规则路径不应额外派发")

    for q, text in [
        ("延迟是多少毫秒？", "服务在七秒后返回。"),
        ("生产环境部署了吗？", "测试环境已部署。"),
        ("单价多少元？", "库存共五件。"),
    ]:
        rows = quotes(text)
        assert review(q, "topic", rows, initial, "basic", unexpected)[0] == initial
        decision, meta = review(q, "topic", rows, initial, "rules", unexpected)
        assert decision.action == "abstain" and meta["flags"]
    decision, meta = review(
        "是否已发布？", "topic", quotes("尚未发布，计划下周验证。"), initial, "rules", unexpected
    )
    assert decision == initial and "status" in meta["flags"]


@pytest.mark.parametrize(
    ("relation", "option"), [("choose", 0), ("choose", 3), ("new", 1), ("continue", True)]
)
def test_followup_protocol_rejects_invalid_choices(relation, option):
    with pytest.raises(ValueError):
        parse_decision(
            {
                "relation": relation,
                "option": option,
                "operation": "topic",
                "time": "selected",
                "rerank": False,
            },
            FOLLOWUP,
            2,
        )
