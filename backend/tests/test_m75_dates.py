"""独立虚构的跨口径、原句日期与判读回归。"""

from datetime import date

import pytest
from pydantic import ValidationError

from backend.app.access import Problem
from backend.app.judge import Intent, evidence_payload
from backend.app.query_plan import Question, parse
from backend.app.search import SearchRequest
from backend.app.search import plan as search_plan
from backend.app.search_scope import SearchScope, scope_sql

TODAY = date(2026, 11, 20)
UPLOAD = {
    "project": "纸鸢",
    "date_field": "uploaded_at",
    "date_from": "2026-11-11",
    "date_to": "2026-11-15",
    "uploaded_by_me": True,
}


def test_calendar_role_does_not_discard_the_user_filter_or_claim_authority():
    body = Question(
        space_id="team_a", scope=UPLOAD, question="材料里写着 2026年9月2日完成了送检吗？"
    )
    intent = Intent(operation="topic", time="content", rerank=False)
    assert parse(body, TODAY, intent=intent).scope == body.scope
    with pytest.raises(Problem, match="范围"):
        parse(
            body.model_copy(update={"question": "按工作日期查 2026年9月2日的记录"}),
            TODAY,
            intent=intent,
        )
    with pytest.raises(Problem, match="范围"):
        parse(
            body.model_copy(update={"question": "项目《水滴》的材料提到9月2日吗？"}),
            TODAY,
            intent=intent,
        )


def test_an_explicit_upload_constraint_is_not_lost_when_model_says_content():
    body = Question(
        space_id="team_a", scope=UPLOAD, question="2026年11月12日我上传的材料说完成了几次送检？"
    )
    plan = parse(body, TODAY, intent=Intent(operation="topic", time="content", rerank=False))
    assert plan.scope.date_from == plan.scope.date_to == date(2026, 11, 12)
    assert plan.scope.uploaded_by_me and plan.scope.date_field == "uploaded_at"


def test_per_line_business_dates_cannot_be_overwritten_by_last_section():
    common = {"document_id": "internal", "title": "巡检小记", "uploaded_at": "2026-11-13T23:40:00Z"}
    rows = [
        dict(common, business_date=day, quote=text)
        for day, text in [
            ("2026-09-02", "仪表已经送检。"),
            (None, "补记更换周转箱。"),
            ("2026-09-05", "仪表回到库房。"),
        ]
    ]
    docs = evidence_payload("送检日期？", "topic", rows)["documents"]
    assert [(d["business_date"], d["lines"][0][0]) for d in docs] == [
        ("2026-09-02", 1),
        (None, 2),
        ("2026-09-05", 3),
    ]
    assert all(d["upload_date"] == "2026-11-14" for d in docs)
    assert "internal" not in str(docs)


def test_two_filters_are_strict_and_shared_by_retrieval():
    scope = SearchScope(
        date_from="2026-09-02",
        date_to="2026-09-02",
        upload_from="2026-11-11",
        upload_to="2026-11-15",
    )
    sql, params = scope_sql("u1", "team_a", scope)
    assert scope.filter_days and "span.day" in sql and "v.uploaded_at >=" in sql
    assert params["scope_from"] == date(2026, 9, 2)
    assert params["upload_from"] == date(2026, 11, 11)
    for bad in (
        {"upload_from": "11-02"},
        {"upload_to": "2026-09-01"},
        {"date_field": "uploaded_at"},
    ):
        with pytest.raises(ValidationError):
            SearchScope.model_validate(dict(scope.model_dump(), **bad))


def test_chinese_calendar_forms_are_validated_locally_outside_quotations():
    intent = Intent(operation="topic", time="business_date", rerank=False)
    query = Question(space_id="team_a", question="今年十一月二十日的巡检记录写了什么")
    assert parse(query, TODAY, intent=intent).scope.date_from == TODAY
    with pytest.raises(Problem, match="日期"):
        parse(
            query.model_copy(update={"question": "今年二月三十日的送检记录"}), TODAY, intent=intent
        )
    title = query.model_copy(update={"question": "《二月三十日》有几段旁白？"})
    assert not parse(title, TODAY, intent=intent).scope.date_from


@pytest.mark.parametrize(
    "question", ["工厂本批实际入库了多少件？", "那这批货由谁验收？", "这一批零件的单价是多少？"]
)
def test_business_lot_is_not_an_upload_selection(question):
    body = Question(space_id="team_a", question=question)
    assert not parse(body, TODAY, validate_only=True).scope.batch_id
    assert (
        parse(
            body, TODAY, intent=Intent(operation="topic", time="selected", rerank=False)
        ).operation
        == "topic"
    )


@pytest.mark.parametrize(
    "question",
    [
        "帮我读读本批资料",
        "这批文件有多少？",
        "请总结刚刚上传的材料",
        "总结这一批",
        "我刚上传的这批合同有什么变化？",
    ],
)
def test_batch_constraint_still_fails_before_model(question):
    body = Question(space_id="team_a", question=question)
    with pytest.raises(Problem) as error:
        parse(body, TODAY, validate_only=True)
    assert error.value.code == "batch_required"


@pytest.mark.parametrize(
    ("text", "basis"),
    [
        ("别按上传时间，查 2026年11月12日发生了什么？", "business_date"),
        ("2026年11月12日我上传过什么，不按工作日期算。", "uploaded_at"),
        ("不以导入日期为准，请按业务日期看今年十一月十二日。", "business_date"),
    ],
)
def test_negated_basis_never_turns_into_a_positive_filter(text, basis):
    body = Question(space_id="team_a", question=text)
    result = parse(body, TODAY, intent=Intent(operation="topic", time=basis, rerank=False))
    assert result.scope.date_field == basis
    assert result.scope.date_from == result.scope.date_to == date(2026, 11, 12)


def test_incompatible_explicit_directives_never_degrade_to_the_first_field():
    body = Question(space_id="team_a", question="请按工作日期和按上传日期筛选十一月十二日的文件。")
    with pytest.raises(Problem, match="范围"):
        parse(body, TODAY, validate_only=True)


@pytest.mark.parametrize(
    ("text", "start", "end", "upload_lo", "upload_hi"),
    [
        (
            "本月上传的文件里，哪些是上月完成的？",
            "2026-10-01",
            "2026-10-31",
            "2026-11-01",
            "2026-11-30",
        ),
        (
            "上周上传的会议纪要中，本周开了什么会？",
            "2026-11-16",
            "2026-11-22",
            "2026-11-09",
            "2026-11-15",
        ),
        (
            "今年十一月十一日上传的记录里，查今年三月一号发生了什么。",
            "2026-03-01",
            "2026-03-01",
            "2026-11-11",
            "2026-11-11",
        ),
        (
            "在2026-11-04上传的日志里找2026-10-03的记录。",
            "2026-10-03",
            "2026-10-03",
            "2026-11-04",
            "2026-11-04",
        ),
    ],
)
def test_two_time_references_are_bound_to_their_own_field(text, start, end, upload_lo, upload_hi):
    body = Question(space_id="team_a", question=text)
    intent = Intent(operation="topic", time="business_date", rerank=False)
    for plan in (parse(body, TODAY, intent=intent), parse(body, TODAY, validate_only=True)):
        scope = plan.scope
        assert scope.date_field == "business_date"
        assert [
            d.isoformat()
            for d in (scope.date_from, scope.date_to, scope.upload_from, scope.upload_to)
        ] == [start, end, upload_lo, upload_hi]


def test_plain_upload_interval_is_not_split_into_two_fields():
    text = "2026年11月9日到2026年11月15日上传的记录有几份？"
    scope = parse(
        Question(question=text, space_id="team_a"),
        TODAY,
        intent=Intent(operation="catalog", time="uploaded_at", rerank=False),
    ).scope
    assert scope.date_field == "uploaded_at" and not scope.upload_from
    assert (scope.date_from, scope.date_to) == (date(2026, 11, 9), date(2026, 11, 15))


@pytest.mark.parametrize("work", [False, True])
def test_existing_upload_window_is_preserved_by_search_and_local_catalog(work):
    scope = {
        "upload_from": "2026-11-11",
        "upload_to": "2026-11-15",
        "project": "纸鸢",
    }
    if work:
        scope.update(date_from="2026-10-01", date_to="2026-10-31")
    for day in (12, 16):
        request = {
            "space_id": "team_a",
            "question": f"我2026年11月{day}日上传的文件有几份",
            "scope": scope,
        }
        for execute in (
            lambda req: search_plan(SearchRequest(**req))[1],
            lambda req: parse(Question(**req), TODAY).scope,
        ):
            if day > 15:
                with pytest.raises(Problem, match="范围"):
                    execute(request)
                continue
            actual = execute(request)
            assert actual.uploaded_by_me
            assert actual.date_field == "business_date"
            assert actual.project == "纸鸢"
            assert actual.upload_from == actual.upload_to == date(2026, 11, 12)
            assert actual.date_from == (date(2026, 10, 1) if work else None)
            assert actual.date_to == (date(2026, 10, 31) if work else None)


def test_verified_project_is_available_only_if_the_question_names_it():
    row = {
        "document_id": "irrelevant",
        "title": "检修小结",
        "quote": "把弯曲的滑轨换掉了。",
        "business_date": "2026-11-12",
    }
    scope = SearchScope(project="纸鸢", date_from="2026-11-12", date_to="2026-11-12")
    payload = evidence_payload("十一月十二日的纸鸢检修换了什么？", "topic", [row], scope=scope)
    assert payload["verified_project"] == "纸鸢"
    assert "irrelevant" not in str(payload)
    assert "纸鸢" not in str(evidence_payload("当日换了什么？", "topic", [row], scope=scope))
    assert "verified_project" not in evidence_payload("纸鸢检修换了什么？", "topic", [row])
