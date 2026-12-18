"""滚动范围、实际模型派发边界与手动压缩只在隔离测试库执行。"""

import json

import httpx
import pytest

from backend.app import judge
from backend.app.chat import ChatError, load_chat
from backend.app.context_window import estimate, pack_history
from backend.app.database import connect
from backend.testing import live_server
from backend.tests.test_chat import Counter
from backend.tests.test_cloud_judge import PLAN, reply
from backend.tests.test_splash import SETTINGS, response
from tests.core_samples import logs, seed
from tests.m1 import authenticated


def test_limits_and_reserve():
    chat = load_chat({**SETTINGS, "LLM_2_CONTEXT_WINDOW": "8192", "LLM_2_TARGET_CONTEXT": "16384"})
    assert chat.registry["windows"]["2"] == {"limit": 8192, "target": 8192}
    assert chat.registry["windows"]["1"]["target"] == 16384
    assert chat.profile("2", judge.WRITE) != load_chat(SETTINGS).profile("2", judge.WRITE)
    assert not load_chat({**SETTINGS, "LLM_2_TARGET_CONTEXT": "-1"}).registry["models"][1][
        "configured"
    ]
    assert estimate("中文") > estimate("ab")
    meter = Counter()
    chat = load_chat(
        {**SETTINGS, "LLM_2_CONTEXT_WINDOW": "8192"},
        transport=httpx.MockTransport(lambda _: pytest.fail("oversize")),
    )
    with pytest.raises(ChatError, match="上下文"):
        chat.judge(
            judge.WRITE,
            {"question": "摘要", "documents": [{"lines": [[1, "长" * 7200]]}]},
            model_id="2",
            cancelled=lambda: False,
            meter=meter,
        )
    assert not meter.calls


def test_streaming_batches_keep_every_anchor():
    chat = load_chat({**SETTINGS, "LLM_2_CONTEXT_WINDOW": "8192"})
    items = [{"id": str(i), "quote": "开发" * 480} for i in range(10)]
    batches = list(chat.generation_batches("2", "总结", "summary", items))
    assert len(batches) > 1 and [v for part in batches for v in part] == items
    with pytest.raises(ChatError):
        list(chat.generation_batches("2", "总结", "summary", [{"id": "1", "quote": "中" * 8192}]))


def test_packing_shortens_older_first():
    entries = [
        {"question": "开头" + "中文" * 400 + str(i), "answer": "项目进展。" * 10} for i in range(4)
    ]
    items, count = pack_history(entries, 1500)
    assert count > 0 and len(items) == 4 and items[-1] == entries[-1]
    assert estimate(json.dumps(items, ensure_ascii=False, separators=(",", ":"))) <= 1500


def _model(calls, window=16384):
    def handler(req):
        message = json.loads(req.content)
        data = json.loads(message["messages"][-1]["content"])
        local = req.url.host == "127.0.0.1"
        calls.append((local, data))
        obj = dict(PLAN, operation="overview")
        if "previous" in data:
            obj.update(relation="new" if "换题" in data["question"] else "continue", option=0)
        elif "draft" in data:
            obj = {"approved": True}
        elif "documents" in data:
            rows = [row for doc in data["documents"] for row in doc["lines"]]
            if "style" in data:
                obj = {
                    "claims": [
                        {"text": "导入问题已修复，性能测试待完成。", "ids": [p[0] for p in rows]}
                    ]
                }
            else:
                ids = [i for i, text in rows if "已修复" in text]
                obj = {"action": "answer" if ids else "abstain", "ids": ids}
        return response(obj) if local else reply(obj)

    return load_chat(
        {**SETTINGS, "LLM_2_CONTEXT_WINDOW": str(window)}, transport=httpx.MockTransport(handler)
    )


def _ask(client, n, **extra):
    payload = {
        "space_id": "team_a",
        "conversation_id": "roll",
        "request_id": str(n),
        "question": f"问题{n}的开发进度？",
        "model_id": "2",
        "answer_style": "natural",
        **extra,
    }
    return client.post("query", json=payload).raise_for_status().json()


@pytest.mark.integration
def test_roll_switch_manual_compression_and_reset():
    calls = []
    path = "conversations/roll/context"
    params = {"space_id": "team_a"}
    with live_server(chat=_model(calls)) as server, authenticated(server) as client:
        seed(server, client, logs(1, 2))
        for n in range(1, 6):
            result = _ask(client, n)
            assert result["status"] == "answered"
        assert result["window"]["peak_tokens"] == 734
        assert result["window"]["calls"] == 4
        before = len(calls)
        view = client.get(path, params=params).raise_for_status().json()
        assert [e["question"] for e in view["items"]] == [
            f"问题{n}的开发进度？" for n in range(2, 6)
        ]
        assert (
            client.post(path + "/compress", params={**params, "request_id": "old"}).status_code
            == 409
        )
        args = {**params, "request_id": "5"}
        compact = client.post(path + "/compress", params=args).raise_for_status().json()
        assert compact["compressed"] == 4 and compact == client.get(path, params=params).json()
        assert client.post(path + "/compress", params=args).json() == compact
        with authenticated(server, "u2") as other:
            assert other.get(path, params=params).status_code in (403, 404)
        assert _ask(client, 5) == result and len(calls) == before
        result = _ask(client, 6, model_id="1")
        assert not calls[before][0] and len(calls[before][1]["recent"]) == 4
        assert all("问题1" not in str(data) for _, data in calls[before:])
        assert result["window"]["compressed"] == 4
        _ask(client, 7, question="换题，其他任务呢？")
        assert len(client.get(path, params=params).json()["items"]) == 1
        _ask(client, 8, scope={"clear": True})
        assert len(client.get(path, params=params).json()["items"]) == 1
        # 摘要按轮保存，删除父会话后不遗留独立记忆。只改本测试的隔离库。
        with connect(server.settings) as conn:
            conn.execute("DELETE FROM conversations WHERE conversation_id='roll'")
            assert not conn.execute(
                "SELECT 1 FROM conversation_turns WHERE conversation_id='roll'"
            ).fetchone()
        assert client.get(path, params=params).status_code == 404


@pytest.mark.integration
def test_auto_compress_and_read_to_end_on_small_model():
    calls = []
    with live_server(chat=_model(calls, 8192)) as server, authenticated(server) as client:
        seed(server, client, logs(3, 55))
        a = _ask(client, 1, question="请回顾" + "详细情况" * 250)
        assert a["coverage"]["read"] == 3 and a["judgment"]["batches"] > 1
        b = _ask(client, 2, question="继续" + "详细情况" * 250)
        assert b["coverage"]["read"] == 3
        c = _ask(client, 3)
        assert c["window"]["compressed"] > 0
        assert c["window"]["peak_reserved"] <= 8192
        assert c["window"]["target"] == 8192
        assert c["coverage"]["supported"] == 3
        args = {"space_id": "team_a", "request_id": "3"}
        view = (
            client.post("conversations/roll/context/compress", params=args)
            .raise_for_status()
            .json()
        )
        assert view["compressed"] == len(view["items"]) == 3
        assert all(len(item["titles"]) == 3 and "answer" not in item for item in view["items"])


def test_local_verdict_requires_one_boolean_even_after_long_followup():
    replies = iter(['先解释，再返回 {"approved":true}', '{"approved":false}'])
    prompts = []

    def handler(request):
        prompts.append(json.loads(request.content)["system"])
        return response({}, content=[{"type": "text", "text": next(replies)}])

    chat = load_chat(SETTINGS, transport=httpx.MockTransport(handler))
    payload = {
        "question": "还有哪些待办？",
        "documents": [{"lines": [[1, "尚未完成。"]]}],
        "draft": {"claims": [{"text": "已全部完成。", "ids": [1]}]},
    }
    options = {"model_id": "2", "meter": Counter(), "cancelled": lambda: False}
    with pytest.raises(ChatError):
        chat.judge(judge.VERIFY, payload, **options)
    assert not chat.judge(judge.VERIFY, payload, **options).approved
    assert len(prompts) == 2 and all("唯一字段 approved" in p for p in prompts)
    assert not chat.profile("2", judge.VERIFY).startswith(judge.profile(judge.VERIFY) + "-")
