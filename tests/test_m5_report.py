"""报告门槛自身也要能对漏项、误放行和同源性破坏返回失败。"""

import pytest

from evaluation.e5 import ARMS, QUESTIONS
from tests.run_m5 import PARSE, _combine, _validate_e5, _validate_parse


def test_m7_promotes_six_frozen_cases_once_and_preserves_phase4():
    from tests import run_m4, run_m7
    from tests.m1 import MANIFEST

    cases, extras = run_m4.plan(run_m7.PHASE)
    assert run_m7.PHASE == 5
    assert cases == tuple(c["id"] for c in MANIFEST["cases"])
    assert len(set(cases)) == 24
    assert set(extras) == {"M4-CATALOG", "M4-CONFLICT", "M4-BATCH"}
    assert not set(cases).intersection(extras)
    assert run_m4.plan(4) == (run_m4.CASES, run_m4.EARLY)
    assert len(run_m4.CASES) == 18 and len(run_m4.EARLY) == 6
    with pytest.raises(ValueError):
        run_m4.plan(3)


def test_m7_omitted_baseline_values_are_not_replaced_from_the_manifest(monkeypatch, tmp_path):
    from tests import m4, m7_baseline, run_m3, run_m4
    from tests.office_source import read, save

    def missing(folder):
        save(folder / "diagnostics.json", {"skipped": {}, "elapsed_ms": {}})
        save(folder / "observed.json", {"observations": {}})
        save(folder / "snapshots.json", {})
        save(folder / "environment.json", {})
        return 0

    calls = []
    monkeypatch.setattr(run_m3, "collect", missing)
    monkeypatch.setattr(m4, "observe_case", calls.append)
    monkeypatch.setattr(m7_baseline, "observe_case", calls.append)
    assert run_m4.collect(tmp_path, phase=5) != 0
    diag = read(tmp_path / "diagnostics.json")
    cases, extras = run_m4.plan(5)
    assert sorted(calls) == sorted([k for k in cases if k not in run_m3.CASES] + list(extras))
    assert len(diag["status"]) == 27 and set(diag["status"].values()) == {"失败"}
    assert "阶段 5" in diag["errors"] and "E3" in diag["skipped"]
    assert not read(tmp_path / "observed.json")["observations"]
    assert "0/24" in (tmp_path / "checker.txt").read_text()


def _rows():
    prior = {k: {"id": k, "passed": True, "file_count": 1} for k in (PARSE[0], PARSE[1], PARSE[-1])}
    prior["PARSE-12"].update(
        file_count=20, completed_count=19, failed_files=["08.txt"], duplicate_imports_after_retry=0
    )
    checks = {
        i: {"id": k, "passed": True, "correct": True, "same_as_probe": True, "status": "ready"}
        for i, k in enumerate(PARSE[2:11], 3)
    }
    checks[10].update(correct=False, status="needs_review", chunks=0)
    return prior, {"hybrid": {"details": checks}}


@pytest.mark.parametrize(
    "mode", ["skip", "release", "duplicate", "wrong_body", "attempt", "failed", "swapped"]
)
def test_fixed_counts_require_observations_of_all_parse_cases(mode):
    prior, arms = _rows()
    assert _validate_parse(_combine(prior, arms))
    probes = arms["hybrid"]["details"]
    if mode == "skip":
        probes.pop(5)
    elif mode == "release":
        probes[10]["status"] = "ready"
    elif mode == "duplicate":
        prior["PARSE-12"]["duplicate_imports_after_retry"] = 1
    elif mode == "wrong_body":
        probes[9]["same_as_probe"] = False
    elif mode == "attempt":
        probes[10]["passed"] = False
    elif mode == "failed":
        probes[3]["correct"] = False
    else:
        probes[8]["id"] = prior["PARSE-01"]["id"]
        with pytest.raises(ValueError):
            _combine(prior, arms)
        return
    assert not _validate_parse(_combine(prior, arms))


@pytest.mark.parametrize(
    "field,value",
    [
        ("citation_misses", [1]),
        ("model_calls", 1),
        ("stable", False),
        ("exact", len(QUESTIONS) - 1),
        ("outcomes", {"错误放行": 1}),
        ("response_status", {}),
    ],
)
def test_e5_rejects_incomplete_or_unreliable_diagnostic_data(field, value):
    n = len(QUESTIONS)
    arms = {
        name: {
            "passed": True,
            "stable": True,
            "model_calls": 0,
            "cloud_tokens": 0,
            "retrieval_count": n,
            "outcomes": {},
            "details": _rows()[1]["hybrid"]["details"],
        }
        for name in ARMS
    }
    end = arms["hybrid"]
    end.update(
        exact=n,
        target_cited=n,
        citation_misses=[],
        sources_verified=n,
        response_status={"partial": n},
    )
    assert _validate_e5(arms)
    end[field] = value
    assert not _validate_e5(arms)
