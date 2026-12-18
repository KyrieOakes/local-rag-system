"""使用测试库和桌面浏览器测慢模型。先运行 npm --prefix frontend run dev -- --port 15175。"""

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
from contextlib import ExitStack
from importlib.metadata import version
from pathlib import Path
from uuid import uuid4

import httpx

from backend.testing import live_server
from evaluation.e4 import MODES, evaluate, summary
from tests.m1 import authenticated
from tests.m3 import _publish, simulated_embedding
from tests.m4_replay import Replay


class SlowStream(httpx.SyncByteStream):
    def __init__(self, body, owner):
        self.body = body
        self.owner = owner
        self.interval = owner.wait / 2
        self.closed = owner.closed

    def __iter__(self):
        for i, chunk in enumerate(self.body.split(b"\n\n")):
            if not chunk:
                continue
            if i < 2:
                time.sleep(self.interval)
            yield chunk + b"\n\n"

    def close(self):
        self.closed.set()


class SlowModel(Replay):
    def __init__(self):
        super().__init__()
        self.wait = 1
        self.closed = threading.Event()

    def respond(self, request):
        response = super().respond(request)
        if self.calls[-1]["type"] != "generate":
            raise AssertionError("日期明确的固定回顾无需额外模型规划")
        payload = response.read()
        return httpx.Response(
            200, stream=SlowStream(payload, self), headers={"Content-Type": "text/event-stream"}
        )


def browser(session, *args):
    command = os.environ.get("PLAYWRIGHT_CLI") or shutil.which("playwright-cli")
    head = [command] if command else ["npx", "--package", "@playwright/cli", "playwright-cli"]
    process = subprocess.run(
        [*head, "-s=" + session, "--raw", *args],
        text=True,
        capture_output=True,
        timeout=70,
        check=False,
    )
    if process.returncode or "### Error" in process.stdout:
        raise RuntimeError(
            "浏览器步骤未完成 " + args[0] + " " + (process.stderr or process.stdout)[:400]
        )
    return process.stdout.strip()


def save(path, obj):
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def sample(model, session, mode, delay):
    model.wait = delay
    model.closed = threading.Event()
    start = len(model.calls)
    browser(session, "goto", "http://127.0.0.1:15175/?e4=" + mode)
    browser(session, "snapshot")
    raw = browser(session, "run-code", "--filename", "evaluation/e4_browser.js")
    observed = json.loads(raw)
    if mode == "cancel":
        before = len(model.calls)
        closed = model.closed.wait(timeout=delay + 3)
        time.sleep(0.6)
        return {
            "before_cancel": before - start,
            "after_cancel": len(model.calls) - before,
            "closed": closed,
            "browser": observed,
        }
    row = dict(mode=mode, wait=delay, error=None, dispatches=len(model.calls) - start, **observed)
    row["metrics"] = evaluate(row)
    return row


def run(path, rounds, waits):
    path.mkdir(parents=True, exist_ok=False)
    model = SlowModel()
    embedding = simulated_embedding()
    session = "e4-" + uuid4().hex[:8]
    records = []
    with ExitStack() as stack:
        server = stack.enter_context(
            live_server(port=18082, chat=model.client(), planner_mode="auto", embedding=embedding)
        )
        u1 = stack.enter_context(authenticated(server))
        _publish(server, embedding, ["A", "B"], {"u1": u1}, "cloud")
        browser(session, "open", "http://127.0.0.1:15175/")
        stack.callback(browser, session, "close")
        browser(session, "snapshot")
        browser(session, "resize", "1440", "960")
        chromium = browser(session, "run-code", "async page=>page.context().browser().version()")
        scripts = [
            "tests/run_e4.py",
            "tests/m4_replay.py",
            "evaluation/e4.py",
            "evaluation/e4_browser.js",
            "backend/app/query.py",
            "backend/app/query_service.py",
            "backend/app/query_graph.py",
            "backend/app/chat.py",
            "frontend/src/query/QueryPanel.tsx",
            "frontend/src/query/api.ts",
            "frontend/src/query/AnswerView.tsx",
        ]
        save(
            path / "environment.json",
            {
                "chromium": chromium,
                "python": sys.version,
                "os": platform.platform(),
                "rounds": rounds,
                "waits": waits,
                "model": "本机模拟，两条完整证据",
                "source": "baseline-v1/A,B",
                "packages": {
                    p: version(p)
                    for p in ("fastapi", "langgraph", "langgraph-checkpoint-postgres", "psycopg")
                },
                "sha256": {p: hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in scripts},
            },
        )
        # 预热同一条路径，不计入样本。
        warm = sample(model, session, "stream", 1)
        save(path / "warmup.json", warm)
        if warm["metrics"]["errors"]:
            raise RuntimeError("预热未通过 " + str(warm["metrics"]["errors"]))
        for round_id in range(rounds):
            for delay in waits:
                modes = list(MODES)
                index = round_id % len(modes)
                for mode in modes[index:] + modes[:index]:
                    print("开始回放", round_id + 1, delay, mode, flush=True)
                    try:
                        row = sample(model, session, mode, delay)
                    except (ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
                        row = {
                            "mode": mode,
                            "wait": delay,
                            "dispatches": 0,
                            "events": [],
                            "dom": {},
                            "error": type(exc).__name__,
                        }
                        row["metrics"] = evaluate(row)
                        print("失败", str(exc)[:240], flush=True)
                    row["round"] = round_id + 1
                    records.append(row)
                    print(row["metrics"], flush=True)
                    save(path / "e4.json", {"samples": records, "cancellation": None})
        stop = sample(model, session, "cancel", min(waits))
        with server.connect() as conn:
            stop["meter"] = conn.execute("""
               SELECT status,error_code FROM model_usage WHERE operation='query.answer'
               ORDER BY started_at DESC LIMIT 1""").fetchone()
        save(path / "e4.json", {"samples": records, "cancellation": stop})
        stage = path.parent.name if path.parent.name in ("M7", "M7.5", "M7.6") else "M4"
        (path / "summary.md").write_text(summary(records, stop, stage=stage), encoding="utf-8")
    return (
        not any(r["metrics"]["errors"] for r in records)
        and stop["closed"]
        and stop["before_cancel"] == 1
        and stop["after_cancel"] == 0
        and stop["meter"][0] in ("unknown", "failed")
        and stop["browser"]["requests"] == 1
        and stop["browser"].get("aborted")
        and "done" not in stop["browser"]["dom"]
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", type=int, default=3, choices=range(1, 11))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--smoke", action="store_true", help="仅 2 秒连通检查，不作正式结论")
    opts = parser.parse_args()
    if not run(opts.output, opts.rounds, [2] if opts.smoke else [10, 20]):
        raise SystemExit("E4 未通过，请检查逐事件记录。")


if __name__ == "__main__":
    main()
