"""M7.5 无日期 TXT 表头，使用虚构文本、实际解析和范围参数，无数据库与模型依赖。"""

from datetime import date

import pytest

from backend.app.search_scope import (
    SearchScope,
    chunk_date_sql,
    extract_metadata,
    make_scoped_chunks,
    scope_sql,
)
from backend.app.text_index import parse_text

KINDS = (
    "开发日志",
    "工作日志",
    "会议纪要",
    "会议记录",
    "接口规范",
    "产品需求",
    "技术方案",
    "项目周报",
    "复盘",
    "制度",
    "变更记录",
)


def metadata(text, name="归档/记录.txt"):
    return extract_metadata(parse_text(name, text.encode("utf-8-sig")), name)


@pytest.mark.parametrize("kind", KINDS)
def test_undated_txt_supports_the_same_kinds_as_dated_headers(kind):
    raw = f"码头装卸安排\r\n  {kind}  \r\n项目：岚港\r\n作者：记录组\r\n\r\n预计 2026-06-18 卸货。"
    fields = metadata(raw)
    assert fields["title"] == {"value": "码头装卸安排", "line": 1, "source": "title_line"}
    assert fields["kind"] == {"value": kind, "line": 2, "source": "kind_line"}
    assert fields["project"] == {"value": "岚港", "line": 3, "source": "field"}
    assert fields["scope_version"] == 2
    assert "business_date" not in fields and "date_spans" not in fields

    dated = metadata(raw.replace(f"  {kind}  ", f"2026-06-16 · {kind}"))
    assert dated["kind"] == {"value": kind, "line": 2, "source": "dated_header"}
    assert dated["business_date"]["value"] == "2026-06-16"
    assert dated["scope_version"] == 1


def test_filter_by_project_kind_and_upload_day_does_not_require_business_date():
    raw = "临时调拨\n会议纪要\n作者: 港务组\n项目 : 岚港\n上传日期：2026-06-17\n正文预计 6 月 18 日到货。"
    fields = metadata(raw, "2026-06-14/晨会.TXT")
    assert fields["project"] == {"value": "岚港", "line": 4, "source": "field"}
    assert fields["kind"]["value"] == "会议纪要"
    assert "business_date" not in fields and "date_spans" not in fields
    day = date(2026, 6, 17)
    scope = SearchScope(
        project="岚港", kind="会议纪要", date_field="uploaded_at", date_from=day, date_to=day
    )
    sql, params = scope_sql("u1", "team_a", scope)
    assert params["scope_project"] == fields["project"]["value"]
    assert params["scope_kind"] == fields["kind"]["value"]
    assert params["upload_from"] == params["upload_to"] == day
    assert "scope_from" not in params and "scope_to" not in params
    assert "v.uploaded_at" in sql and not scope.filter_days and chunk_date_sql(scope) == "TRUE"


def test_author_is_a_header_marker_and_cannot_make_body_fields_or_folder_into_a_work_date():
    raw = "搬运安排\n工作日志\n作者：调度组\n\n项目：这是正文里的示例\n上传时间：2026-06-17"
    fields = metadata(raw, "2026-06-15/记录.txt")
    assert fields["kind"]["value"] == "工作日志"
    assert fields["project"] == {"source": "folder", "value": "2026-06-15", "line": None}
    assert "business_date" not in fields and "date_spans" not in fields


@pytest.mark.parametrize(
    "raw",
    [
        "工作安排\n会议纪要\n今天临时调拨，涉及项目：岚港。",
        "工作安排\n会议纪要\n\n项目：岚港",
        "工作安排\n临时摘要\n项目：岚港",
        "工作安排\n会议纪要见附件\n项目：岚港",
        "工作安排\n开发日志\n作者：  ",
        "正文只是举例。\n会议纪要\n项目：岚港",
        "这是一段说明\n临时调拨\n会议纪要\n项目：岚港",
        "上传日期：2026-06-17\n会议纪要\n项目：岚港",
    ],
)
def test_body_or_unsupported_type_does_not_open_a_txt_header(raw):
    fields = metadata(raw, "记录.txt")
    assert fields == {"scope_version": 1}


def test_undated_prefix_does_not_rewrite_locations_or_date_sections():
    raw = (
        "交接清单\r\n开发日志\r\n项目：岚港\r\n作者：验收组\r\n\r\n"
        "2026-06-11 · 开发日志\r\n入仓核验。\r\n"
        "2026-06-13 · 开发日志\r\n预计 2026-06-18 出库。"
    )
    blocks = parse_text("交接.txt", raw.encode("utf-8-sig"))
    fields = extract_metadata(blocks, "归档/交接.txt")
    assert fields["scope_version"] == 2
    assert "business_date" not in fields
    assert [(s["day"], s["start_line"], s["end_line"]) for s in fields["date_spans"]] == [
        ("2026-06-11", 6, 7),
        ("2026-06-13", 8, 9),
    ]
    chunks = make_scoped_chunks(blocks, fields, target=600)
    assert [c.start_line for c in chunks] == [1, 6, 8]
    for item in [*blocks, *chunks]:
        assert item.text == raw[item.start_char : item.end_char]
        assert item.start_line == raw[: item.start_char].count("\n") + 1
        assert item.end_line == raw[: item.end_char].count("\n") + 1


def test_explicit_work_date_is_not_lost_and_markdown_syntax_does_not_change():
    fields = metadata(
        "交接清单\n开发日志\n项目：岚港\n工作日期：2026年6月10日\n上传日期：2026-06-17"
    )
    assert fields["business_date"] == {"value": "2026-06-10", "line": 4, "source": "field"}
    assert metadata("交接清单\n开发日志\n项目：岚港", "a.md") == {"scope_version": 1}
