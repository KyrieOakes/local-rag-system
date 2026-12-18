"""M6.1 判读边界。模拟模型只给合法编号，后端仍须核实条件、证据与选择。"""

import json
from contextlib import contextmanager
from datetime import date

import pytest

from backend.app.access import Problem
from backend.app.judge import Intent, Judgment
from backend.app.models import load_embedding
from backend.app.query_plan import Question, parse
from backend.testing import live_server
from backend.tests.test_query_flow import MockChat
from backend.worker import run_once
from tests.m1 import Upload, authenticated
from tests.m2 import send

OPINIONS = ("前台提议由门岗签收。", "仓库建议由库管签收。")
SIGN = "签收究竟由谁负责？"


@pytest.mark.parametrize(
    "field,text",
    [
        ("uploaded_at", "2026年10月5日发生了什么？"),
        ("uploaded_at", "2026年10月5日开的会讨论了什么？"),
        ("uploaded_at", "按工作日期筛选资料"),
        ("business_date", "2026年10月5日我上传的文件有多少？"),
    ],
)
@pytest.mark.parametrize("follow_filter", [True, False])
def test_clear_date_meaning_cannot_be_replaced_by_judge(field, text, follow_filter):
    body = Question(
        space_id="team_a",
        question=text,
        scope={"date_field": field, "date_from": "2026-10-03", "date_to": "2026-10-07"},
    )
    intent = Intent(operation="topic", time="selected" if follow_filter else field, rerank=False)
    with pytest.raises(Problem) as exc:
        parse(body, date(2026, 10, 10), intent=intent)
    assert exc.value.code == "conflicting_scope"


class SelectAll(MockChat):
    """刻意把同一块中的所有原句都选上。后端不得发送不匹配的编号。"""

    def __init__(self, operation, action):
        super().__init__()
        self.operation = operation
        self.action = action

    def model_name(self, model_id):
        return "test-qwen"

    def judge(self, operation, payload, **kwargs):
        if operation == "judge_intent":
            return Intent(operation=self.operation, time="selected", rerank=False)
        lines = [line for doc in payload["documents"] for line in doc["lines"]]
        self.calls.append([text for _, text in lines])
        return Judgment(action=self.action, ids=[i for i, _ in lines])

    def generate(self, *args, **kwargs):
        pytest.fail("千问已选择回答编号，不应再发送一次原文")


@contextmanager
def example(text, operation, action, *, cloud=False):
    chat = SelectAll(operation, action)
    embedding = load_embedding({})
    with (
        live_server(embedding=embedding, chat=chat, planner_mode="semantic") as server,
        authenticated(server) as client,
    ):
        send(client, [Upload("验收备忘.md", text.encode())], "cloud" if cloud else "local")
        assert run_once(server.settings, embedding) == 1
        yield client, chat


def choose(result, label):
    card = result["clarification"]
    option = next(o for o in card["options"] if label in o["label"])
    return {"id": card["id"], "revision": card["revision"], "option_id": option["id"]}


@pytest.mark.integration
@pytest.mark.parametrize("operation", ["topic", "overview", "compare"])
@pytest.mark.parametrize("include_requested", [False, True])
def test_wrong_ticket_cannot_be_emitted_or_sent_to_generator(operation, include_requested):
    wrong = "工单 QH-053 还需补发七箱。"
    correct = "工单 QH-052 还需补发两箱。"
    text = wrong + ("\n" + correct if include_requested else "")
    body = {
        "space_id": "team_a",
        "question": "工单 QH-052 还需补发多少？",
        "allow_cloud": True,
    }
    with example(text, operation, "answer", cloud=True) as (client, chat):
        result = client.post("query", json=body).raise_for_status().json()
        stream = client.post("query/stream", json=body).raise_for_status().text
        frames = [json.loads(s[5:]) for s in stream.splitlines() if s.startswith("data:")]
        assert "QH-053" not in stream
        assert not any(wrong in rows for rows in chat.calls)
        for answer in (result, frames[-1]["result"]):
            expected = [correct] if include_requested else []
            assert [s["quote"] for s in answer["sources"]] == expected
            assert [c["text"] for c in answer["claims"]] == expected
            if not include_requested:
                assert answer["status"] != "answered"


@pytest.mark.integration
def test_selected_tail_anchor_survives_read_budget_and_cannot_be_replayed():
    text = "春风吹过山坡。\n" * 140 + "## 到货核对\n" + "\n".join(OPINIONS)
    body = {"space_id": "team_a", "question": SIGN}
    with example(text, "topic", "clarify") as (client, _):
        initial = client.post("query", json=body).raise_for_status().json()
        assert initial["status"] == "clarify"
        assert all(s["locator"]["start_line"] > 128 for s in initial["sources"])
        body["feedback"] = choose(initial, "库管")
        response = client.post("query", json=body)
        assert response.status_code == 200
        result = response.json()
        assert [s["quote"] for s in result["sources"]] == [OPINIONS[1]]
        assert [c["text"] for c in result["claims"]] == [OPINIONS[1]]
        assert client.post("query", json=body).status_code == 409


@pytest.mark.integration
@pytest.mark.parametrize("resume", [True, False])
def test_comparison_preserves_distinct_opinions_in_one_file_without_rewriting(resume):
    body = {
        "space_id": "team_a",
        "question": SIGN if resume else "比较两种签收意见。",
        "allow_cloud": True,
    }
    operation = "topic" if resume else "compare"
    with example("\n".join(OPINIONS), operation, "clarify", cloud=True) as (client, _):
        result = client.post("query", json=body).raise_for_status().json()
        if resume:
            assert result["status"] == "clarify"
            body["feedback"] = choose(result, "对比全部")
            result = client.post("query", json=body).raise_for_status().json()
        assert result["status"] == "answered"
        assert {s["quote"] for s in result["sources"]} == set(OPINIONS)
        assert {c["text"] for c in result["claims"]} == set(OPINIONS)
        assert result["coverage"]["supported"] == 1
