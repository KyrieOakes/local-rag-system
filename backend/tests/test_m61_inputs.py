"""独立证据上下文和时间约束，不改动历史回归。"""

from datetime import date

import pytest

from backend.app.access import Problem
from backend.app.judge import EVIDENCE, Intent, evidence_payload
from backend.app.query_plan import Question, parse
from backend.tests.test_cloud_judge import YES, Spy, evidence, reply, simulated

DAY = date(2026, 12, 17)
TOPIC = Intent(operation="topic", time="selected", rerank=False)


def test_same_month_range_intersects_pinned_scope_and_uses_uploader():
    body = Question(
        space_id="team_a",
        question="看看我 6 月 6 到 8 号上传的资料",
        scope={"date_field": "uploaded_at", "date_from": "2026-06-04", "date_to": "2026-06-07"},
    )
    result = parse(body, DAY, intent=TOPIC)
    assert result.scope.date_from == date(2026, 6, 6) and result.scope.date_to == date(2026, 6, 7)
    assert result.scope.uploaded_by_me


@pytest.mark.parametrize(
    "q", ["6月6日到9号发生了什么", "2026年2月2日到30号做了什么", "2026年2月8日至3号发生了什么"]
)
def test_invalid_range_never_becomes_just_the_first_day(q):
    with pytest.raises(Problem):
        parse(Question(space_id="team_a", question=q), DAY, intent=TOPIC)


def test_before_model_evidence_has_verified_scope_context_only():
    seen = []

    def inspect(request):
        seen.append(evidence(request))
        return reply(YES)

    judge = simulated(inspect)
    row = {
        "document_id": "private",
        "title": "验收",
        "heading_path": ["试验", "二轮"],
        "business_date": "2026-11-07",
        "uploaded_at": "2026-11-08T21:00:00+00:00",
        "locator": {"columns": ["属性", "值"]},
        "quote": "数量为两份。",
    }
    judge.judge(
        EVIDENCE,
        evidence_payload("试验几份？", "topic", [row]),
        model_id="1",
        meter=Spy(),
        cancelled=lambda: False,
    )
    doc = seen[0]["documents"][0]
    assert doc["lines"] == [[1, row["quote"]]] and doc["upload_date"] == "2026-11-09"
    assert doc["business_date"] == "2026-11-07" and "private" not in str(doc)
    assert "二轮" in doc["context"]["1"] and "属性" in doc["context"]["1"]
