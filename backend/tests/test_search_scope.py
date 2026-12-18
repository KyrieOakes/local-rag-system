"""目录与两路召回必须受同一授权、有效版本和明确筛选约束。"""

from datetime import date

import pytest
from psycopg.rows import dict_row
from pydantic import ValidationError

from backend.app.search_scope import SearchScope, chunk_date_sql, scope_sql, unknown_dates
from backend.app.text_index import parse_text
from backend.testing import live_server
from backend.worker import _metadata, run_once
from tests.m1 import Upload, authenticated, begin, fixture, send_file
from tests.m2 import send, simulate

DAY = date(2026, 12, 12)


@pytest.mark.parametrize(
    "params",
    [
        {"owner": "u2"},
        {"date_field": "author"},
        {"date_from": "2026-02-30"},
        {"date_from": 0},
        {"uploaded_by_me": "false"},
        {"cloud_only": 1},
        {"project": " \t"},
        {"kind": "a\x00b"},
        {"date_from": DAY, "date_to": "2025-12-23"},
    ],
)
def test_invalid_filters_do_not_broaden_scope(params):
    with pytest.raises(ValidationError):
        SearchScope(**params)


def test_values_only_enter_bound_parameters():
    phrase = "a' OR true --"
    scope = SearchScope(project=phrase, kind=" 开发日志 ")
    sql, params = scope_sql("u1", "team_a", scope)
    assert phrase not in sql and phrase in params.values()
    assert "开发日志" in params.values()
    assert chunk_date_sql(scope) == "TRUE"


def test_metadata_preserves_provenance_and_never_uses_a_body_mention():
    raw = "# 评审\r\n项目：星舟\r\n类型：会议纪要\r\n计划在 2026-12-12 发版。\n~~~\n2026-12-12 · 开发日志\n~~~"
    fields = _metadata(parse_text("x.md", raw.encode()), "备份/x.md")
    assert fields["title"]["value"] == "评审"
    assert fields["project"]["value"] == "星舟" and fields["project"]["line"] == 2
    assert fields["kind"]["value"] == "会议纪要" and fields["kind"]["line"] == 3
    assert "business_date" not in fields
    path = _metadata(parse_text("a.txt", b"abc"), "folder/a.txt")["project"]
    assert path["value"] == "folder" and path["source"] == "folder"
    for text in (
        "2026-02-29 · 开发日志",
        "## 12 月 12 日",
        "正文提到 2026-12-12",
        "计划日期：2026-12-12",
    ):
        assert "business_date" not in _metadata(parse_text("a.md", text.encode()))


def test_captioned_date_headings_keep_days_but_ranges_and_prose_do_not():
    md = (
        "# 报告\n## 2026-12-10 支付联调\n旧进度\n"
        "## 2026 年 12 月 12 日 · 导入重试\n复核\n"
        "## 2026-12-13 至 2026-12-16 的计划\n尚未实施"
    )
    fields = _metadata(parse_text("a.md", md.encode()))
    assert [s["day"] for s in fields["date_spans"]] == ["2026-12-10", "2026-12-12", None]
    assert "business_date" not in _metadata(parse_text("a.txt", "2026-12-10 前安排联调".encode()))


def _scope(server, scope, user="u1", space="team_a"):
    sql, params = scope_sql(user, space, scope)
    with server.connect() as conn, conn.cursor(row_factory=dict_row) as cur:
        docs = cur.execute(f"WITH scoped AS ({sql}) SELECT * FROM scoped", params).fetchall()
        chunks = cur.execute(
            f"""
            WITH scoped AS ({sql})
            SELECT c.body FROM scoped s JOIN published_chunks c
              ON c.build_id=s.build_id AND c.document_id=s.document_id
              AND c.version_id=s.version_id AND {chunk_date_sql(scope)}
            ORDER BY s.document_id,c.ordinal
            """,
            params,
        ).fetchall()
        return docs, [r["body"] for r in chunks], unknown_dates(conn, user, space, scope)


@pytest.mark.integration
def test_baseline_dates_scope_authorization_and_unknown_dates():
    p = simulate()
    with live_server(embedding=p.client) as server, authenticated(server) as client:
        ids = {}
        for key, stamp in [
            ("A", "2026-12-11T16:00Z"),
            ("B", "2026-12-12T16:00Z"),
            ("C", "2026-12-12T15:59:59.999999Z"),
            ("D", "2026-12-12T03:15Z"),
        ]:
            server.set_time(stamp)
            [ids[key]] = send(client, [fixture(key)])
        send(client, [Upload("待确认.md", "类型：开发日志\n计划 2026-12-12 上线。".encode())])
        assert _scope(server, SearchScope()) == ([], [], 0)
        run_once(server.settings, p.client)
        filters = {"kind": "开发日志", "date_from": DAY, "date_to": DAY}
        docs, _, missing = _scope(server, SearchScope(**filters))
        assert {r["filename"] for r in docs} == {"A.md", "B.md"} and missing == 1
        assert {r["business_date"] for r in docs} == {DAY}
        assert {r["title"] for r in docs} == {"导入重试", "项目筛选"}
        docs, _, missing = _scope(
            server, SearchScope(**filters, date_field="uploaded_at", uploaded_by_me=True)
        )
        assert {r["filename"] for r in docs} == {"A.md", "C.md", "待确认.md"} and not missing
        only = SearchScope(document_ids=[ids["C"]["document_id"]] * 2)
        assert len(_scope(server, only)[0]) == 1
        assert _scope(server, only, user="u2") == ([], [], 0)
        assert _scope(server, SearchScope(), space="team_x") == ([], [], 0)
        with server.connect() as db:
            db.execute("INSERT INTO memberships VALUES('u2','team_a','reader',true)")
            db.execute("UPDATE memberships SET enabled=false WHERE user_id='u1'")
        assert len(_scope(server, only, user="u2")[0]) == 1
        assert _scope(server, SearchScope(uploaded_by_me=True), user="u2") == ([], [], 0)
        assert _scope(server, SearchScope(**filters)) == ([], [], 0)
        assert not p.calls


@pytest.mark.integration
def test_multi_day_chunks_need_a_matching_entry_not_just_a_document():
    p = simulate()
    with live_server(embedding=p.client) as server, authenticated(server) as client:
        md = "# 日志\n项目：星舟\n类型：开发日志\n## 2026-12-10\n旧进度\n## 2026年12月12日\n新记录\n### 小结\n周末安排"
        txt = "\ufeff项目：星舟\r\n2026-12-10 · 开发日志\r旧事项\n2026-12-12 · 开发日志\r\n新事项"
        send(client, [Upload("别的目录/x.md", md.encode()), Upload("y.txt", txt.encode())])
        send(client, [Upload("星舟/z.txt", "计划在 2026-12-12 发版。".encode())])
        run_once(server.settings, p.client)
        docs, chunks, missing = _scope(
            server, SearchScope(project="星舟", date_from=DAY, date_to=DAY)
        )
        assert len(docs) == 2 and all(d["business_date"] == DAY for d in docs)
        assert missing == 1
        text = "".join(chunks)
        assert all(t in text for t in ("新记录", "周末安排", "新事项"))
        assert "旧" not in text and "发版" not in text
        for filters in (
            {"date_from": "2026-12-11", "date_to": "2026-12-11"},
            {"date_to": "2026-12-09"},
            {"date_from": "2026-12-13"},
        ):
            assert _scope(server, SearchScope(**filters)) == ([], [], 1)
        docs, _, missing = _scope(server, SearchScope(date_from="2026-12-10", date_to=DAY))
        assert len(docs) == 2 and all(d["business_date"] is None for d in docs)
        assert len(_scope(server, SearchScope(project="星舟"))[0]) == 3
        assert _scope(server, SearchScope(project="别的目录")) == ([], [], 0)
        assert not p.calls


@pytest.mark.integration
def test_legacy_m2_multiday_text_does_not_leak_under_first_recorded_date():
    from psycopg.types.json import Jsonb

    p = simulate()
    with live_server(embedding=p.client) as server, authenticated(server) as client:
        log = "2026-12-12 · 开发日志\r\n首日工作"
        multi = log + "\r\n2026-12-13 · 开发日志\r\n其他日期工作"
        send(client, [Upload("单日.txt", log.encode()), Upload("多日.txt", multi.encode())])
        run_once(server.settings, p.client)
        # M2 只记录第一条日期的文档级元数据，单日资料应保留，多日期资料不做无依据推断。
        with server.connect() as db:
            old = {"business_date": {"line": 1, "source": "dated_header", "value": "2026-12-12"}}
            db.execute("UPDATE index_builds SET metadata=%s", (Jsonb(old),))
        docs, chunks, unknown = _scope(server, SearchScope(date_from=DAY, date_to=DAY))
        assert [d["filename"] for d in docs] == ["单日.txt"]
        assert unknown == 1 and "其他日期工作" not in "".join(chunks)
        assert len(_scope(server, SearchScope())[0]) == 2


@pytest.mark.integration
def test_ambiguous_heading_ends_first_date_and_explicit_project_header_wins():
    p = simulate()
    with live_server(embedding=p.client) as server, authenticated(server) as client:
        log = "项目：星舟\n2026-12-12 · 开发日志\n确认事项\n## 12 月 13 日\n未定年份"
        send(client, [Upload("备份/z.md", log.encode())])
        run_once(server.settings, p.client)
        docs, chunks, unknown = _scope(
            server, SearchScope(date_from=DAY, date_to=DAY, project="星舟")
        )
        assert len(docs) == 1 and unknown == 0
        assert "确认事项" in "".join(chunks) and "未定年份" not in "".join(chunks)


@pytest.mark.integration
def test_batch_pins_original_version_and_explicit_cloud_limits():
    p = simulate()
    with live_server(embedding=p.client) as server, authenticated(server) as client:
        first = fixture("A")
        [original] = send(client, [first], mode="cloud")
        run_once(server.settings, p.client)
        assert len(_scope(server, SearchScope(cloud_only=True))[0]) == 1
        changed = Upload(first.name, "新版本".encode(), original["version_id"])
        batch = begin(client, [changed])
        current = send_file(client, batch, 1, changed)
        assert _scope(server, SearchScope(batch_id=batch)) == ([], [], 0)
        assert _scope(server, SearchScope(cloud_only=True)) == ([], [], 0)
        [prior], _, _ = _scope(server, SearchScope())
        assert prior["processing_mode"] == "local"
        assert str(prior["version_id"]) == original["version_id"]
        run_once(server.settings, p.client)
        [new], _, _ = _scope(server, SearchScope(batch_id=batch))
        assert str(new["version_id"]) == current["version_id"]
        again = Upload(first.name, b"newer", current["version_id"])
        send(client, [again])
        run_once(server.settings, p.client)
        assert _scope(server, SearchScope(batch_id=batch)) == ([], [], 0)
