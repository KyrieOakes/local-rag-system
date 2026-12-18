"""M7.5 工作日筛选必须同时约束正文、标题路径、判读上下文和追问。"""

import pytest

from backend.app.local_index import index_batch
from backend.testing import live_server
from backend.tests.test_cloud_judge import PLAN, body, evidence, reply, simulated
from backend.tests.test_local_retrieval import answer, local
from backend.worker import run_once
from tests.m1 import Upload, authenticated
from tests.m2 import send

pytestmark = pytest.mark.integration

DAY = {"date_from": "2026-09-02", "date_to": "2026-09-02"}
FILES = [
    Upload(
        "计量.md",
        "# 2026-09-01 界外客户\n界外库存十台。\n## 2026-09-02 当日计量\n计量仪表送检。".encode(),
    ),
    Upload(
        "抽检.md",
        (
            "# 巡查记录\n## 2026-09-01 界外项目\n界外库存两台。\n"
            "### 2026-09-01 至 2026-09-03 界外汇总\n归属不明。\n"
            "2026-09-02 · 开发日志\n抽检仪表送检。\n#### 当日复核\n第二批仪表送检。"
        ).encode(),
    ),
]


@pytest.fixture
def library():
    calls, recalls = [], []

    def decide(request):
        payload = evidence(request)
        calls.append(payload)
        if "previous" in payload:
            return reply(dict(PLAN, operation="overview", relation="continue", option=0))
        if "documents" not in payload:
            return reply(dict(PLAN, operation="overview"))
        ids = [n for doc in payload["documents"] for n, _ in doc["lines"]]
        return reply({"action": "answer", "ids": ids})

    lm = local(answer)
    with (
        live_server(chat=simulated(decide), embedding=lm, search_observer=recalls.append) as server,
        authenticated(server) as http,
    ):
        send(http, FILES)
        assert run_once(server.settings, lm) == len(FILES)
        while index_batch(server.settings, lm):
            pass
        yield http, calls, recalls


def test_catalog_and_both_candidate_lists_drop_other_days_but_keep_local_headings(library):
    http, _, recalls = library

    def search(scope, text=""):
        return http.post("search", json=body(text, scope=scope)).raise_for_status().json()

    catalog = search(DAY)
    assert {d["filename"]: d["title"] for d in catalog["documents"]} == {
        "计量.md": "计量.md",
        "抽检.md": "巡查记录",
    }
    response = search(DAY, "仪表送检")
    assert response["mode"] == "hybrid"
    assert len(recalls) == 1 and all(recalls[0][k] for k in ("keyword", "dense", "fused"))
    assert "界外" not in str((response, recalls))
    paths = {tuple(h["heading_path"]) for h in response["hits"] if "送检" in h["body"]}
    assert paths == {("2026-09-02 当日计量",), ("巡查记录",), ("巡查记录", "当日复核")}

    # 未按工作日筛选时，原始目录标题与章节路径都应保留。
    unrestricted = search({"date_field": "uploaded_at", "date_from": "2000-01-01"}, "仪表送检")
    assert "界外客户" in str(unrestricted) and "界外项目" in str(unrestricted)
    assert "界外汇总" in str(unrestricted)
    first_day = search({"date_from": "2026-09-01", "date_to": "2026-09-01"})
    assert "2026-09-01 界外客户" in str(first_day["documents"])

    # 两天都入选，日期不明的条目仍不入选；第一天的标题也不能贴到第二天的片段上。
    both_days = search(
        {"date_from": "2026-09-01", "date_to": "2026-09-02", "upload_from": "2000-01-01"},
        "仪表送检",
    )
    assert "界外汇总" not in str(both_days) and "归属不明" not in str(both_days)
    sent = [h for h in both_days["hits"] if "送检" in h["body"]]
    assert "界外" not in str(sent) and {tuple(h["heading_path"]) for h in sent} == paths


def test_title_scope_covers_answers_judge_and_followup(library):
    http, calls, _ = library
    for text, scope in (("请概述仪表送检情况", DAY), ("还有哪些细节？", {})):
        result = (
            http.post("query", json=body(text, scope=scope, conversation_id="day-title"))
            .raise_for_status()
            .json()
        )
        assert result["status"] == "answered"
        assert {s["quote"] for s in result["sources"]} == {
            "计量仪表送检。",
            "抽检仪表送检。",
            "第二批仪表送检。",
        }
        assert "界外" not in str(result)
    assert any("previous_titles" in call for call in calls)
    assert "界外" not in str(calls)
    assert "巡查记录" in str(calls) and "当日复核" in str(calls)
