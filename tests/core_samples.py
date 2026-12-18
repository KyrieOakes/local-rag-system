"""独立虚构长日志，末行事实、跨批引用、只读恢复和失败降级。"""

from contextlib import contextmanager

from backend.app.models import load_embedding
from backend.testing import live_server
from backend.tests.test_cloud_judge import PLAN, evidence, reply, simulated
from backend.worker import run_once
from tests.m1 import Upload, authenticated
from tests.m2 import send

QUESTION = "请回顾这些开发日志，各模块修复了什么，还有什么待办？"


def logs(count=14, lines=50):
    for i in range(1, count + 1):
        noise = "".join(f"第{j}项日常检查，环境状态与上次相同。\n" for j in range(lines))
        tail = f"已修复模块{i}的导入问题，性能测试尚未完成。"
        yield Upload(
            f"巡检{i:02}.md",
            f"# 开发日志 {i}\n类型：开发日志\n日期：2026-12-12\n## 例行记录\n{noise}## 进展\n{tail}\n".encode(),
        )


def seed(server, http, files):
    send(http, list(files))
    while run_once(server.settings, load_embedding({})):
        pass


@contextmanager
def library(files, override=None, *, serve_web=False):
    calls = []

    def decide(request):
        data = evidence(request)
        calls.append(data)
        if "documents" not in data:
            return reply(dict(PLAN, operation="overview"))
        items = [pair for doc in data["documents"] for pair in doc["lines"]]
        if override and (out := override(data, items)) is not None:
            return reply(out)
        if "draft" in data:
            return reply({"approved": True})
        if "style" in data:
            return reply(
                {
                    "claims": [
                        {
                            "text": "各模块的导入问题都修好了，性能测试还没完成。",
                            "ids": [i for i, _ in items],
                        }
                    ]
                }
            )
        ids = [i for i, text in items if "已修复" in text]
        return reply({"action": "answer" if ids else "abstain", "ids": ids})

    with (
        live_server(chat=simulated(decide), serve_web=serve_web) as server,
        authenticated(server) as http,
    ):
        seed(server, http, files)
        yield http, calls, server
