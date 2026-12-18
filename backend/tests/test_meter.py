from decimal import Decimal
from uuid import uuid4

import httpx
import pytest

from backend.app.database import connect
from backend.testing import isolated_settings


def test_extract_stream_usage_and_cost():
    from backend.app.usage import Usage, price

    u = Usage("chat")
    u.observe({"choices": [{"delta": {"content": "不留存"}}]})
    u.observe(
        {
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 20,
                "prompt_tokens_details": {"cached_tokens": 40},
                "completion_tokens_details": {"reasoning_tokens": 7},
                "total_tokens": 120,
            }
        }
    )
    u.observe({"choices": []})
    assert (
        u.input_tokens,
        u.output_tokens,
        u.total_tokens,
        u.cached_tokens,
        u.reasoning_tokens,
    ) == (100, 20, 120, 40, 7)
    assert "不留存" not in repr(u)
    assert price("bailian", "qwen3.7-plus", "cn-beijing", u).estimated == Decimal("0.000296")
    assert price("bailian", "qwen3.7-plus", "unknown", u).estimated is None
    assert price("other", "qwen3.7-plus", "cn-beijing", u).estimated is None


def test_extract_compatible_embedding_and_rerank():
    from backend.app.usage import Usage, price

    u = Usage("embedding")
    u.observe({"usage": {"total_tokens": 22}})
    assert u.input_tokens == 22 and u.total_tokens == 22
    assert price("bailian", "text-embedding-v4", "cn-beijing", u).estimated == Decimal("0.000011")
    v = Usage("rerank")
    v.observe(
        {
            "meta": {
                "tokens": {"input_tokens": 150, "output_tokens": 10},
                "billed_units": {"input_tokens": 140},
            }
        }
    )
    assert v.total_tokens == 160 and v.input_tokens == 150
    assert price("siliconflow", "BAAI/bge-reranker-v2-m3", "cn", v).estimated == 0
    for invalid in [None, False, -1, 1.2, "NaN", 10**30]:
        missing = Usage("embedding")
        missing.observe({"usage": {"total_tokens": invalid}})
        assert missing.total_tokens is None
        assert price("bailian", "text-embedding-v4", "cn-beijing", missing).estimated is None


@pytest.mark.integration
def test_usage_precedes_io_and_survives_errors():
    from backend.app.usage import Meter

    with isolated_settings() as s:
        group = uuid4()
        meter = Meter(s, "u1", "team_a", "suite", "p1", market="cn-beijing", request_group=group)
        params = {
            "provider": "bailian",
            "model": "text-embedding-v4",
            "operation": "embedding",
            "item_count": 2,
        }
        with pytest.raises(httpx.ReadTimeout), meter.track(**params):
            with connect(s) as db:
                assert db.execute("select status from model_usage").fetchone() == ("pending",)
            raise httpx.ReadTimeout("私密错误不可落库")
        with meter.track(**params) as u:
            u.observe(
                {
                    "data": [{"embedding": [1, 2]}],
                    "usage": {"prompt_tokens": 22, "total_tokens": 22},
                }
            )
        with connect(s) as db:
            rows = db.execute(
                "select status,attempt,total_tokens,estimated_cny,actual_cny,error_code from model_usage order by started_at"
            ).fetchall()
            assert rows == [
                ("failed", 1, None, None, None, "timeout"),
                ("success", 2, 22, Decimal("0.000011"), None, None),
            ]
            assert "私密" not in repr(db.execute("select * from model_usage").fetchall())


@pytest.mark.integration
def test_http_ledger_counts_one_batch_and_one_retry_without_saving_text():
    from dataclasses import replace

    from backend.testing import live_server
    from backend.worker import run_once
    from tests.m1 import authenticated, fixture
    from tests.m2 import send, simulate

    mock = simulate()
    calls = []

    def respond(req):
        calls.append(1)
        reply = mock.respond(req).json()
        reply.update(usage={"prompt_tokens": 11, "total_tokens": 11})
        if len(calls) == 1:
            reply["data"] = reply["data"][:1]
        return httpx.Response(200, json=reply)

    model = replace(mock.client, _transport=httpx.MockTransport(respond))
    with live_server(embedding=model) as s, authenticated(s) as c:
        [item] = send(c, [fixture("A")], mode="cloud")
        run_once(s.settings, model)
        c.post(
            "documents/" + item["document_id"] + "/retry",
            json={"expected_version_id": item["version_id"], "expected_build_id": None},
        ).raise_for_status()
        run_once(s.settings, model)
        query = {"space_id": "team_a", "days": 0, "scope": "evaluation"}
        report = c.get("usage", params=query).raise_for_status().json()
        stats = report["summary"]
        assert stats["calls"] == 2 and stats["retries"] == 1
        assert stats["succeeded"] == stats["failed"] == 1
        assert stats["total_tokens"] == 22 and stats["estimated_cny"] == 0.000011
        assert stats["missing_tokens"] == 0 and stats["actual_cny"] is None
        assert c.get("usage", params={**query, "scope": "app"}).json()["summary"]["calls"] == 0
        assert b"simulated-only" not in c.get("usage/export", params=query).content
        with s.connect() as db:
            assert db.execute(
                "select item_count, status from model_usage order by attempt"
            ).fetchall() == [(2, "failed"), (2, "success")]


@pytest.mark.integration
def test_rerank_ledger_skips_unauthorized_and_keeps_explicit_zero():
    from backend.app.models import load_reranker
    from backend.app.usage import Meter

    def respond(req):
        return httpx.Response(
            200,
            json={
                "results": [{"index": 0, "relevance_score": 0.5}],
                "meta": {"tokens": {"input_tokens": 123, "output_tokens": 3}},
            },
        )

    model = load_reranker(
        {
            "RERANK_MODE": "cloud",
            "RERANK_MODEL": "BAAI/bge-reranker-v2-m3",
            "RERANK_BASE_URL": "https://api.siliconflow.cn/v1",
            "RERANK_API_KEY": "simulated-only",
        },
        transport=httpx.MockTransport(respond),
    )
    with isolated_settings() as s:
        meter = Meter(s, "u1", "team_a", "M2-test", "rerank", market="cn")
        candidates = [{"chunk_id": "test", "text": "虚构资料", "processing_mode": "cloud"}]
        assert not model.rerank("查询", candidates, 1, meter=meter).attempted
        assert model.rerank("查询", candidates, 1, meter=meter, allow_cloud=True).applied
        with connect(s) as db:
            assert db.execute(
                "select total_tokens,estimated_cny,actual_cny from model_usage"
            ).fetchall() == [(126, 0, None)]


def test_deepseek_flash_beijing_tariffs_and_cache():
    from datetime import datetime

    from backend.app.usage import Usage, price

    def quote(stamp):
        usage = Usage("judge_intent")
        usage.observe(
            {
                "usage": {
                    "prompt_tokens": 100,
                    "prompt_cache_hit_tokens": 25,
                    "completion_tokens": 10,
                }
            }
        )
        return price("deepseek", "deepseek-flash", "cn", usage, at=datetime.fromisoformat(stamp))

    assert quote("2026-12-17T01:00:00+00:00").estimated == Decimal("0.000231")
    for stamp in (
        "2026-12-17T12:00",
        "2026-12-17T18:00",
        "2026-12-19T10:00",
        "2026-10-01T10:00",
        "2027-02-08T15:00",
    ):
        assert quote(stamp + "+08:00").estimated == Decimal("0.0001155")
    assert quote("2026-12-17T14:00:00+08:00").input == 2
    assert quote("2028-04-03T10:00:00+08:00").estimated is None
