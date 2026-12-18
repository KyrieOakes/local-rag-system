"""独立虚构长日志，末行事实、跨批引用、只读恢复和失败降级。"""

import pytest

from backend.tests.test_cloud_judge import body
from tests.core_samples import QUESTION, library, logs
from tests.m1 import Upload, authenticated
from tests.office_collect import ledger


@pytest.mark.integration
def test_read_all_and_replay():
    with library(logs()) as (http, calls, server):
        question = body(QUESTION, conversation_id="core", request_id="run1")
        old = http.post("query", json=question).raise_for_status().json()
        assert old["coverage"]["matched"] == 14, old
        assert old["coverage"]["read"] == 2 and old["coverage"]["pending"] == 11
        question.update(answer_style="natural", request_id="run2", conversation_id="new")
        result = http.post("query", json=question).raise_for_status().json()
        assert result["status"] == "answered"
        assert result["coverage"]["read"] == result["coverage"]["supported"] == 14
        assert len(result["sources"]) == len(result["claims"][0]["source_ids"]) == 14
        assert "还没完成" in result["claims"][0]["text"]
        assert "模块14的" in str(result["sources"])
        size = len(calls)
        assert size > 6
        assert http.post("query", json=question).json() == result and len(calls) == size
        assert len(ledger(server, 0)) == size


@pytest.mark.integration
@pytest.mark.parametrize("fault", ["changed", "unsupported", "invalid"])
def test_misleading_draft_is_never_shown(fault):
    def override(data, items):
        if "style" in data:
            return {
                "claims": [
                    {
                        "text": "已完成99个模块。" if fault == "changed" else "全部已上线。",
                        "ids": [99 if fault == "invalid" else 1],
                    }
                ]
            }
        if "draft" in data:
            return {"approved": fault != "unsupported"}

    with library(logs(1, 141), override) as (http, _calls, _server):
        out = (
            http.post("query", json=body(QUESTION, answer_style="natural"))
            .raise_for_status()
            .json()
        )
        assert out["coverage"]["read"] == 1
        assert out["claims"][0]["text"] == out["sources"][0]["quote"]
        assert "已上线" not in str(out) and "99个" not in str(out)
        assert out["warnings"]


@pytest.mark.integration
@pytest.mark.parametrize("cancel", [False, True])
def test_background_owned_and_read_only(cancel):
    import threading
    import time

    started = threading.Event()
    proceed = threading.Event()

    def pause(data, items):
        if not started.is_set():
            started.set()
            assert proceed.wait(8)

    with library(logs(2), pause) as (http, calls, server):
        params = {"space_id": "team_a", "conversation_id": "core"}
        path = "query/requests/background1"
        query = dict(**params, question=QUESTION, request_id="background1", answer_style="natural")
        try:
            with http.stream("POST", "query/stream", json=query) as stream:
                assert stream.status_code == 200
                assert started.wait(6)
                other = dict(params, conversation_id="other")
                assert http.post(path + "/background", params=other).status_code == 404
                with authenticated(server, "u2") as wrong:
                    assert wrong.post(path + "/cancel", params=params).status_code in {403, 404}
                assert http.post(path + "/background", params=params).status_code == 200
            assert http.get(path, params=params).json()["status"] == "running"
            if cancel:
                assert http.post(path + "/cancel", params=params).status_code == 200
        finally:
            proceed.set()
        for _ in range(80):
            snap = http.get(path, params=params).raise_for_status().json()
            if snap["status"] != "running":
                break
            time.sleep(0.05)
        if cancel:
            assert snap["status"] in {"interrupted", "cancelled"} and len(calls) == 2
        else:
            assert snap["status"] == "done" and snap["result"]["coverage"]["read"] == 2
            assert len(ledger(server, 0)) == len(calls) == 4
            assert http.get(path, params=params).json() == snap and len(calls) == 4


@pytest.mark.integration
def test_later_batch_failure_does_not_count_unfinished_documents():
    count = 0

    def once(data, items):
        nonlocal count
        if "style" not in data and "draft" not in data:
            count += 1
            if count == 2:
                return {"action": "answer", "ids": [129]}

    with library(logs(5), once) as (http, _, _server):
        result = (
            http.post("query", json=body(QUESTION, answer_style="natural"))
            .raise_for_status()
            .json()
        )
        assert result["status"] == "partial"
        assert result["coverage"]["read"] == 2 and result["coverage"]["pending"] == 3
        assert len(result["sources"]) == 2
        assert len(result["read_ids"]) == 2


@pytest.mark.integration
def test_disabled_cloud_does_not_dispatch():
    with library(logs(1)) as (http, calls, _server):
        result = (
            http.post("query", json=body(QUESTION, allow_cloud=False, answer_style="natural"))
            .raise_for_status()
            .json()
        )
        assert not calls and result["sources"]


@pytest.mark.integration
def test_char_budget_does_not_hide_final_section():
    text = ("例行检查记录。" * 50 + "\n") * 85 + "已修复模块1的导入问题，性能测试尚未完成。"
    file = Upload("巡检.md", ("# 巡检\n类型：开发日志\n" + text).encode())
    with library([file]) as (http, calls, _server):
        result = (
            http.post("query", json=body(QUESTION, answer_style="natural"))
            .raise_for_status()
            .json()
        )
        assert result["coverage"]["read"] == 1
        assert "已修复" in result["sources"][0]["quote"]
        assert result["judgment"]["batches"] >= 2
        assert len(calls) >= 5


@pytest.mark.integration
def test_many_selected_sources_need_another_level_of_notes():
    def all_items(data, items):
        if "style" not in data and "draft" not in data:
            return {"action": "answer", "ids": [i for i, _ in items]}

    lines = "".join(f"已修复模块{i}的导入问题，性能测试尚未完成。\n" for i in range(139))
    file = Upload("巡检.md", ("# 巡检\n类型：开发日志\n" + lines).encode())
    with library([file], all_items) as (http, calls, _server):
        out = (
            http.post("query", json=body(QUESTION, answer_style="natural"))
            .raise_for_status()
            .json()
        )
        assert out["status"] == "answered"
        assert [c["style"] for c in calls if "style" in c] == ["notes", "notes", "answer"]
        assert len(out["sources"]) == len(set(out["claims"][0]["source_ids"])) == 139
        assert "links" not in str(out) and len(out["claims"]) == 1


@pytest.mark.integration
def test_complementary_batches_resolve_partial_support():
    def parts(data, items):
        if "style" not in data and "draft" not in data:
            ids = [i for i, text in items if "已修复" in text]
            return {"action": "partial" if len(ids) < 4 else "answer", "ids": ids}

    with library(logs(4), parts) as (http, _, _server):
        out = (
            http.post("query", json=body(QUESTION, answer_style="natural"))
            .raise_for_status()
            .json()
        )
        assert out["status"] == "answered" and out["coverage"]["supported"] == 4
        assert not any("部分问题" in msg for msg in out["warnings"])
