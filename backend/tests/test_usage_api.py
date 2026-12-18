"""用量统计及脱敏导出。仅集成用例访问临时数据库和回环 HTTP。"""

import csv
from datetime import UTC, datetime
from decimal import Decimal
from io import StringIO

import pytest

from backend.app.usage_api import Filters, csv_cell, selection

TODAY = datetime(2026, 12, 15, 16, 1, tzinfo=UTC)


def test_shanghai_calendar_and_bound_parameters():
    f = Filters(space_id="team_a", days=2, model="a' OR true --")
    clause, args = selection(f, "u1", TODAY)
    assert f.model not in clause
    assert f.model in args
    # 上海 12 月 16 日凌晨起算最近 2 个自然日，截止 17 日零点之前。
    assert datetime(2026, 12, 14, 16, tzinfo=UTC) in args
    assert datetime(2026, 12, 16, 16, tzinfo=UTC) in args
    _, args = selection(Filters(space_id="team_a", days=0, scope="all"), "u1", TODAY)
    assert set(args) == {"u1", "team_a"}


@pytest.mark.parametrize("raw", ["=A1", "+1", " -1", "\t@x", "\n=x", "＝99", "\ufeff +10"])
def test_neutralize_spreadsheet_formulas(raw):
    assert csv_cell(raw) == "'" + raw


def test_csv_preserves_cost_precision_and_unknown():
    assert csv_cell(Decimal("1E-12")) == "0.000000000001"
    assert csv_cell(Decimal("0.000000000000")) == "0.000000000000"
    assert csv_cell(None) == ""
    assert csv_cell(TODAY) == "2026-12-16T00:01:00+08:00"


@pytest.fixture
def ledger():
    from backend.testing import live_server
    from tests.m1 import authenticated

    with live_server() as server, authenticated(server) as client:
        server.set_time(TODAY.isoformat())
        with server.connect() as db:
            db.execute("""
                INSERT INTO model_usage
                  (started_at,space_id,user_id,scope,provider,model,operation,profile,run_id,status,
                   attempt,latency_ms,token_source,input_tokens,output_tokens,total_tokens,
                   estimated_cny,actual_cny,provider_request_id)
                VALUES
                ('2026-12-15 16:00Z','team_a','u1','app','test','a','embed','v1','r1','failed',
                   1,120,'unknown',NULL,NULL,NULL,NULL,NULL,'internal'),
                ('2026-12-15 16:01Z','team_a','u1','app','test','a','embed','v1','r1','success',
                   2,80,'provider',11,0,11,0.000000000001,0,'internal'),
                ('2026-12-15 16:01Z','team_a','u1','app','test','b','chat','v1','r1','unknown',
                   1,NULL,'estimated',100,20,120,NULL,NULL,'internal'),
                ('2026-12-15 15:59Z','team_a','u1','app','test','b','chat','v2','r2','pending',
                   1,NULL,'unknown',NULL,NULL,NULL,NULL,NULL,'internal'),
                ('2026-12-15 16:01Z','team_a','u1','evaluation','test','=A1','embed','v1','r3','success',
                   1,0,'provider',7,NULL,7,0.000000000002,NULL,'internal'),
                ('2026-12-15 16:01Z','team_a','u2','app','test','other','embed','v1','r1','success',
                   1,0,'provider',99,99,198,1,1,'internal'),
                ('2026-12-15 16:01Z','team_x','u1','app','test','foreign','embed','v1','r1','success',
                   1,0,'provider',99,99,198,1,1,'internal')
            """)
        yield server, client


@pytest.mark.integration
def test_usage_totals_and_grouping(ledger):
    _, client = ledger
    params = {"space_id": "team_a", "days": 1}
    data = client.get("usage", params=params).raise_for_status().json()
    summary = data["summary"]
    assert summary["calls"] == 3
    assert summary["succeeded"] == summary["failed"] == summary["unknown"] == 1
    assert summary["input_tokens"] == summary["total_tokens"] == 11
    assert summary["output_tokens"] == 0 and summary["missing_tokens"] == 2
    assert summary["retries"] == 1 and summary["avg_latency_ms"] == 100
    assert summary["estimated_cny"] == 1e-12 and summary["unpriced"] == 2
    assert summary["actual_cny"] == 0 and summary["unbilled"] == 2
    assert {row["label"] for row in data["groups"]} == {"a", "b"}
    assert all(row["started_at"].startswith("2026-12-16T") for row in data["recent"])
    [estimated] = [r for r in data["recent"] if r["model"] == "b"]
    assert estimated["total_tokens"] is None
    assert "internal" not in str(data)
    for key in ("operation", "profile", "run"):
        result = client.get("usage", params={**params, "group_by": key}).raise_for_status().json()
        assert len(result["groups"]) == 2 and result["summary"] == summary
    daily = client.get(
        "usage", params={**params, "group_by": "day", "days": 0, "scope": "all"}
    ).json()
    assert {r["label"]: r["calls"] for r in daily["groups"]} == {"2026-12-15": 1, "2026-12-16": 4}
    assert daily["summary"]["estimated_cny"] == 3e-12
    assert daily["summary"]["total_tokens"] == 18


@pytest.mark.integration
def test_usage_filters_invalid_dates_and_no_observations(ledger):
    _, client = ledger
    params = {
        "space_id": "team_a",
        "days": 1,
        "start_date": "2026-12-15",
        "end_date": "2026-12-15",
        "operation": "chat",
        "model": "b",
        "run_id": "r2",
        "profile": "v2",
    }
    data = client.get("usage", params=params).raise_for_status().json()
    assert data["summary"]["calls"] == data["summary"]["unknown"] == 1
    assert data["summary"]["total_tokens"] is None
    assert data["summary"]["actual_cny"] is None
    assert data["summary"]["avg_latency_ms"] is None
    empty = client.get("usage", params={**params, "run_id": "no-match"}).json()
    assert empty["summary"]["calls"] == 0
    assert empty["summary"]["total_tokens"] is None and empty["summary"]["estimated_cny"] is None
    assert not empty["recent"] and not empty["groups"]
    for key, value in (
        ("start_date", "2026-12-16"),
        ("model", "a\x00b"),
        ("scope", "bad"),
        ("days", -1),
        ("group_by", "arbitrary"),
    ):
        assert client.get("usage", params={**params, key: value}).status_code == 422


@pytest.mark.integration
def test_full_csv_filters_and_recent_limit(ledger):
    server, client = ledger
    with server.connect() as db:
        db.execute("""
            INSERT INTO model_usage
              (started_at,space_id,user_id,provider,model,operation,profile,run_id,status)
            SELECT '2026-12-15 16:01Z','team_a','u1','test','c','embed','v3','r4','success'
            FROM generate_series(1,101)
        """)
    params = {"space_id": "team_a", "scope": "all", "days": 0}
    assert len(client.get("usage", params=params).json()["recent"]) == 50
    response = client.get("usage/export", params=params).raise_for_status()
    assert response.content.startswith(b"\xef\xbb\xbf")
    rows = list(csv.DictReader(StringIO(response.content.decode("utf-8-sig"))))
    assert len(rows) == len({r["event_id"] for r in rows}) == 106
    assert {"space_id", "user_id", "provider_request_id", "build_ids"}.isdisjoint(rows[0])
    assert not {"other", "foreign"} & {r["model"] for r in rows}
    [sim] = [r for r in rows if r["scope"] == "evaluation"]
    assert sim["model"] == "'=A1" and sim["estimated_cny"] == "0.000000000002"
    assert sim["actual_cny"] == ""
    [est] = [r for r in rows if r["token_source"] == "estimated"]
    assert est["total_tokens"] == "120"
    only = client.get("usage/export", params={**params, "scope": "evaluation"}).content
    assert list(csv.DictReader(StringIO(only.decode("utf-8-sig")))) == [sim]


@pytest.mark.integration
def test_usage_authorization_rechecked(ledger):
    server, client = ledger
    with server.connect() as db:
        db.execute("UPDATE memberships SET enabled=false WHERE user_id='u1'")
    for endpoint in ("usage", "usage/export"):
        for space in ("team_a", "team_x"):
            assert client.get(endpoint, params={"space_id": space}).status_code == 403
        assert (
            client.get(
                endpoint, params={"space_id": "team_a"}, headers={"Authorization": ""}
            ).status_code
            == 401
        )
