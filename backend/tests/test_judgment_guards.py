"""直接证据、时间口径与同文件分歧，独立于长期评测。"""

from datetime import date

import pytest

from backend.app.access import Problem
from backend.app.judge import Intent
from backend.app.query_judgment import grouped_claims
from backend.app.query_plan import Question, parse

TODAY = date(2026, 12, 17)


@pytest.mark.parametrize("time", ["uploaded_at", "selected", "business_date"])
def test_selected_dates_are_never_extended_by_intent(time):
    body = Question(
        space_id="team_a",
        question="按工作日期看昨天的事",
        scope={
            "date_field": "uploaded_at",
            "date_from": "2026-12-14",
            "date_to": "2026-12-16",
            "uploaded_by_me": True,
        },
    )
    with pytest.raises(Problem) as exc:
        parse(body, TODAY, intent=Intent(time=time, operation="catalog", rerank=False))
    assert exc.value.code == "conflicting_scope"


def test_single_catalog_filter_does_not_assert_author():
    body = Question(
        space_id="team_a",
        question="2026年12月15日我传上来的材料，里面写的工作日期是哪天？",
        scope={
            "project": "茶园",
            "uploaded_by_me": True,
            "date_field": "uploaded_at",
            "date_from": "2026-12-01",
            "date_to": "2026-12-17",
        },
    )
    intent = Intent(time="selected", operation="catalog", rerank=False)
    result = parse(body, TODAY, intent=intent)
    assert result.operation == "catalog" and result.scope.uploaded_by_me
    assert result.scope.project == "茶园" and result.scope.date_field == "uploaded_at"
    assert result.scope.date_from == result.scope.date_to == date(2026, 12, 15)


def test_no_authority_from_model_even_at_high_confidence():
    intent = Intent(time="selected", operation="overview", rerank=True)
    with pytest.raises(Problem):
        parse(Question(space_id="team_a", question="我撰写的记录"), TODAY, intent=intent)
    with pytest.raises(Problem):
        parse(
            Question(space_id="team_a", question="项目《北》的资料", scope={"project": "南"}),
            TODAY,
            intent=intent,
        )


def test_merge_verbatim_duplicates_keeps_all_locations_and_distinct_negation():
    claims = list(
        grouped_claims(
            [
                {"id": "s1", "quote": "还未发货。"},
                {"id": "s2", "quote": "已发货。"},
                {"id": "s3", "quote": "还未发货。"},
            ]
        )
    )
    assert claims == [
        {"text": "还未发货。", "source_ids": ["s1", "s3"]},
        {"text": "已发货。", "source_ids": ["s2"]},
    ]
