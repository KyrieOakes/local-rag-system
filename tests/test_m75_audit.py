"""验证 M7.5 评测标签及送判原句审计，独立于冻结题集。"""

import hashlib
from types import SimpleNamespace

import pytest

from tests import office_collect, office_judge
from tests.test_m7_audit import config


def test_stage_and_ledger_cannot_cross_m7_and_m75():
    m75 = config("M7.5")
    assert office_judge.cloud_run(m75)
    assert not office_judge.cloud_run(dict(m75, stage="M7"))
    assert not office_judge.cloud_run(dict(config(), stage="M7.5"))
    assert office_judge.answer_run_id({"worker": 2}, m75["answer"]) == "M7.5-evaluation-w2"


def test_m76_stage_meter_is_independent():
    stage = config("M7.6")
    assert office_judge.cloud_run(stage)
    assert not office_judge.cloud_run(dict(stage, stage="M7.5"))
    assert office_judge.answer_run_id({"worker": 2}, stage["answer"]) == "M7.6-evaluation-w2"


def test_candidate_audit_requires_matching_version_span_and_meter(monkeypatch):
    monkeypatch.setattr(office_collect, "measure", lambda *args: [])
    text = "虚构原文。"
    data = SimpleNamespace(documents={"a": "d"}, builds={"b": "build"})
    span = {
        "document_id": "d",
        "version_id": "v",
        "build_id": "build",
        "start_char": 0,
        "end_char": len(text),
        "sha256": hashlib.sha256(text.encode()).hexdigest(),
    }

    def run(candidate, count=1):
        detail = {}
        office_collect.record_judgment(
            {"status": "ok"},
            detail,
            [{"operation": "judge_evidence", "item_count": count}],
            [{"event": "judge_evidence", "candidates": [candidate]}],
            [],
            config("M7.5")["answer"],
            "run",
            data,
            {"v": ("a", "b")},
            {"v": text},
        )
        return detail

    assert run(span)["evidence_candidates"] == [
        {"doc_id": "a", "version_id": "b", "start_char": 0, "end_char": len(text)}
    ]
    with pytest.raises(ValueError, match="计量"):
        run(span, count=2)
    with pytest.raises(ValueError, match="原句"):
        run(dict(span, end_char=1))
    with pytest.raises(office_collect.ObservationError):
        run(dict(span, build_id="other"))
