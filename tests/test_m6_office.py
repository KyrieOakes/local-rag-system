"""阶段切换必须真的建本机索引、计量和计分。这里只用合成数据。"""

import sys
from types import SimpleNamespace

import pytest

from tests import office_collect, office_report, run_m5
from tests.office_source import ROOT


def test_hybrid_preserves_isolated_build_and_usage_tag(monkeypatch, tmp_path):
    import backend.testing

    settings = SimpleNamespace(text_profile="structure-300-10-v1", run_id="M6-chunks-300-10")

    class Probe(Exception):
        pass

    def inspect(**options):
        assert options.get("settings") is settings
        assert options["embedding"].local and callable(options["search_observer"])
        raise Probe

    monkeypatch.setattr(backend.testing, "live_server", inspect)
    snap = SimpleNamespace(key="dev", documents=[])
    with pytest.raises(Probe):
        office_collect.collect(snap, tmp_path, ["retrieval"], True, settings=settings)


def test_m61_passes_only_expected_bailian_configuration(monkeypatch, tmp_path):
    import backend.testing
    from backend.app import chat
    from tests.office_judge import CloudBudget, config_for
    from tests.office_source import save

    client = chat.load_chat(
        {
            "LLM_2_MODEL": "qwen3.7-plus",
            "LLM_2_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "LLM_2_API_KEY": "simulated",
            "LLM_2_DISPLAY_NAME": "千问",
            "LLM_DEFAULT_ID": "2",
        }
    )
    cfg = config_for(client)
    assert cfg["model_id"] == "2" and "simulated" not in str(cfg)
    monkeypatch.setattr(chat, "load_chat", lambda: client)
    save(tmp_path / "environment.json", {"answer": cfg, "stop_after_cny": "1"})

    class Probe(Exception):
        pass

    def inspect(**options):
        assert options["chat"] is client and options["planner_mode"] == "semantic"
        assert options["embedding"].local
        assert callable(options["query_observer"]) and "reranker" not in options
        raise Probe

    monkeypatch.setattr(backend.testing, "live_server", inspect)
    snap = SimpleNamespace(key="dev", documents=[])
    with pytest.raises(Probe):
        office_collect.collect(
            snap, tmp_path, ["answer"], True, judge=True, budget=CloudBudget("1")
        )
    with pytest.raises(ValueError, match="配置"):
        office_collect.collect(
            snap, tmp_path, ["answer"], True, judge=True, budget=CloudBudget("2")
        )


def test_partial_measurements_are_archived_before_cleanup(monkeypatch, tmp_path):
    from tests.office_judge import CloudBudget
    from tests.office_source import read

    monkeypatch.setattr(
        office_collect, "ledger", lambda server, offset: [{"operation": "judge_intent"}]
    )
    row = {"id": "q", "status": "failed"}
    with (
        pytest.raises(KeyboardInterrupt),
        office_collect.preserve_answers(None, tmp_path, "dev", [row], {}, CloudBudget()),
    ):
        raise KeyboardInterrupt
    assert read(tmp_path / "dev.interrupted.json")[0]["operation"] == "judge_intent"
    assert read(tmp_path / "dev-answer.interrupted.json")["observations"] == [row]


@pytest.mark.parametrize("stage", ["M5", "M5.5", "M5.6", "M6", "M6.1"])
def test_collection_dispatch(monkeypatch, tmp_path, stage):
    from backend.app import search
    from backend.app.fusion import BASELINE

    policy = search.POLICY
    monkeypatch.setattr(search, "POLICY", policy)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "collect",
            "--output",
            str(tmp_path),
            "--stage",
            stage,
            "--suite",
            "dev",
            "--source",
            str(ROOT),
        ],
    )
    runs = []
    hooks = []
    monkeypatch.setattr(sys, "addaudithook", hooks.append)
    monkeypatch.setattr(office_collect, "load_snapshot", lambda split: split)
    monkeypatch.setattr(office_collect, "collect", lambda *args, **kw: runs.append((args, kw)))
    office_collect.main()
    if stage == "M6.1":
        assert not hooks
        assert runs[0][1].pop("budget").spent == 0
    else:
        assert hooks == [office_collect._local_only]
    assert runs == [
        (("dev", tmp_path, ["retrieval", "answer"], stage != "M5"), {"judge": stage == "M6.1"})
    ]
    assert search.POLICY == (BASELINE if stage == "M5.5" else policy)


def test_m61_query_and_retrieval_do_not_share_cloud_or_scoring_fields():
    q = {
        "id": "simulated",
        "question": "问答",
        "scope": {},
        "space_id": "team_a",
        "expected_action": "answer",
        "task": "single",
        "gold": "secret",
    }
    body = office_collect.request_body(q, None, "answer", judged=True)
    assert body == {
        "question": "问答",
        "scope": {},
        "space_id": "team_a",
        "allow_cloud": True,
        "rerank_mode": "off",
    }
    assert office_collect.request_body(q, None, "answer")["allow_cloud"] is False
    assert office_collect.request_body(q, None, "retrieval")["allow_cloud"] is False
    with pytest.raises(ValueError):
        office_collect.request_body(q, None, "retrieval", judged=True)


def test_m61_cloud_only_in_answer_suites(monkeypatch, tmp_path):
    from tests import run_office

    monkeypatch.setenv("LLM_DEFAULT_ID", "2")
    monkeypatch.setenv("LLM_2_MODEL", "fake")
    monkeypatch.setenv("LLM_1_MODEL", "other")
    monkeypatch.setenv("OFFICE_CNY_LIMIT", "1.1")
    dispatched = []
    monkeypatch.setattr(run_office.subprocess, "run", lambda *a, **kw: dispatched.append(kw["env"]))
    for stage, suite in [("M6", "all"), ("M6.1", "scale"), ("M6.1", "all")]:
        run_office.collect(tmp_path, stage, suite)
    for env in dispatched[:2]:
        assert not any(k.startswith("LLM_") for k in env)
    assert dispatched[-1]["LLM_2_MODEL"] == "fake" and "LLM_1_MODEL" not in dispatched[-1]
    assert dispatched[-1]["OFFICE_CNY_LIMIT"] == "1.1"


def test_m6_uses_current_title(tmp_path):
    diag = {"status": {}, "errors": {}, "elapsed_ms": {"total": 1}}
    title = run_m5._summary(tmp_path / "M6" / "run", diag, {}, None, None)
    assert title.startswith("# M6 累计")
    assert "保留阶段 4" in title


def test_hybrid_requires_dense_for_nonempty_scope():
    suite = SimpleNamespace(questions={"q": {"eval_tracks": ["retrieval"]}})
    obs = [{"id": "q", "status": "ok", "ranked": [], "usage": {"calls": 0}}]
    detail = {
        "mode": "keyword",
        "documents_in_scope": 1,
        "events": [],
        "keyword": [],
        "dense": [],
        "diagnostics": {"dense_ran": False, "dense_coverage": {"total": 2, "ready": 2}},
    }
    with pytest.raises(ValueError, match="双路"):
        office_report.consistent(obs, {"q": detail}, suite, "retrieval", True)
    detail.update(documents_in_scope=0, diagnostics={"dense_ran": False})
    office_report.consistent(obs, {"q": detail}, suite, "retrieval", True)


def test_topic_queries_cannot_hide_bm25_fallback_even_with_no_ledger_event():
    # 目录、逐份读和空范围都无检索观测。实际触发的每次检索必须有向量候选。
    office_collect.check_recall([], [])
    office_collect.check_recall([{"dense": ["a"]}], [{}])
    for calls in ([], [{}]):
        with pytest.raises(ValueError, match="向量"):
            office_collect.check_recall([{"dense": [], "keyword": ["a"]}], calls)
    with pytest.raises(ValueError, match="向量"):
        office_collect.check_recall([{"dense": ["a"]}], [])
