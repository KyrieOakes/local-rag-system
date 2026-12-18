"""趋势工具合成回归。仅构造内存小题库，不打开任何正式划分。"""

import json
import re
from pathlib import Path

import pytest

from evaluation import office_history as history
from evaluation.office_v1 import score


def synthetic(split, scale=None):
    base = {
        "split": split,
        "user_id": "u1",
        "space_id": "team_a",
        "scope": {},
        "now": "2026-12-16T12:00:00+08:00",
        "question": "模拟问题不得复制到报告",
    }
    tasks = {
        "q1": ("single", "answer"),
        "q2": ("multi", "answer"),
        "q3": ("absent", "abstain"),
        "q4": ("access", "deny"),
        "q5": ("conflict", "clarify"),
    }
    qs, gold = {}, {}
    for qid, (task, action) in tasks.items():
        ranked = qid in ("q1", "q2")
        if scale and not ranked:
            continue
        qs[qid] = dict(base, id=qid, task=task, eval_tracks=["retrieval"] if ranked else ["answer"])
        gold[qid] = {
            "expected_doc_ids": ["doc"] if ranked else [],
            "expected_action": action,
            "reference_answer": "模拟标注不得复制到报告",
            "evidence_groups": [{"group_id": "g", "alternatives": [hit()]}] if ranked else [],
        }
    doc = {
        "doc_id": "doc",
        "active": True,
        "split": split,
        "space_id": "team_a",
        "char_count": 12,
        "uploaded_at": "2026-12-10T11:00:00+08:00",
    }
    return score.Suite(
        {
            "version": "office-v1",
            "snapshot_id": f"demo-{scale}",
            "split": split,
            "suite_sha256": "2" * 64,
        },
        qs,
        gold,
        {"v1": doc, "x1": {**doc, "space_id": "team_x", "doc_id": "restricted-doc"}},
    )


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    def load(_root, split, *, scale=None):
        assert split in ("dev", "fixed")
        return synthetic(split, scale)

    monkeypatch.setattr(score, "load_suite", load)


def hit():
    return {"doc_id": "doc", "version_id": "v1", "start_char": 0, "end_char": 4}


def obs(qid, **values):
    return {"id": qid, "status": "ok", **values}


def write(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def make_run(root, name, day, entries, stage="M3"):
    folder = root / name
    folder.mkdir()
    meta = {
        "version": "office-v1",
        "stage": stage,
        "run_id": name,
        "mode": "local",
        "source_sha256": f"{day:064x}",
        "created_at": f"2026-12-{day:02d}T09:00:00+08:00",
        "entries": [],
    }
    for key, observations in entries.items():
        head, track = key.rsplit("-", 1)
        scale = int(head.split("-")[1]) if head.startswith("scale-") else None
        split = "dev" if scale else head
        suite = synthetic(split, scale)
        run = dict(suite.meta, mode="measured", run_id=name, observations=observations)
        entry = {
            "key": key,
            "split": split,
            "track": track,
            "scale": scale,
            "run": key + ".run.json",
            "scores": key + ".scores.json",
        }
        write(folder / entry["run"], run)
        # 刻意不裁剪官方分数，开发集 5 题中只有 2 题应按检索计。
        write(folder / entry["scores"], score.score_run(suite, run))
        meta["entries"].append(entry)
    write(folder / "office.json", meta)
    return folder


def test_recompute_project_pair_and_render(tmp_path):
    a = make_run(
        tmp_path,
        "before",
        1,
        {
            "dev-retrieval": [
                obs("q1", ranked=[hit()], latency_ms=80, usage={"calls": 0, "charged_cny": None}),
                obs("q2", ranked=[], latency_ms=120),
            ],
            "fixed-retrieval": [],
        },
    )
    b = make_run(
        tmp_path,
        "after",
        2,
        {
            "dev-retrieval": [
                obs("q1", ranked=[], latency_ms=30),
                obs("q2", ranked=[hit()], latency_ms=130),
            ],
            "dev-answer": [obs("q3", action="abstain")],
            "scale-100-retrieval": [obs("q2", ranked=[])],
            "scale-250-retrieval": [],
        },
        stage="M4",
    )
    output = tmp_path / "summary"
    args = ["--runs", str(b), str(a), "--output", str(output)]
    assert history.main(args) == 0
    data = json.loads((output / "history.json").read_text())
    page, board = embedded_board((output / "index.html").read_text())
    assert board["stages"] == [3, 4]
    assert board["series"]["dev-retrieval"][1]["pair"]["metrics"]["recall_at_5"]["paired"] == 2
    assert board["series"]["dev-answer"][0]["run"] == 2
    for label in ("同题变化", "资料规模", "题型", "P95", "仅作对照", "动作匹配", "未测"):
        assert label in page
    assert [r["run_id"] for r in data["runs"]] == ["before", "after"]
    assert len(data["series"]) == 5
    series = data["series"]["dev-retrieval"]
    old, new = series["points"]
    assert old["status"] == {"ok": 2, "failed": 0, "untested": 0}
    assert old["outside_track"] == 3
    assert set(old["rows"]) == {"q1", "q2"}
    assert old["empty_ranked"] == 1
    assert old["metrics"]["recall_at_5"]["mean"] == new["metrics"]["recall_at_5"]["mean"] == 0.5
    assert old["metrics"]["latency_ms"]["p95"] == 120
    assert old["metrics"]["calls"]["sum"] == 0
    assert old["metrics"]["charged_cny"]["sum"] is None
    assert "answer_correct" not in old["metrics"]
    assert data["series"]["dev-answer"]["points"][0]["status"]["untested"] == 4
    assert not data["series"]["fixed-retrieval"]["pairs"]
    assert not data["series"]["scale-100-retrieval"]["pairs"]
    delta = series["pairs"][0]
    assert delta["paired_ok"] == 2
    assert delta["metrics"]["recall_at_5"]["paired"] == 2
    assert delta["rows"]["q1"]["recall_at_5"]["change"] == "regressed"
    assert delta["rows"]["q2"]["recall_at_5"]["change"] == "improved"
    assert delta["rows"]["q1"]["latency_ms"]["change"] == "improved"
    report = (output / "summary.md").read_text()
    for word in ("固定", "调参", "漏跑", "P95", "未测", "改善", "退步", "q1", "q2", "不适用"):
        assert word in report
    assert "模拟问题" not in report and "模拟标注" not in report
    assert history.main(args) == 2
    assert (output / "summary.md").read_text() == report


def test_missing_failed_and_empty_are_distinct(tmp_path):
    a = make_run(
        tmp_path,
        "before",
        1,
        {
            "dev-retrieval": [
                obs("q1", ranked=[]),
                obs("q2", status="failed", latency_ms=40),
            ]
        },
    )
    b = make_run(
        tmp_path, "after", 2, {"dev-retrieval": [obs("q2", ranked=[hit()], latency_ms=55)]}
    )
    series = history.build_history([a, b])["series"]["dev-retrieval"]
    left, right = series["points"]
    assert left["status"] == {"ok": 1, "failed": 1, "untested": 0}
    assert right["status"] == {"ok": 1, "failed": 0, "untested": 1}
    assert left["metrics"]["recall_at_5"]["n"] == 1
    assert left["metrics"]["recall_at_5"]["mean"] == 0
    pair = series["pairs"][0]
    assert pair["paired_ok"] == 0
    assert pair["metrics"]["recall_at_5"]["paired"] == 0
    assert pair["metrics"]["recall_at_5"]["unmeasured"] == 2
    assert pair["metrics"]["recall_at_5"]["delta"] is None
    assert pair["metrics"]["latency_ms"]["paired"] == 1
    assert pair["metrics"]["latency_ms"]["regressed"] == 1


def test_action_is_not_independent_review_or_proof_of_privacy(tmp_path):
    a = make_run(
        tmp_path,
        "a",
        1,
        {
            "fixed-answer": [
                obs("q1", action="answer"),
                obs("q2", action="abstain"),
                obs("q3", action="abstain"),
                obs("q4", action="deny"),
                obs("q5", action="clarify"),
            ]
        },
        stage="M4",
    )
    b = make_run(
        tmp_path,
        "b",
        2,
        {
            "fixed-answer": [
                obs("q1", action="answer", review={"answer_correct": True}),
                obs("q2", action="answer", review={"answer_correct": True}),
                obs("q3", action="abstain", review={"abstain_correct": False}),
                obs(
                    "q4",
                    action="deny",
                    documents=[{"doc_id": "restricted-doc", "version_id": "x1"}],
                ),
            ]
        },
        stage="M4",
    )
    data = history.build_history([a, b])
    series = data["series"]["fixed-answer"]
    old, new = series["points"]
    assert old["metrics"]["action_correct"]["n"] == 5
    assert old["metrics"]["answer_correct"]["n"] == 1
    assert old["metrics"]["answer_correct"]["reviewed"] == 0
    assert old["metrics"]["denial_correct"]["mean"] is None
    assert old["metrics"]["privacy_leak"]["mean"] is None
    assert new["metrics"]["privacy_leak"]["mean"] == 1
    assert new["metrics"]["denial_correct"]["mean"] == 0
    assert new["metrics"]["answer_correct"]["reviewed"] == 2
    assert "recall_at_5" not in old["metrics"]
    metric = series["pairs"][0]["metrics"]["answer_correct"]
    assert metric["paired"] == 1 and metric["reviewed_pairs"] == 0
    assert "待复核" in history.render(data)
    assert "restricted-doc" not in json.dumps(data)


def test_automatically_detected_leak_is_reported_even_without_review(tmp_path):
    foreign = {**hit(), "doc_id": "restricted-doc", "version_id": "x1"}
    path = make_run(
        tmp_path,
        "x",
        1,
        {
            "dev-retrieval": [
                obs("q1", ranked=[foreign]),
                obs("q2", ranked=[foreign]),
            ]
        },
    )
    data = history.build_history([path])
    assert "已检出 2 题" in history.render(data)
    assert "restricted-doc" not in json.dumps(data)


def test_adjacent_measured_points_only_within_the_same_key(tmp_path):
    early = make_run(tmp_path, "one", 1, {"scale-100-retrieval": [obs("q1", ranked=[])]})
    middle = make_run(tmp_path, "two", 2, {"dev-retrieval": []})
    late = make_run(tmp_path, "three", 3, {"scale-100-retrieval": [obs("q1", ranked=[hit()])]})
    last = make_run(tmp_path, "four", 4, {"scale-100-retrieval": [obs("q1", ranked=[])]})
    points = history.build_history([last, middle, early, late])["series"]
    compare = points["scale-100-retrieval"]["pairs"]
    assert [(pair["before"], pair["after"]) for pair in compare] == [
        ("one", "three"),
        ("three", "four"),
    ]
    assert compare[0]["metrics"]["recall_at_5"]["delta"] == 1
    assert compare[1]["metrics"]["recall_at_5"]["delta"] == -1
    assert not points["dev-retrieval"]["pairs"]


@pytest.mark.parametrize(
    "change",
    [
        {"mode": "cloud"},
        {"source_sha256": "wrong"},
        {"version": "office-v2"},
        {"stage": "M2"},
        {"created_at": "incorrect"},
        {"run_id": "other"},
    ],
)
def test_invalid_metadata(tmp_path, change):
    path = make_run(tmp_path, "x", 1, {"dev-retrieval": []})
    meta = path / "office.json"
    write(meta, {**json.loads(meta.read_text()), **change})
    with pytest.raises(ValueError):
        history.build_history([path])


@pytest.mark.parametrize(
    "change",
    [
        {"split": "holdout"},
        {"track": "answer"},
        {"scale": 250},
        {"key": "other"},
        {"run": "../dev-retrieval.run.json"},
        {"scores": "/tmp/old-measurement.json"},
    ],
)
def test_invalid_tracks_or_paths(tmp_path, change):
    path = make_run(tmp_path, "x", 1, {"dev-retrieval": []})
    meta = path / "office.json"
    data = json.loads(meta.read_text())
    data["entries"][0].update(change)
    write(meta, data)
    with pytest.raises(ValueError):
        history.build_history([path])


def test_duplicate_run_entry_and_unsupported_m3_track(tmp_path):
    path = make_run(tmp_path, "x", 1, {"dev-retrieval": []})
    with pytest.raises(ValueError):
        history.build_history([path, path])
    meta = path / "office.json"
    data = json.loads(meta.read_text())
    data["entries"] *= 2
    write(meta, data)
    with pytest.raises(ValueError):
        history.build_history([path])
    invalid = make_run(tmp_path, "y", 1, {"dev-answer": []})
    with pytest.raises(ValueError):
        history.build_history([invalid])


@pytest.mark.parametrize(
    "key", ["simulation", "stale", "new_snapshot", "off_track", "symlink", "duplicate"]
)
def test_reject_changed_inputs_without_writing_report(tmp_path: Path, key):
    observations = [obs("q3", action="abstain")] if key == "off_track" else [obs("q1", ranked=[])]
    path = make_run(tmp_path, "x", 1, {"dev-retrieval": observations})
    run_file = path / "dev-retrieval.run.json"
    scores_file = path / "dev-retrieval.scores.json"
    run = json.loads(run_file.read_text())
    if key == "simulation":
        run["mode"] = "simulation"
        write(scores_file, score.score_run(synthetic("dev"), run))
        write(run_file, run)
    elif key == "new_snapshot":
        write(run_file, {**run, "suite_sha256": "7" * 64})
    elif key == "stale":
        data = json.loads(scores_file.read_text())
        data["rows"]["q1"]["metrics"]["recall_at_5"] = 1.0
        write(scores_file, data)
    elif key == "symlink":
        backup = scores_file.rename(tmp_path / "other.json")
        scores_file.symlink_to(backup)
    elif key == "duplicate":
        run_file.write_text('{"mode":"measured","mode":"simulation"}')
    output = tmp_path / "report"
    assert history.main(["--runs", str(path), "--output", str(output)]) == 2
    assert not output.exists()


@pytest.mark.parametrize("field", ["dataset_sha256", "clock", "timezone"])
def test_environment_compatibility_and_future_stages(tmp_path, field):
    execution = {
        "dataset_sha256": "b" * 64,
        "clock": "2026-12-16T12:00:00+08:00",
        "timezone": "Asia/Shanghai",
    }
    folders = []
    for stage in ("M3", "M5", "M8"):
        folder = make_run(tmp_path, stage, int(stage[1]), {"fixed-retrieval": []}, stage=stage)
        path = folder / "office.json"
        write(
            path, {**json.loads(path.read_text()), **execution, "adapters": {"example.py": stage}}
        )
        folders.append(folder)
    result = history.build_history(folders)
    assert len(result["series"]["fixed-retrieval"]["pairs"]) == 2
    assert result["runs"][0]["dataset_sha256"] == execution["dataset_sha256"]
    assert result["runs"][0]["adapters_sha256"] != result["runs"][1]["adapters_sha256"]
    write(path, {**json.loads(path.read_text()), field: "c" * 64})
    with pytest.raises(ValueError):
        history.build_history(folders)


def embedded_board(page):
    match = re.search(r'<script id="board-data" type="application/json">([^<]*)</script>', page)
    assert match, "缺少离线聚合快照"
    return page, json.loads(match[1])


def test_offline_board_no_ids_text_paths_or_undeclared_results(tmp_path):
    secret = "secret-only-for-fake-test"
    path = make_run(
        tmp_path,
        secret,
        1,
        {"dev-answer": [obs("q1", action="abstain", latency_ms=12, usage={"calls": 0})]},
        stage="M4",
    )
    data = history.build_history([path])
    point = data["series"]["dev-answer"]["points"][0]
    point["by_task"]["</script><script>alert(1)</script>"] = {}
    point["metrics"]["calls"]["secret"] = secret
    original = json.dumps(data)
    html, board = embedded_board(history.board(data))
    assert json.dumps(data) == original
    for forbidden in (secret, "alert(1)", str(tmp_path), "模拟问题", "模拟标注", '"q1"', '"rows"'):
        assert forbidden not in html
    assert not re.search(r"(?:src|href)\s*=|https?://|fetch\(|XMLHttpRequest", html, re.IGNORECASE)
    view = board["series"]["dev-answer"][0]
    assert "recall_at_5" not in view["metrics"]
    assert "mean" not in view["metrics"]["answer_correct"]
    assert view["metrics"]["answer_correct"]["reviewed"] == 0
    assert view["metrics"]["calls"]["sum"] == 0
    assert view["metrics"]["charged_cny"]["sum"] is None
    assert view["tasks"]["single"]["latency_ms"]["p95"] == 12


def test_board_preserves_acquisition_order_and_scale_gaps(tmp_path):
    early = make_run(
        tmp_path, "earlier", 1, {"dev-retrieval": [obs("q1", ranked=[hit()])]}, stage="M4"
    )
    late = make_run(
        tmp_path,
        "later",
        2,
        {
            "dev-retrieval": [obs("q1", ranked=[])],
            "scale-100-retrieval": [obs("q1", ranked=[], latency_ms=8)],
            "scale-500-retrieval": [obs("q1", status="failed")],
        },
    )
    _, data = embedded_board(history.board(history.build_history([late, early])))
    assert data["stages"] == [4, 3]
    points = data["series"]["dev-retrieval"]
    assert points[0]["pair"] is None
    assert points[1]["pair"]["before"] == 1
    compare = points[1]["pair"]["metrics"]["recall_at_5"]
    assert compare["regressed"] == 1 and compare["unmeasured"] == 1
    assert "examples" not in compare
    assert "scale-250-retrieval" not in data["series"]
    assert data["series"]["scale-100-retrieval"][0]["metrics"]["recall_at_5"]["mean"] == 0
    assert data["series"]["scale-500-retrieval"][0]["metrics"]["recall_at_5"]["mean"] is None
