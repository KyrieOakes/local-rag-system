"""Bank 外部集的 M5 适配器只做隔离导入。这里的题号、定位和文字均为合成数据。"""

import json
from io import BytesIO
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image

from tests import run_bank_m5 as bank


def test_reject_changed_archive_and_inventory_before_upload(tmp_path):
    path = tmp_path / "fake.zip"
    path.write_bytes(b"unsafe")
    with pytest.raises(ValueError, match="ZIP"):
        bank.load_source(path)
    with pytest.raises(ValueError, match="清单"):
        bank.load_source(path, path)


def test_split_whole_topics_and_audit_common_links():
    rows = [
        ("VER-001", "版本更新", {1, 21, 28}),
        ("BF-001", "基础事实", {26, 30}),
        ("VER-002", "版本更新", {21, 33, 35}),
        ("MH-001", "多跳检索", {34, 36, 30}),
    ]
    data = bank.split(rows)
    assert data == bank.split(rows[::-1])
    assert data["dev"]["ids"] == ["BF-001", "VER-001"]
    assert data["candidate_holdout"]["ids"] == ["MH-001", "VER-002"]
    assert data["shared_documents"] == ["A21", "A30"]
    assert not data["shared_families"]
    assert data["dev"]["only_common"] == 1
    assert data["candidate_holdout"]["categories"].get("基础事实", 0) == 0
    assert not data["human_verified"]
    for invalid in (rows[0], ("MH-002", "多跳检索", {9, 33}), ("MH-003", "多跳检索", {101})):
        with pytest.raises(ValueError):
            bank.split([*rows, invalid])


def test_preview_bound_to_same_build_and_version():
    stream = BytesIO()
    Image.new("RGB", (32, 16), "white").save(stream, "PNG")
    headers = {"X-Document-Version": "v", "X-Build-Id": "b", "Content-Type": "image/png"}
    response = httpx.Response(200, content=stream.getvalue(), headers=headers)
    assert bank.preview(response, "v", "b") == "white"
    assert bank.preview(response, "v2", "b") == "invalid"
    assert bank.preview(response, "v", "b2") == "invalid"
    assert (
        bank.preview(httpx.Response(200, content=b"broken", headers=headers), "v", "b") == "invalid"
    )


def _parsed():
    text = "合成样例4未签收"
    block = {
        "locator": {"page": 1, "bbox": [0.1, 0.2, 0.8, 0.3]},
        "text": text,
        "start_char": 0,
        "end_char": len(text),
        "kind": "paragraph",
    }
    pages = [{"page": 1, "route": "native", "layout": False, "ocr_calls": 0}]
    return {"text": text, "blocks": [block], "pages": pages}, [block.copy()]


def test_requires_real_page_original_and_full_index_not_merely_parsed_text():
    parsed, chunks = _parsed()
    ref = parsed["text"] + "5"
    result = bank.page(1, ref, parsed, chunks, published=True, image="ink")
    assert result["locatable"] and result["missing_chars"] == 1
    assert "合成样例" not in json.dumps(result, ensure_ascii=False)
    for published, image, candidates in (
        (True, "invalid", chunks),
        (False, "ink", chunks),
        (True, "ink", []),
        (True, "ink", [dict(chunks[0], text="篡改")]),
        (True, "ink", [dict(chunks[0], locator={"page": 2, "bbox": [0, 0, 1, 1]})]),
        (True, "ink", [dict(chunks[0], locator={"page": 1, "bbox": [0.5, 0, 0.2, 1]})]),
        (True, "ink", [dict(chunks[0], text=ref[:2], end_char=2)]),
    ):
        row = bank.page(1, ref, parsed, candidates, published=published, image=image)
        assert not row["locatable"]


def test_blank_does_not_count_as_locatable_or_hide_visible_ink():
    parsed = {"pages": [{"page": 1, "route": "blank"}], "blocks": [], "text": ""}
    row = bank.page(1, "", parsed, [], published=True, image="white")
    assert row["blank_verified"] and not row["locatable"]
    assert not bank.page(1, "", parsed, [], published=True, image="ink")["blank_verified"]
    assert not bank.page(1, "文字", parsed, [], published=True, image="white")["blank_verified"]


def test_order_difference_is_visible_even_if_character_counts_match():
    parsed, chunks = _parsed()
    row = bank.page(1, parsed["text"][::-1], parsed, chunks, published=True, image="ink")
    assert row["missing_chars"] == row["extra_chars"] == 0
    assert not row["sequence_equal"]
    assert row["comparison"] == "content_order"
    assert bank._comparison("内容，保留", "内容保留，") == "symbol_order"
    assert bank._comparison("费用8.25元", "费用825元") == "characters"
    assert bank._comparison("同一行", "同一行") == "equal"


def test_cell_comparison_preserves_literal_pipe_and_tracks_display_difference():
    parsed, _ = _parsed()
    block = parsed["blocks"][0]
    cells = ["左|列", "右列"]
    block.update(kind="table_row", cells=cells, text=" | ".join(cells))
    block["locator"].update(table=1, row=1, cell_boxes=[[0.1, 0.2, 0.5, 0.3], [0.5, 0.2, 0.8, 0.3]])
    parsed["text"] = block["text"]
    block["end_char"] = len(block["text"])
    row = bank.page(1, "左|列右列", parsed, [block.copy()], published=True, image="ink")
    assert row["sequence_equal"] and row["locatable"]
    assert row["comparison_display"] == "characters"
    assert row["table_separators"] == 1 and row["table_cells"] == 2
    block["cells"] = ["篡改", "右列"]
    row = bank.page(1, "左|列右列", parsed, [block.copy()], published=True, image="ink")
    assert not row["locatable"] and not row["sequence_equal"]


def test_only_within_one_row_differences_are_separately_explained():
    parts = [
        {"kind": "paragraph", "text": "导言"},
        {"kind": "table_row", "cells": ["左列", "右"], "locator": {"table": 1, "row": 2}},
        {"kind": "table_row", "cells": ["甲", "乙"], "locator": {"table": 1, "row": 3}},
    ]
    assert bank._row_differences("导言左右列甲乙", parts) == [[1, 2]]
    assert not bank._row_differences("导言左列甲右乙", parts)
    assert not bank._row_differences("言导左列右甲乙", parts)


def test_cell_recheck_flips_vertical_axis_and_never_saves_text():
    def bounded(left, bottom, right, top):
        assert (bottom, top) == pytest.approx((300, 400))
        assert right - left == pytest.approx(50)
        return "左 列" if left == 0 else "与原文不符"

    rows = [
        {
            "locator": {
                "table": 1,
                "row": 3,
                "cell_boxes": [[0, 0.2, 0.5, 0.4], [0.5, 0.2, 1, 0.4]],
            },
            "cells": ["左列", "右列"],
        }
    ]
    textpage = SimpleNamespace(get_text_bounded=bounded)
    assert bank._cell_differences(rows, textpage, 100, 500) == [[1, 3, 2]]


@pytest.mark.parametrize("review", [False, True])
def test_collect_same_version_and_redact_review_messages(review):
    parsed, chunks = _parsed()
    parsed.update(
        document_id="d",
        version_id="v",
        build_id="b",
        quality="needs_review" if review else "ok",
        review=["未识别行 不允许输出"] if review else [],
    )
    source = b"synthetic pdf body"
    doc = bank.Document("A01", bank.Upload("A01.pdf", source), [parsed["text"]])
    item = {"document_id": "d", "version_id": "v", "status": "received"}

    def transport(request):
        assert request.method == "GET" and request.url.params["version_id"] == "v"
        headers = {"X-Document-Version": "v"}
        target = request.url.path.removeprefix("/documents/d/")
        if target == "content":
            return httpx.Response(200, content=source, headers=headers)
        if target == "index":
            return httpx.Response(
                200,
                json={
                    "index_status": "needs_review" if review else "ready",
                    "version_id": "v",
                    "processing_mode": "local",
                    "active_version_id": None if review else "v",
                    "active_build_id": None if review else "b",
                    "chunks": [] if review else chunks,
                    "chunk_count": 0 if review else 1,
                },
            )
        assert request.url.params.get("build_id") == (None if review else "b")
        if target == "parsed":
            return httpx.Response(200, json=parsed)
        assert target == "pages/1"
        stream = BytesIO()
        Image.new("RGB", (16, 16), "black").save(stream, "PNG")
        headers.update({"Content-Type": "image/png", "X-Build-Id": "b"})
        return httpx.Response(200, content=stream.getvalue(), headers=headers)

    with httpx.Client(
        base_url="http://localhost", transport=httpx.MockTransport(transport)
    ) as client:
        row = bank._inspect(client, doc, item)
    assert not row["issues"] and row["original_verified"]
    assert row["pages"][0]["locatable"] is not review
    assert row["reasons"] == (["未识别行"] if review else [])
    data = json.dumps(row, ensure_ascii=False)
    assert all(s not in data for s in ("合成样例", "不允许输出", "synthetic pdf", "A01.pdf"))
    assert bank.totals([row])["flagged"] == (["A01"] if review else [])


def test_output_never_replaces_existing_report(tmp_path):
    (tmp_path / "summary.md").write_text("original")
    with pytest.raises(FileExistsError):
        bank.run(tmp_path)
    assert (tmp_path / "summary.md").read_text() == "original"
