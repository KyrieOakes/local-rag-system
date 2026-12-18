"""M5.6 先复现双路尾部挤掉单路第一，再检验补位、去重与分流。"""

from backend.app.fusion import BASELINE, Policy, fuse


def hit(n, start=0):
    return {
        "build_id": n,
        "version_id": n,
        "ordinal": start,
        "start_char": start,
        "end_char": start + 100,
    }


def order(rows):
    return [h["build_id"] for h in rows]


def test_tail_pair_beats_solo_first_only_with_large_k():
    kw = [hit(i) for i in range(30)]
    vec = [hit(i + 31) for i in range(29)] + [hit(29)]
    assert order(fuse(kw, vec, BASELINE))[0] == 29
    assert order(fuse(kw, vec, Policy(5, 50)))[:2] == [0, 31]
    assert order(fuse(kw, vec, Policy(5, 30)))[0] == 31
    assert order(fuse(kw, [])) == list(range(30))
    assert order(fuse([], vec)) == order(vec)
    assert fuse([], []) == []
    assert "score" not in vec[0]


def test_guard_only_moves_missing_candidates_to_budget_boundary():
    kw = [hit(i) for i in range(30)]
    vec = [hit(99), hit(98), hit(97), *kw[2:29]]
    base = order(fuse(kw, vec))
    for mode, limit, keep in [("dense1", 5, [99]), ("pool", 20, [99, 98, 97, 0, 1])]:
        after = order(fuse(kw, vec, Policy(60, 50, mode)))
        assert set(keep) <= set(after[:limit])
        assert after[: limit - len(keep)] == base[: limit - len(keep)]
        assert sorted(after) == sorted(base)
        assert [n for n in after if n not in keep] == [n for n in base if n not in keep]
        assert order(fuse(kw[:2], kw[:2], Policy(60, 50, mode))) == [0, 1]


def test_guard_never_resurrects_suppressed_span_or_duplicate():
    kw = [hit(i) for i in range(8)]
    vec = [hit(0, 1), *kw, hit(0)]
    for mode in ("off", "pool", "dense1"):
        result = fuse(kw, vec, Policy(60, 50, mode))
        assert order(result) == list(range(8))
        assert result[0]["ordinal"] == 0 and result[0]["dense_rank"] == 2


def test_dynamic_weights_use_only_query_and_fixed_priority():
    p = Policy(5, None)
    for query, weight in [
        ("印象中 API-204 对比", 75),
        ("“年度规划”", 75),
        ("好像变更过", 10),
        ("对比上周", 40),
        ("进展", 30),
    ]:
        assert p.route(query)[1] == weight
        assert order(fuse([hit(1)], [hit(2)], p, query))[0] == (1 if weight > 50 else 2)
