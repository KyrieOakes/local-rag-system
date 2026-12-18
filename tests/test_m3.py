"""阶段 3 真实 HTTP 与数据库回归。仅使用本地模拟向量和精排。"""

import json
from dataclasses import replace

import pytest

from backend.app.config import Settings
from backend.testing import isolated_settings, live_server
from tests.m1 import MANIFEST


def test_reject_existing_nonisolated_settings(tmp_path):
    dev = Settings(tmp_path, 15433, "not-a-password")
    for config in (dev, replace(dev, schema="test_" + "1" * 32)):
        with pytest.raises(ValueError, match="隔离"), live_server(settings=config):
            pytest.fail("非隔离环境不应启动服务")


@pytest.mark.integration
@pytest.mark.parametrize("case", [c["id"] for c in MANIFEST["cases"] if c["phase"] == 3])
def test_business(case):
    from tests.m3 import observe_case

    actual, audit = observe_case(case)
    assert json.loads(json.dumps(audit)) == audit
    assert actual == next(c["expect"] for c in MANIFEST["cases"] if c["id"] == case)


@pytest.mark.integration
def test_e2_live_routes_and_summary():
    from evaluation import e2

    with isolated_settings() as initial:
        settings = replace(initial, run_id="test-m3")
        result = e2.run(settings=settings)
        with live_server(settings=settings) as server, server.connect() as conn:
            assert (
                conn.execute("SELECT count(DISTINCT document_id) FROM published_chunks").fetchone()[
                    0
                ]
                == 5
            )
        with pytest.raises(ValueError, match="空"):
            e2.run(settings=settings)
    assert result["dataset"]["documents"] == 5 and result["dataset"]["questions"] == 20
    assert len(result["scores"]) == 20
    assert result["transport"] == "mock"
    assert result["queries"] == 20
    assert sum(result["mock_batches"]["index"]) == result["index"]["chunks"]
    assert result["mock_batches"]["search"] == [1] * 20
    for route in ("keyword", "dense", "fused"):
        metrics = result["routes"][route]
        assert metrics["questions"] == 20
        assert metrics["p95_ms"] >= 0
        assert 0 <= metrics["document_exact_at_5"] <= 1
        assert metrics["recall_at_5"] == pytest.approx(
            sum(row[route]["recall_at_5"] for row in result["scores"].values()) / 20
        )
        assert sum(row["questions"] for row in metrics["categories"].values()) == 20
    encoded = json.dumps(result, ensure_ascii=False)
    assert "API-204" not in encoded and "Bearer " not in encoded
    assert "Recall@5" in e2.summary(json.loads(encoded))


def test_e2_requires_caller_owned_isolation_before_real_calls():
    from evaluation import e2

    with pytest.raises(ValueError, match="隔离"):
        e2.run(client=object())


@pytest.mark.integration
def test_e2_keeps_only_evaluation_usage_after_isolated_data_is_destroyed(tmp_path):
    from backend.app.database import connect
    from tests import live_m3
    from tests.m3 import simulated_embedding

    with isolated_settings() as ledger:
        out = tmp_path / "probe"
        live_m3.collect(out, simulated_embedding(), ledger, "test-evaluation")
        with connect(ledger) as conn:
            assert conn.execute("SELECT count(*) FROM documents").fetchone() == (0,)
            rows = conn.execute("""
                SELECT scope,operation,sum(item_count) FROM model_usage
                WHERE run_id='test-evaluation' AND status='success' AND cardinality(build_ids)=0
                GROUP BY scope,operation ORDER BY operation
            """).fetchall()
        assert rows == [("evaluation", "embedding", 33), ("evaluation", "query_embedding", 20)]
        saved = json.loads((out / "usage.json").read_text())
        assert all(r["total_tokens"] is None and r["estimated_cny"] is None for r in saved)
        assert "未提供" in (out / "summary.md").read_text()
        with pytest.raises(FileExistsError):
            live_m3.collect(out, simulated_embedding(), ledger, "other-run")


@pytest.mark.integration
def test_reject_changed_storage_and_expired_isolated_context(tmp_path):
    with (
        isolated_settings() as settings,
        pytest.raises(ValueError, match="隔离"),
        live_server(settings=replace(settings, files=tmp_path)),
    ):
        pytest.fail("不能把隔离环境指向其他目录")
    with pytest.raises(ValueError, match="隔离"), live_server(settings=settings):
        pytest.fail("已回收的环境不能再次使用")


def test_e2_blocks_changed_corpus_before_opening_service(monkeypatch):
    from evaluation import e2

    monkeypatch.setattr(e2, "FROZEN_SHA256", "out-of-date")
    monkeypatch.setattr(e2, "live_server", lambda **kwargs: pytest.fail("冻结集变化时不可启动回放"))
    with pytest.raises(ValueError, match="原件"):
        e2.run()


def test_e2_metrics_require_complete_evidence_and_exact_document_set():
    from evaluation import e2

    gold = [("a", 3, 5), ("a", 8, 10)]
    first = e2._score([("a", 2, 4), ("a", 3, 5), ("a", 3, 5)], gold, 1.0)
    assert first["recall_at_5"] == 0.5 and first["mrr_at_10"] == 0.5
    assert first["document_exact_at_5"] is True
    second = e2._score([("a", 3, 10), ("b", 2, 4)], gold, 2.0)
    assert second["recall_at_5"] == 1 and not second["document_exact_at_5"]
    rows = [e2._score([], gold, t) for t in range(1, 21)]
    stats = e2._stats(rows)
    assert stats["p50_ms"] == 10.5 and stats["p95_ms"] == 19 and stats["empty"] == 20


def test_failed_cumulative_gate_keeps_redacted_report(monkeypatch, tmp_path):
    from tests import run_m2, run_m3

    def fail(out):
        raise RuntimeError("not-for-report")

    monkeypatch.setattr(run_m2, "collect", fail)
    assert run_m3.collect(tmp_path) != 0
    summary = (tmp_path / "summary.md").read_text()
    assert "未通过" in summary and "not-for-report" not in summary
    assert json.loads((tmp_path / "diagnostics.json").read_text())["errors"]


def test_e2_frozen_groups_and_small_sample_p95():
    from evaluation import e2

    _, _, questions, _ = e2._dataset()
    sample = [("demo", 1, 4)]
    scores = {
        q["id"]: {"category": q["category"], **{r: e2._score(sample, sample, i) for r in e2.ROUTES}}
        for i, q in enumerate(questions, 1)
    }
    for data in e2._aggregate(scores).values():
        observed = {k: row["questions"] for k, row in data["categories"].items()}
        assert observed == {"编号": 3, "多文档": 4, "长文": 6, "同义改写": 3, "限制条件": 4}
        for group, row in data["categories"].items():
            assert row["p95_ms"] == max(
                i for i, q in enumerate(questions, 1) if q["category"] == group
            )


def test_mock_vectors_are_stable_and_independent_of_batch_order():
    from tests.m3 import simulated_embedding

    batches = []
    client = simulated_embedding(batches)
    first = client.embed(["玉树", "木棉"])
    later = client.embed(["木棉", "玉树"])
    assert first.vectors[0] != first.vectors[1]
    assert first.vectors == list(reversed(later.vectors))
    assert batches == [2, 2]
