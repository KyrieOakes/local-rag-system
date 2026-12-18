"""合成原件覆盖导入与校验。测试不会打开办公集、答案或报告。"""

import json
from dataclasses import replace
from datetime import datetime
from hashlib import sha256

import pytest

from backend.testing import live_server
from tests.m1 import authenticated, content, get_batch
from tests.office_import import import_documents


def _document(
    root,
    version,
    *,
    doc=None,
    batch=None,
    day=2,
    active=True,
    project="甲",
    user="u1",
    split="dev",
    name="值班.md",
):
    relative = f"{project}/会议纪要/{name}"
    prefix = f"{split}/corpus/"
    path = prefix + ("" if split == "scale" else f"{version}/") + relative
    raw = f"# 来源{version}\r\n项目：{project}\r\n\r\n安排了值班。\r\n".encode()
    original = root / path
    original.parent.mkdir(parents=True, exist_ok=True)
    original.write_bytes(raw)
    return {
        "doc_id": doc or version,
        "version_id": version,
        "active": active,
        "split": split,
        "batch_id": batch or version,
        "uploaded_at": f"2026-02-{day:02d}T09:15:00+08:00",
        "uploaded_by": user,
        "space_id": "team_a" if user == "u1" else "team_x",
        "processing_mode": "local",
        "relative_path": relative,
        "path": path,
        "sha256": sha256(raw).hexdigest(),
        "char_count": len(raw.decode()),
        "title": "伪造标题",
        "project": "伪造项目",
        "business_date": "2001-01-01",
    }


@pytest.mark.integration
def test_import_round_trip_preserves_replacements_and_scoped_names(tmp_path):
    old = _document(tmp_path, "v0", doc="one", day=1, active=False)
    current = _document(tmp_path, "v1", doc="one", batch="pair")
    second = _document(tmp_path, "v2", project="乙", batch="pair")
    other = _document(tmp_path, "v3", user="u2")
    scale = _document(tmp_path, "v4", project="丙", split="scale", name="值班.txt")
    rows = [current, second, other, old, scale]
    now = "2026-12-16T09:00:00+08:00"
    with live_server() as server:
        data = import_documents(server, rows, root=tmp_path, now=now)
        assert server.now == datetime.fromisoformat(now)
        assert len(set(data.documents.values())) == 4
        assert len(set(data.batches.values())) == 4
        assert len(set(data.versions.values())) == len(set(data.builds.values())) == 5
        assert set(data.actual) == set(data.versions) == set(data.builds)
        with authenticated(server) as a, authenticated(server, "u2") as b:
            pair = get_batch(a, data.batches["pair"])["items"]
            assert [i["version_id"] for i in pair] == [data.versions["v1"], data.versions["v2"]]
            for row in rows:
                version = row["version_id"]
                item = {
                    "document_id": data.documents[row["doc_id"]],
                    "version_id": data.versions[version],
                }
                owner, outsider = (b, a) if row["uploaded_by"] == "u2" else (a, b)
                assert content(owner, item).content == (tmp_path / row["path"]).read_bytes()
                assert not content(outsider, item).is_success
                observed = data.actual[version]
                assert observed["active"] is row["active"]
                assert observed["status"] == ("ready" if row["active"] else "superseded")
                assert (
                    observed["chunk_count"] and observed["block_count"] and observed["token_count"]
                )
                assert datetime.fromisoformat(observed["uploaded_at"]) == datetime.fromisoformat(
                    row["uploaded_at"]
                )
                assert (
                    observed["metadata"]["project"]["value"] == row["relative_path"].split("/")[0]
                )
                assert "business_date" not in observed["metadata"]
        assert data.actual["v1"]["metadata"]["title"]["value"] == "来源v1"
        assert data.diagnostics["documents"] == data.diagnostics["active"] == 4
        assert data.diagnostics["versions"] == 5
        assert data.diagnostics["historical"] == 1
        assert data.diagnostics["model_calls"] == 0
        assert data.diagnostics["batches"] == 4
        assert data.diagnostics["active_chunk_count"] == sum(
            r["chunk_count"] for r in data.actual.values() if r["active"]
        )
        assert data.diagnostics["worker_ms"] > 0 and data.diagnostics["upload_ms"] > 0
        assert "伪造" not in json.dumps(data.actual, ensure_ascii=False)
        assert "安排了值班" not in json.dumps(data.diagnostics, ensure_ascii=False)
        with pytest.raises(ValueError, match="空"):
            import_documents(server, rows, root=tmp_path)


@pytest.mark.integration
def test_validation_precedes_upload_and_rejects_unsafe_inputs(tmp_path):
    first = _document(tmp_path, "v1", batch="pair")
    second = _document(tmp_path, "v2", batch="pair", project="乙")
    with live_server() as server:
        with pytest.raises(ValueError):
            import_documents(
                replace(server, base_url="https://example.invalid/"), [first], root=tmp_path
            )
        for change in (
            {"split": "holdout"},
            {"processing_mode": "cloud"},
            {"space_id": "team_x"},
            {"uploaded_by": "u2", "space_id": "team_x"},
            {"sha256": "0" * 64},
            {"uploaded_at": "2026-02-02"},
            {"version_id": "v1"},
            {"active": False},
            {"path": "../other.txt"},
            {"relative_path": "../other.txt"},
            {"doc_id": "v1"},
            {"char_count": 0},
        ):
            with pytest.raises(ValueError):
                import_documents(server, [first, second | change], root=tmp_path)
        original = tmp_path / second["path"]
        original.rename(tmp_path / "linked")
        original.symlink_to(tmp_path / "linked")
        with pytest.raises(ValueError):
            import_documents(server, [first, second], root=tmp_path)
        with server.connect() as conn:
            assert conn.execute("SELECT count(*) FROM upload_batches").fetchone()[0] == 0
    with pytest.raises(ValueError):
        import_documents(server, [first], root=tmp_path)


@pytest.mark.integration
def test_worker_drains_more_than_one_claim(tmp_path):
    rows = [_document(tmp_path, str(i), project=f"组{i}", batch="group") for i in range(21)]
    with live_server() as server:
        data = import_documents(server, rows, root=tmp_path)
        assert data.diagnostics["active"] == 21
        assert all(r["active"] and r["status"] == "ready" for r in data.actual.values())
