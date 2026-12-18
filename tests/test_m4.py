"""先核对采集器会拒绝假阳性，再对隔离测试库运行问答场景。"""

import json
from copy import deepcopy

import pytest

from tests.m1 import MANIFEST


@pytest.mark.parametrize(
    "case,document,text",
    [
        ("BASE-14", "D", "性能测试已经完成。"),
        ("BASE-14", "D", "下周补充性能测试。"),
        ("BASE-14", "C", "团队计划下周补充性能测试。"),
        ("BASE-15", "B", "项目筛选已增加，性能测试已完成。"),
        ("BASE-16", "G", "API-204 生产环境超时 3 秒，沙箱未确定。"),
        ("BASE-16", "G", "API-204 沙箱超时 30 秒，生产环境未确定。"),
        ("BASE-16", "G", "API-204 沙箱超时 3 分钟，生产环境未确定。"),
        ("BASE-16", "G", "API-204 沙箱超时 3 秒，生产同样超时 3 秒。"),
        ("BASE-19", "D", "性能测试还缺少峰值流量样本，评审顺延。"),
        ("BASE-19", "E", "评审顺延。"),
        ("BASE-19", "E", "峰值流量样本已经补齐，评审顺延。"),
        ("BASE-21", "A", "搜索页增加了项目筛选。"),
    ],
)
def test_semantic_audit_rejects_bad_answer(case, document, text):
    from tests.m4 import review

    ok, note = review(case, [(document, text)])
    assert not ok and note


def test_semantic_audit_rejects_extra_unsupported_claim():
    from tests.m4 import review

    claims = [
        ("A", "导入失败的单个文件现在可以独立重试。"),
        ("B", "搜索页已经增加项目筛选，性能测试尚未完成。"),
    ]
    assert review("BASE-15", claims)[0]
    assert not review("BASE-15", claims + [("B", "性能测试已完成。")])[0]
    assert not review("BASE-15", claims + [("C", "修复导出文件名乱码。")])[0]
    assert not review("BASE-15", claims + [("B", "2025 年还有其他资料吗？")])[0]


def test_quote_check_requires_location_not_just_text():
    from tests.m4 import exact_quote

    raw = "# 测试\n第二行\n第三行\n"
    source = {
        "quote": "第二行",
        "locator": {"start_char": 5, "end_char": 8, "start_line": 2, "end_line": 2},
    }
    assert exact_quote(raw, source)
    for field in source["locator"]:
        bad = deepcopy(source)
        bad["locator"][field] += 1
        assert not exact_quote(raw, bad)
    assert not exact_quote(raw, {**source, "quote": "第三行"})
    assert not exact_quote(raw, {**source, "quote": ""})


def test_failed_m3_stops_m4_and_redacts_failure(monkeypatch, tmp_path):
    from tests import run_m3, run_m4

    def fail(out):
        raise RuntimeError("private-failure-content")

    monkeypatch.setattr(run_m3, "collect", fail)
    assert run_m4.collect(tmp_path) != 0
    diagnostics = json.loads((tmp_path / "diagnostics.json").read_text())
    assert diagnostics["errors"] and "E3" in diagnostics["skipped"]
    assert set(diagnostics["status"].values()) == {"未执行"}
    assert "未通过" in (tmp_path / "summary.md").read_text()
    for file in tmp_path.iterdir():
        if file.is_file():
            assert "private-failure-content" not in file.read_text()


def test_e3_changed_sample_is_rejected_before_execution(monkeypatch):
    from evaluation import e3

    monkeypatch.setattr(e3, "FROZEN_SHA256", "modified")
    with pytest.raises(ValueError, match="冻结"):
        e3.run()


def test_e3_needs_a_fact_and_its_own_document():
    from evaluation import e3

    q = next(task for task in e3._TASKS if task.number == "E3-05")
    result = {
        "operation": "topic",
        "status": "answered",
        "scope": {**q.explicit_scope(), "date_field": "uploaded_at"},
    }
    seen = {"matched_ids": ["R12"], "read_ids": ["R12"], "source_ids": ["R12"]}
    wrong = [("R11", "归档预览已上线。"), ("R12", "归档还原功能已上线。")]
    score = e3._grade(q, result, seen, wrong)
    assert not score["covered"] and score["excerpts"] == ["R12"]
    assert not score["date_correct"] and score["correct"] == []
    assert score["required_facts"] == 2


@pytest.mark.parametrize("error", ["after_done", "seq", "missing_source", "sensitive"])
def test_stream_reader_rejects_invalid_replay(error):
    import httpx

    from tests.m4_replay import _stream

    source, claim = {"id": "a"}, {"id": "c", "source_ids": ["a"]}
    result = {"request_id": "r", "claims": [claim], "sources": [source]}
    entries = [
        ("accepted", {}),
        ("source", {"source": source}),
        ("claim", {"claim": claim}),
        ("done", {"result": result}),
    ]
    if error == "missing_source":
        entries[1], entries[2] = entries[2], entries[1]
    if error == "after_done":
        entries.append(entries[-1])
    if error == "sensitive":
        entries.insert(1, ("progress", {"message": "X77"}))
    lines = []
    for number, (event, data) in enumerate(entries, 1):
        stamp = {"seq": 1 if error == "seq" else number, "request_id": "r", "timestamp": "now"}
        lines.append(f"event: {event}\ndata: {json.dumps(stamp | data)}\n\n")
    stream = httpx.Response(200, text="".join(lines), headers={"content-type": "text/event-stream"})
    with pytest.raises(AssertionError):
        _stream(stream)


@pytest.mark.integration
@pytest.mark.parametrize("case", [r["id"] for r in MANIFEST["cases"] if r["phase"] == 4])
def test_phase4(case):
    from tests.m4 import observe_case

    row, trace = observe_case(case)
    spec = next(r for r in MANIFEST["cases"] if r["id"] == case)
    assert {k: row[k] for k in spec["expect"]} == spec["expect"]
    if spec.get("audit"):
        assert row["audit_passed"] is True and row["audit_note"].strip()
    encoded = json.dumps(trace, ensure_ascii=False)
    assert json.loads(encoded) == trace
    assert "Bearer " not in encoded and "mock-only" not in encoded
    assert "API-204" not in encoded and "X77" not in encoded


@pytest.mark.integration
@pytest.mark.parametrize("case", ["BASE-19", "BASE-20", "BASE-22"])
def test_phase5_new_paths(case):
    from tests.m7_baseline import observe_case

    row, trace = observe_case(case)
    spec = next(c for c in MANIFEST["cases"] if c["id"] == case)
    assert {k: row[k] for k in spec["expect"]} == spec["expect"]
    if spec.get("audit"):
        assert row["audit_passed"] is True and row["audit_note"].strip()
    encoded = json.dumps(trace, ensure_ascii=False)
    assert json.loads(encoded) == trace
    assert not any(s in encoded for s in ("X77", "峰值流量", "独立重试", "Bearer ", "mock-only"))


def test_m7_uses_actual_candidate_mapping_and_rejects_duplicate_options():
    from types import SimpleNamespace

    from tests.m1 import fixture
    from tests.m7_baseline import meeting_options, stale_visible

    session = SimpleNamespace(
        files={key: fixture(key) for key in "ADE"},
        mapping={key: {"version_id": f"version-{key}"} for key in "ADE"},
    )
    opts = [{"id": "3", "label": "E.md · 周一"}, {"id": "7", "label": "D.md · 周六"}]
    mapped = meeting_options(session, opts)
    assert mapped["E"]["id"] == "3" and sorted(mapped) == ["D", "E"]
    with pytest.raises(ValueError):
        meeting_options(session, [*opts, opts[0]])
    with pytest.raises(ValueError):
        meeting_options(session, [*opts, {"id": "8", "label": "unknown.md"}])
    assert stale_visible(session, "E", "version-E")
    assert stale_visible(session, "E", "性能测试还缺少峰值流量样本，评审顺延。")
    assert not stale_visible(session, "E", "选择已经失效。")


@pytest.mark.integration
@pytest.mark.parametrize(
    "case", ["BASE-18", "BASE-21", "BASE-24", "M4-CONFLICT", "M4-BATCH", "M4-CATALOG"]
)
def test_early_case(case):
    from tests.m4 import observe_case

    row, trace = observe_case(case)
    if case == "M4-CATALOG":
        for key in ("BASE-08", "BASE-09"):
            assert row[key] == next(r["expect"] for r in MANIFEST["cases"] if r["id"] == key)
    elif case.startswith("BASE-"):
        spec = next(r for r in MANIFEST["cases"] if r["id"] == case)
        assert {k: row[k] for k in spec["expect"]} == spec["expect"]
        if spec.get("audit"):
            assert row["audit_passed"] is True and row["audit_note"].strip()
    else:
        assert row["passed"] is True
    assert json.loads(json.dumps(trace)) == trace


@pytest.mark.integration
def test_e3_is_paired_and_measured():
    from evaluation import e3

    data = e3.run()
    assert data["transport"] == "mock"
    n = data["dataset"]["questions"]
    assert n >= 4 and len(data["scores"]) == n
    methods = {"top_k", "enumerate", "rule", "model"}
    assert set(data["metrics"]) == methods
    for scores in data["scores"].values():
        assert set(scores) == methods
    for name, item in data["metrics"].items():
        assert item["questions"] == n
        assert item["required_files"] == data["metrics"]["rule"]["required_files"] > 0
        assert item["required_facts"] == data["metrics"]["rule"]["required_facts"] > 0
        assert item["covered_files"] == sum(
            len(row[name]["covered"]) for row in data["scores"].values()
        )
        assert item["correct_facts"] == sum(
            len(row[name]["correct"]) for row in data["scores"].values()
        )
        assert item["misread"] == 0
        assert item["plan_calls"] == (n - item["unanswerable"] if name == "model" else 0)
        assert item["elapsed_ms"] > 0
    assert data["metrics"]["top_k"]["covered_files"] < data["metrics"]["enumerate"]["covered_files"]
    encoded = json.dumps(data, ensure_ascii=False)
    assert "Bearer " not in encoded and "mock-only" not in encoded
    assert "关键事实" in e3.summary(json.loads(encoded))
