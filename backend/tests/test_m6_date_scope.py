"""只用新编问题区分入库时间和业务时间，不从固定组提取问法。"""

from datetime import date

import pytest

from backend.app.access import Problem
from backend.app.query_plan import Question, parse

NOW = date(2026, 10, 10)
SCOPE = {
    "date_field": "uploaded_at",
    "date_from": "2026-10-03",
    "date_to": "2026-10-07",
    "project": "青山",
    "uploaded_by_me": True,
}


def plan(text, scope=SCOPE):
    return parse(Question(question=text, space_id="team_a", scope=scope), NOW).scope


@pytest.mark.parametrize("verb", ["入库的", "导入的", "传到资料库的", "放进知识库的"])
def test_upload_filter_intersects_import_window(verb):
    result = plan(f"2026年10月5日至10月9日我{verb}文档，哪些是工作日志？")
    assert result.date_field == "uploaded_at"
    assert result.date_from == date(2026, 10, 5)
    assert result.date_to == date(2026, 10, 7)
    assert result.project == "青山" and result.uploaded_by_me


@pytest.mark.parametrize(
    "question",
    [
        "按工作日期查2026年10月5日的会议纪要",
        "2026年10月5日发生了什么？",
        "2026年10月5日的日志提到了导入异常吗？",
        "2026年10月5日的入库单有几份？",
        "2026年10月1日我导入的文件清单",
    ],
)
def test_explicit_date_conflicts_still_fail_closed(question):
    with pytest.raises(Problem) as exc:
        plan(question)
    assert exc.value.code == "conflicting_scope"


def test_ingestion_words_alone_are_not_an_upload_date():
    for text in ("今天的仓库入库记录", "昨天开会时讨论导入格式", "昨天原料入库的数量是多少"):
        assert plan(text, {}).date_field == "business_date"


@pytest.mark.parametrize(
    "text",
    [
        "筛选2026年10月5日的文件，有哪些？",
        "请按已选时间统计2026年10月5日的资料。",
        "2026年10月5日至10月7日，我传过哪些会议纪要？",
    ],
)
def test_unmarked_date_keeps_explicit_upload_filter(text):
    scope = plan(text)
    assert scope.date_field == "uploaded_at" and scope.uploaded_by_me
    assert scope.date_from == date(2026, 10, 5)
    assert scope.date_to <= date(2026, 10, 7) and scope.project == "青山"


@pytest.mark.parametrize(
    "text",
    [
        "2026年10月5日我都完成了哪些工作？",
        "按会议日期找2026年10月5日的资料",
        "2026年10月5日开的会讨论了什么？",
        "2026年10月5日的开发日志里有哪些问题？",
    ],
)
def test_work_event_does_not_inherit_upload_time(text):
    with pytest.raises(Problem, match="范围"):
        plan(text)
