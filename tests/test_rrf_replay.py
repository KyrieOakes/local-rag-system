"""离线选型的分母、排序和证据区间不能暗中改变。"""

import pytest

from backend.app.fusion import BASELINE, Policy
from evaluation.rrf_replay import coverage, group_ranks, load_candidates, matrix, pref, replay
from tests.office_source import save


def test_predeclared_grid_and_tie_breaks():
    grid = matrix()
    assert len(set(grid)) == 108
    assert BASELINE in grid and Policy(5, 50, "dense1") in grid

    def row(policy, recall=0.5, mrr=0.9, pool=1):
        return {"policy": vars(policy), "r5": recall, "mrr10": mrr, "r20": pool}

    assert max(grid, key=lambda p: pref(row(p))) == BASELINE
    assert pref(row(Policy(1, None, "pool"), 0.51, 0.1, 0.6)) > pref(row(BASELINE))
    assert pref(row(Policy(5, 50))) > pref(row(Policy(5, 50, "dense1")))


def test_one_group_counts_once_and_requires_full_matching_version_and_span():
    h = {"doc_id": "d", "version_id": "v", "start_char": 2, "end_char": 10}
    groups = [{"alternatives": [h, h]}, {"alternatives": [dict(h, version_id="w")]}]
    ranks = group_ranks(
        [dict(h, start_char=3), dict(h, end_char=9), dict(h, start_char=0), h], groups
    )
    assert ranks == [3, None]
    assert coverage(ranks, 2) == 0 and coverage(ranks, 5) == 0.5


def test_capture_must_match_full_order_and_visible_prefix(tmp_path):
    h = {"doc_id": "d", "version_id": "v", "start_char": 2, "end_char": 10}
    kw = [dict(h, start_char=i * 11, end_char=i * 11 + 10) for i in range(12)]
    data = {"keyword": kw, "dense": [kw[0]]}
    data["fused"] = replay(data, BASELINE, "")
    assert data["fused"] == kw
    data["fused"][-2:] = data["fused"][-2:][::-1]
    save(tmp_path / "dev-retrieval.top30.json", {"q": data})
    save(
        tmp_path / "dev-retrieval.observations.json",
        [{"id": "q", "status": "ok", "ranked": kw[:10]}],
    )
    with pytest.raises(ValueError, match="离线与实测排序不一致"):
        load_candidates(tmp_path, "dev", {"q": ""}, BASELINE)
    with pytest.raises(ValueError, match="漏题"):
        load_candidates(tmp_path, "dev", {"q": "", "extra": ""}, BASELINE)
