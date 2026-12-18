"""办公集采集与计分隔离，使用合成反例，日常回归不探查固定组题意。"""

from types import SimpleNamespace

import pytest

from tests.office_collect import ObservationError, ranked, references, request_body
from tests.office_source import checked, load_snapshot


def test_verify_whitelist_rejects_rewritten_hash_traversal_and_link(tmp_path):
    import hashlib

    p = tmp_path / "a"
    p.write_bytes(b"1")
    digest = hashlib.sha256(b"1").hexdigest()
    assert checked(tmp_path, "a", digest).read_bytes() == b"1"
    (tmp_path / "b").symlink_to("a")
    for name in ("../a", "b", str(p), "a/../a"):
        with pytest.raises(ValueError):
            checked(tmp_path, name, digest)
    p.write_bytes(b"0")
    with pytest.raises(ValueError):
        checked(tmp_path, "a", digest)


@pytest.mark.parametrize(
    "split,scale", [("holdout", None), ("fixed", 100), ("dev", 200), ("../dev", None)]
)
def test_reject_ineligible_splits(split, scale):
    with pytest.raises(ValueError):
        load_snapshot(split, scale)


def test_system_input_includes_only_question_and_explicit_scope():
    question = {
        "id": "irrelevant",
        "question": "按我勾选的文件汇总",
        "task": "fuzzy",
        "user_id": "u1",
        "space_id": "team_a",
        "scope": {"document_ids": ["a"], "batch_id": "b"},
        "tags": ["no"],
        "eval_tracks": ["answer"],
        "expected_action": "clarify",
    }
    mapping = SimpleNamespace(documents={"a": "actual-a"}, batches={"b": "actual-b"})
    expected = {
        "question": question["question"],
        "space_id": "team_a",
        "scope": {"document_ids": ["actual-a"], "batch_id": "actual-b"},
        "allow_cloud": False,
    }
    assert request_body(question, mapping, "answer") == expected
    assert request_body(question, mapping, "retrieval") == {
        **expected,
        "allow_rerank": False,
        "limit": 10,
    }
    assert question["scope"]["document_ids"] == ["a"]
    for scope in ({"author_id": "a"}, {"cloud_only": True}, {"document_ids": ["missing"]}):
        with pytest.raises(ValueError):
            request_body({**question, "scope": scope}, mapping, "retrieval")


def test_retrieval_preserves_duplicates_ranks_and_real_offsets():
    hit = {"document_id": "A", "version_id": "B", "start_char": 1, "end_char": 4, "body": "abc"}
    refs = {"B": ("doc", "version")}
    span = {"doc_id": "doc", "version_id": "version", "start_char": 1, "end_char": 4}
    assert ranked([hit, hit], refs) == [span, span]
    assert ranked([], refs) == []
    with pytest.raises(ObservationError):
        ranked([hit], {})


def test_scan_all_returned_versions_including_non_final_sources():
    maps = SimpleNamespace(documents={"doc": "D"}, versions={"v": "V"}, builds={"v": "K"})
    reverse = {"V": ("doc", "v")}
    valid = {"version_id": "V", "document_id": "D", "build_id": "K"}
    references({"sources": [valid]}, maps, reverse)
    for bad in ({"version_id": "old"}, {"document_id": "other"}, {"build_id": "changed"}):
        with pytest.raises(ObservationError):
            references({"sources": [valid, {**valid, **bad}]}, maps, reverse)


def test_measured_spans_are_not_inferred_from_text_matches():
    from tests.office_collect import verify_spans

    item = {
        "version_id": "v",
        "quote": "雨过",
        "locator": {"start_line": 2, "end_line": 2, "start_char": 4, "end_char": 6},
    }
    original = {"v": "雨过\r\n雨过"}
    verify_spans([item], original, "quote")
    for field, value in (("start_line", 1), ("end_line", 1), ("start_char", 0), ("end_char", 5)):
        changed = {**item, "locator": {**item["locator"], field: value}}
        with pytest.raises(ObservationError):
            verify_spans([changed], original, "quote")


def test_reject_unmeasured_or_label_injected_office_records():
    from tests.office_report import consistent

    suite = SimpleNamespace(
        questions={
            "q": {"eval_tracks": ["retrieval", "answer"]},
            "absent": {"eval_tracks": ["answer"]},
        }
    )
    valid = {"id": "q", "status": "ok", "ranked": [], "usage": {"calls": 0}}
    details = {"q": {}}
    consistent([valid], details, suite, "retrieval")
    for rows, track in [
        ([], "retrieval"),
        ([valid, valid], "retrieval"),
        ([{**valid, "review": {"answer_correct": True}}], "retrieval"),
        ([{**valid, "usage": {"calls": 1}}], "retrieval"),
        ([{**valid, "action": "answer"}], "retrieval"),
        ([valid], "answer"),
    ]:
        with pytest.raises(ValueError):
            consistent(rows, details, suite, track)


def test_indexed_evidence_cannot_join_across_chunks_or_versions():
    from tests.office_report import indexed

    evidence = {"version_id": "v", "start_char": 3, "end_char": 7}
    suite = SimpleNamespace(
        questions={"q": {"eval_tracks": ["retrieval"]}},
        gold={"q": {"evidence_groups": [{"alternatives": [evidence]}]}},
    )
    snap = {"boundaries": {"v": [[0, 4], [4, 8]], "old": [[0, 8]]}}
    assert indexed(suite, snap) == (0, 1)
    snap["boundaries"]["v"].append([3, 7])
    assert indexed(suite, snap) == (1, 1)


def test_archive_must_be_present_before_replaying_m3(monkeypatch, tmp_path):
    from tests import run_office

    monkeypatch.setattr(run_office, "BACKUP", tmp_path / "missing.tar.gz")
    with pytest.raises(ValueError, match="归档"), run_office.source("M3"):
        pytest.fail("不能使用当前版本冒充 M3")
