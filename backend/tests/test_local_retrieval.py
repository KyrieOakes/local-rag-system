"""M5.5 先约定向量空间、权限、回退和排序。服务协议在本机模拟。"""

import json
import math
from collections import Counter
from dataclasses import replace

import httpx
import pytest

from backend.app.bm25 import scores
from backend.app.local_index import index_batch
from backend.app.models import EmbeddingError, load_local_embedding
from backend.testing import live_server
from backend.worker import run_once
from tests.m1 import Upload, authenticated
from tests.m2 import send

MODEL = "text-embedding-qwen3-embedding-4b"


def test_bm25_uses_full_scope_length_frequency_and_rarest_terms():
    rows = [Counter(x=1), Counter(x=2, z=1), Counter(z=1), Counter()]
    values = scores(rows, [3, 5, 2, 6], ["x", "x"])
    assert values[0] == pytest.approx(math.log(2) * 2.2 / (1 + 1.2 * (0.25 + 0.75 * 3 / 4)))
    assert values[1] > values[0] and values[2:] == [0, 0]
    assert scores([], [], ["x"]) == []
    assert scores([Counter()], [0], ["abc"]) == [0]


def local(dispatch, **env):
    return load_local_embedding(
        {"LOCAL_EMBEDDING_ENABLED": "true", **env}, transport=httpx.MockTransport(dispatch)
    )


def answer(request, *, dims=2560):
    assert str(request.url) == "http://127.0.0.1:1234/v1/embeddings"
    assert "authorization" not in request.headers
    data = json.loads(request.content)
    assert data["model"] == MODEL and "dimensions" not in data
    rows = []
    for i, t in enumerate(data["input"]):
        match = "商议" in t or "推迟" in t
        rows.append({"index": i, "embedding": [int(match), int(not match)] + [0] * (dims - 2)})
    return httpx.Response(
        200, json={"model": MODEL, "data": rows[::-1], "usage": {"total_tokens": 0}}
    )


def test_local_url_and_model_are_pinned_and_query_has_instruction():
    assert not load_local_embedding({}).configured
    for bad in [
        "http://localhost:1234/v1",
        "https://api.siliconflow.cn/v1",
        "http://127.0.0.1:1234@outside.test/v1",
        "http://127.0.0.1:1234/v1?proxy=1",
    ]:
        assert not local(answer, LOCAL_EMBEDDING_BASE_URL=bad).configured
    assert not local(answer, LOCAL_EMBEDDING_MODEL="qwen3-8b").configured
    log = []

    def inspect(request):
        log.append(json.loads(request.content)["input"])
        return answer(request)

    lm = local(inspect)
    batch = lm.embed(["蓝色", "商议"])
    assert len(batch.vectors[0]) == 2560 and batch.vectors[1][0] == 1 and batch.tokens is None
    lm.embed_query("推迟")
    assert log[0] == ["蓝色", "商议"]
    assert log[1][0].startswith("Instruct: ") and log[1][0].endswith("Query: 推迟")
    assert replace(lm, revision="v2").profile != lm.profile
    with pytest.raises(EmbeddingError, match="计量"):
        replace(lm, _transport=None).embed(["阻断未计量请求"])


@pytest.mark.parametrize(
    "bad", ["status", "malformed", "model", "zero", "wrong_size", "redirect", "duplicate"]
)
def test_bad_local_response_never_enters_index(bad):
    def broken(req):
        if bad == "status":
            raise httpx.ReadTimeout("private")
        if bad == "redirect":
            return httpx.Response(307, headers={"Location": "https://example.com/"})
        if bad == "malformed":
            return httpx.Response(200, text="private")
        payload = answer(req, dims=1024 if bad == "wrong_size" else 2560).json()
        if bad == "model":
            payload["model"] = "other"
        if bad == "zero":
            payload["data"][0]["embedding"] = [0] * 2560
        if bad == "duplicate":
            payload["data"][0]["index"] = 0
        return httpx.Response(200, json=payload)

    with pytest.raises(EmbeddingError) as e:
        local(broken).embed(["a", "b"])
    assert "private" not in str(e.value)


def search(http, question="推迟", **kw):
    return http.post("search", json={"space_id": "team_a", "question": question, **kw})


@pytest.mark.integration
def test_local_rerank_timeout_preserves_fusion_and_records_failure(monkeypatch):
    from backend.app import main
    from backend.app.models import load_local_reranker

    def timeout(req):
        assert str(req.url) == "http://127.0.0.1:8082/v1/rerank"
        assert len(json.loads(req.content)["documents"]) == 2
        raise httpx.ReadTimeout("模拟上游超时，切勿回传原文", request=req)

    monkeypatch.setattr(
        main,
        "load_local_reranker",
        lambda _: load_local_reranker({}, transport=httpx.MockTransport(timeout)),
    )
    lm = local(answer)
    with live_server(embedding=lm) as server, authenticated(server) as c:
        send(
            c, [Upload("a.txt", "工期推迟两天。".encode()), Upload("b.txt", "另行商议。".encode())]
        )
        run_once(server.settings, lm)
        assert index_batch(server.settings, lm) == 2
        before = search(c).raise_for_status().json()
        result = search(c, rerank_mode="local").raise_for_status().json()
        assert result["hits"] == before["hits"] and len(result["hits"]) == 2
        assert result["status"] == "degraded" and result["mode"] == "hybrid"
        assert result["diagnostics"]["rerank_attempted"]
        assert not result["diagnostics"]["rerank_applied"]
        assert "保留融合顺序" in result["notice"] and "模拟上游" not in str(result)
        with server.connect() as conn:
            assert conn.execute(
                "SELECT provider, status, error_code, item_count FROM model_usage WHERE operation='rerank'"
            ).fetchall() == [("local_rerank", "failed", "timeout", 2)]


@pytest.mark.integration
def test_single_space_and_recall_metering():
    calls = []

    def dispatch(req):
        calls.append(json.loads(req.content)["input"])
        return answer(req)

    lm = local(dispatch)
    with live_server(embedding=lm) as server, authenticated(server) as c:
        a = send(c, [Upload("A.txt", "会议将另行商议。".encode())])[0]
        send(c, [Upload("B.txt", "苹果上市。".encode())])
        run_once(server.settings, lm)
        cold = search(c, "苹果").raise_for_status().json()
        assert cold["status"] == "degraded" and cold["diagnostics"]["lexical"] == "bm25"
        assert not calls and cold["hits"][0]["filename"] == "B.txt"
        assert index_batch(server.settings, lm) == 2
        assert index_batch(server.settings, lm) == 0
        assert search(c, "", allow_cloud=True).json()["mode"] == "catalog"
        assert search(c, space_id="team_x").status_code == 403
        assert len(calls) == 1
        out = search(c, allow_cloud=True, allow_rerank=True).raise_for_status().json()
        assert out["mode"] == "hybrid" and out["diagnostics"]["dense_provider"] == "lmstudio"
        assert out["hits"][0]["document_id"] == a["document_id"]
        assert not out["diagnostics"]["rerank_attempted"]
        assert out["diagnostics"]["fusion"] == "k5-50-dense1"
        both = search(c, "商议").json()["hits"][0]
        assert both["dense_rank"] == both["keyword_rank"] == 1 and both["score"] == pytest.approx(
            2 / 6
        )
        with server.connect() as db:
            assert db.execute(
                "select count(*) from chunks where embedding is not null"
            ).fetchone() == (0,)
            assert db.execute(
                "select count(*) from local_embeddings where vector_dims(embedding)=2560"
            ).fetchone() == (2,)
            rows = db.execute(
                "select operation,token_source,estimated_cny,total_tokens from model_usage where provider='lmstudio' order by started_at"
            ).fetchall()
            assert (
                rows
                == [("embedding", "unknown", 0, None)]
                + [("query_embedding", "unknown", 0, None)] * 2
            )
        cloud_doc = send(c, [Upload("C.txt", "橘子价格".encode())], mode="cloud")[0]
        run_once(server.settings, lm)
        assert index_batch(server.settings, lm) == 1
        mixed = search(c, "苹果", allow_cloud=True, allow_rerank=True).json()
        assert mixed["diagnostics"]["dense_provider"] == "lmstudio"
        only = search(c, "橘子", allow_cloud=True, scope={"cloud_only": True}).json()
        assert only["diagnostics"]["dense_provider"] == "lmstudio"
        assert {h["document_id"] for h in only["hits"]} == {cloud_doc["document_id"]}


def test_cloud_embedding_options_cannot_change_runtime(monkeypatch):
    from backend.app.models import legacy_fixture, load_embedding, load_local_reranker

    old = {
        "EMBEDDING_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "EMBEDDING_API_KEY": "fake-key",
        "EMBEDDING_MODEL": "text-embedding-v4",
    }
    for key, value in old.items():
        monkeypatch.setenv(key, value)
    assert load_embedding().model == MODEL and load_embedding().dimensions == 2560
    assert load_embedding(old).local
    with pytest.raises(EmbeddingError, match="仅允许本机"):
        legacy_fixture(old).embed(["不可外发"], meter=object())
    for url in [
        "http://127.0.0.1:1234@remote.test/v1",
        "https://api.siliconflow.cn/v1",
        "http://127.0.0.1:99999/v1",
    ]:
        assert not load_local_reranker({"LOCAL_RERANK_BASE_URL": url}).configured


@pytest.mark.integration
def test_rerank_choice_and_chat_do_not_switch_embedding(monkeypatch):
    from backend.app import main
    from backend.app.models import load_local_reranker, load_reranker

    calls = []

    def rank(req):
        body = json.loads(req.content)
        calls.append(req.url.host)
        if req.url.host == "127.0.0.1":
            assert str(req.url) == "http://127.0.0.1:8082/v1/rerank"
            assert "authorization" not in req.headers
        else:
            assert req.url.host == "api.siliconflow.cn"
            assert "authorization" in req.headers
        return httpx.Response(
            200,
            json={
                "results": [
                    {"index": i, "relevance_score": i} for i in range(len(body["documents"]))
                ]
            },
        )

    def embed(req):
        calls.append("lmstudio")
        return answer(req)

    lm = local(embed)
    transport = httpx.MockTransport(rank)
    monkeypatch.setattr(
        main, "load_local_reranker", lambda _: load_local_reranker({}, transport=transport)
    )
    remote = load_reranker(
        {
            "RERANK_MODE": "cloud",
            "RERANK_API_KEY": "fake-rank",
            "RERANK_MODEL": "BAAI/bge-reranker-v2-m3",
            "RERANK_BASE_URL": "https://api.siliconflow.cn/v1",
        },
        transport=transport,
    )
    with live_server(embedding=lm, reranker=remote) as server, authenticated(server) as c:
        send(c, [Upload("a.txt", "项目将另行商议。".encode())], mode="cloud")
        run_once(server.settings, lm)
        assert index_batch(server.settings, lm) == 1
        search(c, allow_cloud=True).raise_for_status()
        assert calls == ["lmstudio"] * 2
        assert search(c, rerank_mode="cloud").json()["diagnostics"]["rerank_applied"]
        assert calls[-2:] == ["lmstudio", "api.siliconflow.cn"]
        send(c, [Upload("b.txt", "项目仍要商议。".encode())])
        run_once(server.settings, lm)
        assert index_batch(server.settings, lm) == 1
        mixed = search(c, allow_cloud=False, rerank_mode="cloud").json()
        assert mixed["diagnostics"]["rerank_applied"]
        assert calls[-2:] == ["lmstudio", "api.siliconflow.cn"]
        assert search(c, rerank_mode="local").json()["diagnostics"]["rerank_applied"]
        assert calls[-2:] == ["lmstudio", "127.0.0.1"]
        for allow in (False, True):
            q = c.post(
                "query",
                json={
                    "space_id": "team_a",
                    "question": "项目何时推迟？",
                    "allow_cloud": allow,
                    "rerank_mode": "local",
                },
            )
            q.raise_for_status()
            assert calls[-2:] == ["lmstudio", "127.0.0.1"]
        assert calls.count("api.siliconflow.cn") == 2
        assert search(c, rerank_mode="bad").status_code == 422
        assert search(c, embedding_provider="cloud").status_code == 422


@pytest.mark.integration
def test_local_failure_recovery_and_stale_profile():
    broken = False

    def dispatch(req):
        if broken:
            raise httpx.ConnectError("private")
        return answer(req)

    lm = local(dispatch)
    with live_server(embedding=lm) as server, authenticated(server) as c:
        send(c, [Upload("a.txt", "项目将另行商议。".encode())])
        run_once(server.settings, lm)
        assert index_batch(server.settings, lm) == 1
        broken = True
        out = search(c, "商议", allow_cloud=True).json()
        assert out["hits"] and out["mode"] == "keyword" and out["status"] == "degraded"
        assert out["diagnostics"]["reason"] == "embedding_unavailable"
        broken = False
        with server.connect() as conn:
            conn.execute("update local_embeddings set profile='stale'")
        assert search(c).json()["diagnostics"]["reason"] == "embedding_pending"
        assert index_batch(server.settings, lm) == 1
        assert search(c).json()["mode"] == "hybrid"
