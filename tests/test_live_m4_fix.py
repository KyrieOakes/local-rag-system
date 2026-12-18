"""保持受限规划偏差，检查回放预算不超额、模型提取独立于最终原文补齐。"""

import pytest

from backend.testing import isolated_settings
from tests.live_m4_fix import collect
from tests.m3 import simulated_embedding
from tests.m4_replay import Replay


@pytest.mark.integration
def test_four_call_targeted_replay(tmp_path):
    replay = Replay()
    with isolated_settings() as ledger:
        report = collect(
            tmp_path / "fix", simulated_embedding(), replay.client(), ledger, "fix-mock"
        )
    assert report["passed"]
    assert report["topic"]["source_ids"] == ["G"] and report["summary"]["source_ids"] == ["B"]
    assert report["topic"]["operation"] == "topic"
    assert report["replayed_suggestion"] == "compare"
    assert len(replay.calls) == 2
    assert not replay.exposed(str(report))


@pytest.mark.integration
def test_incomplete_summary_is_not_model_success(tmp_path, monkeypatch):
    from tests import m4_replay

    original = m4_replay._completion

    def incomplete(payload):
        if payload["operation"] == "summary":
            return ['{"text":"搜索页已经增加项目筛选。","source_ids":["s1"]}\n']
        return original(payload)

    monkeypatch.setattr(m4_replay, "_completion", incomplete)
    with isolated_settings() as ledger:
        report = collect(
            tmp_path / "fix", simulated_embedding(), Replay().client(), ledger, "fix-mock"
        )
    assert not report["passed"] and report["summary"]["audit_passed"]
    assert not report["summary"]["model_supported"]
