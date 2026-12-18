"""本地精排服务离线契约。测试期间不读取真实权重。"""

import pytest
from fastapi.testclient import TestClient

from local_rerank import server

BODY = {"model": server.MODEL, "query": "供应商是谁", "documents": ["虚构一", "虚构二"], "top_n": 2}


@pytest.fixture()
def client():
    with TestClient(server.app, base_url="http://127.0.0.1:8082", client=("127.0.0.1", 51000)) as c:
        yield c


def test_loopback_rank_never_returns_content(monkeypatch, client):
    monkeypatch.setattr(server.engine, "score", lambda q, d: ([0.2, 0.95], 22))
    result = client.post("/v1/rerank", json=BODY).raise_for_status()
    assert result.json()["usage"]["total_tokens"] == 22
    assert [r["index"] for r in result.json()["results"]] == [0, 1]
    assert "虚构" not in result.text


def test_local_rerank_rejects_foreign_origin_unknown_models_and_oversize(monkeypatch, client):
    monkeypatch.setattr(server.engine, "score", lambda *_: pytest.fail("不应推理"))
    assert (
        client.post("/v1/rerank", json=BODY, headers={"Origin": "http://example.org"}).status_code
        == 403
    )
    assert client.post("/v1/rerank", json=BODY, headers={"Host": "example.org"}).status_code == 400
    for fields in (
        {"return_documents": True},
        {"model": "outside"},
        {"top_n": 1},
        {"documents": []},
        {"query": "a" * 8193},
    ):
        assert client.post("/v1/rerank", json=BODY | fields).status_code == 422


def test_missing_local_model_does_not_start_download(monkeypatch, client):
    monkeypatch.setattr(server, "valid", lambda _: False)
    assert client.post("/v1/rerank", json=BODY).status_code == 503
