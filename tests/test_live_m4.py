"""真实入口的联网限制、成本上限和账本隔离。所有测试均使用模拟传输。"""

import json
from dataclasses import replace
from uuid import uuid4

import pytest

from backend.app.config import Settings
from backend.app.usage import Meter
from tests import live_m4 as live
from tests.m3 import simulated_embedding
from tests.m4_replay import Replay


def test_manual_cli_requires_full_confirmation_before_loading_settings(monkeypatch):
    from backend.app import chat, models

    monkeypatch.setattr(models, "load_embedding", lambda: pytest.fail("未确认时不能载入云配置"))
    monkeypatch.setattr(chat, "load_chat", lambda: pytest.fail("未确认时不能载入云配置"))
    for args in (
        [],
        ["--confirm-bailian"],
        ["--confirm"],
        ["--confirm-bailian", "--input", "other"],
    ):
        with pytest.raises(SystemExit) as exc:
            live.main(args)
        assert exc.value.code == 2


def test_scope_requires_frozen_inputs_before_sending(monkeypatch):
    data = live._fixtures()
    assert set(data) == set("ABDG")
    monkeypatch.setitem(live.DIGESTS, "D", "modified")
    with pytest.raises(ValueError, match="冻结"):
        live._fixtures()


def test_rejects_live_without_confirmation_mock_in_dev_and_wrong_model(tmp_path):
    emb = simulated_embedding()
    replay = Replay()
    chat = replay.client()
    dev = Settings(tmp_path, 15433, "simulation-only")
    test = replace(dev, schema="test_" + uuid4().hex)
    with pytest.raises(ValueError, match="确认"):
        live.collect(tmp_path / "bad", emb, chat, dev, "x")
    with pytest.raises(ValueError, match="模拟"):
        live.collect(tmp_path / "bad", emb, chat, dev, "x", confirm_bailian=True)
    with pytest.raises(ValueError):
        live.collect(tmp_path / "bad", replace(emb, _transport=None), chat, test, "x")
    replay.config["LLM_1_MODEL"] = "other-model"
    with pytest.raises(ValueError):
        live.collect(tmp_path / "bad", emb, replay.client(), test, "x")
    assert not replay.calls and not (tmp_path / "bad").exists()


def test_meter_requires_single_owner_and_bounded_model_attempts(tmp_path):
    local = Settings(tmp_path, 15433, "simulation-only", "test_" + uuid4().hex, "M4-test")
    ledger = replace(local, schema="test_" + uuid4().hex)
    meter = Meter(local, "u1", "team_a", local.run_id, "mock", scope="evaluation", trace_id=uuid4())
    budget = live._Budget(local, ledger, live._fixtures())
    for changes in (
        {"user_id": "u2"},
        {"space_id": "team_x"},
        {"scope": "app"},
        {"settings": ledger},
        {"run_id": "other"},
        {"trace_id": None},
    ):
        with pytest.raises(ValueError):
            budget.reserve(replace(meter, **changes), "query.plan")
    for operation, limit in live.LIMITS.items():
        for _ in range(limit):
            entered = budget.reserve(
                replace(meter, request_group=uuid4(), trace_id=uuid4()), operation
            )
            assert (
                entered.settings == ledger
                and not entered.build_ids
                and entered.scope == "evaluation"
            )
    assert sum(live.LIMITS.values()) <= 10
    with pytest.raises(ValueError):
        budget.reserve(replace(meter, request_group=uuid4(), trace_id=uuid4()), "query.plan")


def test_wrapper_blocks_non_fixture_question_content_and_model(tmp_path):
    local = Settings(tmp_path, 15433, "simulation-only", "test_" + uuid4().hex, "M4-test")
    ledger = replace(local, schema="test_" + uuid4().hex)
    budget = live._Budget(local, ledger, live._fixtures())
    meter = Meter(local, "u1", "team_a", local.run_id, "mock", scope="evaluation", trace_id=uuid4())
    replay = Replay()
    chat = live._Restricted(replay.client(), budget)
    embedding = live._Restricted(simulated_embedding(), budget)
    args = {"meter": meter, "model_id": "1", "cancelled": lambda: False}
    with pytest.raises(ValueError):
        chat.plan("题目以外的输入", **args)
    with pytest.raises(ValueError):
        chat.plan(live.TOPIC, **{**args, "model_id": "6"})
    with pytest.raises(ValueError):
        list(
            chat.generate(
                live.TOPIC, [{"id": "s1", "quote": "文件集外的句子"}], operation="topic", **args
            )
        )
    with pytest.raises(ValueError):
        embedding.embed(["文件集外的句子"], meter=meter)
    with pytest.raises(ValueError):
        embedding.embed(["题目以外的输入"], meter=replace(meter, query_embedding=True))
    assert not replay.calls


@pytest.mark.integration
def test_manual_report_with_mock_transport_only(tmp_path):
    from backend.testing import isolated_settings

    replay = Replay()
    folder = tmp_path / "round"
    with isolated_settings() as ledger:
        result = live.collect(folder, simulated_embedding(), replay.client(), ledger, "M4-mock")
        rows = live._usage(ledger, "M4-mock")
        with pytest.raises(ValueError, match="标签"):
            live.collect(
                tmp_path / "repeat", simulated_embedding(), replay.client(), ledger, "M4-mock"
            )
    assert result["passed"] and not result["live"]
    assert 6 <= len(rows) <= 10
    assert {r["operation"] for r in rows} == set(live.LIMITS)
    assert all(r["trace_id"] for r in rows if r["operation"] != "embedding")
    assert all(r["actual_cny"] is None for r in rows)
    assert all(r["total_tokens"] is None for r in rows if r["operation"] == "embedding")
    assert len(replay.calls) == 5
    saved = json.loads((folder / "answers.json").read_text())
    assert saved["results"]["overview"]["events"][-1]["event"] == "done"
    assert saved["results"]["summary"]["source_ids"] == ["A", "B"]
    assert saved["results"]["topic"]["source_ids"] == ["G"]
    assert all(r["audit_passed"] for r in saved["results"].values())
    assert all(r["model_supported"] for r in saved["results"].values())
    assert saved["chunks"] == sum(r["item_count"] for r in rows if r["operation"] == "embedding")
    assert "模拟" in (folder / "summary.md").read_text()
    assert "未提供" in (folder / "summary.md").read_text()
    assert not replay.exposed("".join(f.read_text() for f in folder.iterdir()))


@pytest.mark.integration
def test_unsupported_proposals_cannot_pass_as_real_model_answers(monkeypatch, tmp_path):
    from backend.testing import isolated_settings
    from tests import m4_replay

    def untrusted(payload):
        fake = {"text": "未经证实的答案不可保存", "source_ids": [payload["evidence"][0]["id"]]}
        return [json.dumps(fake) + "\n"]

    monkeypatch.setattr(m4_replay, "_completion", untrusted)
    folder = tmp_path / "unsupported"
    with isolated_settings() as ledger:
        result = live.collect(
            folder, simulated_embedding(), Replay().client(), ledger, "M4-unsupported"
        )
    assert not result["passed"]
    assert result["results"]["topic"]["audit_passed"]
    assert not result["results"]["topic"]["model_supported"]
    assert "未经证实的答案不可保存" not in "".join(f.read_text() for f in folder.iterdir())
