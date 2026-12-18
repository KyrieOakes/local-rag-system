"""M3 检索边界。使用真实 API 和隔离库，模型传输均在本机模拟。"""

from dataclasses import replace

import httpx
import pytest

from backend.testing import live_server
from backend.worker import run_once
from tests.m1 import Upload, authenticated, fixture
from tests.m2 import send
from tests.m3 import simulated_embedding


def test_fusion_uses_ranks_preserves_sources_and_drops_overlaps():
    from backend.app.fusion import fuse

    def hit(name, n, start=0, end=100):
        return {
            "document_id": name,
            "build_id": name,
            "version_id": name,
            "ordinal": n,
            "start_char": start,
            "end_char": end,
        }

    a, b, c, d = hit("A", 1), hit("B", 1), hit("A", 2, 5, 105), hit("A", 3, 100, 115)
    result = fuse([a, b, c, d], [b, a, c])
    assert len(result) == 3
    assert result[0]["score"] == pytest.approx(1 / 61 + 1 / 62)
    assert result[1]["score"] == result[0]["score"]
    assert result[2]["dense_rank"] is None and result[2]["keyword_rank"] == 4
    assert result[2]["score"] == pytest.approx(1 / 64)
    assert "score" not in a


def test_catalog_intent_is_narrow_and_never_silently_relaxes_a_filter():
    from backend.app.access import Problem
    from backend.app.search import SearchRequest, plan

    q = "2026 年 12 月 12 日我上传了几份开发日志？"
    term, scope = plan(SearchRequest(space_id="team_a", question=q))
    assert not term and scope.uploaded_by_me and scope.date_field == "uploaded_at"
    assert str(scope.date_from) == "2026-12-12" and scope.date_to == scope.date_from
    for text in ("我记得 12 月 12 日有性能测试", "2026年12月12日记录的开发日志需要做什么？"):
        term, scope = plan(SearchRequest(space_id="team_a", question=text))
        assert term == text and scope.date_from is None
    with pytest.raises(Problem):
        plan(SearchRequest(space_id="team_a", question=q, scope={"date_from": "2026-12-15"}))
    with pytest.raises(Problem):
        plan(SearchRequest(space_id="team_a", question="2026年2月30日上传的会议纪要有哪些？"))


def search(client, question="", **fields):
    return client.post("search", json={"space_id": "team_a", "question": question, **fields})


@pytest.mark.integration
def test_published_source_is_rechecked_when_opened():
    emb = simulated_embedding()
    with live_server(embedding=emb) as server, authenticated(server) as client:
        item = send(client, [fixture("A")])[0]
        run_once(server.settings, emb)
        hit = search(client, "导入").raise_for_status().json()["hits"][0]
        endpoint = f"documents/{item['document_id']}/content"
        params = {"version_id": item["version_id"], "build_id": hit["build_id"]}
        assert client.get(endpoint, params=params).content == fixture("A").content
        send(client, [Upload("A.md", b"new release", item["version_id"])])
        assert client.get(endpoint, params=params).status_code == 200
        run_once(server.settings, emb)
        assert client.get(endpoint, params=params).status_code == 409
        assert not search(client, "导入").json()["hits"]


@pytest.mark.integration
def test_keyword_finds_filename_and_avoids_keyword_syntax_errors():
    emb = simulated_embedding()
    with live_server(embedding=emb) as server, authenticated(server) as client:
        send(client, [Upload("星舟付款核验.txt", b"ABC-89-X\nOK")])
        run_once(server.settings, emb)
        assert search(client, "付款核验").raise_for_status().json()["hits"]
        for q in ("ABC-89-X", "abc", "ＯＫ"):
            assert search(client, q).raise_for_status().json()["hits"]
        for q in ("!!!", "¿ ' | !", "a" * 2048):
            assert search(client, q).raise_for_status().json()["status"] == "empty"


@pytest.mark.integration
def test_rerank_needs_separate_permission_and_original_scope():
    import json

    from backend.app.models import load_reranker

    requests = []

    def reorder(request):
        data = json.loads(request.content)
        requests.append(data)
        rows = [{"index": i, "relevance_score": float(i)} for i in range(len(data["documents"]))]
        return httpx.Response(
            200,
            json={"results": rows, "meta": {"tokens": {"input_tokens": 12, "output_tokens": 0}}},
        )

    ranker = load_reranker(
        {
            "RERANK_MODE": "cloud",
            "RERANK_BASE_URL": "https://api.siliconflow.cn/v1",
            "RERANK_MODEL": "BAAI/bge-reranker-v2-m3",
            "RERANK_API_KEY": "dummy-for-test",
        },
        transport=httpx.MockTransport(reorder),
    )
    emb = simulated_embedding()
    with live_server(embedding=emb, reranker=ranker) as server, authenticated(server) as client:
        send(client, [fixture("A"), fixture("B")], mode="cloud")
        run_once(server.settings, emb)
        before = search(client, "开发日志", allow_cloud=True).raise_for_status().json()
        assert not requests
        assert len(before["hits"]) > 1
        after = (
            search(client, "开发日志", allow_cloud=True, allow_rerank=True)
            .raise_for_status()
            .json()
        )
        assert after["diagnostics"]["rerank_applied"] is True
        assert after["hits"] == list(reversed(before["hits"]))
        assert requests[0]["documents"] == [h["body"] for h in before["hits"]]
        send(client, [fixture("C")])
        run_once(server.settings, emb)
        blocked = (
            search(client, "开发日志", allow_cloud=True, allow_rerank=True)
            .raise_for_status()
            .json()
        )
        assert not blocked["diagnostics"]["rerank_attempted"] and len(requests) == 1
        with server.connect() as db:
            assert db.execute(
                "SELECT total_tokens FROM model_usage WHERE operation='rerank'"
            ).fetchall() == [(12,)]


@pytest.mark.integration
def test_unauthorized_ambiguous_and_mixed_sources_never_send_query():
    calls, traces = [], []
    emb = simulated_embedding(calls)
    with (
        live_server(embedding=emb, search_observer=traces.append) as server,
        authenticated(server) as client,
    ):
        local = send(client, [fixture("A")])[0]
        cloud = send(client, [fixture("B")], mode="cloud")[0]
        run_once(server.settings, emb)
        calls.clear()
        assert search(client, "不能查", space_id="team_x", allow_cloud=True).status_code == 403
        for opt in (
            {"allow_cloud": "true"},
            {"scope": {"sql": "anything"}},
            {"limit": 0},
            {"question": "\0"},
        ):
            assert search(client, **opt).status_code == 422
        catalog = search(client, allow_cloud=True, limit=1, offset=1).raise_for_status().json()
        assert catalog["count"] == 2 and len(catalog["documents"]) == 1
        assert not catalog["hits"] and catalog["mode"] == "catalog"
        assert (
            search(client, "导入", allow_cloud=True, scope={"project": "不存在"}).json()["count"]
            == 0
        )
        for opt in (
            {"allow_cloud": True},
            {"scope": {"cloud_only": True}},
            {"scope": {"document_ids": [local["document_id"]]}, "allow_cloud": True},
        ):
            result = search(client, "开发日志", **opt).raise_for_status().json()
            assert result["mode"] == "keyword" and result["hits"]
            assert not result["diagnostics"]["dense_ran"]
        assert calls == []
        result = (
            search(client, "性能测试", scope={"cloud_only": True}, allow_cloud=True)
            .raise_for_status()
            .json()
        )
        assert result["mode"] == "hybrid" and calls == [1]
        assert set(traces[-1]) >= {"keyword", "dense", "fused"}
        assert {h["document_id"] for group in traces[-1].values() for h in group} == {
            cloud["document_id"]
        }
        with server.connect() as conn:
            assert conn.execute(
                "SELECT count(*) FROM model_usage WHERE operation='query_embedding'"
            ).fetchone() == (1,)


@pytest.mark.integration
@pytest.mark.parametrize("fault", ["revoke", "replace", "timeout", "wrong_dimension", "reprofile"])
def test_recheck_before_return_and_recover_without_other_scope(fault):
    calls = []
    original = simulated_embedding()

    def intercept(req):
        calls.append(1)
        if fault == "timeout":
            raise httpx.ReadTimeout("timeout", request=req)
        if fault == "revoke":
            with server.connect() as db:
                db.execute("UPDATE memberships SET enabled=false WHERE user_id='u1'")
        if fault == "replace":
            send(client, [Upload("B.md", b"offline only", item["version_id"])])
        if fault == "wrong_dimension":
            return httpx.Response(
                200, json={"model": original.model, "data": [{"index": 0, "embedding": [1]}]}
            )
        return original._transport.handle_request(req)

    emb = replace(original, _transport=httpx.MockTransport(intercept))
    if fault == "reprofile":
        emb = replace(emb, revision="other-revision")
    traces = []
    with (
        live_server(embedding=original, search_observer=traces.append) as server,
        authenticated(server) as client,
    ):
        item = send(client, [fixture("B")], mode="cloud")[0]
        run_once(server.settings, original)
        with (
            live_server(
                embedding=emb, settings=server.settings, search_observer=traces.append
            ) as second,
            authenticated(second) as user,
        ):
            response = search(user, "性能测试", allow_cloud=True)
            assert len(calls) == (0 if fault == "reprofile" else 1)
            if fault in ("revoke", "replace"):
                assert response.status_code == (403 if fault == "revoke" else 409)
                assert "性能测试" not in response.text and not traces
            else:
                data = response.raise_for_status().json()
                assert data["status"] == "degraded" and data["mode"] == "keyword"
                assert data["hits"] and data["notice"] and data["diagnostics"]["reason"]


@pytest.mark.integration
def test_date_filter_both_branches_and_confirmed_source():
    recorder = []
    emb = simulated_embedding()
    raw = "2026-12-11 · 开发日志\n阶段一联调\n2026-12-12 · 开发日志\n阶段二联调"
    with (
        live_server(embedding=emb, search_observer=recorder.append) as server,
        authenticated(server) as client,
    ):
        send(
            client,
            [Upload("星舟/多日.txt", raw.encode()), Upload("星舟/未知.txt", b"undated")],
            mode="cloud",
        )
        run_once(server.settings, emb)
        data = (
            search(
                client,
                "联调",
                scope={"date_from": "2026-12-12", "project": "星舟"},
                allow_cloud=True,
            )
            .raise_for_status()
            .json()
        )
        assert data["unknown_dates"] == 1 and data["count"] == 1
        for branch in recorder[0].values():
            assert branch
            for hit in branch:
                assert (
                    hit["start_line"] >= 3
                    and hit["body"] == raw[hit["start_char"] : hit["end_char"]]
                )
        assert data["hits"][0]["version_id"] and "阶段二联调" in data["hits"][0]["body"]
