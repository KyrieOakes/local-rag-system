"""仅供本地测试进程使用。每次服务有独立的 schema、原件目录、时钟和端口。"""

import os
import socket
import tempfile
import threading
import time
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import uvicorn
from psycopg import sql

from .app.config import Settings
from .app.database import connect, migrate

# 外部试验可在同一隔离上下文中采集计量，再由原上下文回收库和原件。
_isolated: dict[str, Settings] = {}


@dataclass
class TestServer:
    settings: Settings
    base_url: str
    now: datetime

    def set_time(self, iso_time: str):
        stamp = datetime.fromisoformat(iso_time)
        if stamp.utcoffset() is None:
            raise ValueError("测试时间必须包含时区")
        self.now = stamp

    def connect(self):
        return connect(self.settings)


@contextmanager
def isolated_settings(*, text_target=600, text_overlap_pct=0):
    schema = "test_" + uuid4().hex
    with tempfile.TemporaryDirectory(prefix="myrag-") as directory:
        settings = replace(
            Settings.for_test(Path(directory), schema),
            text_target=text_target,
            text_overlap_pct=text_overlap_pct,
        )
        name = sql.Identifier(schema)
        with connect(settings) as conn:
            if conn.execute("SELECT current_database(), current_user").fetchone() != (
                "myrag_test",
                "myrag_test",
            ):
                raise RuntimeError("拒绝在非测试库中运行")
            conn.execute(sql.SQL("CREATE SCHEMA {}").format(name))
        try:
            migrate(settings)
            _isolated[schema] = settings
            yield settings
        finally:
            _isolated.pop(schema, None)
            with connect(settings) as conn:
                conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(name))


@contextmanager
def live_server(
    *,
    embedding=None,
    reranker=None,
    search_observer=None,
    settings: Settings | None = None,
    chat=None,
    query_observer=None,
    planner_mode="semantic",
    port=0,
    serve_web=False,
):
    from .app.main import create_app

    if settings is not None:
        initial = _isolated.get(settings.schema)
        if initial is None or replace(settings, run_id=initial.run_id) != initial:
            raise ValueError("只能复用当前活动的测试隔离环境，并且只允许更改 run_id")
    context = isolated_settings() if settings is None else nullcontext(settings)
    with context as current, socket.socket() as sock:
        sock.bind(("127.0.0.1", port))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}/api/v1"
        test = TestServer(current, url, datetime.fromisoformat("2026-12-16T12:00:00+08:00"))
        options = {}
        if chat is not None:
            options["chat"] = chat
        if query_observer is not None:
            options["query_observer"] = query_observer
        if planner_mode != "semantic":
            options["planner_mode"] = planner_mode
        if reranker is not None:
            options["reranker"] = reranker
        if search_observer is not None:
            options["search_observer"] = search_observer
        app = create_app(current, clock=lambda: test.now, embedding=embedding, **options)
        if serve_web:
            from fastapi.staticfiles import StaticFiles

            from .app.config import ROOT

            # 验收构建与常驻服务的 frontend/dist 分开，避免旧 API 会话读到新页面。
            web = (
                ".local/check-web"
                if os.environ.get("MYRAG_CHECK_BUILD") == "1"
                else "frontend/dist"
            )
            app.mount("/", StaticFiles(directory=ROOT / web, html=True))
        config = uvicorn.Config(
            app,
            log_level="warning",
            ws="none",
            access_log=False,
            timeout_graceful_shutdown=3,
            proxy_headers=False,
        )
        service = uvicorn.Server(config)
        worker = threading.Thread(target=service.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 10
            while not service.started:
                if not worker.is_alive() or time.monotonic() > deadline:
                    raise RuntimeError("测试 API 未能启动")
                time.sleep(0.01)
            yield test
        finally:
            service.should_exit = True
            worker.join(timeout=6)
            if worker.is_alive():
                raise RuntimeError("测试 API 未能停止")


if __name__ == "__main__":
    # 仅供桌面端验收。使用临时测试库，关闭服务后丢弃本轮上传。
    from .app.main import create_app
    from .worker import serve

    with isolated_settings() as config:
        print("独立浏览器验收环境，退出后清除本次测试数据。", flush=True)
        stop = threading.Event()
        runner = threading.Thread(target=serve, args=(config, stop), daemon=True)
        runner.start()
        try:
            uvicorn.run(
                create_app(config),
                host="127.0.0.1",
                port=18082,
                proxy_headers=False,
                access_log=False,
            )
        finally:
            stop.set()
            runner.join()
