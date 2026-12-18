"""云端默认路径的调用时机与证据预算。所有模型由 MockTransport 或替身提供。"""

import json
from datetime import date

import pytest

from backend.app.judge import Intent
from backend.app.query_plan import Question, parse
from backend.testing import live_server
from backend.tests.test_cloud_judge import PLAN, body, library, pick, simulated
from backend.tests.test_reading_cache import _batch, _task, _work
from tests.m1 import Upload, authenticated
from tests.m4_replay import scenario


@pytest.mark.parametrize("prefix", ["", "2026年11月2日到5日"])
def test_identifier_cannot_be_counted_as_the_whole_catalog(prefix):
    q = Question(space_id="team_a", question=prefix + "工单 QH-052 还需补发多少？")
    advice = Intent(operation="catalog", time="selected", rerank=False)
    assert parse(q, date(2026, 12, 17), intent=advice).operation == "topic"


@pytest.mark.integration
def test_invalid_hard_constraints_do_not_consume_a_model_call():
    with library(lambda _: PLAN) as (http, calls, _):
        for question, code in [
            ("请总结本批资料", "batch_required"),
            ("我写的记录", "author_unknown"),
            ("2026年2月30日的材料", "invalid_date"),
        ]:
            for url in ("query", "query/stream"):
                res = http.post(url, json=body(question))
                if url == "query":
                    assert res.status_code == 422 and res.json()["code"] == code
                else:
                    assert code in res.text and "event: source" not in res.text
        assert calls == []


@pytest.mark.integration
def test_stable_display_name_does_not_reuse_other_cloud_config():
    def decide(data):
        if "documents" not in data:
            return dict(PLAN, operation="overview")
        return {"action": "clarify", "ids": [pick(data, "门岗"), pick(data, "仓管")]}

    with library(decide) as (http, calls, server):
        req = body("签收最终以谁为准？")
        clarify = http.post("query", json=req).raise_for_status().json()["clarification"]
        req["feedback"] = {"id": clarify["id"], "revision": clarify["revision"], "option_id": "1"}
        for model, mode in [("qwen3.7-plus-other", "semantic"), ("qwen3.7-plus", "auto")]:
            chat = simulated(lambda _: pytest.fail("旧的选择不能触发模型调用"), model_name=model)
            with (
                live_server(settings=server.settings, chat=chat, planner_mode=mode) as other,
                authenticated(other) as client,
            ):
                assert client.post("query", json=req).status_code == 409
        result = http.post("query", json=req).raise_for_status().json()
        assert result["judgment"]["action"] == "selected" and len(calls) == 2


@pytest.mark.integration
def test_unusable_long_batch_never_pays_for_a_discarded_summary():
    with scenario() as s:
        text = "\n".join(f"材料 {i} 已登记入库。" for i in range(129))
        batch, _ = _batch(s, Upload("长文.md", text.encode()))
        path = _task(s, batch)
        assert _work(s)
        [item] = s.client.get(path).raise_for_status().json()["items"]
        assert not s.replay.calls
        assert item["status"] == "failed" and "预算" in item["message"]
        assert not _work(s)


def test_count_utf8_and_escaped_fields_in_evidence_budget():
    from backend.app.judge import fit_evidence

    rows = [
        {
            "document_id": str(i),
            "title": "题" * 100,
            "heading_path": ["章" * 96],
            "quote": "文" * 218 + "。",
            "business_date": "2026-12-17",
            "uploaded_at": "2026-12-17T09:00:00+08:00",
        }
        for i in range(100)
    ]
    question = "请总结各篇材料中与此有关的事实" + "汉" * 2000
    payload, limit = fit_evidence(question, "overview", rows)
    assert len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()) <= 131072
    assert 0 < limit <= 100
    assert [line for doc in payload["documents"] for line in doc["lines"]] == [
        [i + 1, rows[i]["quote"]] for i in range(limit)
    ]
