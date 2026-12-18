"""M6.1 回归。点名文件和澄清已选的原句都不能被其他资料替代。"""

from contextlib import contextmanager

import pytest

from backend.app.models import load_embedding
from backend.testing import live_server
from backend.tests.test_cloud_judge import PLAN, body, evidence, reply, simulated
from backend.worker import run_once
from tests.m1 import Upload, authenticated
from tests.m2 import send

pytestmark = pytest.mark.integration


@contextmanager
def library(operation, *, opinions=()):
    """捕获实际发给模拟百炼的原话。只用本机关键词召回，固定初次查询的排序。"""
    batches = []

    def respond(request):
        data = evidence(request)
        if "documents" not in data:
            return reply(dict(PLAN, operation=operation))
        lines = [line for doc in data["documents"] for line in doc["lines"]]
        batches.append([text for _, text in lines])
        ids = [i for i, text in lines if not opinions or text in opinions]
        return reply({"action": "clarify" if opinions else "answer", "ids": ids})

    embedding = load_embedding({})
    with (
        live_server(
            chat=simulated(respond), embedding=embedding, planner_mode="semantic"
        ) as server,
        authenticated(server) as client,
    ):

        def publish(files):
            send(client, [Upload(name, text.encode()) for name, text in files], "cloud")
            assert run_once(server.settings, embedding) == len(files)

        yield client, server, publish, batches


@pytest.mark.parametrize(
    ("quoted", "name", "suffix"),
    [
        ("《星海 计划.md》", "星海 计划.md", "计划.md"),
        ("星海 计划.md", "星海 计划.md", "计划.md"),
        (" 南区 会议 说明.txt", "南区 会议 说明.txt", "说明.txt"),
        ("“总结报告.md”", "总结报告.md", "报告.md"),
        ('"南区 说明.txt"', "南区 说明.txt", "说明.txt"),
    ],
)
@pytest.mark.parametrize("exists", [True, False], ids=["present", "missing"])
def test_quoted_filename_is_not_replaced_by_an_existing_suffix(quoted, name, suffix, exists):
    requested = "定点资料要求先检查库存。"
    unrelated = "无关资料只讨论场地租金。"
    files = [(suffix, unrelated)]
    if exists:
        files.append((name, requested))
    with library("overview") as (client, _, publish, batches):
        publish(files)
        result = client.post("query", json=body(f"请总结{quoted}")).raise_for_status().json()
        assert batches == ([[requested]] if exists else [])
        assert result["status"] == ("answered" if exists else "no_evidence")
        assert [s["filename"] for s in result["sources"]] == ([name] if exists else [])
        assert [c["text"] for c in result["claims"]] == ([requested] if exists else [])
        if not exists:
            assert not result["read_ids"]


def test_compare_across_a_large_space_retrieves_unless_files_are_selected(monkeypatch):
    from backend.app import query_service

    monkeypatch.setattr(query_service, "TOPIC_LIMIT", 2, raising=False)
    first = "签收流程暂由门岗负责。"
    second = "签收流程改由仓库负责。"
    extra = "后山园林定于周六修剪。"
    with library("compare") as (client, _, publish, batches):
        publish([("甲.md", first), ("乙.md", second), ("丙.md", extra)])
        req = body("对比各方的签收流程")
        result = client.post("query", json=req).raise_for_status().json()
        assert set(batches[0]) == {first, second}
        assert result["operation"] == "compare"
        assert any("按相关性查找" in warning for warning in result["warnings"])
        catalog = client.post("search", json={"space_id": "team_a"}).raise_for_status().json()
        req["scope"] = {"document_ids": [doc["document_id"] for doc in catalog["documents"]]}
        selected = client.post("query", json=req).raise_for_status().json()
        assert set(batches[1]) == {first, second, extra}
        assert not any("按相关性查找" in warning for warning in selected["warnings"])


def test_compare_all_preserves_both_anchors_when_catalog_order_reverses_hits():
    earlier = "到货签收究竟由谁负责，前台意见是门岗。"
    later = "仓库建议由库管签收。"
    question = body("到货签收究竟由谁负责？")
    with library("topic", opinions=(earlier, later)) as (client, server, publish, batches):
        server.set_time("2026-12-15T10:00:00+08:00")
        publish([("A.md", earlier)])
        server.set_time("2026-12-16T10:00:00+08:00")
        # B 的同一命中片段有 129 行，若按目录重读，B 会先耗尽 128 条候选预算。
        publish([("B.md", later + "\n" + "晴。\n" * 128)])
        catalog = client.post("search", json={"space_id": "team_a"}).raise_for_status().json()
        assert [doc["filename"] for doc in catalog["documents"]] == ["B.md", "A.md"]
        first = client.post("query", json=question).raise_for_status().json()
        assert first["status"] == "clarify"
        assert len(batches) == 1 and batches[0][:2] == [earlier, later]
        assert [s["filename"] for s in first["sources"]] == ["A.md", "B.md"]
        card = first["clarification"]
        option = next(item for item in card["options"] if item["label"] == "对比全部说法")
        feedback = {"id": card["id"], "revision": card["revision"], "option_id": option["id"]}
        response = client.post("query", json=dict(question, feedback=feedback))
        assert response.status_code == 200, response.text
        result = response.json()
        assert {c["text"] for c in result["claims"]} == {earlier, later}
        assert result["coverage"]["supported"] == 2
        assert len(batches) == 1
        for old in first["sources"]:
            new = next(row for row in result["sources"] if row["quote"] == old["quote"])
            for field in ("document_id", "version_id", "build_id", "locator"):
                assert new[field] == old[field]
