"""E1 只测固定语料的切块，分开检查分母、证据判定和实际输出。"""

import json

import pytest

from evaluation import e1


def test_complete_evidence_and_dedupe():
    # 第一个片段只覆盖半句话。第二、第三个片段重复覆盖同一证据。
    top = [
        ("a.txt", 0, 9),
        ("a.txt", 5, 20),
        ("a.txt", 4, 19),
        ("b.txt", 4, 18),
        ("a.txt", 20, 30),
        ("c.txt", 0, 10),
    ]
    score = e1.score_hits(top, [("a.txt", 5, 10), ("c.txt", 1, 8)])
    assert score["recall_at_5"] == 0.5
    assert score["mrr_at_10"] == 0.5
    assert score["covered"] == [1]
    assert score["document_recall_at_5"] == 0.5
    assert score["document_mrr_at_10"] == 1
    assert e1.score_hits([], [("a.txt", 5, 10)])["mrr_at_10"] == 0


def test_e1_fails_if_annotation_has_moved():
    with pytest.raises(ValueError):
        e1.locate({"a.md": "# 日志\n事实已变更\n"}, ["a.md", 2, "旧事实"])


def test_e1_variants_are_comparable():
    report = e1.run()
    assert report["dataset"]["version"] == "e1-v1"
    assert report["dataset"]["documents"] == 5
    assert report["dataset"]["questions"] == 20
    assert report["dataset"]["groups"] == 27
    assert report["dataset"]["sha256"] == (
        "d30c8805a2392653b368fef6c3139c55010b77b9e3909cdc65ca332dc6a86b03"
    )
    variants = report["variants"]
    assert {(v["strategy"], v["target"], v["overlap"]) for v in variants.values()} == {
        ("fixed", 300, 0),
        ("structure", 300, 0),
        ("structure", 600, 0),
        ("structure", 300, 0.1),
        ("structure", 600, 0.1),
    }
    for v in variants.values():
        assert len(v["scores"]) == report["dataset"]["questions"]
        assert v["scores"].keys() == variants["fixed300"]["scores"].keys()
        assert v["chunks"] > 5
        assert v["estimated_tokens"] > 0 and v["index_bytes"] > 0
        assert v["location_success"] == 1
        for metric in ("recall_at_5", "mrr_at_10", "document_recall_at_5", "document_mrr_at_10"):
            scores = [s[metric] for s in v["scores"].values()]
            assert v[metric] == pytest.approx(sum(scores) / len(scores))
            assert 0 <= v[metric] <= 1
    assert (
        variants["structure300"]["estimated_tokens"]
        < variants["structure300_10"]["estimated_tokens"]
    )
    assert variants["structure300"]["chunks"] > variants["structure600"]["chunks"]
    assert "Recall@5" in e1.summary(json.loads(json.dumps(report)))
