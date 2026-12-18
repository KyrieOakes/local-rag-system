"""两份虚构资料，真实本机向量与云端判读，隔离浏览器验收。"""

import argparse
import json
import os
import shutil
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from backend.app.judge import EVIDENCE, INTENT
from backend.app.local_index import index_batch
from backend.app.models import load_local_embedding
from backend.testing import live_server
from backend.worker import run_once
from tests.m1 import authenticated
from tests.m2 import send
from tests.office_collect import ledger
from tests.office_source import ROOT, save
from tests.run_e4 import browser
from tests.run_m61_cloud import FILES, target_for
from tests.run_m61_cloud import client as cloud_client

CAPTIONS = [
    "只问单价",
    "同时询问数量和单价",
    "查看原文",
    "确认参考依据",
    "并列两种说法",
    "核对文件清单",
    "对比且追问裁决",
]


def render_script(output, target):
    script = (ROOT / "evaluation/m61_browser.js").read_text()
    return script.replace("__TARGET__", json.dumps(asdict(target), ensure_ascii=False)).replace(
        "__OUT__", json.dumps(str(output))
    )


def run(output):
    if not (os.environ.get("PLAYWRIGHT_CLI") or shutil.which("playwright-cli")):
        raise RuntimeError("请指定已安装的 PLAYWRIGHT_CLI")
    output.mkdir(exist_ok=False, parents=True)
    session = "m61-" + uuid4().hex[:10]
    lm = load_local_embedding({"LOCAL_EMBEDDING_ENABLED": "true"})
    chat = cloud_client()
    target = target_for(chat)
    (ROOT / ".local").mkdir(exist_ok=True)
    with (
        live_server(embedding=lm, chat=chat, serve_web=True) as server,
        authenticated(server) as client,
        TemporaryDirectory(dir=ROOT / ".local") as folder,
    ):
        send(client, FILES, mode="cloud")
        if run_once(server.settings, lm) != len(FILES):
            raise ValueError("未发布两份资料")
        while index_batch(server.settings, lm):
            pass
        path = Path(folder) / "m61.js"
        path.write_text(render_script(output, target))
        try:
            browser(session, "open", server.base_url.split("/api/")[0])
            browser(session, "resize", "1440", "960")
            result = json.loads(browser(session, "run-code", "--filename", str(path)))
        finally:
            events = ledger(server, 0)
            save(output / "usage.json", events)
            browser(session, "close")
    calls = Counter(e["operation"] for e in events)
    if (
        any(
            not target.accepts(e)
            or e["actual_cny"] is not None
            or e["operation"] == "reading.summary"
            for e in events
        )
        or calls[INTENT] != 5
        or calls[EVIDENCE] != 4
        or min(calls["embedding"], calls["query_embedding"]) == 0
    ):
        raise ValueError(
            f"请核对 {target.title}、本机向量与判读次数。清单不读正文，澄清恢复不重复判读。"
        )
    save(output / "browser.json", result)
    lines = [
        f"# M6.1 · {target.title} 真实判读桌面验收",
        "",
        (
            f"{target.title}、本机 LM Studio 向量、真实 HTTP、生产前端构建、隔离数据库和虚构原件。{len(result['checks'])} 项检查通过，"
            f"模型 HTTP 共 {len(events)} 次。{calls[INTENT]} 次意图判断、{calls[EVIDENCE]} 次证据判读，澄清恢复只复核已选原文。实扣未知。"
        ),
        "",
        "[检查清单](browser.json) · [逐次计量](usage.json) · 使用 `make report-m61-browser` 复测。",
        "",
    ]
    for name, caption in zip(result["shots"], CAPTIONS, strict=True):
        p = output / name
        if p.parent != output or not p.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("截图缺失")
        lines.extend([f"## {caption}", "", f"![{caption}]({name})", ""])
    (output / "summary.md").write_text("\n".join(lines))
    print(output / "summary.md")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, required=True)
    run(p.parse_args().output.resolve())
