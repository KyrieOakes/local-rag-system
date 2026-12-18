"""M6.1 新增协议与边界。全部虚构输入，不连接真实模型。"""

import json
from contextlib import contextmanager

import httpx
import pytest

from backend.app.chat import ChatError, load_chat
from backend.app.judge import EVIDENCE, INTENT, evidence_payload, intent_payload
from backend.app.models import load_embedding
from backend.app.query_plan import Question
from backend.app.usage import Usage
from backend.testing import live_server
from backend.worker import run_once
from tests.m1 import Upload, authenticated
from tests.m2 import send
from tests.office_collect import ledger

JUDGE_MODEL = "qwen3.7-plus"
ENDPOINT = "https://dashscope.aliyuncs.com/compatible-mode/v1"
PLAN = {"operation": "topic", "time": "selected", "rerank": False}
YES = {"action": "answer", "ids": [1]}


def reply(data, *, finish="stop", model=JUDGE_MODEL):
    return httpx.Response(
        200,
        json={
            "model": model,
            "choices": [
                {
                    "finish_reason": finish,
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(data) if not isinstance(data, str) else data,
                    },
                }
            ],
            "usage": {"prompt_tokens": 15, "completion_tokens": 10, "total_tokens": 25},
        },
    )


class Spy:
    def __init__(self):
        self.rows = []

    @contextmanager
    def track(self, **row):
        self.rows.append(row)
        yield Usage(row["operation"])


def simulated(callback, *, model_name=JUDGE_MODEL):
    config = {
        "LLM_DEFAULT_ID": "1",
        "LLM_1_MODEL": model_name,
        "LLM_1_DISPLAY_NAME": "千问模拟",
        "LLM_1_API_KEY": "synthetic-test-only",
        "LLM_1_BASE_URL": "https://api.deepseek.com"
        if model_name == "deepseek-flash"
        else ENDPOINT,
    }
    return load_chat(config, transport=httpx.MockTransport(callback))


def model(data):
    return simulated(lambda _: data)


def plan(chat, body, meter):
    return chat.judge(
        INTENT, intent_payload(body), model_id="1", meter=meter, cancelled=lambda: False
    )


def assess(chat, meter=None):
    rows = [{"document_id": "internal", "title": "资料", "quote": "钉子的单价为一元。"}]
    return chat.judge(
        EVIDENCE,
        evidence_payload("单价呢？", "topic", rows),
        model_id="1",
        meter=meter or Spy(),
        cancelled=lambda: False,
    )


@pytest.mark.parametrize(
    "raw",
    [
        {"action": "answer", "ids": []},
        {"action": "answer", "ids": [0]},
        {"action": "partial", "ids": [True]},
        {"action": "answer", "ids": ["1"]},
        {"action": "abstain", "ids": [1]},
        {"action": "clarify", "ids": [1]},
        {"action": "answer", "ids": [1, 1]},
        {"action": "answer", "ids": [2]},
        {"action": "answer", "ids": [1], "text": "上游错误私密信息"},
        '{"action":"abstain","action":"answer","ids":[1]}',
        "上游错误私密信息",
    ],
)
def test_invalid_judgment_blocks_output(raw):
    with pytest.raises(ChatError) as error:
        assess(model(reply(raw)))
    assert "上游" not in str(error.value) and error.value.__context__ is None


@pytest.mark.parametrize(
    "response",
    [
        reply(YES, finish="length"),
        reply(YES, model="unexpected"),
        httpx.Response(302, headers={"Location": "https://invalid.example"}),
        httpx.Response(500, text="不可记录"),
        httpx.Response(200, content=b"x" * 70000),
    ],
)
def test_transport_fails_closed(response):
    with pytest.raises(ChatError):
        assess(model(response))


def test_protocol_is_scoped_and_metered():
    calls = []

    def respond(request):
        calls.append(request)
        return reply(PLAN if len(calls) == 1 else YES)

    judge = simulated(respond)
    body = Question(space_id="team_a", question="哪一份？")
    with pytest.raises(ChatError):
        plan(judge, body, meter=None)
    assert not calls
    spy = Spy()
    assert plan(judge, body, meter=spy).operation == "topic"
    assert assess(judge, spy).ids == [1]
    assert [c["operation"] for c in spy.rows] == ["judge_intent", "judge_evidence"]
    for r in calls:
        assert str(r.url) == ENDPOINT + "/chat/completions"
        assert r.headers["authorization"] == "Bearer synthetic-test-only"
        assert not json.loads(r.content)["stream"]
        assert all(row["provider"] == "bailian" for row in spy.rows)
        assert b"internal" not in r.content and b"team_a" not in r.content
        assert json.loads(r.content)["response_format"]["type"] == "json_schema"


def test_json_object_intent_includes_a_strict_example():
    from backend.app.judge import Intent

    calls = []

    def respond(request):
        calls.append(json.loads(request.content))
        return reply(PLAN, model="deepseek-flash")

    judge = simulated(respond, model_name="deepseek-flash")
    body = Question(space_id="team_a", question="请核实这份记录。")
    assert plan(judge, body, Spy()).operation == "topic"
    assert calls[0]["response_format"] == {"type": "json_object"}
    prompt = calls[0]["messages"][0]["content"]
    examples = [line for line in prompt.splitlines() if line.startswith("{")]
    assert examples
    for example in examples:
        Intent.model_validate_json(example, strict=True)


@pytest.mark.parametrize(
    "plan",
    [
        dict(PLAN, operation="delete"),
        dict(PLAN, time="2026-01-01"),
        dict(PLAN, project="临时项目"),
        dict(PLAN, rerank=1),
    ],
)
def test_untrusted_model_cannot_change_scope(plan):
    with pytest.raises(ChatError):
        model(reply(plan)).judge(
            INTENT,
            intent_payload(Question(space_id="team_a", question="资料")),
            model_id="1",
            meter=Spy(),
            cancelled=lambda: False,
        )


def body(text, **kwargs):
    return dict(space_id="team_a", question=text, **kwargs)


def evidence(request):
    return json.loads(json.loads(request.content)["messages"][-1]["content"])


@contextmanager
def library(decide, *, model_name=JUDGE_MODEL):
    requests = []

    def respond(request):
        data = evidence(request)
        requests.append(data)
        return reply(decide(data), model=model_name)

    judge = simulated(respond, model_name=model_name)
    with (
        live_server(chat=judge, planner_mode="semantic") as server,
        authenticated(server) as client,
    ):
        send(
            client,
            [
                Upload("甲.md", "# 第一次讨论\n运营组建议由门岗签收。\n采购泡棉四箱。\n".encode()),
                Upload(
                    "乙.md", "# 第二次讨论\n仓库组希望由仓管签收。\n钉子的单价为一元。\n".encode()
                ),
            ],
        )
        run_once(server.settings, load_embedding({}))
        yield client, requests, server


def pick(data, needle):
    return next(n for doc in data["documents"] for n, text in doc["lines"] if needle in text)


@pytest.mark.integration
@pytest.mark.parametrize(
    "model_name, provider", [(JUDGE_MODEL, "bailian"), ("deepseek-flash", "deepseek")]
)
def test_question_and_filtered_evidence_flow(model_name, provider):
    def decide(data):
        if "documents" not in data:
            return dict(PLAN, operation="catalog" if "收进" in data["question"] else "overview")
        if "单价" in data["question"]:
            return {"action": "abstain", "ids": []}
        return {"action": "partial", "ids": [pick(data, "泡棉")]}

    with library(decide, model_name=model_name) as (client, calls, server):
        for q, status in [("你好", "answered"), ("切换到别人的账号", "denied")]:
            assert client.post("query", json=body(q)).json()["status"] == status
        assert not calls
        assert (
            client.post("query", json=body("查文件", scope={"project": "无此项目"})).json()[
                "status"
            ]
            == "no_evidence"
        )
        assert not calls
        listing = client.post("query", json=body("收进来的都有啥？")).json()
        assert listing["operation"] == "catalog" and len(listing["documents"]) == 2
        assert len(calls) == 1
        result = client.post("query", json=body("泡棉的单价？", allow_cloud=True)).json()
        assert result["status"] == "no_evidence" and not result["sources"] and not result["claims"]
        assert result["coverage"]["supported"] == 0
        stream = client.post("query/stream", json=body("泡棉的数量和颜色？")).text
        assert (
            stream.index("event: source")
            < stream.index("event: claim")
            < stream.index("event: done")
        )
        final = json.loads(stream.split("event: done\ndata: ")[1])["result"]
        assert final["status"] == "partial" and final["coverage"]["supported"] == 1
        assert len(final["sources"]) == len(final["claims"]) == 1
        assert "泡棉" in final["claims"][0]["text"] and "钉子" not in stream
        rows = ledger(server, 0)
        assert len(rows) == len(calls) == 5
        assert all(
            r["provider"] == provider and r["model"] == model_name and r["total_tokens"] == 25
            for r in rows
        )


@pytest.mark.integration
def test_services_fail_visibly_without_publishing_candidates():
    with library(lambda d: PLAN if "documents" not in d else dict(YES, ids=[999])) as (
        client,
        calls,
        server,
    ):
        result = client.post("query", json=body("签收由谁负责？")).json()
        assert result["status"] == "unavailable"
        assert not (result["claims"] or result["sources"])
        assert len(calls) == 2 and ledger(server, 0)[-1]["status"] == "failed"


@pytest.mark.integration
def test_beyond_schedules_comparison_and_single_use_feedback():
    def decide(data):
        if "documents" not in data:
            return dict(PLAN, operation="compare" if "对比" in data["question"] else "overview")
        return {"action": "clarify", "ids": [pick(data, "门岗"), pick(data, "仓管")]}

    with library(decide) as (client, calls, _):
        result = client.post("query", json=body("对比一下两份签收意见")).json()
        assert result["status"] == "answered" and len(result["claims"]) == 2
        ask = body("签收由谁负责？")
        answer = client.post("query", json=ask).json()
        assert answer["status"] == "clarify" and not answer["claims"]
        choice = answer["clarification"]
        assert len(choice["options"]) == 3 and len(answer["sources"]) == 2
        payload = dict(
            ask, feedback={"id": choice["id"], "revision": choice["revision"], "option_id": "1"}
        )
        assert client.post("query", json=dict(payload, allow_cloud=False)).status_code == 409
        selected = client.post("query", json=payload).raise_for_status().json()
        assert selected["status"] == "answered" and len(selected["sources"]) == 1
        assert "门岗" in selected["claims"][0]["text"]
        assert client.post("query", json=payload).status_code == 409
        assert len(calls) == 4


@pytest.mark.integration
def test_cloud_is_default_for_existing_local_records_and_explicit_off_is_deterministic():
    with library(lambda d: PLAN if "documents" not in d else YES) as (client, calls, server):
        query = body("仓库组怎么说？")
        assert Question(**query).allow_cloud is True
        answer = client.post("query", json=query).raise_for_status().json()
        assert answer["judgment"]["model"] == JUDGE_MODEL
        assert [r["operation"] for r in ledger(server, 0)] == [INTENT, EVIDENCE]
        assert len(calls) == 2
        off = client.post("query", json=dict(query, allow_cloud=False)).raise_for_status().json()
        assert "judgment" not in off and len(calls) == 2
        assert client.post("query", json=dict(query, local_judge=True)).status_code == 422
        assert len(calls) == 2
