"""M4 的决策与数据边界。独立于冻结用例，在隔离的 PostgreSQL 运行。"""

import json
from contextlib import contextmanager
from datetime import date
from typing import ClassVar
from uuid import uuid4

import pytest

from backend.app.access import Problem
from backend.app.query_evidence import checked_claim
from backend.app.query_plan import Question, parse, quick_reply
from backend.testing import live_server
from backend.worker import run_once
from tests.m1 import authenticated, fixture
from tests.m2 import send
from tests.m3 import simulated_embedding


@pytest.mark.parametrize(
    "text", ["谢谢，查一下会议", "你好，12月工作？", "好像谢谢", "你好！找下文档"]
)
def test_whole_phrase_only(text):
    assert quick_reply(" 谢谢！ ") and not quick_reply(text)


@pytest.mark.parametrize(
    "text,meaning,op",
    [
        ("2026 年 12 月 12 日我上传了几份开发日志？", "uploaded_at", "catalog"),
        ("12月12号都干了些啥？", "business_date", "overview"),
        ("2026年12月12日的两份开发日志做了什么？", "business_date", "overview"),
        ("12 月 12 日的排期怎么变的？", "business_date", "compare"),
    ],
)
def test_dates_and_purpose(text, meaning, op):
    plan = parse(Question(space_id="team_a", question=text), date(2026, 12, 16))
    assert plan.scope.date_field == meaning and plan.operation == op
    assert plan.scope.date_from == date(2026, 12, 12) or plan.month_day == (12, 12)


@pytest.mark.parametrize("q", ["2026年2月30日的文档", "2025年3月7日的文件"])
def test_no_scope_expansion(q):
    with pytest.raises(Problem):
        parse(
            Question(space_id="team_a", question=q, scope={"date_from": "2026-01-01"}),
            date(2026, 12, 16),
        )


@pytest.mark.parametrize(
    "claim", ["已完成性能测试。", "性能测试。", "已经上线。", "下周完成性能测试。", "已完成。"]
)
def test_only_supported_claims_can_leave_backend(claim):
    source = {"s1": {"quote": "性能测试尚未完成。"}}
    assert checked_claim({"text": claim, "source_ids": ["s1"]}, source) is None
    assert checked_claim({"text": "性能测试尚未完成。", "source_ids": ["s2"]}, source) is None
    assert checked_claim({"text": "性能测试尚未完成。", "source_ids": ["s1"]}, source)


def test_measurement_question_is_not_a_document_count():
    body = Question(space_id="team_a", question="接口在沙箱中的超时时间是多少？")
    assert parse(body, date(2026, 12, 16)).operation == "topic"


class MockChat:
    registry: ClassVar[dict] = {
        "models": [{"id": "1", "configured": True, "display_name": "测试模型"}],
        "default_id": "1",
        "default_configured": True,
    }

    def __init__(self):
        self.calls = []

    def market(self, model_id):
        return "cn-beijing"

    def profile(self, model_id, operation):
        return "mock-v1"

    def plan(self, question, **kwargs):
        self.calls.append("plan")
        return {"operation": "topic", "terms": ["性能测试"]}

    def generate(self, question, evidence, **kwargs):
        self.calls.append("generate")
        yield {"text": "没有证据却声称完成。", "source_ids": ["s1"]}
        for s in evidence:
            yield {"text": s["quote"], "source_ids": [s["id"]]}


@contextmanager
def sample(labels, mode="local"):
    chat, events, sizes = MockChat(), [], []
    emb = simulated_embedding(sizes)
    with (
        live_server(
            embedding=emb, chat=chat, planner_mode="auto", query_observer=events.append
        ) as server,
        authenticated(server) as client,
    ):
        if labels:
            send(client, [fixture(k) for k in labels], mode)
            run_once(server.settings, emb)
            sizes.clear()
        yield server, client, chat, events, sizes


def req(text, **kw):
    return {"space_id": "team_a", "question": text, **kw}


@pytest.mark.integration
def test_conflicting_time_filters_do_not_read_or_dispatch_in_json_or_sse():
    scope = {
        "date_field": "uploaded_at",
        "date_from": "2026-12-12",
        "date_to": "2026-12-16",
        "uploaded_by_me": True,
    }
    with sample("AB", "cloud") as (_server, http, chat, events, sizes):
        data = req("按工作日期回顾2026年12月12日的开发日志", scope=scope, allow_cloud=True)
        response = http.post("query", json=data)
        assert response.status_code == 422
        assert response.json()["code"] == "conflicting_scope"
        stream = http.post("query/stream", json=data).raise_for_status()
        frames = [
            json.loads(line[5:]) for line in stream.text.splitlines() if line.startswith("data:")
        ]
        assert frames[-1]["code"] == "conflicting_scope" and not frames[-1]["retryable"]
        assert not any({"source", "claim", "result"} & f.keys() for f in frames)
        assert not any(e["event"] in {"read", "retrieve"} for e in events)
        assert not sizes and not chat.calls


@pytest.mark.integration
def test_resume_after_restart_is_bound_to_question_version_and_owner():
    with sample("ABF") as (server, http, _chat, events, _sizes):
        body = req("12月12号都做了哪些开发？", conversation_id="conversation")
        result = http.post("query", json=body).raise_for_status().json()
        assert result["status"] == "clarify" and not result["sources"]
        assert not [e for e in events if e["event"] in ("read", "retrieve", "generate")]
        cl = result["clarification"]
        choice = next(o["id"] for o in cl["options"] if o["year"] == 2026)
        body["feedback"] = {"id": cl["id"], "revision": cl["revision"], "option_id": choice}
        with server.connect() as conn:
            assert conn.execute("SELECT count(*) FROM checkpoints").fetchone()[0] > 0
            store = str(conn.execute("SELECT checkpoint,metadata FROM checkpoints").fetchall())
            assert body["question"] not in store and "性能测试" not in store
        with (
            live_server(settings=server.settings, chat=MockChat(), planner_mode="auto") as second,
            authenticated(second) as new,
        ):
            for change in (
                {"question": "偷偷改问题"},
                {"allow_cloud": False},
                {"conversation_id": "other"},
            ):
                assert new.post("query", json={**body, **change}).status_code == 409
            with authenticated(second, "u2") as other:
                assert other.post("query", json={**body, "space_id": "team_x"}).status_code == 409
            resumed = new.post("query", json=body).raise_for_status().json()
            assert resumed["coverage"]["read"] == 2 and "去年" not in str(resumed)
            assert new.post("query", json=body).status_code == 409
            with server.connect() as conn:
                assert not conn.execute("SELECT count(*) FROM checkpoints").fetchone()[0]


@pytest.mark.integration
def test_mixed_scope_allows_chat_but_unauthorized_never_dispatches():
    with sample("A", "cloud") as (server, http, chat, _events, sizes):
        send(http, [fixture("B")])
        run_once(server.settings, simulated_embedding())
        data = req("查一下项目筛选的进度", allow_cloud=True)
        out = http.post("query", json=data).raise_for_status().json()
        assert "项目筛选" in str(out["claims"]) and "generate" in chat.calls and not sizes
        chat.calls.clear()
        assert http.post("query", json={**data, "space_id": "team_x"}).status_code == 403
        assert http.post("query", json={**data, "model_id": "https://invalid"}).status_code == 422
        with server.connect() as conn:
            conn.execute("UPDATE memberships SET enabled=false WHERE user_id='u1'")
        assert http.post("query", json=data).status_code == 403
        assert not chat.calls and not sizes


@pytest.mark.integration
def test_real_sse_sequence_and_forged_claim_suppressed():
    with sample("BD", "cloud") as (_server, http, chat, _events, _sizes):
        data = req("总结这些资料", allow_cloud=True, request_id=uuid4().hex)
        response = http.post("query/stream", json=data).raise_for_status()
        frames = [
            json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")
        ]
        assert [f["seq"] for f in frames] == list(range(1, len(frames) + 1))
        assert all(f["request_id"] == data["request_id"] for f in frames)
        assert "没有证据却声称" not in response.text
        assert [k for k, f in enumerate(frames) if "result" in f] == [len(frames) - 1]
        assert any("claim" in f for f in frames) and "generate" in chat.calls
        assert next(f["seq"] for f in frames if "source" in f) < next(
            f["seq"] for f in frames if "claim" in f
        )


@pytest.mark.integration
def test_damage_is_a_gap_and_never_silently_covered():
    with sample("AB") as (server, http, _chat, _events, _sizes):
        with server.connect() as conn:
            key = conn.execute("SELECT storage_key FROM document_versions LIMIT 1").fetchone()[0]
        (server.settings.files / key.hex).write_bytes(b"changed")
        out = http.post("query", json=req("12月12日都做了哪些开发？")).raise_for_status().json()
        assert out["status"] == "partial"
        assert out["coverage"]["read"] == out["coverage"]["failed"] == 1
        assert len({s["document_id"] for s in out["sources"]}) == 1


@pytest.mark.integration
@pytest.mark.parametrize("op", ["compare", "overview", "catalog"])
def test_named_parameter_keeps_its_anchor_despite_plan(op):
    with sample("ABDG", "cloud") as (server, http, chat, events, sizes):
        chat.plan = lambda *a, **kw: {"operation": op, "terms": ["沙箱", "生产"]}
        out = (
            http.post(
                "query", json=req("API-204 在沙箱和生产的超时时间分别是多少？", allow_cloud=True)
            )
            .raise_for_status()
            .json()
        )
        assert out["operation"] == "topic"
        assert len(out["sources"]) == 1 and out["sources"][0]["filename"] == "G.md"
        assert out["coverage"]["supported"] == 1
        assert any(e["event"] == "retrieve" for e in events)
        assert sizes == [1]
        params = {"space_id": "team_a", "trace_id": out["trace_id"], "scope": "all", "days": 0}
        usage = http.get("usage", params=params).raise_for_status().json()
        assert len(usage["recent"]) == usage["summary"]["calls"] == 1
        assert usage["recent"][0]["operation"] == "query_embedding"
        assert usage["recent"][0]["trace_id"] == out["trace_id"]
        exported = http.get("usage/export", params=params).raise_for_status().text
        assert out["trace_id"] in exported and len(exported.splitlines()) == 2
        assert http.get("usage", params={**params, "trace_id": "fake"}).status_code == 422
        with server.connect() as db:
            assert (
                db.execute(
                    "SELECT count(*) FROM model_usage WHERE trace_id IS NOT NULL"
                ).fetchone()[0]
                == 1
            )


@pytest.mark.integration
@pytest.mark.parametrize("mode", ["local", "cloud"])
def test_code_is_a_whole_token_not_a_prefix(mode):
    with sample("G", mode) as (_, http, _, _, _):
        wrong = (
            http.post("query", json=req("API-20 在沙箱中的超时是多少秒？", allow_cloud=True))
            .raise_for_status()
            .json()
        )
        assert wrong["status"] == "no_evidence" and not wrong["claims"]
        partial = (
            http.post(
                "query", json=req("API-204 和 API-205 在沙箱的超时是多少？", allow_cloud=True)
            )
            .raise_for_status()
            .json()
        )
        assert partial["status"] == "partial" and partial["claims"]
        assert "API-205" in str(partial["warnings"])


@pytest.mark.integration
def test_unpublished_file_is_not_used_as_evidence_for_cloud_answer():
    with sample("A", "cloud") as (server, http, chat, _, sizes):
        send(http, [fixture("B")], "local")
        with server.connect() as conn:
            docs = [str(k) for (k,) in conn.execute("SELECT id FROM documents")]
        body = req("请总结所选资料", allow_cloud=True, scope={"document_ids": docs})
        out = http.post("query", json=body).raise_for_status().json()
        assert chat.calls == ["generate"] and not sizes
        assert len(out["read_ids"]) == 1 and out["read_ids"] == list(
            {row["document_id"] for row in out["sources"]}
        )
        chat.calls.clear()
        assert (
            out["status"] == "partial"
            and out["coverage"]["pending"] == 1
            and out["coverage"]["matched"] == 2
        )
        http.post("search", json={**body, "question": "单个文件"}).raise_for_status()
        assert not sizes
        scoped = (
            http.post("query", json={**body, "scope": {"document_ids": docs, "cloud_only": True}})
            .raise_for_status()
            .json()
        )
        assert scoped["coverage"]["skipped"] == 1 and scoped["coverage"]["read"] == 1
        assert chat.calls == ["generate"]


@pytest.mark.integration
def test_unscoped_schedule_also_detects_adjustment():
    from tests.m1 import Upload

    with sample("") as (server, http, _, _, _):
        send(
            http,
            [
                Upload("周会纪要.md", "周会记录：原定周五上线。".encode()),
                Upload("调整.md", "变更记录：建议改到下周一。".encode()),
            ],
        )
        run_once(server.settings, simulated_embedding())
        result = http.post("query", json=req("到底哪天上线？")).raise_for_status().json()
        assert (
            result["status"] == "clarify" and len(result["sources"]) == 2 and not result["claims"]
        )


@pytest.mark.integration
@pytest.mark.parametrize("op", ["query.plan", "query_embedding", "query.answer"])
def test_revoke_after_reservation_stops_outbound(monkeypatch, op):
    from backend.app.usage import Meter
    from tests.m4_replay import Replay

    replay = Replay()
    counts = []
    emb = simulated_embedding(counts)
    with (
        live_server(chat=replay.client(), embedding=emb, planner_mode="auto") as server,
        authenticated(server) as http,
    ):
        send(http, [fixture("G")], "cloud")
        run_once(server.settings, emb)
        counts.clear()
        register = Meter._start

        def revoke(self, provider, model, operation, item_count):
            key = register(self, provider, model, operation, item_count)
            if operation == op:
                with server.connect() as db:
                    db.execute("UPDATE memberships SET enabled=false WHERE user_id='u1'")
            return key

        monkeypatch.setattr(Meter, "_start", revoke)
        response = http.post("query", json=req("API-204 在沙箱中的超时是多少？", allow_cloud=True))
        assert not [r for r in replay.calls if r["type"] == "generate"]
        if op != "query.answer":
            assert not counts
        if op == "query.plan":
            assert not replay.calls
        assert response.status_code == 403


@pytest.mark.integration
def test_named_file_project_and_explicit_batch_are_never_broadened():
    from tests.m1 import Upload

    with sample("") as (server, http, _, _, _):
        send(
            http,
            [
                Upload("甲组/alpha.md", "2026-12-12 · 开发日志\n修复提交。".encode()),
                Upload("乙组/beta.md", "2026-12-12 · 开发日志\n另组待办。".encode()),
            ],
        )
        run_once(server.settings, simulated_embedding())
        for question in ("请总结 alpha.md 这份资料", "请总结项目甲组的开发日志"):
            out = http.post("query", json=req(question)).raise_for_status().json()
            assert len(out["read_ids"]) == 1 and "另组待办" not in str(out)
        assert http.post("query", json=req("请总结刚刚上传的这批资料")).status_code == 422
        out = http.post("query", json=req("请总结 ghost.md")).raise_for_status().json()
        assert out["status"] == "no_evidence" and not out["read_ids"]
        for q in (
            "比较 API-205 与 API-206 的超时",
            "总结 API-205 的约束",
            "列出 API-205 的超时设置",
        ):
            out = http.post("query", json=req(q)).raise_for_status().json()
            assert out["status"] == "no_evidence" and not out["sources"]
