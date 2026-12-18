"""E6 试验不允许候选漂移、越界、暗中降级和未对账请求。"""

import pytest


def test_rerank_only_permutes_top20_and_fallback_keeps_order():
    from tests.m6_collect import validate_pair

    rows = [{"doc_id": str(i)} for i in range(28)]
    validate_pair(rows, rows[10:20], applied=True)
    validate_pair(rows, rows[:10], applied=False)
    validate_pair([], [], applied=False)
    for bad in (rows[11:21], rows[:8], rows[1:10] + rows[1:2]):
        with pytest.raises(ValueError):
            validate_pair(rows, bad, applied=True)
    with pytest.raises(ValueError):
        validate_pair(rows, rows[1:11], applied=False)


def test_same_branch_is_required_and_no_billing_without_attempt():
    from tests.m6_collect import validate_events

    def event(operation, provider, model, n):
        return {
            "operation": operation,
            "provider": provider,
            "model": model,
            "item_count": n,
            "status": "success",
            "estimated_cny": 0,
            "actual_cny": None,
            "run_id": "M6-e6",
        }

    embed = event("query_embedding", "lmstudio", "text-embedding-qwen3-embedding-4b", 1)
    rank = event("rerank", "local_rerank", "BAAI/bge-reranker-v2-m3", 20)
    validate_events([], 0, False, "M6-e6")
    validate_events([embed, rank], 25, True, "M6-e6")
    validate_events([embed, dict(rank, status="failed")], 25, False, "M6-e6")
    for events in (
        [embed],
        [embed, rank, rank],
        [embed, dict(rank, provider="siliconflow")],
        [embed, dict(rank, item_count=19)],
        [embed, dict(rank, status="failed")],
    ):
        with pytest.raises(ValueError):
            validate_events(events, 25, True, "M6-e6")
