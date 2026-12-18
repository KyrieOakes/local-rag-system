"""生产前端构建与隔离测试库的桌面验收。原件仅为本项目虚构测试资料。"""

import argparse
import json
import os
import shutil
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx

from backend.app.models import load_local_embedding
from backend.testing import live_server
from backend.worker import run_once, serve
from tests.m1 import DOCS, MANIFEST, authenticated
from tests.m2 import send
from tests.m5_demo import batch_files, review_files
from tests.run_e4 import browser
from tests.run_m1 import save


@contextmanager
def desktop(inputs, *, port=0):
    calls = []

    def forbidden(request):
        calls.append(request.method)
        raise AssertionError("无模型的定位回放不应派发请求")

    model = load_local_embedding({}, transport=httpx.MockTransport(forbidden))
    with (
        live_server(serve_web=True, embedding=model, port=port) as server,
        authenticated(server) as http,
    ):
        review = review_files()
        batch = batch_files()
        for name in "ABCD":
            server.set_time(DOCS[name]["uploaded_at"])
            send(http, [review[name]])
        server.set_time("2026-12-10T09:00:00+08:00")
        send(http, [batch["OLD"]])
        assert run_once(server.settings, model, parallel=1) == 5
        server.set_time(MANIFEST["now"])
        files = []
        for key in "PQRS":
            f = batch[key]
            path = inputs / f.name
            path.write_bytes(f.content)
            files.append(path)
        fixture = Path("evaluation/parse/fixtures")
        files.append(fixture / "PARSE-10.jpg")
        other = [fixture / "PARSE-07.pdf", fixture / "PARSE-08.docx", fixture / "PARSE-09.png"]
        stop = threading.Event()
        thread = threading.Thread(target=serve, args=(server.settings, stop, model), daemon=True)
        thread.start()
        try:
            usage = {}
            yield (
                server.base_url.split("/api/")[0],
                {"batch": [str(p) for p in files], "other": [str(p) for p in other]},
                usage,
            )
            usage["model_http_calls"] = len(calls)
            with server.connect() as conn:
                usage["usage_records"] = conn.execute(
                    "SELECT count(*) FROM model_usage"
                ).fetchone()[0]
            assert not any(usage.values())
        finally:
            stop.set()
            thread.join(timeout=30)
            assert not thread.is_alive()


def run(out):
    out.mkdir(exist_ok=True, parents=True)
    if any(out.iterdir()):
        raise ValueError("请使用空目录。")
    if not (os.environ.get("PLAYWRIGHT_CLI") or shutil.which("playwright-cli")):
        raise RuntimeError("请用 PLAYWRIGHT_CLI 指向本机已安装的 playwright-cli")
    session = "m5-" + uuid4().hex[:10]
    Path(".local").mkdir(exist_ok=True)
    with TemporaryDirectory(dir=".local", prefix="e5-desktop-") as name:
        temp = Path(name)
        with desktop(temp) as (url, files, usage):
            try:
                browser(session, "open", url)
                browser(session, "resize", "1440", "960")
                script = Path("evaluation/e5_browser.js").read_text()
                assets = {
                    **files,
                    "out": str(out),
                    "m6": out.parent.name in ("M6", "M6.1", "M7", "M7.5", "M7.6", "M8"),
                }
                (temp / "play.js").write_text(script.replace("__ASSETS__", json.dumps(assets)))
                result = json.loads(
                    browser(session, "run-code", "--filename", str(temp / "play.js"))
                )
                assert result["passed"]
            finally:
                browser(session, "close")
    result.update(usage)
    captions = [
        "工作日期选中两份日志",
        "电子 PDF 第 1 页",
        "本次上传的范围和失败项",
        "混合 PDF 中截图的原位置",
        "模糊金额只可复核",
        "Word 第 4 段内嵌图的跨行引用",
        "倾斜调拨单的三行标记",
        "原表第 3 列为空",
    ]
    target = "report-m5-browser"
    if out.parent.name in ("M6", "M6.1", "M7", "M7.5", "M7.6", "M8"):
        captions.insert(2, "上传日期筛选和工作日期分别命中不同的日志")
        captions.insert(3, "时间口径冲突时保留问题和范围，等待用户核对")
        target = {
            "M6": "report-m6-browser",
            "M6.1": "report-m61-browser",
            "M7": "report-m7-browser",
            "M7.5": "report-m7-browser",
            "M7.6": "report-m7-browser",
            "M8": "report-m7-browser",
        }[out.parent.name]
    lines = [
        f"# {out.parent.name} 桌面浏览器验收",
        "",
        (
            f"已通过 {len(result['checks'])} 项检查。浏览器尺寸 {result['viewport']['width']} × {result['viewport']['height']}。"
            f"模型 HTTP 调用 {usage['model_http_calls']} 次，用量表 {usage['usage_records']} 行。"
        ),
        "",
        (
            "生产构建与真实本地 HTTP、Worker、隔离数据库和临时原件目录联测，使用虚构资料和本地 OCR。"
            "检查打开引用、翻页、切换账号时的文字与边界框，未调用云端模型。"
        ),
        "",
        f"[逐项记录](browser.json) · 在项目根目录执行 `make {target}` 可复测。",
        "",
    ]
    for caption, name in zip(captions, result["shots"], strict=True):
        path = out / name
        assert path.parent == out and path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
        lines.extend([f"## {caption}", "", f"![{caption}]({name})", ""])
    save(out / "browser.json", result)
    (out / "summary.md").write_text("\n".join(lines), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    options = parser.parse_args()
    if not __debug__:
        parser.error("请开启 assert。")
    run(options.output)
    print("浏览器验收通过", options.output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
