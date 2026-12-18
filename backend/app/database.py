"""开发库与一次性测试 schema 共用迁移，只有显式管理命令会修改开发库结构。"""

import hashlib
from pathlib import Path

import psycopg

from .config import Settings


def connection_options(settings: Settings) -> dict:
    # schema 在 Settings 中收窄为 app 或 test_<随机十六进制>，public 仅用于 vector 扩展。
    return {
        "host": "127.0.0.1",
        "hostaddr": "127.0.0.1",
        "port": settings.db_port,
        "user": settings.database,
        "dbname": settings.database,
        "password": settings.db_password,
        "connect_timeout": 3,
        "application_name": "myrag",
        "options": f"-c search_path={settings.schema},public -c timezone=UTC "
        "-c statement_timeout=15000 -c lock_timeout=5000",
    }


def connect(settings: Settings, **kwargs) -> psycopg.Connection:
    return psycopg.connect(**connection_options(settings), **kwargs)


def migrate(settings: Settings) -> None:
    directory = Path(__file__).resolve().parents[1] / "migrations"
    with connect(settings) as conn:
        if conn.execute("SELECT current_schema()").fetchone()[0] != settings.schema:
            raise RuntimeError("未找到专用 schema，请检查数据库初始化状态。")
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(current_schema()))")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS migrations (
                name text PRIMARY KEY,
                digest text NOT NULL,
                applied_at timestamptz NOT NULL DEFAULT now()
            )
        """)
        for path in sorted(directory.glob("*.sql")):
            sql = path.read_bytes()
            digest = hashlib.sha256(sql).hexdigest()
            row = conn.execute(
                "SELECT digest FROM migrations WHERE name=%s", (path.name,)
            ).fetchone()
            if row:
                if digest != row[0]:
                    raise RuntimeError(f"已执行的迁移 {path.name} 被修改，请追加迁移")
                continue
            conn.execute(sql.decode("utf-8"))
            conn.execute(
                "INSERT INTO migrations(name, digest) VALUES (%s, %s)", (path.name, digest)
            )
    # 官方检查点迁移包含并发索引，必须在事务外、同一个专用 schema 执行。
    from langgraph.checkpoint.postgres import PostgresSaver
    from psycopg.rows import dict_row

    with connect(settings, autocommit=True, row_factory=dict_row) as conn:
        conn.execute("SELECT pg_advisory_lock(hashtext(current_schema()))")
        PostgresSaver(conn).setup()
    settings.files.mkdir(mode=0o700, parents=True, exist_ok=True)
