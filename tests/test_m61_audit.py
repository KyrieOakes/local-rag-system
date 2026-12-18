from decimal import Decimal
from types import SimpleNamespace

import pytest

from backend.app.judge import EVIDENCE, INTENT
from backend.app.models import LOCAL_MODEL
from evaluation.m61_audit import pair
from tests.office_collect import usage
from tests.office_judge import (
    CloudBudget,
    cloud_run,
    config_for,
    measure,
    totals,
    validate_judged,
)
from tests.office_report import consistent


def simulated_chat(model="qwen3.7-plus", market="cn-beijing", ready=True):
    return SimpleNamespace(
        registry={"default_id": "1", "default_configured": ready},
        model_name=lambda _: model,
        market=lambda _: market,
        profile=lambda _, op: f"sample-{op}",
    )


def test_cloud_config_rejects_accidental_model_or_region_switch():
    config = config_for(simulated_chat())
    assert config["model"] == "qwen3.7-plus"
    assert config["market"] == "cn-beijing"
    assert config["provider"] == "bailian"
    assert config["allow_cloud"] is True and config["rerank_mode"] == "off"
    for client in (
        simulated_chat(model="other"),
        simulated_chat(market="unknown"),
        simulated_chat(market="cn"),
        simulated_chat(model="deepseek-flash"),
        simulated_chat(ready=False),
    ):
        with pytest.raises(ValueError):
            config_for(client)


def test_deepseek_registry_and_concurrency_boundaries():
    from backend.app.chat import load_chat

    client = load_chat(
        {
            "LLM_DEFAULT_ID": "3",
            "LLM_3_DISPLAY_NAME": "模拟官网",
            "LLM_3_MODEL": "deepseek-flash",
            "LLM_3_BASE_URL": "https://api.deepseek.com",
            "LLM_3_API_KEY": "mock-only",
        }
    )
    config = config_for(client)
    assert config["provider"] == "deepseek" and config["market"] == "cn"
    assert config["model_id"] == "3" and "mock-only" not in str(config)
    env = {
        "mode": "cloud_llm",
        "stage": "M6.1",
        "suite": "dev",
        "retrieval": {"allow_cloud": False, "allow_rerank": False},
        "answer": config,
    }
    assert cloud_run(env)
    for limit in (1, 4, 12):
        assert cloud_run(dict(env, answer=dict(config, concurrency=limit)))
    for invalid in (0, -1, 13, None, True, 1.2, "4"):
        assert not cloud_run(dict(env, answer=dict(config, concurrency=invalid)))
    for change in ({"provider": "bailian"}, {"market": "cn-beijing"}, {"model": "qwen3.7-plus"}):
        assert not cloud_run(dict(env, answer=dict(config, **change)))


@pytest.mark.parametrize(
    "price, output, cache, expected", [(2, 8, 0.04, 0.0003804), (1, 4, 0.02, 0.0001902)]
)
def test_deepseek_price_snapshot_and_provider_agreement(price, output, cache, expected):
    config = config_for(simulated_chat("deepseek-flash", "cn"))
    config["concurrency"] = 4
    item = dict(
        event(),
        model=config["model"],
        provider=config["provider"],
        input_rate=price,
        output_rate=output,
        cache_rate=cache,
        estimated_cny=expected,
    )
    kwargs = {
        "run_id": "test",
        "status": "ok",
        "detail": {"operation": "catalog", "judgment": {"action": "catalog"}},
        "config": config,
    }
    validate_judged([item], **kwargs)
    for bad in (event(), dict(item, estimated_cny=0.000384), dict(item, provider="bailian")):
        with pytest.raises(ValueError):
            validate_judged([bad], **kwargs)
    budget = CloudBudget("1")
    budget.observe([item])
    budget.observe([event()])
    assert budget.spent == Decimal(str(expected)) + Decimal("0.000384")


def test_paired_denominator_does_not_reward_service_failure():
    before = {
        "a": {
            "target": "answer",
            "action": "answer",
            "measured": True,
            "groups": 1,
            "coverage": 1.0,
            "all_hit": True,
            "cited_spans": 2,
            "extra_spans": 1,
            "hit_groups": 1,
        }
    }
    before["b"] = before["a"].copy()
    after = {
        "a": dict(before["a"], extra_spans=0, cited_spans=1),
        "b": {"target": "answer", "measured": False, "action": None},
    }
    result = pair(before, after)
    assert result["after"]["coverage"] == 1
    assert result["after"]["conservative"] == 0.5
    assert result["change"]["actions"]["paired"] == 1
    assert result["unpaired"] == ["b"]
    with pytest.raises(ValueError):
        pair(before, {"a": after["a"]})


def event(op=INTENT):
    return {
        "provider": "bailian",
        "operation": op,
        "model": "qwen3.7-plus",
        "run_id": "test",
        "scope": "evaluation",
        "attempt": 1,
        "input_tokens": 100,
        "output_tokens": 25,
        "cached_tokens": 10,
        "total_tokens": 125,
        "estimated_cny": 0.000384,
        "input_rate": 2,
        "output_rate": 8,
        "cache_rate": 0.4,
        "price_version": "simulated-card",
        "actual_cny": None,
        "status": "success",
        "profile": f"sample-{op}",
    }


def test_model_and_trace_agreement():
    config = config_for(simulated_chat())
    entry = event()
    obs = [
        {"event": INTENT, "model_id": "1"},
        {
            "event": "intent_decision",
            "operation": "catalog",
            "time": "selected",
            "rerank": False,
            "model_id": "1",
        },
    ]
    detail = {"operation": "catalog", "judgment": {"action": "catalog"}}
    assert not measure(detail, [entry], obs, "ok", "test", config)
    assert detail["intent"]["operation"] == "catalog"
    for entries in (
        [],
        [entry, entry],
        [dict(entry, attempt=2)],
        [dict(entry, model="fake")],
        [dict(entry, provider="remote")],
        [dict(entry, provider="lmstudio")],
        [dict(entry, scope="app")],
        [dict(entry, profile="old")],
        [dict(entry, estimated_cny=0)],
        [dict(entry, status="failed")],
    ):
        with pytest.raises(ValueError):
            validate_judged(entries, run_id="test", status="ok", detail=detail, config=config)
    with pytest.raises(ValueError):
        measure(detail, [entry], obs[:1], "ok", "test", config)
    with pytest.raises(ValueError):
        measure(detail, [entry], [dict(v, model_id="2") for v in obs], "ok", "test", config)


def test_vector_stays_local_with_cloud_llm_and_unknown_tokens():
    config = config_for(simulated_chat())
    local = dict(
        event("query_embedding"),
        provider="lmstudio",
        model=LOCAL_MODEL,
        total_tokens=None,
        input_tokens=None,
        output_tokens=None,
        estimated_cny=0,
    )
    calls = [event(), local, event(EVIDENCE)]
    detail = {"operation": "topic", "status": "answered", "judgment": {"action": "answer"}}
    kwargs = {"run_id": "test", "status": "ok", "config": config, "detail": detail}
    validate_judged(calls, **kwargs)
    for invalid in [
        [calls[0], dict(local, provider="bailian"), calls[-1]],
        [calls[0], calls[-1], local],
        [calls[0], local],
        [calls[0], event("rerank")],
        [],
    ]:
        with pytest.raises(ValueError):
            validate_judged(invalid, **kwargs)
    assert usage(calls) == {
        "calls": 3,
        "input_tokens": None,
        "output_tokens": None,
        "estimated_cny": 0.000768,
        "charged_cny": None,
    }
    error = dict(
        event(),
        status="failed",
        estimated_cny=None,
        total_tokens=None,
        input_tokens=None,
        output_tokens=None,
    )
    assert usage([*calls, error])["estimated_cny"] is None
    breakdown = totals([calls[0], error])
    assert breakdown["known_cny"] == 0.000384 and breakdown["unpriced"] == 1
    assert breakdown["missing_tokens"] == 1 and breakdown["failures"] == 1


def test_fast_paths_and_service_failure_cannot_masquerade_as_normal_answers():
    config = config_for(simulated_chat())
    for detail in ({"status": "forbidden"}, {"status": "no_evidence"}, {"operation": "quick"}):
        assert not measure(detail, [], [], "ok", "test", config)
    with pytest.raises(ValueError):
        measure({"status": "answered", "operation": "topic"}, [], [], "ok", "test", config)
    bad = dict(event(), status="failed")
    observed = [{"event": INTENT, "model_id": "1"}]
    assert not measure({"status": "unavailable"}, [bad], observed, "failed", "test", config)
    with pytest.raises(ValueError):
        measure({"status": "no_evidence"}, [bad], observed, "ok", "test", config)


def test_cost_and_failure_stops_count_only_real_cloud_requests():
    for limit in ("NaN", "Infinity", "0", "-1", "bad"):
        with pytest.raises(ValueError):
            CloudBudget(limit)
    budget = CloudBudget("0.000768")
    budget.observe([event()])
    assert budget.spent == Decimal("0.000384")
    budget.observe([dict(event(), provider="lmstudio", estimated_cny=0)])
    with pytest.raises(RuntimeError, match="标价"):
        budget.observe([event()])
    for bad in (dict(event(), status="failed"), dict(event(), estimated_cny=None)):
        budget = CloudBudget("1")
        budget.observe([bad])
        budget.observe([event()])
        budget.observe([bad])
        budget.observe([bad])
        with pytest.raises(RuntimeError, match="连续"):
            budget.observe([bad])


def test_report_rejects_incorrect_llm_cost_and_trace():
    config = config_for(simulated_chat())
    calls = [dict(event(), run_id="M6.1-evaluation")]
    detail = {
        "events": calls,
        "operation": "catalog",
        "judgment": {"action": "catalog"},
        "intent": {"operation": "catalog", "time": "selected", "rerank": False},
    }
    row = {"id": "i", "status": "ok", "action": "list", "usage": usage(calls)}
    suite = SimpleNamespace(questions={"i": {}})
    consistent([row], {"i": detail}, suite, "answer", True, judged=config)
    with pytest.raises(ValueError):
        consistent(
            [dict(row, usage=dict(row["usage"], estimated_cny=0))],
            {"i": detail},
            suite,
            "answer",
            True,
            judged=config,
        )
    with pytest.raises(ValueError):
        consistent([row], {"i": dict(detail, intent=None)}, suite, "answer", True, judged=config)


def test_cloud_history_only_accepts_real_llm_configuration(monkeypatch, tmp_path):
    from evaluation import office_history as history
    from tests.office_source import read
    from tests.test_office_history import make_run, obs, synthetic, write

    monkeypatch.setattr(
        history.score, "load_suite", lambda root, split, scale: synthetic(split, scale)
    )
    data = {"dev-answer": [obs("q1", action="abstain")]}
    before = make_run(tmp_path, "old", 1, data, stage="M6")
    after = make_run(tmp_path, "new", 2, data, stage="M6.1")
    path = after / "office.json"
    md = dict(
        read(path),
        mode="cloud_llm",
        suite="dev",
        answer=config_for(simulated_chat()),
        retrieval={"allow_cloud": False, "allow_rerank": False},
    )
    write(path, md)
    trend = history.build_history([before, after])
    assert trend["mode"] == "mixed"
    assert "百炼" in history.render(trend)
    assert trend["runs"][-1]["concurrency"] == 1
    deep = dict(config_for(simulated_chat("deepseek-flash", "cn")), concurrency=6)
    write(path, dict(md, answer=deep))
    trend = history.build_history([before, after])
    display = history.render(trend)
    assert "DeepSeek" in display and "并发 6" in display and "百炼" not in display
    assert trend["runs"][-1]["concurrency"] == 6
    for bad in [
        dict(md, answer=dict(md["answer"], provider="lmstudio")),
        dict(md, retrieval=dict(md["retrieval"], allow_cloud=True)),
        dict(md, stage="M6"),
    ]:
        write(path, bad)
        with pytest.raises(ValueError):
            history.build_history([before, after])


@pytest.mark.parametrize("status", ["ok", "failed"])
def test_parallel_answer_worker_and_ledger_are_bound_even_on_failure(status):
    config = dict(config_for(simulated_chat("deepseek-flash", "cn")), concurrency=3)
    calls = [
        dict(
            event(),
            run_id="M6.1-evaluation-w2",
            provider="deepseek",
            model="deepseek-flash",
            status="success" if status == "ok" else "failed",
            cache_rate=0.04,
            estimated_cny=0.0003804,
        )
    ]
    detail = {
        "worker": 2,
        "events": calls,
        "operation": "catalog",
        "judgment": {"action": "catalog" if status == "ok" else "unavailable"},
    }
    row = {"id": "q", "status": status, "usage": usage(calls)}
    if status == "ok":
        row["action"] = "list"
        detail["intent"] = {"operation": "catalog", "time": "selected", "rerank": False}
    suite = SimpleNamespace(questions={"q": {}})

    def check(d, cfg=config):
        consistent([row], {"q": d}, suite, "answer", True, judged=cfg)

    check(detail)
    for invalid in [None, True, 0, 1, 4, 2.0, "2"]:
        with pytest.raises(ValueError):
            check(dict(detail, worker=invalid))
    with pytest.raises(ValueError):
        check({k: v for k, v in detail.items() if k != "worker"})
    with pytest.raises(ValueError):
        check(dict(detail, events=[dict(calls[0], run_id="M6.1-evaluation")]))
    with pytest.raises(ValueError):
        check(detail, dict(config, concurrency=1))


@pytest.mark.parametrize(
    "model, market, provider, workers",
    [("deepseek-flash", "cn", "deepseek", 2), ("qwen3.7-plus", "cn-beijing", "bailian", 1)],
)
def test_failed_requests_keep_provider_specific_reports(
    monkeypatch, tmp_path, model, market, provider, workers
):
    from tests import office_report
    from tests.office_source import read, save
    from tests.test_office_history import synthetic

    suite = synthetic("dev")
    monkeypatch.setattr(office_report.score, "load_suite", lambda *a, **kw: suite)
    config = {
        "run_id": "simulated",
        "stage": "M6.1",
        "suite": "dev",
        "mode": "cloud_llm",
        "retrieval": {"allow_cloud": False, "allow_rerank": False},
        "answer": config_for(simulated_chat(model, market)),
    }
    if workers > 1:
        config["answer"]["concurrency"] = workers
    save(
        tmp_path / "dev.import.json",
        {
            "diagnostics": {
                "documents": 1,
                "versions": 1,
                "historical": 0,
                "active_chunk_count": 1,
                "active": 1,
                "total_ms": 1,
                "index_ms": 1,
                "index_calls": 1,
            },
            "fields": {"project": 1, "kind": 1, "business_date": 1},
            "boundaries": {"v1": [[0, 12]]},
        },
    )
    search, answers = {}, {}
    for n, (key, q) in enumerate(suite.questions.items()):
        if "retrieval" in q["eval_tracks"]:
            search[key] = {"events": [], "documents_in_scope": 0, "keyword": [], "dense": []}
        worker = 1 + n % workers
        run_id = "M6.1-evaluation" if workers == 1 else f"M6.1-evaluation-w{worker}"
        failed = dict(
            event(),
            status="failed",
            run_id=run_id,
            model=model,
            provider=provider,
            total_tokens=None,
            input_tokens=None,
            output_tokens=None,
            estimated_cny=None,
        )
        answers[key] = {"events": [failed], "status": "unavailable"}
        if workers > 1:
            answers[key]["worker"] = worker
    for track, details in (("retrieval", search), ("answer", answers)):
        state = {"status": "ok", "ranked": []} if track == "retrieval" else {"status": "failed"}
        rows = [
            dict(state, id=k, latency_ms=3, usage=usage(v["events"])) for k, v in details.items()
        ]
        save(tmp_path / f"dev-{track}.observations.json", rows)
        save(tmp_path / f"dev-{track}.details.json", details)
    assert office_report.report(tmp_path, config, {"source_sha256": "0" * 64}) is True
    path = tmp_path / f"dev-answer.{provider}.json"
    other = "bailian" if provider == "deepseek" else "deepseek"
    assert not (tmp_path / f"dev-answer.{other}.json").exists()
    charges = read(path)
    assert charges["failures"] == charges["unpriced"] == len(answers) == charges["calls"]
    assert charges["charged_cny"] is None
    md = (tmp_path / "summary.md").read_text()
    assert f"问答并发 {workers}" in md and model in md and path.name in md
    assert "独立检索逐题" in md and "按冻结顺序" in md


@pytest.mark.parametrize("key", ["dev", "fixed"])
def test_parallel_counts_include_failed_and_zero_call_questions(tmp_path, key):
    from evaluation.m61_audit import check_parallel
    from tests.test_office_history import write

    path = tmp_path / f"{key}-answer.parallel.json"
    details = {
        "q1": {"worker": 2, "events": [{"status": "failed"}]},
        "q2": {"worker": 1, "events": []},
        "q3": {"worker": 1, "events": [{}, {}, {}]},
    }
    summary = {
        "concurrency": 3,
        "test_slots": 3,
        "questions": 3,
        "events_per_worker": {"1": 3, "2": 1, "3": 0},
        "questions_per_worker": {"1": 2, "2": 1, "3": 0},
        "elapsed_seconds": 1.0,
    }
    config = {"concurrency": 3}
    with pytest.raises(ValueError, match="并发"):
        check_parallel(tmp_path, key, config, details)
    for change in (
        {"concurrency": 2},
        {"test_slots": 2},
        {"questions": 2},
        {"questions_per_worker": {"1": 1, "2": 2, "3": 0}},
        {"events_per_worker": {"1": 1, "2": 3, "3": 0}},
        {"events_per_worker": {"1": 3, "2": 1}},
        {"events_per_worker": {"1": 3, "2": True, "3": 0}},
        {"questions_per_worker": {"1": 2, "2": 1, "3": 0, "4": 0}},
    ):
        write(path, dict(summary, **change))
        with pytest.raises(ValueError, match="并发"):
            check_parallel(tmp_path, key, config, details)
    write(path, summary)
    check_parallel(tmp_path, key, config, details)
    for bad in ("2", True, 4, None):
        with pytest.raises(ValueError, match="并发"):
            check_parallel(tmp_path, key, config, dict(details, q1=dict(details["q1"], worker=bad)))


def test_parallel_summary_must_be_a_json_object(tmp_path):
    from evaluation.m61_audit import check_parallel
    from tests.office_source import save

    save(tmp_path / "dev-answer.parallel.json", [])
    with pytest.raises(TypeError, match="并发统计"):
        check_parallel(tmp_path, "dev", {"concurrency": 2}, {})


def test_serial_and_legacy_runs_without_parallel_summary(tmp_path):
    from evaluation.m61_audit import check_parallel

    for config in ({}, {"concurrency": 1}):
        check_parallel(tmp_path, "dev", config, {"q": {"events": []}})


def test_locked_audit_requires_full_run_and_exact_config(tmp_path, monkeypatch):
    from evaluation import m61_audit as audit
    from tests.office_source import read, sha
    from tests.test_office_history import write

    lock = tmp_path / "lock.json"
    before, after = tmp_path / "m6", tmp_path / "m61"
    before.mkdir()
    after.mkdir()
    config = {
        "stage": "M6.1",
        "mode": "cloud_llm",
        "clock": audit.CLOCK,
        "dataset_sha256": audit.DIGEST,
        "source_sha256": "a" * 64,
        "adapters": {"office_collect.py": "b" * 64},
        "answer": dict(config_for(simulated_chat("deepseek-flash", "cn")), concurrency=8),
        "retrieval": {"allow_cloud": False, "allow_rerank": False},
    }
    write(before / "office.json", dict(config, suite="all", stage="M6", mode="local"))
    write(after / "office.json", dict(config, suite="all"))
    write(after / "source.json", {"source_sha256": config["source_sha256"]})
    monkeypatch.setattr(audit, "verify", lambda: None)
    monkeypatch.setattr(
        audit, "load_snapshot", lambda split, scale=None: SimpleNamespace(key=str(scale or split))
    )
    monkeypatch.setattr(audit, "audit_track", lambda *args: {})
    monkeypatch.setattr(audit, "render", lambda *args: "ok")
    output = tmp_path / "out"

    def reject():
        with pytest.raises(ValueError, match="锁定"):
            audit.run(before, after, output, lock=lock)
        assert not output.exists()

    for field in config:
        write(lock, {k: v for k, v in config.items() if k != field})
        reject()
    for change in (
        {"adapters": {"office_collect.py": "c" * 64}},
        {"answer": dict(config["answer"], concurrency=12)},
        {"answer": dict(config["answer"], profiles={})},
        {"retrieval": dict(config["retrieval"], allow_cloud=0)},
        {"source_sha256": "c" * 64},
    ):
        write(lock, dict(config, **change))
        reject()
    write(lock, dict(config, notes="extra lock metadata"))
    write(after / "office.json", dict(config, suite="dev"))
    reject()
    write(after / "office.json", dict(config, suite="all"))
    write(after / "source.json", {"source_sha256": "c" * 64})
    reject()
    write(after / "source.json", {"source_sha256": config["source_sha256"]})
    audit.run(before, after, output, lock=lock)
    result = read(output / "audit.json")
    assert len(result["tracks"]) == 2 + len(audit.SCALES)
    assert result["lock_sha256"] == sha(lock)
