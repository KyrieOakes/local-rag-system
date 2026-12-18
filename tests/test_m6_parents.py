"""向量分组不能跨空间、日期、版本，也不能把父级当成新证据。"""

import pytest


def test_duplicate_parent_votes_share_one_original():
    from evaluation.m6_parents import expand

    a, b, c, d = [
        {"version_id": "v", "start_char": 10 * i, "end_char": 10 * i + 9} for i in range(4)
    ]
    raw = {"fused": [a, b, c], "dense": [b]}
    assert expand(raw, []) == [a, b, c]
    out = expand(raw, [[d, b], [d, b]])
    assert len(out) == 4 and out.count(d) == 1 and out.count(b) == 1
    assert set(map(id, out)) == set(map(id, [a, b, c, d]))
    assert out.index(b) < out.index(a)
    with pytest.raises(ValueError):
        expand(raw, [[a, a]])


@pytest.mark.integration
def test_parent_expansion_obeys_tenant_and_day_and_does_not_leak_vectors():
    from unittest.mock import patch

    from backend.app import search as service
    from backend.app.local_index import index_batch
    from backend.testing import live_server
    from backend.tests.test_local_retrieval import answer, local
    from backend.worker import run_once
    from tests.m1 import Upload, authenticated
    from tests.m2 import send
    from tests.m6_parent_capture import _leaders, probe

    lm = local(answer)
    calls = []
    diary = "# 任务\n## 2026-01-01 记录\n红茶\n## 2026-01-02 记录\n绿茶"
    with (
        patch.object(service, "SearchRange", probe(calls)),
        live_server(embedding=lm) as server,
        authenticated(server) as c,
    ):
        send(c, [Upload("日记.md", diary.encode())])
        with authenticated(server, "u2") as other:
            send(
                other,
                [Upload("日记.md", diary.replace("红茶", "保密").encode())],
                space_id="team_x",
            )
        run_once(server.settings, lm)
        assert index_batch(server.settings, lm) > 0
        assert index_batch(server.settings, lm) > 0
        filters = service.SearchScope(date_from="2026-01-01", date_to="2026-01-01")
        area = service.SearchRange(server.settings, "u1", "team_a", filters, lm)
        snap, _, _ = area.describe(False, 10, 0)
        for section in (False, True):
            assert _leaders(area, snap, [0, 1] + [0] * 2558, section)
        r = (
            c.post(
                "search",
                json={
                    "space_id": "team_a",
                    "question": "红茶",
                    "scope": {"date_from": "2026-01-01", "date_to": "2026-01-01"},
                },
            )
            .raise_for_status()
            .json()
        )
        assert len(calls) == 1 and r["mode"] == "hybrid"
        for name in ("document", "section"):
            hits = calls[0][name]
            assert hits and all("绿茶" not in h["body"] and "保密" not in h["body"] for h in hits)
            assert all("embedding" not in h for h in hits)
            assert all(h["version_id"] == r["hits"][0]["version_id"] for h in hits)
