"""M7.5 对日期核验信息和模糊提问的有限扩读进行独立验证。"""

from types import SimpleNamespace

from backend.app.judge import Intent, fit_evidence
from backend.app.query_plan import Question
from backend.app.query_service import topic_window
from backend.tests.test_m75_dates import UPLOAD


def test_verified_dates_expose_no_scope_identifiers_or_unverified_claims():
    question = Question(space_id="team_a", question="文件提到哪天送检？", scope=UPLOAD)
    rows = [
        {
            "document_id": "private",
            "title": "交接单",
            "quote": "仪表已送检。",
            "business_date": None,
        }
    ]
    data, n = fit_evidence(question.question, "topic", rows, scope=question.scope)
    assert n == 1 and data["verified_dates"] == {"uploaded_at": ["2026-11-11", "2026-11-15"]}
    assert "private" not in str(data) and "纸鸢" not in str(data) and "team_a" not in str(data)
    assert data["documents"][0]["business_date"] is None


def test_extra_hits_require_a_vague_topic_and_budget_and_keep_order():
    candidates = [{"ordinal": i, "body": "模拟片段" + str(i)} for i in range(35)]
    question = Question(space_id="team_a", question="之前聊过的包装怎么办？")
    intent = Intent(operation="topic", time="selected", rerank=True)
    run = SimpleNamespace(
        intent=intent,
        judging=True,
        body=question,
        plan=SimpleNamespace(scope=question.scope, operation="topic"),
    )
    assert topic_window(run, candidates) == candidates[:30]
    for updated in (
        {"intent": None},
        {"judging": False},
        {"intent": intent.model_copy(update={"rerank": False})},
        {"body": question.model_copy(update={"rerank_mode": "cloud"})},
        {"body": question.model_copy(update={"question": "工单 BG-012 后来怎样了？"})},
        {
            "plan": SimpleNamespace(
                scope=question.scope.model_copy(update={"batch_id": "id"}), operation="topic"
            )
        },
    ):
        assert (
            topic_window(SimpleNamespace(**{**vars(run), **updated}), candidates) == candidates[:20]
        )
    candidates[20]["body"] = "密集段落\n" * 130
    assert topic_window(run, candidates) == candidates[:20]
    candidates[20]["body"] = "大" * 23000
    assert topic_window(run, candidates) == candidates[:20]
