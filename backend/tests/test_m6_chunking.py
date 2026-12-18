"""非默认切块仅允许隔离库，每个字符与间隔都必须按实际重建核对。"""

import itertools
from dataclasses import replace

import pytest

from backend.app.config import Settings
from backend.app.search_scope import extract_metadata, make_scoped_chunks
from backend.app.text_index import parse_text


def test_no_experimental_profile_in_app(tmp_path):
    config = Settings(tmp_path, 15433, "dummy")
    assert config.text_profile == "structure-600-0-v1"
    with pytest.raises(ValueError):
        replace(config, text_target=300)
    trial = replace(config, schema="test_" + "a" * 32, text_target=300, text_overlap_pct=10)
    assert trial.text_profile == "structure-300-10-v1"
    for bad in ({"text_target": 500}, {"text_overlap_pct": 1}, {"text_target": 300.0}):
        with pytest.raises(ValueError):
            replace(trial, **bad)


def test_overlapping_entries_keep_dates_separate():
    text = "2026-01-01 工作日志\n" + "海棠" * 400 + "\n2026-01-02 工作日志\n" + "松柏" * 400
    blocks = parse_text("日记.txt", text.encode())
    meta = extract_metadata(blocks)
    assert len(meta["date_spans"]) == 2
    rows = make_scoped_chunks(blocks, meta, target=300, overlap=0.1)
    assert any(a.end_char > b.start_char for a, b in itertools.pairwise(rows))
    assert all(text[r.start_char : r.end_char] == r.text for r in rows)
    assert all(not ("海棠" in r.text and "松柏" in r.text) for r in rows)


@pytest.mark.integration
def test_worker_retains_only_exact_reconstructed_overlap():
    from backend.app.index_checks import InvalidBuild, verify_build
    from backend.app.models import load_local_embedding
    from backend.testing import isolated_settings, live_server
    from backend.worker import db, run_once
    from tests.m1 import Upload, authenticated
    from tests.m2 import send

    with (
        isolated_settings(text_target=300, text_overlap_pct=10) as settings,
        live_server(settings=settings) as server,
        authenticated(server) as c,
    ):
        send(c, [Upload("实验.txt", ("晨风" * 620).encode())])
        run_once(settings, load_local_embedding({}))
        with db(settings) as conn:
            record = conn.execute(
                "SELECT id,chunk_profile,chunk_count FROM index_builds WHERE status='ready'"
            ).fetchone()
            assert (
                record
                and record["chunk_profile"] == settings.text_profile
                and record["chunk_count"] == 5
            )
            build = record["id"]
            verify_build(conn, settings, build)
            # 重复文本平移一个字符后原句仍相同，必须拒绝伪造的重叠区间。
            conn.execute(
                "UPDATE chunks SET start_char=start_char+2,end_char=end_char+2 WHERE build_id=%s AND ordinal=2",
                (build,),
            )
            with pytest.raises(InvalidBuild):
                verify_build(conn, settings, build)
