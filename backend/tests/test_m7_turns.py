"""只使用本机虚构资料和协议模拟，覆盖对话的授权、重入及版本依赖。"""

from uuid import uuid4

import pytest

from backend.app import conversations
from backend.app.access import Problem
from backend.worker import run_once
from tests.m1 import Upload, authenticated
from tests.m2 import send
from tests.m4_replay import SPACE, scenario

pytestmark = pytest.mark.integration


def body(question, **extra):
    return dict(
        space_id=SPACE, question=question, allow_cloud=False, conversation_id="chat", **extra
    )


def history(client):
    return client.get("conversations/chat", params={"space_id": SPACE})


def test_feedback_interruption_keeps_previous_choice_until_commit(monkeypatch):
    with scenario("DE") as s:
        request = body("讨论性能测试的是哪次会？")
        choice = s.client.post("query", json=request).raise_for_status().json()["clarification"]
        item = next(o for o in choice["options"] if "E.md" in o["label"])
        payload = dict(
            request,
            feedback={"id": choice["id"], "revision": choice["revision"], "option_id": item["id"]},
        )
        original = conversations.consume_choice

        def abort(conn, run):
            original(conn, run)
            raise Problem(499, "cancelled", "模拟用户断开")

        with monkeypatch.context() as patch:
            patch.setattr(conversations, "consume_choice", abort)
            assert s.client.post("query", json=payload).status_code == 499
        rows = history(s.client).raise_for_status().json()["turns"]
        assert rows[-1]["status"] == "interrupted" and rows[0]["result"]["clarification"] == choice
        resumed = s.client.post("query", json=payload).raise_for_status().json()
        assert resumed["read_ids"] == [s.mapping["E"]["document_id"]]
        assert s.client.post("query", json=payload).status_code == 409
        with s.server.connect() as conn:
            assert conn.execute("SELECT count(*) FROM query_choices").fetchone()[0] == 0
            assert conn.execute("SELECT count(*) FROM checkpoints").fetchone()[0] == 0


def test_replacing_an_unselected_meeting_keeps_the_selected_result_visible():
    with scenario("DE") as s:
        request = body("讨论性能测试的是哪次会？")
        choice = s.client.post("query", json=request).raise_for_status().json()["clarification"]
        item = next(o for o in choice["options"] if "E.md" in o["label"])
        payload = dict(
            request,
            feedback={"id": choice["id"], "revision": choice["revision"], "option_id": item["id"]},
        )
        selected = s.client.post("query", json=payload).raise_for_status().json()
        send(
            s.client,
            [Upload("D.md", "# 另一场会议\n讨论其他主题。".encode(), s.mapping["D"]["version_id"])],
        )
        run_once(s.server.settings, s.embedding)
        rows = history(s.client).json()["turns"]
        assert rows[0]["status"] == "scope_changed" and rows[1]["result"] == selected
        again = s.client.post("query", json=body("为什么顺延？")).raise_for_status().json()
        assert again["read_ids"] == [s.mapping["E"]["document_id"]]


def test_durable_turn_is_idempotent_and_rechecks_membership_on_replay():
    with scenario("A") as s:
        req = body("总结这些资料", request_id="once", model_id="1")
        req["allow_cloud"] = True
        first = s.client.post("query", json=req).raise_for_status().json()
        assert first["claims"] and s.replay.calls
        calls = len(s.replay.calls)
        assert s.client.post("query", json=req).json() == first
        assert len(s.replay.calls) == calls
        assert history(s.client).json()["turns"][0]["result"] == first
        assert s.client.post("query", json={**req, "question": "换一个问题"}).status_code == 409
        with authenticated(s.server, "u2") as other:
            assert history(other).status_code == 403
        with s.server.connect() as conn:
            conn.execute("UPDATE memberships SET enabled=false WHERE user_id='u1'")
        assert history(s.client).status_code == 403
        assert s.client.post("query", json=req).status_code == 403
        assert len(s.replay.calls) == calls


def test_followup_is_bound_to_chosen_meeting_until_clear():
    with scenario("BDE") as s:
        prompt = body("讨论性能测试的是哪次会？")
        reply = s.client.post("query", json=prompt).raise_for_status().json()
        assert reply["status"] == "clarify"
        choice = reply["clarification"]
        item = next(o for o in choice["options"] if "E.md" in o["label"])
        feedback = {k: choice[k] for k in ("id", "revision")}
        selected = (
            s.client.post("query", json=dict(prompt, feedback=dict(feedback, option_id=item["id"])))
            .raise_for_status()
            .json()
        )
        wanted = s.mapping["E"]["document_id"]
        assert selected["read_ids"] == [wanted]
        answer = s.client.post("query", json=body("为什么顺延？")).raise_for_status().json()
        assert answer["read_ids"] == [wanted] and "峰值流量" in str(answer["claims"])
        reset = (
            s.client.post("query", json=body("列出所有文件", scope={"clear": True}))
            .raise_for_status()
            .json()
        )
        assert len(reset["matched_ids"]) == 3


def test_no_evidence_does_not_clear_explicit_file_for_the_next_followup():
    with scenario("DE") as s:
        wanted = s.mapping["D"]["document_id"]
        q = body("合同金额是多少元？", scope={"document_ids": [wanted]})
        assert s.client.post("query", json=q).raise_for_status().json()["status"] == "no_evidence"
        again = (
            s.client.post("query", json=body("那它提到峰值流量了吗？")).raise_for_status().json()
        )
        assert again["scope"]["document_ids"] == [wanted]
        assert set(again["read_ids"]) <= {wanted}
        assert "评审顺延" not in str(again)


def test_later_keeps_the_known_project_even_with_selected_end_date():
    with scenario() as s:
        files = []
        for name, project, day, latest in [
            ("早", "银杉", "12", "讨论交货"),
            ("晚", "银杉", "14", "正常交货"),
            ("别", "海盐", "15", "暂停交货"),
        ]:
            files.append(
                Upload(
                    name + ".md",
                    f"# 交货方案\n项目：{project}\n2026-12-{day} · 会议纪要\n{latest}。".encode(),
                )
            )
        items = send(s.client, files)
        run_once(s.server.settings, s.embedding)
        first = body(
            "总结交货方案",
            scope={"date_to": "2026-12-12", "document_ids": [items[0]["document_id"]]},
        )
        assert s.client.post("query", json=first).raise_for_status().json()["claims"]
        answer = s.client.post("query", json=body("那后来呢？")).raise_for_status().json()
        assert answer["scope"]["project"] == "银杉"
        assert answer["read_ids"] == [items[1]["document_id"]]
        assert "暂停交货" not in str(answer)


def test_history_is_redacted_after_new_publication_and_comparison_is_explicit():
    with scenario("D") as s:
        req = body("总结这些资料", request_id=uuid4().hex)
        old = s.client.post("query", json=req).raise_for_status().json()["sources"][0]
        doc = old["document_id"]
        send(
            s.client,
            [
                Upload(
                    s.files["D"].name,
                    "# 新方案\n验证改到周一，尚未确认。".encode(),
                    old["version_id"],
                )
            ],
            "cloud",
        )
        run_once(s.server.settings, s.embedding)
        versions = (
            s.client.get(f"documents/{doc}/versions", params={"space_id": SPACE})
            .raise_for_status()
            .json()["versions"]
        )
        assert len(versions) == 2 and sum(row["current"] for row in versions) == 1
        gone = history(s.client).json()["turns"][0]
        assert gone["result"] is None and old["quote"] not in str(gone)
        refs = [{k: d[k] for k in ("document_id", "version_id", "build_id")} for d in versions]
        comparison = (
            s.client.post("query", json=body("比较这两个修订的变化", scope={"version_refs": refs}))
            .raise_for_status()
            .json()
        )
        assert {r["version_id"] for r in comparison["sources"]} == {r["version_id"] for r in refs}
        assert all(row["historical"] for row in comparison["sources"])
        url = f"documents/{doc}/content"
        query = {k: old[k] for k in ("version_id", "build_id")}
        assert s.client.get(url, params=query).status_code == 409
        assert (
            s.client.get(url, params=dict(query, historical=True)).content == s.files["D"].content
        )
        assert (
            s.client.post(
                "query",
                json=body(
                    "查看版本",
                    scope={"version_refs": [dict(refs[0], build_id=refs[1]["build_id"])]},
                ),
            ).status_code
            == 409
        )
