"""办公格式与文字版同题，检查真实服务返回的数据和重连复用。"""

import json

import pytest

from tests import m5_demo


def test_demo_inputs_are_real_formats_and_have_text_twins():
    review = m5_demo.review_files()
    batch = m5_demo.batch_files()
    assert review.keys() == m5_demo.review_files(False).keys() == set("ABCDEF")
    assert batch.keys() == m5_demo.batch_files(False).keys() == {"OLD", "P", "Q", "R", "S", "T"}
    assert all(review[k].content.startswith(b"PK\x03\x04") for k in "ADF")
    assert all(review[k].content.startswith(b"%PDF-") for k in "BCE")
    assert all(batch[k].content.startswith(b"PK\x03\x04") for k in "PQ")
    assert all(batch[k].content.startswith(b"%PDF-") for k in "RS")
    assert all(f.name.endswith((".md", ".txt")) for f in m5_demo.batch_files(False).values())


@pytest.mark.integration
def test_both_demos_hold_for_office_and_text_pairs():
    data = m5_demo.run()
    assert data["passed"], data
    assert data["paired"] == {"review": True, "batch": True}
    for mode in ("text", "office"):
        review = data[mode]["review"]
        batch = data[mode]["batch"]
        assert review["business"] == ["A", "B"]
        assert review["uploaded"] == ["A", "C"]
        assert review["years"] == [2025, 2026]
        assert review["year_choice"] == ["A", "B"]
        assert review["meetings"] == ["D", "E"]
        assert review["meeting_choice"] == ["E"]
        assert review["sse"]["done"] == 1
        assert batch["initial"] == [0, 0, 5]
        assert batch["early"] == [1, 0, 4]
        assert batch["partial"] == [4, 1, 0]
        assert batch["complete"] == [5, 0, 0]
        assert batch["reconnected"] and batch["before_after_stable"]
        assert batch["comparison"] == ["P", "Q"]
        assert batch["retried"] == ["T"] and batch["new_versions"] == 1
        assert batch["failure"] == "size_mismatch"
        assert batch["old_visible"] is False
        assert review["model_calls"] == batch["model_calls"] == 0
    assert data["office"]["batch"]["image_page"] == 3
    first = data["office"]["review"]["events"][0]
    assert len(first["citations"]) == first["quotes"]
    anchors = {c["file"]: c["locator"] for c in first["citations"]}
    assert anchors["A"]["paragraph"] == 3 and anchors["B"]["page"] == 1
    assert all(len(c["sha256"]) == 64 and "quote" not in c for c in first["citations"])
    report = m5_demo.summary(data)
    assert "上传" in report and "复核" in report
    payload = report + json.dumps(data, ensure_ascii=False)
    assert not any(
        secret in payload for secret in ("Bearer ", "mock-only", "access_token", "周三上线")
    )
