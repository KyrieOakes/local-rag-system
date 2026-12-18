"""M7 办公集回归只使用合成记录，不访问外部模型、测试库或固定题。"""

import sys

import pytest

from evaluation import office_history
from tests import office_collect, office_judge
from tests.office_source import ROOT, read
from tests.test_m61_audit import event, simulated_chat
from tests.test_office_history import make_run, obs, synthetic, write


def config(stage="M7"):
    chat = simulated_chat("deepseek-flash", "cn")
    return {
        "stage": stage,
        "mode": "cloud_llm",
        "suite": "dev",
        "retrieval": {"limit": 10, "allow_cloud": False, "allow_rerank": False},
        "answer": dict(office_judge.config_for(chat, stage=stage), concurrency=8),
    }


def test_m7_only_first_answer_uses_cloud_and_explicit_basic_review():
    assert all(office_judge.uses_cloud("M7", s) for s in ("dev", "main", "all"))
    assert not office_judge.uses_cloud("M7", "scale")
    cfg = config()
    assert office_judge.cloud_run(cfg)
    answer = cfg["answer"]
    assert answer["planner_mode"] == "semantic" and answer["review_mode"] == "basic"
    assert "judge_review" not in answer["profiles"]
    for bad in (
        config("M6.1")["answer"],
        dict(answer, review_mode="selective"),
        dict(answer, feedback=True),
        dict(answer, rerank_mode="local"),
        dict(answer, stream=True),
        dict(answer, profiles={**answer["profiles"], "judge_review": "extra"}),
    ):
        assert not office_judge.cloud_run(dict(cfg, answer=bad))
    assert not office_judge.cloud_run(dict(cfg, stage="M6.1"))
    q = {
        "id": "q1",
        "scope": {"project": "A"},
        "space_id": "team_a",
        "question": "模拟问题",
        "conversation_id": "not-a-first-turn",
        "gold": "hidden",
    }
    assert office_collect.request_body(q, None, "answer", judged=True, review_mode="basic") == {
        "question": "模拟问题",
        "scope": {"project": "A"},
        "space_id": "team_a",
        "allow_cloud": True,
        "rerank_mode": "off",
        "review_mode": "basic",
    }
    with pytest.raises(ValueError):
        office_collect.request_body(q, None, "answer", judged=True, review_mode="selective")
    assert "review_mode" not in office_collect.request_body(q, None, "retrieval")


def test_m7_office_dispatch_never_invokes_e7_or_feedback(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "collect",
            "--output",
            str(tmp_path),
            "--stage",
            "M7",
            "--suite",
            "dev",
            "--source",
            str(ROOT),
        ],
    )
    monkeypatch.setattr(sys, "addaudithook", lambda hook: pytest.fail("误用离线采集"))
    monkeypatch.setattr(office_collect, "load_snapshot", lambda split: split)
    monkeypatch.setattr(office_collect, "collect", lambda *args, **kw: seen.append((args, kw)))
    office_collect.main()
    assert len(seen) == 1
    args, kwargs = seen[0]
    assert args == ("dev", tmp_path, ["retrieval", "answer"], True)
    assert kwargs["judge"] is True and kwargs["budget"].spent == 0


def test_m7_event_labels_cannot_mix_with_m61_or_include_second_review():
    answer = config()["answer"]
    label = office_judge.answer_run_id({"worker": 2}, answer)
    assert label == "M7-evaluation-w2"
    assert office_judge.answer_run_id({}, dict(answer, concurrency=1)) == "M7-evaluation"
    assert office_judge.answer_run_id({"worker": 2}, config("M6.1")["answer"]) == (
        "M6.1-evaluation-w2"
    )
    first = dict(
        event(),
        run_id=label,
        provider="deepseek",
        model="deepseek-flash",
        estimated_cny=0.0003804,
        cache_rate=0.04,
    )
    args = {
        "run_id": label,
        "status": "ok",
        "config": answer,
        "detail": {"operation": "catalog", "judgment": {"action": "catalog"}},
    }
    office_judge.validate_judged([first], **args)
    for wrong in (
        [dict(first, run_id="M6.1-evaluation-w2")],
        [first, dict(first, operation="judge_review")],
    ):
        with pytest.raises(ValueError):
            office_judge.validate_judged(wrong, **args)
    with pytest.raises(ValueError, match="判读"):
        office_judge.measure(
            {"status": "forbidden"},
            [],
            [{"model_id": answer["model_id"], "event": "judge_review"}],
            "ok",
            label,
            answer,
        )


def test_history_enforces_m7_cloud_mode_and_shows_first_turn(monkeypatch, tmp_path):
    monkeypatch.setattr(
        office_history.score, "load_suite", lambda root, split, scale: synthetic(split, scale)
    )
    runs = []
    for n, stage in enumerate(("M6.1", "M7"), 1):
        folder = make_run(
            tmp_path, stage, n, {"dev-answer": [obs("q1", action="abstain")]}, stage=stage
        )
        path = folder / "office.json"
        write(path, dict(read(path), **config(stage)))
        runs.append(folder)
    history = office_history.build_history(runs)
    assert history["runs"][-1]["review_mode"] == "basic"
    assert "basic" in office_history.render(history)
    write(path, dict(read(path), mode="local"))
    with pytest.raises(ValueError):
        office_history.build_history(runs)


def test_audit_preserves_failures_unknown_cost_and_latency():
    from evaluation.m7_audit import compare_rows
    from evaluation.office_v1 import score

    suite = synthetic("dev")

    def points(label, actions):
        rows = []
        for i, (action, cost) in enumerate(actions, 1):
            row = {
                "id": f"q{i}",
                "latency_ms": 10 if label == "a" else 11,
                "status": "ok" if action else "failed",
                "usage": {"calls": 1, "estimated_cny": cost, "charged_cny": None},
            }
            if action:
                row["action"] = action
            rows.append(row)
        scored = score.score_run(
            suite, dict(suite.meta, mode="measured", run_id=label, observations=rows)
        )
        outcomes = {row["id"]: {"response": row["status"]} for row in rows}
        return scored, outcomes

    old = points("a", [("abstain", 0.0003), ("answer", 0.0004), (None, 0.0002)])
    new = points("b", [("answer", 0.0001), ("abstain", None), ("abstain", 0.0002)])
    change = compare_rows(old, new, "action_correct")
    assert change["metrics"]["action_correct"]["paired"] == 2
    assert change["rows"]["q1"]["action_correct"]["change"] == "improved"
    assert change["rows"]["q1"]["estimated_cny"]["delta"] == -0.0002
    assert change["rows"]["q2"]["action_correct"]["change"] == "regressed"
    assert change["rows"]["q2"]["estimated_cny"]["delta"] is None
    failed = change["rows"]["q3"]
    assert failed["before"]["status"] == "failed" and failed["after"]["status"] == "ok"
    assert failed["latency_ms"]["delta"] == 1
    assert failed["action_correct"]["change"] == "unmeasured"
    assert failed["estimated_cny"]["before"] == 0.0002


def test_lock_matches_full_m7_against_m61_and_no_other_configuration(tmp_path):
    from evaluation import m7_audit
    from tests.office_source import CLOCK, DIGEST, sha

    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    lock = tmp_path / "lock.json"
    for folder, stage in ((old, "M6.1"), (new, "M7")):
        saved = dict(
            config(stage),
            suite="all",
            dataset_sha256=DIGEST,
            version="office-v1",
            clock=CLOCK,
            timezone="Asia/Shanghai",
            source_sha256="a" * 64,
            adapters={"office_judge.py": "b" * 64},
            stop_after_cny="4",
            run_id=folder.name,
        )
        write(folder / "source.json", {"source_sha256": saved["source_sha256"]})
        write(folder / "office.json", saved)
    record = dict(saved, baseline=old.name, limits={"suite": "all", "stop_after_cny": "4"})
    write(lock, record)
    _, _, digest = m7_audit.configurations(old, new, lock)
    assert digest == sha(lock)
    for change in (
        {"baseline": "other"},
        {"limits": {"stop_after_cny": "3"}},
        {"answer": dict(saved["answer"], concurrency=7)},
        {"stage": "M6.1"},
    ):
        write(lock, dict(record, **change))
        with pytest.raises(ValueError):
            m7_audit.configurations(old, new, lock)
    write(lock, record)
    for change in (
        {"suite": "dev"},
        {"answer": dict(saved["answer"], review_mode="selective")},
        {"stage": "M6.1"},
        {"dataset_sha256": "0" * 64},
    ):
        write(new / "office.json", dict(saved, **change))
        with pytest.raises(ValueError):
            m7_audit.configurations(old, new, lock)
    write(new / "office.json", dict(saved, suite="dev"))
    assert m7_audit.configurations(old, new, None)[2] is None


def test_report_and_audit_use_impartial_first_answer_and_retrieval_denominators(
    tmp_path, monkeypatch
):
    from evaluation import m7_audit
    from tests import office_report

    suite = synthetic("dev")
    monkeypatch.setattr(office_report.score, "load_suite", lambda *a, **kw: suite)
    measured = []
    for stage in ("M6.1", "M7"):
        folder = tmp_path / stage
        folder.mkdir()
        meta = dict(config(stage), run_id=stage)
        label = office_judge.answer_run_id({"worker": 1}, meta["answer"])
        failed = dict(
            event(),
            run_id=label,
            provider="deepseek",
            model="deepseek-flash",
            status="failed",
            estimated_cny=0.0003804,
            cache_rate=0.04,
        )
        write(
            folder / "dev.import.json",
            {
                "diagnostics": {
                    "documents": 1,
                    "versions": 1,
                    "active": 1,
                    "historical": 0,
                    "active_chunk_count": 1,
                    "total_ms": 1,
                    "index_ms": 1,
                    "index_calls": 1,
                },
                "fields": {"project": 1, "kind": 1, "business_date": 1},
                "boundaries": {"v1": [[0, 12]]},
            },
        )
        for name in ("retrieval", "answer"):
            answers = name == "answer"
            rows, details = [], {}
            for key, q in suite.questions.items():
                if not answers and "retrieval" not in q["eval_tracks"]:
                    continue
                detail = (
                    {"worker": 1, "status": "unavailable", "events": [failed]}
                    if answers
                    else {"events": [], "documents_in_scope": 0, "keyword": [], "dense": []}
                )
                details[key] = detail
                state = {"status": "failed"} if answers else {"status": "ok", "ranked": []}
                rows.append(
                    dict(state, id=key, latency_ms=1, usage=office_collect.usage(detail["events"]))
                )
            write(folder / f"dev-{name}.observations.json", rows)
            write(folder / f"dev-{name}.details.json", details)
        assert office_report.report(folder, meta, {"source_sha256": "0" * 64}) is True
        if stage == "M7":
            assert "首次问答 basic" in (folder / "summary.md").read_text()
        measured.append(
            {
                name: m7_audit._points(folder, meta, suite, "dev", name)
                for name in ("retrieval", "answer")
            }
        )
    for name, metric, expected in (
        ("retrieval", "recall_at_5", 2),
        ("answer", "action_correct", 5),
    ):
        paired = m7_audit.compare_rows(measured[0][name], measured[1][name], metric)
        assert len(paired["rows"]) == expected
        assert paired["metrics"][metric]["eligible"] == expected
        assert paired["metrics"]["estimated_cny"]["paired"] == expected
        if name == "answer":
            assert paired["metrics"][metric]["paired"] == 0
