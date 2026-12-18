from uuid import uuid4

import pytest

from backend.app.config import Settings
from backend.app.database import connect, migrate
from backend.manage import init_env
from backend.testing import isolated_settings


def test_init_keeps_existing_secrets(tmp_path):
    (tmp_path / ".env.example").write_text("MYRAG_DEV_PASSWORD=\n")
    init_env(tmp_path)
    config = tmp_path / ".env"
    assert config.stat().st_mode & 0o077 == 0
    before = config.read_text()
    assert len(before.split("=")[1].strip()) == 64
    init_env(tmp_path)
    assert before == config.read_text()


def test_no_shared_or_production_schema_for_tests(tmp_path):
    for schema in ["app", "public", "test_x,public", "test_"]:
        with pytest.raises(ValueError):
            Settings.for_test(tmp_path, schema)


@pytest.mark.integration
def test_dev_and_test_are_separate_and_have_vector(tmp_path):
    dev = Settings.load()
    test = Settings.for_test(tmp_path, f"test_{uuid4().hex}")
    assert dev.files != test.files
    for settings, name, other in [
        (test, "myrag_test", "myrag_dev"),
        (dev, "myrag_dev", "myrag_test"),
    ]:
        with connect(settings) as conn:
            row = conn.execute(
                "SELECT current_database(), current_user, "
                "has_database_privilege(current_user, %s, 'CONNECT'), "
                "'[1,2]'::vector <-> '[4,6]'::vector",
                (other,),
            ).fetchone()
            assert row == (name, name, False, 5.0)


@pytest.mark.integration
def test_migrations_repeat_and_parallel_schemas_do_not_share_state():
    with isolated_settings() as first, isolated_settings() as second:
        assert first.files != second.files and first.schema != second.schema
        migrate(first)
        with connect(first) as conn:
            conn.execute("UPDATE users SET display_name='隔离标记' WHERE id='u1'")
        with connect(second) as conn:
            assert (
                conn.execute("SELECT display_name FROM users WHERE id='u1'").fetchone()[0]
                != "隔离标记"
            )
    assert not first.files.exists() and not second.files.exists()
    with connect(first) as conn:
        assert conn.execute("SELECT to_regnamespace(%s)", (first.schema,)).fetchone() == (None,)
