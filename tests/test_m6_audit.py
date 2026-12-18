"""检索和问答使用不同输入与候选，不能把检索前二十误当成问答实际阅读。"""

import pytest


def span(index):
    return {
        "doc_id": "doc",
        "version_id": "v",
        "start_char": index * 10,
        "end_char": index * 10 + 8,
    }


def test_measured_query_pool_and_final_citations_are_separate():
    from evaluation.m6_audit import evidence_paths

    groups = [{"alternatives": [span(i)]} for i in [0, 5, 24, 44]]
    record = {
        "keyword": [span(0), span(5)],
        "dense": [span(24)],
        "fused": [span(i) for i in range(30)],
    }
    answer = {"topic_pools": [[span(0), span(24)]], "citations": [span(0), span(100)]}
    paths = evidence_paths(groups, record, answer)
    assert [p["loss"] for p in paths] == ["top5", "rank6_20", "after20", "absent"]
    assert [p["topic_rank"] for p in paths] == [1, None, 2, None]
    assert [p["cited"] for p in paths] == [True, False, False, False]
    assert evidence_paths(groups, record, None)[0]["cited"] is None
    assert evidence_paths(groups, record, {"topic_pools": [], "citations": []})[0]["topic"] is False
    with pytest.raises(ValueError):
        evidence_paths(
            groups, record, {"topic_pools": [[span(i) for i in range(21)]], "citations": []}
        )


def test_stage_pair_does_not_relabel_partial_or_wrong_runs():
    from evaluation.m6_audit import verify_environment
    from tests.office_source import CLOCK, DIGEST

    base = {
        "version": "office-v1",
        "suite": "all",
        "clock": CLOCK,
        "mode": "local",
        "stage": "M5.6",
        "dataset_sha256": DIGEST,
        "timezone": "Asia/Shanghai",
    }
    current = dict(base, stage="M6")
    verify_environment(base, current)
    for change in (
        {"suite": "dev"},
        {"stage": "M5.6"},
        {"mode": "simulation"},
        {"clock": "yesterday"},
        {"dataset_sha256": "altered"},
    ):
        with pytest.raises(ValueError):
            verify_environment(base, {**current, **change})


def test_lock_must_predate_all_and_bind_real_capture(tmp_path):
    from evaluation.m6_audit import DEFAULTS, verify_lock
    from tests.office_source import DIGEST, save, sha

    source = {"source_sha256": "code"}
    env = {
        "created_at": "2026-12-17T12:01:00+08:00",
        "adapters": {"collector": "same"},
        "retrieval": {"limit": 10, "allow_cloud": False, "allow_rerank": False},
        "answer": {"allow_cloud": False, "stream": False, "feedback": False},
    }
    save(tmp_path / "source.json", source)
    captured = tmp_path / "dev-retrieval.top30.json"
    save(captured, {})
    lock = {
        "created_at": "2026-12-17T12:00:00+08:00",
        "dataset_sha256": DIGEST,
        "defaults": DEFAULTS,
        "adapters": env["adapters"],
        "dev_top30_sha256": sha(captured),
        **source,
    }
    verify_lock(lock, tmp_path, env)
    for wrong in (
        {"defaults": dict(DEFAULTS, rerank="local")},
        {"created_at": env["created_at"]},
        {"source_sha256": "other"},
        {"adapters": {}},
        {"dev_top30_sha256": "other"},
        {"dataset_sha256": "other"},
    ):
        with pytest.raises(ValueError):
            verify_lock({**lock, **wrong}, tmp_path, env)
    with pytest.raises(ValueError):
        verify_lock(lock, tmp_path, {**env, "answer": {"allow_cloud": True}})


def test_development_losses_keep_separate_arms_and_recheck_actual_rank():
    from evaluation.m6_audit import loss_cases

    arms = {
        "document": {"rows": [["a", 1, 0, 1, 0], ["b", 0, 1, 0, 1]]},
        "rerank": {"rows": [["a", 1, 0.5, 1, 1], ["b", 0, 0, 0, 0]]},
    }
    paths = {"a": [{"fused": 1}, {"fused": 5}], "b": [{"fused": 6}]}
    cases = loss_cases(arms, paths)
    assert cases == {"a": {"default": 1, "losses": {"document": 0, "rerank": 0.5}}}
    paths["a"][1]["fused"] = 6
    with pytest.raises(ValueError, match="正式"):
        loss_cases(arms, paths)
