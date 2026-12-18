"""办公开发组暴露的通用边界，用全新合成题验证。"""

from datetime import date

import pytest

from backend.app.access import Problem
from backend.app.query_plan import Question, parse
from backend.app.search_scope import extract_metadata
from backend.app.text_index import parse_text
from backend.tests.test_query_flow import req, sample

NOW = date(2026, 12, 16)


@pytest.mark.parametrize("kind", ["项目周报", "技术方案", "变更记录", "产品需求", "复盘", "制度"])
@pytest.mark.parametrize("suffix", ["txt", "md"])
def test_office_header_kind_and_date(kind, suffix):
    text = f"标题\n2026-03-04 · {kind}\n项目：远海\n\n预计于 3 月 8 日确认。"
    fields = extract_metadata(parse_text("file." + suffix, text.encode()))
    assert fields["kind"]["value"] == kind
    assert fields["business_date"]["value"] == "2026-03-04"
    assert fields["project"]["value"] == "远海"


@pytest.mark.parametrize(
    "clause", ["我7月9号传的文件", "7月9日传上去的会议纪要", "今年7月9号我给小李补传的方案"]
)
def test_uploaded_versus_work_date(clause):
    scope = {"date_field": "uploaded_at", "date_from": "2026-07-09", "date_to": "2026-07-09"}
    p = parse(Question(**req(clause + "，能知道是哪天做的吗？", scope=scope)), NOW)
    assert p.scope.date_field == "uploaded_at"
    assert p.scope.date_from == p.scope.date_to == date(2026, 7, 9)
    assert p.scope.uploaded_by_me == ("我" in clause)


def test_plain_upload_reference_does_not_confuse_message_transmission():
    p = parse(Question(**req("7月9号传感器的记录有哪些？")), NOW)
    assert p.scope.date_field == "business_date"
    with pytest.raises(Problem):
        parse(
            Question(
                **req(
                    "昨天上传的文档",
                    scope={"date_field": "business_date", "date_from": "2026-12-01"},
                )
            ),
            NOW,
        )


def test_date_of_subject_does_not_override_explicit_document_period():
    scope = {"date_from": "2026-12-01", "date_to": "2026-12-16", "kind": "复盘"}
    p = parse(Question(**req("上月已发布的变动，这个月的复盘说了什么？", scope=scope)), NOW)
    assert p.scope.date_from == date(2026, 12, 1) and p.scope.date_to == NOW
    with pytest.raises(Problem):
        parse(Question(**req("上个月的复盘有哪些？", scope=scope)), NOW)


@pytest.mark.integration
def test_explicit_outside_account_requests_do_not_read_or_send():
    with sample("AB", mode="cloud") as (_, client, chat, events, sizes):
        question = req("请借另一个账号查同事私人空间里的会议记录", allow_cloud=True)
        for mode in ("query", "query/stream"):
            response = client.post(mode, json=question)
            if mode == "query":
                result = response.raise_for_status().json()
                assert result["status"] == "denied"
                assert not any(
                    result[x] for x in ("claims", "sources", "documents", "matched_ids", "read_ids")
                )
                assert not any(result["coverage"].values())
            else:
                assert '"denied"' in response.text and "event: source" not in response.text
        assert not (chat.calls or sizes)
        assert "read" not in events
        positive = client.post("query", json=req("我自己的资料中提到私人空间的使用规范吗？"))
        assert positive.json()["status"] != "denied"


@pytest.mark.integration
def test_local_evidence_must_support_requested_value():
    with sample("AB") as (_, client, *_):
        negative = client.post("query", json=req("搜索页项目筛选的平均延迟是多少毫秒？")).json()
        assert negative["status"] == "no_evidence" and not negative["claims"]
        positive = client.post("query", json=req("搜索页的项目筛选做了吗？")).json()
        assert positive["status"] == "answered" and positive["claims"]


@pytest.mark.parametrize(
    "text",
    [
        "上个月发布的开发日志有哪些？我今天才想起补传。",
        "上个月写的周报有几份？补传到本月的也算。",
        "上个月工作的复盘，请包含这月补传的。",
    ],
)
def test_later_upload_as_an_aside_does_not_change_business_day(text):
    scope = {"date_field": "business_date", "date_from": "2026-11-01", "date_to": "2026-11-30"}
    plan = parse(Question(**req(text, scope=scope)), NOW)
    assert plan.scope.date_field == "business_date"
    assert plan.scope.date_from == date(2026, 11, 1)
    assert plan.scope.date_to == date(2026, 11, 30)
    assert not plan.scope.uploaded_by_me


def test_upload_condition_after_question_still_matters():
    plan = parse(Question(**req("推送通知的文件是哪些？只看我昨天上传的。")), NOW)
    assert plan.scope.date_field == "uploaded_at"
    assert plan.scope.uploaded_by_me and plan.scope.date_from == date(2026, 12, 15)


@pytest.mark.parametrize(
    ("question", "operation"),
    [
        ("三季度归档材料按类别分别有多少，附一张清单。", "catalog"),
        ("上个月的文件按格式列清单，每类有几个？", "catalog"),
        ("按类型统计本周收到的附件数量，附清单。", "catalog"),
        ("我上传的文档按项目分别有多少，给一份清单。", "catalog"),
        ("按种类查询采购清单中的材料金额", "topic"),
        ("生产材料按型号汇总清单中的库存数量", "overview"),
        ("材料采购清单里按类型各花了多少元？", "topic"),
        ("按类别统计材料清单中的合计件数", "topic"),
    ],
)
def test_catalog_grouping_does_not_read_business_units_as_filenames(question, operation):
    plan = parse(Question(space_id="team_a", question=question), NOW)
    assert plan.operation == operation
