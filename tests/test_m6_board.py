"""离线对照页不能混用不同分母、不同基线或包含原始内容。"""

import pytest

from tests.office_source import save, sha


def test_arms_have_the_same_questions_and_actual_reference():
    from evaluation.m6_board import paired

    baseline = {"Q-1111111111111111": {"r5": 0.5, "doc5": 1.0, "mrr10": 0.25}}
    trial = {"Q-1111111111111111": {"r5": 1.0, "doc5": 1.0, "mrr10": 1.0, "body": "不要带出"}}
    assert paired(baseline, trial) == [["Q-1111111111111111", 0.5, 1.0, 0.25, 1.0]]
    with pytest.raises(ValueError):
        paired(baseline, {"Q-2222222222222222": {"r5": 1}})
    with pytest.raises(ValueError):
        paired({"真实提问": {}}, {"真实提问": {}})


def test_only_load_verified_evaluation_inputs(tmp_path):
    from evaluation.m6_board import locked_inputs

    path = tmp_path / "arm" / "metrics.json"
    path.parent.mkdir()
    save(path, {"r5": 0.5})
    lock = {"inputs": {"arm/metrics.json": sha(path)}}
    assert locked_inputs(lock, tmp_path) == [(path.parent, {"r5": 0.5})]
    path.write_text("{}")
    with pytest.raises(ValueError):
        locked_inputs(lock, tmp_path)
    with pytest.raises(ValueError):
        locked_inputs({"inputs": {"../metrics.json": "1"}}, tmp_path)
