"""实测入账与账单核对。测试只连接隔离环境。"""

import io
from decimal import Decimal

import pytest

from backend.app.database import connect
from backend.testing import isolated_settings

pytestmark = pytest.mark.integration


def test_archive_idempotent_and_reconciliation_atomic():
    from backend.usage_admin import reconcile, record_probe

    report = {
        "time": "2026-12-16T12:25:00+08:00",
        "provider": "阿里云百炼",
        "model": "text-embedding-v4",
        "requests": 1,
        "input_count": 2,
        "dimensions": 1024,
        "revision": "v1",
        "market": "cn-beijing",
        "usage": [{"tokens": 22, "items": 2, "elapsed_ms": 330, "outcome": "ok"}],
        "passed": True,
    }
    with isolated_settings() as s:
        eid = record_probe(s, report)
        assert eid == record_probe(s, report)
        with connect(s) as db:
            assert db.execute(
                "select scope,total_tokens,estimated_cny,actual_cny from model_usage"
            ).fetchall() == [("evaluation", 22, Decimal("0.000011"), None)]
        table = f"event_id,actual_cny\n{eid},0.00000\n"
        with pytest.raises(ValueError):
            reconcile(s, io.StringIO(table + "00000000-0000-0000-0000-000000000001,2\n"))
        with connect(s) as db:
            assert db.execute("select actual_cny from model_usage").fetchone() == (None,)
        assert reconcile(s, io.StringIO(table)) == 1
        assert reconcile(s, io.StringIO(table)) == 0
        with pytest.raises(ValueError):
            reconcile(s, io.StringIO(f"event_id,actual_cny\n{eid},1\n"))
        with connect(s) as db:
            assert db.execute("select estimated_cny,actual_cny from model_usage").fetchone() == (
                Decimal("0.000011"),
                Decimal(0),
            )
