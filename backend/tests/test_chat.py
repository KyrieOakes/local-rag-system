"""M4 百炼适配器。所有供应商传输均为内存模拟，计量单独在隔离库验证。"""

import json
from contextlib import contextmanager
from decimal import Decimal
from threading import Event

import httpx
import pytest

from backend.app.chat import PROMPT_VERSION, ChatError, load_chat
from backend.app.usage import Usage

ENDPOINT = "https://dashscope.aliyuncs.com/compatible-mode/v1"
MODEL = "qwen3.7-plus"
CONFIG = {
    "LLM_DEFAULT_ID": "1",
    "LLM_1_BASE_URL": ENDPOINT,
    "LLM_1_API_KEY": "simulation-only-one",
    "LLM_1_DISPLAY_NAME": "一",
    "LLM_1_MODEL": MODEL,
    "LLM_6_BASE_URL": ENDPOINT,
    "LLM_6_API_KEY": "simulation-only-six",
    "LLM_6_DISPLAY_NAME": "六",
    "LLM_6_MODEL": MODEL,
}
QUESTION = "性能测试进展？"
SOURCES = [
    {"id": "s1", "quote": "性能测试未完成。"},
    {"id": "s2", "quote": "下周补测。"},
]
PLAN = {"operation": "topic", "terms": ["性能测试"]}
USAGE = {"prompt_tokens": 30, "completion_tokens": 5, "total_tokens": 35}


class Counter:
    def __init__(self):
        self.calls = []

    @contextmanager
    def track(self, **labels):
        usage = Usage(labels["operation"])
        self.calls.append((labels, usage))
        yield usage


def client(handler):
    return load_chat(CONFIG, transport=httpx.MockTransport(handler))


def options(meter=None):
    return {"model_id": "6", "meter": meter or Counter(), "cancelled": lambda: False}


def plan_response(plan=PLAN):
    return httpx.Response(
        200,
        json={
            "model": MODEL,
            "usage": USAGE,
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(plan)}}],
        },
    )


def line(i):
    row = SOURCES[i]
    return json.dumps({"text": row["quote"], "source_ids": [row["id"]]}, ensure_ascii=False)


def event(*, content="", finish=None, usage=None, model=MODEL):
    data = {
        "model": model,
        "choices": [
            {
                "delta": {"content": content, "reasoning_content": "内部推理不可见"},
                "index": 0,
                "finish_reason": finish,
            }
        ],
    }
    if usage is not None:
        data.update(choices=[], usage=usage)
    return ("data: " + json.dumps(data, ensure_ascii=False) + "\r\n\r\n").encode()


STOP = event(finish="stop")
TOTAL = event(usage=USAGE)
DONE = b"data: [DONE]\n\n"


class Wire(httpx.SyncByteStream):
    def __init__(self, chunks):
        self.chunks = iter(chunks)
        self.closed = False

    def __iter__(self):
        yield from self.chunks

    def close(self):
        self.closed = True


def stream_response(*chunks):
    return httpx.Response(200, stream=Wire(chunks), headers={"content-type": "text/event-stream"})


def test_selection_profile_prompt_structure_and_meter():
    meter = Counter()

    def respond(req):
        assert req.headers["authorization"] == "Bearer simulation-only-six"
        assert req.url == ENDPOINT + "/chat/completions"
        body = json.loads(req.content)
        assert body["model"] == MODEL and body["enable_thinking"] is False
        assert [msg["role"] for msg in body["messages"]] == ["system", "user"]
        content = json.loads(body["messages"][-1]["content"])
        if not body["stream"]:
            assert content == {"question": QUESTION}
            assert body["response_format"]["type"] == "json_schema"
            assert body["response_format"]["json_schema"]["strict"] is True
            return plan_response()
        assert body["stream_options"] == {"include_usage": True}
        assert content == {"question": QUESTION, "evidence": SOURCES, "operation": "summary"}
        return stream_response(event(content=line(0)), STOP, TOTAL, DONE)

    api = client(respond)
    assert api.market("6") == "cn-beijing"
    assert PROMPT_VERSION in api.profile("6", "summary")
    assert api.profile("6", "summary") != api.profile("1", "summary")
    assert api.profile("6", "summary") != api.profile("6", "topic")
    assert api.registry["default_id"] == "1"
    assert "simulation-only" not in repr(api) + repr(api.registry)
    assert api.plan(QUESTION, **options(meter)) == PLAN
    assert list(api.generate(QUESTION, SOURCES, operation="summary", **options(meter))) == [
        json.loads(line(0))
    ]
    assert [args["operation"] for args, _ in meter.calls] == ["query.plan", "reading.summary"]
    assert [u.total_tokens for _, u in meter.calls] == [35, 35]


@pytest.mark.parametrize(
    "bad",
    [
        {**PLAN, "sql": "SELECT 1"},
        {**PLAN, "operation": "delete"},
        {**PLAN, "terms": ["a"] * 7},
        {**PLAN, "terms": [False]},
        {**PLAN, "terms": ["x" * 41]},
        {"operation": "topic"},
        ["bad"],
    ],
)
def test_bad_plan_is_not_executable(bad):
    with pytest.raises(ChatError) as exc:
        client(lambda r: plan_response(bad)).plan(QUESTION, **options())
    assert exc.value.code == "chat_response"
    assert exc.value.__context__ is None


def test_no_dispatch_for_wrong_model_invalid_scope_meter_or_pre_cancel():
    def forbidden(req):
        pytest.fail("不应发出模型请求")

    api = client(forbidden)
    for setting in ({"model_id": "3"}, {"meter": None}, {"cancelled": lambda: True}):
        args = {**options(), **setting}
        with pytest.raises(ChatError):
            api.plan(QUESTION, **args)
        with pytest.raises(ChatError):
            list(api.generate(QUESTION, SOURCES, operation="overview", **args))
    for inputs in (
        [],
        SOURCES * 2,
        [{"id": "s1", "quote": ""}],
        [{"id": "s1", "quote": "x" * 135000}],
    ):
        with pytest.raises(ChatError):
            list(api.generate(QUESTION, inputs, operation="topic", **options()))
    bad = load_chat(
        {**CONFIG, "LLM_6_BASE_URL": ENDPOINT + ".invalid"},
        transport=httpx.MockTransport(forbidden),
    )
    with pytest.raises(ChatError):
        bad.plan(QUESTION, **options())


def test_incremental_non_ascii_and_multiple_claims_per_delta_no_chain_of_thought():
    meter = Counter()
    seen = []
    first = event(content=line(0)[:12])
    cut = first.index("性".encode()) + 1

    def chunks():
        yield b": heartbeat\n\n"
        yield first[:cut]
        yield first[cut:] + event(content=line(0)[12:] + "\n" + line(1)[:8])
        seen.append("later")
        yield event(content=line(1)[8:] + "\n")
        yield STOP + TOTAL + DONE

    res = httpx.Response(200, stream=Wire(chunks()), headers={"Content-Type": "text/event-stream"})
    it = client(lambda r: res).generate(QUESTION, SOURCES, operation="compare", **options(meter))
    assert next(it) == json.loads(line(0))
    assert not seen and not res.is_closed
    assert list(it) == [json.loads(line(1))]
    assert seen == ["later"] and res.is_closed
    assert meter.calls[0][0]["operation"] == "query.answer"
    assert meter.calls[0][1].total_tokens == 35


@pytest.mark.parametrize(
    "chunks",
    [
        [event(content='{"text":"伪造","source_ids":["s9"]}'), STOP, TOTAL, DONE],
        [event(content='{"text":"伪造","source_ids":[]}'), STOP, TOTAL, DONE],
        [event(content='{"text":"伪造","source_ids":["s1"],"other":0}'), STOP, TOTAL, DONE],
        [event(content=line(0)[:-2]), STOP, TOTAL, DONE],
        [event(content=line(0), model="other"), STOP, TOTAL, DONE],
        [event(content=line(0)), event(finish="length"), TOTAL, DONE],
        [event(content=line(0)), STOP, TOTAL],
        ['data: {"error":{"message":"上游原文"}}\n\n'.encode(), DONE],
    ],
)
def test_bad_claim_truncation_or_upstream_error_never_becomes_success(chunks):
    with pytest.raises(ChatError) as exc:
        list(
            client(lambda r: stream_response(*chunks)).generate(
                QUESTION, SOURCES, operation="topic", **options()
            )
        )
    assert exc.value.code == "chat_response"
    assert "伪造" not in repr(exc.value) and "上游原文" not in repr(exc.value)
    assert exc.value.__context__ is None


def test_no_support_and_no_usage():
    meter = Counter()
    api = client(lambda r: stream_response(event(content="{}"), STOP, DONE))
    assert list(api.generate(QUESTION, SOURCES, operation="topic", **options(meter))) == []
    assert meter.calls[0][1].total_tokens is None


def test_cancel_mid_stream_closes_transport_and_does_not_emit_buffered_line():
    cancel = Event()
    res = stream_response(event(content=line(0) + "\n" + line(1) + "\n"), STOP, TOTAL, DONE)
    it = client(lambda r: res).generate(
        QUESTION, SOURCES, operation="topic", **{**options(), "cancelled": cancel.is_set}
    )
    assert next(it) == json.loads(line(0))
    cancel.set()
    with pytest.raises(ChatError) as exc:
        next(it)
    assert exc.value.code == "cancelled" and res.is_closed


@pytest.mark.parametrize("plan", [True, False])
def test_cancel_while_reserving_usage_slot_prevents_send(plan):
    cancel = Event()

    class LateCancel:
        @contextmanager
        def track(self, **labels):
            cancel.set()
            yield Usage(labels["operation"])

    api = client(lambda req: pytest.fail("取消后仍请求模型"))
    args = {**options(LateCancel()), "cancelled": cancel.is_set}
    with pytest.raises(ChatError) as exc:
        if plan:
            api.plan(QUESTION, **args)
        else:
            list(api.generate(QUESTION, SOURCES, operation="overview", **args))
    assert exc.value.code == "cancelled"


@pytest.mark.parametrize("plan", [True, False])
def test_transport_timeout_has_no_private_context_or_automatic_retry(plan):
    calls = []

    def timeout(req):
        calls.append(req.url)
        raise httpx.ReadTimeout("模拟密钥与上游正文", request=req)

    api = client(timeout)
    with pytest.raises(ChatError) as exc:
        if plan:
            api.plan(QUESTION, **options())
        else:
            list(api.generate(QUESTION, SOURCES, operation="summary", **options()))
    assert exc.value.code == "chat_timeout" and exc.value.retryable
    assert len(calls) == 1
    assert exc.value.__context__ is None and "模拟密钥" not in repr(exc.value)


def test_non_stream_errors_do_not_hide_usage_or_leak_credentials():
    def respond(req):
        return httpx.Response(200, json={"error": "供应商原文", "usage": USAGE})

    meter = Counter()
    with pytest.raises(ChatError) as exc:
        list(client(respond).generate(QUESTION, SOURCES, operation="topic", **options(meter)))
    assert exc.value.code == "chat_response" and exc.value.__context__ is None
    assert "供应商原文" not in repr(exc.value)
    assert meter.calls[0][1].total_tokens == 35


def test_model_id_must_not_include_another_configured_key():
    api = load_chat({**CONFIG, "LLM_6_MODEL": "model-" + CONFIG["LLM_1_API_KEY"]})
    assert not api.registry["models"][1]["configured"]


def test_only_last_cumulative_usage_and_no_extra_metadata():
    api = client(
        lambda req: stream_response(
            event(usage={"total_tokens": 18}), event(content=line(0)), STOP, TOTAL, DONE
        )
    )
    meter = Counter()
    assert list(api.generate(QUESTION, SOURCES, operation="topic", **options(meter))) == [
        json.loads(line(0))
    ]
    assert meter.calls[0][1].total_tokens == 35
    with pytest.raises(ChatError):
        list(
            api.generate(
                QUESTION,
                [{**SOURCES[0], "filename": "不可外发"}],
                operation="topic",
                **options(meter),
            )
        )
    assert len(meter.calls) == 1


@pytest.mark.parametrize("plan", [True, False])
def test_no_redirect_or_replay_and_sanitized_http_errors(plan):
    for status, code in (
        (302, "chat_rejected"),
        (401, "chat_auth"),
        (429, "chat_rate_limit"),
        (504, "chat_unavailable"),
    ):
        seen = []

        def reject(req, seen=seen, status=status):
            seen.append(req.url)
            return httpx.Response(
                status,
                json={"error": "上游原文", "usage": USAGE},
                headers={"Retry-After": "8", "Location": "https://example.invalid"},
            )

        api, meter = client(reject), Counter()
        with pytest.raises(ChatError) as exc:
            if plan:
                api.plan(QUESTION, **options(meter))
            else:
                list(api.generate(QUESTION, SOURCES, operation="topic", **options(meter)))
        assert exc.value.code == code and exc.value.__context__ is None
        if status == 429:
            assert exc.value.retry_after == 8
        assert len(seen) == 1 and meter.calls[0][1].total_tokens == 35
        assert "上游原文" not in repr(exc.value) and ENDPOINT not in str(exc.value)


@pytest.mark.integration
def test_ledger_accounts_partial_invalid_response_and_cancel():
    from backend.app.database import connect
    from backend.app.usage import Meter
    from backend.testing import isolated_settings

    with isolated_settings() as s:
        meter = Meter(s, "u1", "team_a", "m4-check", PROMPT_VERSION, market="cn-beijing")
        args = options(meter)
        client(lambda req: plan_response()).plan(QUESTION, **args)

        def answer(content):
            api = client(lambda req: stream_response(event(content=content), STOP, TOTAL, DONE))
            return api.generate(QUESTION, SOURCES, operation="topic", **args)

        assert list(answer(line(0))) == [json.loads(line(0))]
        with pytest.raises(ChatError):
            list(answer("x"))
        interrupted = answer(line(0) + "\n")
        assert next(interrupted) == json.loads(line(0))
        interrupted.close()
        with connect(s) as db:
            rows = db.execute(
                "select operation,status,estimated_cny,total_tokens,error_code from model_usage order by started_at"
            ).fetchall()
            assert rows == [
                ("query.plan", "success", Decimal("0.0001"), 35, None),
                ("query.answer", "success", Decimal("0.0001"), 35, None),
                ("query.answer", "failed", Decimal("0.0001"), 35, "invalid_response"),
                ("query.answer", "unknown", None, None, "interrupted"),
            ]
            snapshot = repr(db.execute("select * from model_usage").fetchall())
            for private in (QUESTION, "simulation-only", SOURCES[0]["quote"], ENDPOINT):
                assert private not in snapshot


def test_deepseek_official_flash_judgment_and_stream():
    from backend.app import judge

    model = "deepseek-flash"
    meter = Counter()

    def respond(req):
        assert req.url == "https://api.deepseek.com/chat/completions"
        assert req.headers["authorization"] == "Bearer simulation-only-six"
        body = json.loads(req.content)
        assert body["model"] == model and body["thinking"] == {"type": "disabled"}
        assert "enable_thinking" not in body
        if body["stream"]:
            assert body["stream_options"] == {"include_usage": True}
            return stream_response(
                event(content=line(0), model=model),
                event(finish="stop", model=model),
                event(usage={**USAGE, "prompt_cache_hit_tokens": 12}, model=model),
                DONE,
            )
        assert body["response_format"] == {"type": "json_object"}
        result = (
            {"operation": "topic", "time": "selected", "rerank": False}
            if len(meter.calls) == 1
            else {"action": "answer", "ids": [1]}
        )
        return httpx.Response(
            200,
            json={
                "model": model,
                "usage": USAGE,
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": json.dumps(result)},
                    }
                ],
            },
        )

    config = {
        **CONFIG,
        "LLM_DEFAULT_ID": "6",
        "LLM_6_MODEL": model,
        "LLM_6_BASE_URL": "https://api.deepseek.com",
    }
    api = load_chat(config, transport=httpx.MockTransport(respond))
    assert api.registry["default_configured"] and api.market("6") == "cn"
    assert api.market("1") == "cn-beijing"
    args = options(meter)
    api.judge(judge.INTENT, {"question": QUESTION}, **args)
    api.judge(judge.EVIDENCE, {"question": QUESTION, "documents": [{"lines": ["示例"]}]}, **args)
    assert list(api.generate(QUESTION, SOURCES, operation="summary", **args)) == [
        json.loads(line(0))
    ]
    assert [row["provider"] for row, _ in meter.calls] == ["deepseek"] * 3
    assert meter.calls[-1][1].cached_tokens == 12
    for override in (
        {"LLM_6_API_KEY": ""},
        {"LLM_6_MODEL": MODEL},
        {"LLM_6_BASE_URL": ENDPOINT},
        {"LLM_6_BASE_URL": "https://api.deepseek.com.example.com"},
        {"LLM_6_BASE_URL": "https://api.deepseek.com?redirect=elsewhere"},
    ):
        assert not load_chat({**config, **override}).registry["default_configured"]
