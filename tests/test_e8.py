"""E8 测量口径与隔离护栏。离线测试不启动 HTTP 或数据库。"""

from types import SimpleNamespace

import pytest

from tests.run_e8 import CASES, audit_calls, configure_slots, percentile, summarize


def test_e8_uses_nearest_rank_and_counts_errors_separately():
    assert percentile(list(range(20, 0, -1)), 95) == 19
    assert percentile([4, 1, 2], 50) == 2 and percentile([], 95) is None
    rows = [
        {
            "queries": [{"ms": 50, "ok": True}, {"ms": 200, "ok": False}],
            "online_ms": 250,
            "total_ms": 450,
            "wait_ms": {"online": [30, 80], "summary": [190], "query_embedding": []},
            "background_ms": {"summary": 400},
            "errors": {"http_429": 1},
            "duplicates": 0,
        }
    ]
    metrics = summarize(rows)
    assert metrics["completed"] == 1 and metrics["attempted"] == 2
    assert metrics["p95_ms"] == 200 and metrics["success_p95_ms"] == 50
    assert metrics["queries_per_second"] == 4
    assert metrics["errors"] == {"http_429": 1}
    assert metrics["summary_wait_p95_ms"] == 190 and metrics["online_wait_p95_ms"] == 80


def test_e8_repeated_calls_are_not_hidden_by_successful_responses():
    good = [
        ("trace", op, "success", None, 1)
        for op in ("judge_intent", "judge_evidence", "query_embedding")
    ]
    audit = audit_calls(good + [("summary", "reading.summary", "success", None, 1)], 1, 1)
    assert audit["valid"] and not audit["duplicates"]
    assert not audit_calls(good[:-1], 1, 0)["valid"]
    duplicate = audit_calls(good + good[:1], 1, 0)
    assert not duplicate["valid"] and duplicate["duplicates"] == 1
    error = audit_calls([("trace", "judge_intent", "failed", "timeout", 1)], 1, 0)
    assert error["errors"] == {"timeout": 1} and not error["valid"]
    assert not audit_calls([("other", *good[0][1:]), *good[1:]], 1, 0)["valid"]


def test_e8_scenarios_pair_reserve_and_concurrency_and_guard_database():
    with pytest.raises(ValueError):
        configure_slots(SimpleNamespace(settings=SimpleNamespace(schema="app")), False)
    assert {c.clients for c in CASES if not c.jobs} == {1, 2, 4}
    for load in ({"summary"}, {"upload", "embedding", "summary"}):
        pair = [c for c in CASES if c.jobs == load]
        assert {c.reserve for c in pair} == {True, False}
        assert {c.clients for c in pair} == {2}
