"""只在隔离库重现跨时间范围、日期歧义、恢复与原文投影。"""

from contextlib import contextmanager

import pytest

from backend.app.models import load_embedding
from backend.testing import live_server
from backend.tests.test_cloud_judge import PLAN, body, evidence, reply, simulated
from backend.tests.test_m75_dates import UPLOAD
from backend.worker import run_once
from tests.m1 import Upload, authenticated
from tests.m2 import send

pytestmark = pytest.mark.integration


@contextmanager
def calendar_library(role):
    calls = []

    def decide(request):
        payload = evidence(request)
        calls.append(payload)
        if "options" in payload:
            return reply(dict(PLAN, operation="overview", relation="continue", option=0))
        if "documents" not in payload:
            return reply(dict(PLAN, operation="overview", time=role))
        ids = [n for d in payload["documents"] for n, _ in d["lines"]]
        return reply({"action": "answer", "ids": ids})

    with (
        live_server(chat=simulated(decide), planner_mode="semantic") as server,
        authenticated(server) as http,
    ):
        server.set_time("2026-11-13T08:00:00+08:00")
        send(
            http,
            [
                Upload(
                    "巡检.md",
                    (
                        "# 巡检小记\n项目：纸鸢\n## 2026-09-02\n仪表送检，库管签收。\n"
                        "## 2026-09-05\n仪表归还，已入库。\n"
                    ).encode(),
                ),
                Upload(
                    "补记.txt",
                    "无日期小记\n开发日志\n项目：纸鸢\n\n另有一台旧仪表，标签未写日期。".encode(),
                ),
            ],
        )
        assert run_once(server.settings, load_embedding({})) == 2
        server.set_time("2026-11-16T00:00:00+08:00")
        send(
            http,
            [Upload("界外.md", "# 另一次\n项目：纸鸢\n## 2026-09-02\n界外仪表检修。".encode())],
        )
        assert run_once(server.settings, load_embedding({})) == 1
        server.set_time("2026-11-20T08:00:00+08:00")
        yield http, calls


def ask(http, question, **kwargs):
    return http.post("query", json=body(question, **kwargs)).raise_for_status().json()


@pytest.mark.parametrize(
    "question,scope",
    [
        ("2026年9月2日完成了什么？", UPLOAD),
        ("从上周上传的资料里，查今年九月二日发生了什么？", {"project": "纸鸢"}),
        (
            "十一月十三日上传的资料分别写了什么？",
            {"project": "纸鸢", "date_from": "2026-09-02", "date_to": "2026-09-02"},
        ),
    ],
)
def test_crossed_filters_and_followup_do_not_read_the_next_day(question, scope):
    role = "uploaded_at" if "十一月" in question else "business_date"
    with calendar_library(role) as (http, calls):
        result = ask(http, question, scope=scope, conversation_id="calendar")
        again = ask(http, "还有哪些细节？", conversation_id="calendar")
        for turn in (result, again):
            assert turn["scope"]["date_from"] == turn["scope"]["date_to"] == "2026-09-02"
            assert "upload_from" in turn["scope"] and turn["scope"]["date_field"] == "business_date"
            assert [s["quote"] for s in turn["sources"]] == ["仪表送检，库管签收。"]
            assert turn["sources"][0]["business_date"] == "2026-09-02"
        assert "界外" not in str(calls) and "归还" not in str(calls) and "旧仪表" not in str(calls)


@pytest.mark.parametrize("option", ["1", "2"])
def test_second_date_role_uses_existing_control_and_rechecks_the_user_choice(option):
    with calendar_library("selected") as (http, calls):
        question = "2026年9月2日发生了什么？"
        card = ask(http, question, scope=UPLOAD)
        assert card["status"] == "clarify" and not card["sources"] and len(calls) == 1
        choice = card["clarification"]
        feedback = {"id": choice["id"], "revision": choice["revision"], "option_id": option}
        result = ask(http, question, scope=UPLOAD, feedback=feedback)
        assert len(calls) == 2 and "documents" in calls[-1]
        assert "界外" not in str(calls)
        if option == "1":
            assert result["scope"]["date_field"] == "uploaded_at" and "归还" in str(calls[-1])
        else:
            assert result["scope"]["date_field"] == "business_date" and "归还" not in str(calls[-1])


def test_a_content_date_preserves_original_uploads_and_per_section_days():
    with calendar_library("content") as (http, calls):
        result = ask(http, "核实记录里说的是2026年9月2日完成了送检吗？", scope=UPLOAD)
        assert result["scope"]["date_from"] == UPLOAD["date_from"]
        rows = {t: d["business_date"] for d in calls[-1]["documents"] for _, t in d["lines"]}
        assert rows["仪表送检，库管签收。"] == "2026-09-02"
        assert rows["仪表归还，已入库。"] == "2026-09-05"
        assert rows["另有一台旧仪表，标签未写日期。"] is None
        assert "界外" not in str(calls[-1])
        assert "upload_from" not in result["scope"]


def test_empty_intersection_does_not_fetch_any_out_of_scope_text():
    with calendar_library("selected") as (http, calls):
        result = ask(http, "2026年10月20日的资料有哪些？", scope=UPLOAD)
        assert result["status"] == "no_evidence" and not result["sources"]
        assert len(calls) == 1 and "documents" not in calls[0]


def test_negated_upload_basis_in_followup_never_releases_the_prior_document():
    with calendar_library("business_date") as (http, calls):
        first = ask(
            http,
            "2026年9月5日发生了什么？",
            scope={"project": "纸鸢"},
            conversation_id="date-basis",
        )
        assert len(first["sources"]) == 1
        again = ask(http, "那天做了什么？不要按上传时间。", conversation_id="date-basis")
        assert again["scope"]["date_field"] == "business_date"
        assert again["scope"]["document_ids"] == [first["sources"][0]["document_id"]]
        assert [s["quote"] for s in again["sources"]] == ["仪表归还，已入库。"]
        assert "界外" not in str(calls)
