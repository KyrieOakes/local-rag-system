"""分层导航只能重排已核验原文，不能扩大候选或把摘要作为引用。"""

from copy import deepcopy

import pytest


def hits():
    return [
        {
            "build_id": "v",
            "heading_path": ["甲"],
            "body": "排期更新",
            "dense_rank": 1,
            "start_char": 0,
        },
        {
            "build_id": "w",
            "heading_path": ["甲"],
            "body": "北区计划",
            "dense_rank": 2,
            "start_char": 0,
        },
        {
            "build_id": "v",
            "heading_path": ["乙"],
            "body": "接口返回码",
            "dense_rank": None,
            "start_char": 10,
        },
        {"build_id": "x", "heading_path": [], "body": "接口变更", "dense_rank": 3, "start_char": 0},
    ]


def test_parents_are_versioned_and_expanded_once():
    from evaluation.m6_navigation import parents

    rows = hits()
    assert [i for i, _ in parents(rows, "document")] == [0, 1, 3]
    assert [i for i, _ in parents(rows, "section")] == [0, 1, 2]
    assert "北区" not in parents(rows, "document")[0][1]
    assert "返回码" not in parents(rows, "section")[0][1]
    with pytest.raises(ValueError):
        parents(rows, "global")


def test_navigation_preserves_original_hits_and_no_match_order():
    from evaluation.m6_navigation import navigate

    rows = hits()
    prior = deepcopy(rows)
    assert navigate([], "编号", sections=True) == []
    assert navigate(rows, "无人机", sections=True) == rows
    assert navigate(rows, "返回码", sections=False) == rows
    order = navigate(rows, "返回码", sections=True)
    assert order[:2] == [rows[0], rows[2]]
    assert sorted(map(id, rows)) == sorted(map(id, order))
    assert rows == prior


def test_reapply_first_guard_after_navigation():
    from evaluation.m6_navigation import navigate

    rows = [
        {
            "build_id": str(i),
            "heading_path": ["一"],
            "body": "降温通知",
            "dense_rank": None,
            "keyword_rank": i + 1,
            "start_char": 0,
        }
        for i in range(10)
    ]
    rows[4].update(body="安全指引", dense_rank=1)
    ranked = navigate(rows, "降温通知", sections=True)
    assert ranked[4] is rows[4]
