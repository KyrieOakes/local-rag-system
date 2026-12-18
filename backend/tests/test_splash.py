"""本机 Qwen4 与云端同会话切换，保留 Messages 用量和原句核验。"""

import json

import httpx
import pytest

from backend.app import judge
from backend.app.chat import ChatError, load_chat
from backend.app.usage import price
from backend.tests.test_chat import CONFIG, PLAN, QUESTION, SOURCES, Counter, line, stream_response

MODEL = "local/UD-Q4_K_M"
BASE = "http://127.0.0.1:8000"
SETTINGS = {
    **CONFIG,
    "LLM_2_MODEL": MODEL,
    "LLM_2_BASE_URL": BASE,
    "LLM_2_DISPLAY_NAME": "Qwen4",
}
TOKEN = {"input_tokens": 15, "cache_read_input_tokens": 704, "output_tokens": 15}
INTENT = {"operation": "overview", "time": "selected", "rerank": False}


def options(meter):
    return {"model_id": "2", "meter": meter, "cancelled": lambda: False}


def response(obj, **extra):
    return httpx.Response(
        200,
        json={
            "type": "message",
            "model": MODEL,
            "role": "assistant",
            "stop_reason": "end_turn",
            "content": [{"type": "text", "text": json.dumps(obj)}],
            "usage": TOKEN,
            **extra,
        },
    )


def test_native_selection_optional_key_and_cache():
    meter = Counter()

    def handle(req):
        assert req.url == BASE + "/v1/messages"
        assert req.headers["anthropic-version"] == "2023-06-01"
        assert "authorization" not in req.headers and "x-api-key" not in req.headers
        body = json.loads(req.content)
        assert body["model"] == MODEL and body["thinking"] == {"type": "disabled"}
        assert "response_format" not in body and not body["stream"]
        assert [m["role"] for m in body["messages"]] == ["user"]
        assert json.loads(body["messages"][0]["content"])["question"] == QUESTION
        return response(INTENT if body["system"] == judge.PROMPTS[judge.INTENT] else PLAN)

    chat = load_chat(SETTINGS, transport=httpx.MockTransport(handle))
    assert chat.registry["default_id"] == "1"
    assert chat.registry["models"][1] == {
        "id": "2",
        "configured": True,
        "display_name": "Qwen4",
        "local": True,
    }
    assert BASE not in str(chat.registry) and "simulation" not in str(chat.registry)
    assert chat.market("2") == "local"
    assert (
        chat.judge(judge.INTENT, {"question": QUESTION}, **options(meter)).operation == "overview"
    )
    assert chat.plan(QUESTION, **options(meter)) == PLAN
    for labels, u in meter.calls:
        assert labels["provider"] == "splash" and labels["model"] == MODEL
        assert (u.input_tokens, u.output_tokens, u.total_tokens, u.cached_tokens) == (
            719,
            15,
            734,
            704,
        )
        assert price("splash", MODEL, "local", u).estimated == 0


@pytest.mark.parametrize(
    "bad",
    [
        {"BASE_URL": "http://127.0.0.1:8001"},
        {"BASE_URL": BASE + "@example.com"},
        {"BASE_URL": BASE + "/v1?test"},
        {"BASE_URL": CONFIG["LLM_1_BASE_URL"], "API_KEY": "test"},
        {"MODEL": CONFIG["LLM_1_MODEL"], "API_KEY": "test"},
        {"API_KEY": CONFIG["LLM_1_API_KEY"]},
        {"API_KEY": "invalid key"},
    ],
)
def test_local_endpoint_is_pinned_and_never_reuses_cloud_key(bad):
    chat = load_chat({**SETTINGS, **{"LLM_2_" + k: v for k, v in bad.items()}})
    assert not chat.registry["models"][1]["configured"]
    with pytest.raises(ChatError, match="未配置"):
        chat.model_name("2")


def event(kind, **fields):
    return ("event: " + kind + "\ndata: " + json.dumps({"type": kind, **fields}) + "\n\n").encode()


def stream(text, *, stop=True):
    return stream_response(
        event(
            "message_start",
            message={
                "model": MODEL,
                "role": "assistant",
                "usage": {**TOKEN, "output_tokens": 0, "cache_creation_input_tokens": 1},
            },
        ),
        event("ping"),
        event("content_block_start", index=0, content_block={"type": "text", "text": ""}),
        event("content_block_delta", index=0, delta={"type": "text_delta", "text": text[:3]}),
        event("content_block_delta", index=0, delta={"type": "text_delta", "text": text[3:]}),
        event("content_block_stop", index=0),
        event("message_delta", delta={"stop_reason": None}, usage={"output_tokens": 3}),
        event(
            "message_delta",
            delta={"stop_reason": "end_turn"},
            usage={"output_tokens": 18, "output_tokens_details": {"thinking_tokens": 2}},
        ),
        event("message_stop") if stop else b"",
    )


@pytest.mark.parametrize("text,stop", [(line(0), True), ("bad", True), (line(0), False)])
def test_summary_split_usage_and_required_stop(text, stop):
    meter = Counter()

    def handle(req):
        assert req.headers["authorization"] == "Bearer separate-only"
        assert json.loads(req.content)["stream"]
        return stream(text, stop=stop)

    chat = load_chat(
        {**SETTINGS, "LLM_2_API_KEY": "separate-only"}, transport=httpx.MockTransport(handle)
    )
    claims = chat.generate(QUESTION, SOURCES, operation="summary", **options(meter))
    if stop and text != "bad":
        assert list(claims) == [json.loads(line(0))]
    else:
        with pytest.raises(ChatError):
            list(claims)
    ((labels, u),) = meter.calls
    assert labels["operation"] == "reading.summary"
    assert (
        u.input_tokens,
        u.output_tokens,
        u.cached_tokens,
        u.total_tokens,
        u.reasoning_tokens,
    ) == (720, 18, 704, 738, 2)


@pytest.mark.parametrize(
    "extra",
    [
        {"model": "another"},
        {"stop_reason": "max_tokens"},
        {"content": [{"type": "tool_use", "text": "fake"}]},
        {"content": [{"type": "text", "text": "{}"}]},
    ],
)
def test_invalid_native_output_still_metered(extra):
    meter = Counter()
    chat = load_chat(SETTINGS, transport=httpx.MockTransport(lambda req: response(INTENT, **extra)))
    with pytest.raises(ChatError):
        chat.judge(judge.INTENT, {"question": QUESTION}, **options(meter))
    assert meter.calls[0][1].total_tokens == 734


def test_offline_no_cloud_fallback():
    urls = []

    def offline(req):
        urls.append(str(req.url))
        raise httpx.ConnectError("sensitive")

    meter = Counter()
    chat = load_chat(SETTINGS, transport=httpx.MockTransport(offline))
    with pytest.raises(ChatError, match="本机") as failed:
        chat.plan(QUESTION, **options(meter))
    assert "sensitive" not in str(failed.value) and urls == [BASE + "/v1/messages"]
    assert meter.calls[0][1].total_tokens is None


@pytest.mark.integration
def test_switch_turns_keep_per_model_ledger_and_read_only_replay():
    from backend.testing import live_server
    from backend.tests.test_cloud_judge import reply
    from tests.core_samples import QUESTION as overview
    from tests.core_samples import logs, seed
    from tests.m1 import authenticated

    def handle(req):
        data = json.loads(json.loads(req.content)["messages"][-1]["content"])
        if "previous" in data:
            obj = dict(INTENT, relation="new", option=0)
        elif "documents" in data:
            items = [p for d in data["documents"] for p in d["lines"]]
            obj = {"action": "answer", "ids": [i for i, text in items if "已修复" in text]}
        else:
            obj = INTENT
        return response(obj) if req.url.host == "127.0.0.1" else reply(obj)

    chat = load_chat(SETTINGS, transport=httpx.MockTransport(handle))
    with live_server(chat=chat) as server, authenticated(server) as http:
        seed(server, http, logs(1, 1))
        for n, model_id in enumerate(("2", "1", "2")):
            payload = {
                "question": overview,
                "conversation_id": "mixed",
                "request_id": f"test{n}",
                "model_id": model_id,
                "space_id": "team_a",
            }
            out = http.post("query", json=payload).raise_for_status().json()
            assert out["status"] == "answered" and out["model_id"] == model_id
            assert http.post("query", json=payload).json() == out
            params = {
                "space_id": "team_a",
                "scope": "evaluation",
                "days": 0,
                "trace_id": out["trace_id"],
            }
            data = http.get("usage", params=params).raise_for_status().json()
            local = model_id == "2"
            assert data["summary"]["calls"] == 2
            assert data["summary"]["total_tokens"] == (1468 if local else 50)
            assert data["summary"]["cached_tokens"] == (1408 if local else None)
            assert {row["provider"] for row in data["recent"]} == (
                {"splash"} if local else {"bailian"}
            )
            assert {row["model"] for row in data["recent"]} == {chat.model_name(model_id)}


@pytest.mark.parametrize(
    "form,valid",
    [
        ("```json\n%s\n```", True),
        ("  ```JSON\r\n%s\r\n```\n", True),
        ("前言\n```json\n%s\n```", False),
        ("```json\n%s\n```\n另有说明", False),
        ("```json\n%s\n```\n```json\n{}\n```", False),
        ('```json\n{"ids":[],"ids":[1],"action":"answer"}\n```', False),
        ('```json\n{"ids":[2],"action":"answer"}\n```', False),
    ],
)
def test_fenced_decision_requires_exact_single_json_and_verified_ids(form, valid):
    meter = Counter()
    text = form.replace("%s", json.dumps({"action": "answer", "ids": [1]}))
    chat = load_chat(
        SETTINGS,
        transport=httpx.MockTransport(
            lambda req: response({}, content=[{"type": "text", "text": text}])
        ),
    )
    payload = {"question": QUESTION, "documents": [{"lines": [[1, "示例"]]}]}
    if valid:
        assert chat.judge(judge.EVIDENCE, payload, **options(meter)).ids == [1]
    else:
        with pytest.raises(ChatError):
            chat.judge(judge.EVIDENCE, payload, **options(meter))
    assert len(meter.calls) == 1 and meter.calls[0][1].total_tokens == 734
