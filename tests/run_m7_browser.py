"""M7 桌面按钮、真实 HTTP 与 SSE 回放。向量和判读使用进程内协议模拟。"""

import argparse
import json
import os
import shutil
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx

from backend.app.chat import load_chat
from backend.app.judge import EVIDENCE, FOLLOWUP, INTENT, VERIFY, WRITE
from backend.app.local_index import index_batch
from backend.app.models import (
    DEEPSEEK_FLASH,
    DEEPSEEK_URL,
    LOCAL_MODEL,
    QUERY_PREFIX,
    load_local_embedding,
)
from backend.app.reading import work_once
from backend.testing import live_server
from backend.worker import run_once
from tests.m1 import DOCS, MANIFEST, Upload, authenticated, begin, fixture, send_file
from tests.m2 import send
from tests.office_collect import ledger
from tests.office_source import ROOT, save
from tests.run_e4 import browser

SPACE = MANIFEST["space_id"]
CAPTIONS = [
    "两次会议可供选择",
    "只追问已选会议",
    "从服务器恢复上次会话",
    "同一资料两个版本的交付安排",
    "定位到历史原件",
    "从服务器找回一份成功、一份失败的任务",
]


class Simulation:
    """测试模型协议。只回传传入的候选编号，不将预期文件、结论或用户选择注入模型。"""

    def __init__(self):
        self.calls = Counter()
        self.embedding = load_local_embedding(
            {"LOCAL_EMBEDDING_ENABLED": "true"}, transport=httpx.MockTransport(self.vector)
        )
        self.chat = load_chat(
            {
                "LLM_DEFAULT_ID": "1",
                "LLM_1_MODEL": DEEPSEEK_FLASH,
                "LLM_1_BASE_URL": DEEPSEEK_URL,
                "LLM_1_API_KEY": "m7-simulation-only",
                "LLM_1_DISPLAY_NAME": "模拟判读",
            },
            transport=httpx.MockTransport(self.language),
        )

    def vector(self, request):
        body = json.loads(request.content)
        if body["model"] != LOCAL_MODEL or request.url.host != "127.0.0.1":
            raise ValueError("本机向量协议不符")
        inputs = body["input"]
        self.calls["query_embedding" if inputs[0].startswith(QUERY_PREFIX) else "embedding"] += 1
        # 所有资料给出同一非零向量。此处核对数据通路，不测检索排序质量。
        rows = [{"index": i, "embedding": [1] + [0] * 2559} for i in range(len(inputs))]
        return httpx.Response(200, json={"model": LOCAL_MODEL, "data": rows})

    def language(self, request):
        body = json.loads(request.content)
        if (
            body["model"] != DEEPSEEK_FLASH
            or str(request.url) != DEEPSEEK_URL + "/chat/completions"
        ):
            raise ValueError("判读协议不符")
        payload = json.loads(body["messages"][-1]["content"])
        if "draft" in payload:
            self.calls[VERIFY] += 1
            decision = {"approved": True}
        elif "style" in payload:
            self.calls[WRITE] += 1
            decision = {
                "claims": [
                    {"text": text, "ids": [i]}
                    for doc in payload["documents"]
                    for i, text in doc["lines"]
                ]
            }
        elif "documents" in payload:
            self.calls[EVIDENCE] += 1
            ids = [line[0] for doc in payload["documents"] for line in doc["lines"]]
            decision = {"action": "answer", "ids": ids}
        else:
            decision = {"operation": "topic", "time": "selected", "rerank": False}
            if "previous" in payload:
                self.calls[FOLLOWUP] += 1
                decision.update(relation="continue", option=0)
            else:
                self.calls[INTENT] += 1
        message = {"role": "assistant", "content": json.dumps(decision)}
        return httpx.Response(
            200,
            json={
                "model": DEEPSEEK_FLASH,
                "choices": [{"message": message, "finish_reason": "stop"}],
            },
        )


def prepare(server, client, sim):
    def publish(expected):
        if run_once(server.settings, sim.embedding) != expected:
            raise ValueError("虚构资料未按预期交给 Worker")

    server.set_time(DOCS["D"]["uploaded_at"])
    send(client, [fixture("D")], mode="cloud")
    server.set_time(DOCS["E"]["uploaded_at"])
    files = [fixture("E"), Upload("损坏记录.txt", b"\xff\xfe")]
    batch = begin(client, files, mode=None)
    received = [send_file(client, batch, i, f) for i, f in enumerate(files, 1)]
    if [item["status"] for item in received] != ["received", "failed"]:
        raise ValueError("批次未产生一个可读项和一个失败项")

    name = "交付说明.md"
    server.set_time("2026-12-15T09:00:00+08:00")
    old = Upload(name, "# 交付说明\n设备安排在周五交付。\n".encode())
    previous = send(client, [old], mode="cloud")[0]
    publish(3)
    server.set_time(MANIFEST["now"])
    new = Upload(name, "# 交付说明\n设备安排改在周一交付。\n".encode(), previous["version_id"])
    current = send(client, [new], mode="cloud")[0]
    publish(1)
    while index_batch(server.settings, sim.embedding):
        pass
    doc = previous["document_id"]
    versions = (
        client.get(f"documents/{doc}/versions", params={"space_id": SPACE})
        .raise_for_status()
        .json()["versions"]
    )
    if (
        len(versions) != 2
        or current["document_id"] != doc
        or {v["version_id"] for v in versions} != {previous["version_id"], current["version_id"]}
        or sum(v["current"] for v in versions) != 1
    ):
        raise ValueError("待比较资料缺少两个不同的已发布版本")
    older = next(v for v in versions if not v["current"])
    if older["version_id"] != previous["version_id"]:
        raise ValueError("版本指针没有切换到新原件")

    # 预先用同一账号创建一个任务。新浏览器无本地索引，必须从服务端恢复。
    task = (
        client.post(
            "reading-tasks", json={"space_id": SPACE, "batch_id": batch, "allow_cloud": False}
        )
        .raise_for_status()
        .json()
    )
    for _ in range(5):
        if not work_once(server.settings, chat=sim.chat, embedding=sim.embedding):
            break
    task_id = task["task_id"]
    task = client.get(f"reading-tasks/{task_id}").raise_for_status().json()
    coverage = task["result"]["coverage"]
    if task["status"] != "partial" or (coverage["read"], coverage["failed"]) != (1, 1):
        raise ValueError("部分完成的任务与测试批次不符")
    return {
        "name": name,
        "doc": doc,
        "old": previous["version_id"],
        "oldBuild": older["build_id"],
        "latest": current["version_id"],
        "task": task_id,
    }


SCRIPT = r"""
async page => {
  const assets = __ASSETS__
  const checks = [], shots = [], errors = [], posted = [], streams = [], reads = []
  const check = (condition, name) => {
    if (!condition) throw Error(name)
    checks.push(name)
  }
  const capture = async name => {
    const file = name + '.png'
    await page.screenshot({path: assets.out + '/' + file, animations: 'disabled'})
    shots.push(file)
  }
  page.setDefaultTimeout(12000)
  await page.setViewportSize({width: 1440, height: 960})
  page.on('pageerror', err => errors.push(err.name))
  page.on('request', req => {
    const url = new URL(req.url())
    if (!url.pathname.startsWith('/api/v1/')) return
    if (req.method() === 'GET') reads.push(url)
    if (url.pathname.endsWith('/query/stream') && req.method() === 'POST') {
      posted.push(req.postDataJSON())
    }
  })
  page.on('response', response => {
    if (response.url().endsWith('/query/stream')) {
      streams.push(response.status() === 200 &&
        response.headers()['content-type']?.startsWith('text/event-stream'))
    }
  })
  const button = name => page.getByRole('button', {name, exact: true})
  const question = page.getByTestId('m4-question')
  const active = page.locator('.asked')
  const choices = active.getByTestId('m4-clarification')
  const done = active.getByTestId('m4-done')
  const claims = () => active.getByTestId('m4-claim').allTextContents()
  const settled = async (text, state) => {
    await active.getByRole('heading', {name: text, exact: true}).waitFor()
    await done.locator('strong').filter({hasText: state}).waitFor()
  }
  const ask = async (text, state) => {
    await question.fill(text)
    await page.getByTestId('m4-submit').click()
    await settled(text, state)
  }

  const first = '讨论性能测试的是哪次会？'
  const follow = '为什么顺延？'
  await page.getByTestId('m4-model').locator('option:checked').filter({hasText: '模拟判读'}).waitFor({state:'attached'})
  await ask(first, '待确认')
  const options = choices.getByRole('button')
  check(await options.count() === 2 && await options.filter({hasText: 'D.md'}).count() === 1 &&
    await options.filter({hasText: 'E.md'}).count() === 1, '会议有歧义时允许选择 D 或 E')
  await capture('01-meetings')
  await options.filter({hasText: 'E.md'}).click()
  await choices.waitFor({state:'hidden'})
  await settled(first, '已完成')
  check((await claims()).join('').includes('峰值流量样本'), '选择 E 后得到该次会议的依据')
  await button('继续追问').click()
  check(await question.inputValue() === '', '继续追问保留会话并清空输入框')
  await ask(follow, '已完成')
  const reason = (await claims()).join('')
  const sources = await active.getByTestId('m4-source').allTextContents()
  check(reason.includes('缺少峰值流量样本') && reason.includes('顺延') &&
    sources.length > 0 && sources.every(text => text.includes('E.md') && !text.includes('D.md')),
    '追问只引用选中的 E，显示顺延原因')
  const cid = posted[0].conversation_id
  check(posted.length === 3 && cid && posted.every(p => p.conversation_id === cid) &&
    new Set(posted.map(p => p.request_id)).size === 3 && posted[1].feedback?.option_id &&
    !posted[2].feedback && !posted[2].scope.clear && !posted[2].scope.document_ids?.length,
    '三次提交使用同一会话、独立请求编号，追问未手动指定文件')
  await capture('02-followup')

  await page.reload()
  await page.locator('[aria-label="会话列表"]').getByRole('button').filter({hasText:'3 轮'}).click()
  await settled(follow, '已完成')
  // 历史轮次的答案内部还包含依据和已读清单，只数直接子项。
  check(await page.locator('[aria-label="之前的提问"] > .past-turn').count() === 2 &&
    (await claims()).join('') === reason && posted.length === 3 &&
    reads.some(u => u.pathname.endsWith('/conversations/' + cid)),
    '刷新后读取会话中的三轮记录，恢复原结论且没有重发问题')
  await capture('03-history')

  await button('新对话').click()
  await button('限定范围').click()
  await page.locator('summary').filter({hasText:'限定资料'}).click()
  await page.getByLabel(assets.name, {exact:true}).check()
  await button('版本比较').click()
  await page.getByLabel('查阅版本', {exact:true}).selectOption(assets.old)
  await page.getByLabel('对照版本', {exact:true}).selectOption(assets.latest)
  const comparison = '比较两个版本的设备交付安排。'
  await question.fill(comparison)
  await button('比较所选版本').click()
  await settled(comparison, '已完成')
  const last = posted.at(-1)
  const refs = last.scope.version_refs || []
  check(posted.length === 4 && last.conversation_id !== cid && last.scope.clear === true &&
    refs.length === 2 && refs.every(r => r.document_id === assets.doc && r.build_id) &&
    refs[0].version_id === assets.old && refs[0].build_id === assets.oldBuild &&
    refs[1].version_id === assets.latest, '新会话显式选择同一文档的两个已发布版本')
  const comparisonText = (await claims()).join('')
  check(comparisonText.includes('周五交付') && comparisonText.includes('周一交付'),
    '比较结果有两个版本的原句')
  await active.locator('.answer-sources summary').click()
  const older = active.getByTestId('m4-source').filter({hasText:'周五交付'})
  await older.getByRole('button', {name:/核对原文/}).waitFor()
  check(await older.count() === 1 && (await older.innerText()).includes('历史版'),
    '新旧版本的来源可以区分')
  await capture('04-versions')
  await question.fill('下一轮的草稿')
  const scroll = page.locator('.chat-scroll')
  const pos = await scroll.evaluate(el => el.scrollTop)
  await older.getByRole('button', {name:/核对原文/}).click()
  const dialog = page.getByRole('dialog', {name:'核对原文'})
  await dialog.locator('mark').waitFor()
  check((await dialog.locator('mark').innerText()).includes('周五交付') &&
    !(await dialog.innerText()).includes('周一交付') && reads.some(u =>
      u.pathname.endsWith('/documents/' + assets.doc + '/content') &&
      u.searchParams.get('version_id') === assets.old &&
      u.searchParams.get('build_id') === assets.oldBuild &&
      u.searchParams.get('historical') === 'true'),
    '历史原文按文档、版本、构建重新核验，高亮旧原句')
  const chatBox = await question.boundingBox()
  const sourceBox = await dialog.boundingBox()
  check(chatBox.x + chatBox.width <= sourceBox.x && await question.isEditable(), '聊天与原文并排可操作')
  await capture('05-historical-source')
  for (const width of [1024, 900]) {
    await page.setViewportSize({width, height:720})
    const editor = await question.boundingBox()
    const panel = await dialog.boundingBox()
    check(editor.x + editor.width <= panel.x && panel.x + panel.width <= width &&
      editor.y + editor.height <= 720 && await dialog.locator('mark').isVisible(),
      width + ' 像素窗口能同时阅读原句与编辑草稿')
  }
  await page.setViewportSize({width:1440, height:960})
  await button('关闭原文').click()
  await dialog.waitFor({state:'hidden'})
  check(await question.inputValue() === '下一轮的草稿' &&
    Math.abs(await scroll.evaluate(el => el.scrollTop) - pos) < 2, '关闭原文恢复滚动位置与输入草稿')

  await page.getByRole('button', {name:/总结任务/}).click()
  await button('从服务器恢复任务').click()
  await page.getByRole('button').filter({hasText:assets.task.slice(0,12)}).click()
  const task = page.locator('.reading-task')
  await task.getByRole('status').filter({hasText:'部分完成'}).waitFor()
  const progress = await task.innerText()
  check(reads.some(u => u.pathname.endsWith('/reading-tasks') &&
    u.searchParams.get('space_id') === 'team_a') &&
    reads.some(u => u.pathname.endsWith('/reading-tasks/' + assets.task)) &&
    progress.includes('已读 1 份') && progress.includes('失败 1 份') &&
    progress.includes('损坏记录.txt') && progress.includes('峰值流量样本'),
    '从服务器恢复部分完成的总结，保留已读内容并单列失败项')
  await capture('06-reading')
  check(streams.length === 4 && streams.every(Boolean) && posted.length === 4 &&
    posted.every(row => row.allow_cloud && row.model_id === '1' && !row.rerank_mode),
    '四次问答均经过实际 POST 和 SSE，精排关闭')
  check(!errors.length, '浏览器未报告页面异常')
  return {passed:true, checks, shots, viewport:page.viewportSize(), query_posts:posted.length,
    sse_responses:streams.length}
}
"""


def desktop(base_url, assets):
    session = "m7-" + uuid4().hex[:10]
    (ROOT / ".local").mkdir(exist_ok=True)
    with TemporaryDirectory(dir=ROOT / ".local", prefix="m7-desktop-") as temp:
        path = Path(temp) / "check.js"
        path.write_text(SCRIPT.replace("__ASSETS__", json.dumps(assets)), encoding="utf-8")
        try:
            browser(session, "open", base_url.split("/api/")[0])
            browser(session, "resize", "1440", "960")
            return json.loads(browser(session, "run-code", "--filename", str(path)))
        finally:
            browser(session, "close")


def run(output):
    if not (os.environ.get("PLAYWRIGHT_CLI") or shutil.which("playwright-cli")):
        raise RuntimeError("请用 PLAYWRIGHT_CLI 指向本机已安装的 playwright-cli")
    if not (ROOT / "frontend/dist/index.html").is_file():
        raise RuntimeError("缺少生产前端构建")
    output.mkdir(exist_ok=False, parents=True)
    sim = Simulation()
    measured = []
    try:
        with (
            live_server(embedding=sim.embedding, chat=sim.chat, serve_web=True) as server,
            authenticated(server) as client,
        ):
            try:
                assets = prepare(server, client, sim)
                result = desktop(server.base_url, {**assets, "out": str(output)})
            finally:
                measured = ledger(server, 0)
                save(output / "usage.json", measured)
        if (
            not result["passed"]
            or result["viewport"] != {"width": 1440, "height": 960}
            or len(result["shots"]) != len(CAPTIONS)
        ):
            raise ValueError("未完成全部桌面操作或窗口大小有误")
        counts = Counter(item["operation"] for item in measured)
        if (
            counts != sim.calls
            or min(counts["embedding"], counts[INTENT], counts[EVIDENCE]) < 1
            or counts[FOLLOWUP] != 1
            or not counts[WRITE]
            or counts[WRITE] != counts[VERIFY]
            or any(e["status"] != "success" or e["actual_cny"] is not None for e in measured)
        ):
            raise ValueError("浏览器回放的模型模拟与后端逐次计量不一致")
        result["checks"].append("模拟请求次数、操作与逐次计量一致")
        result.update(model_transport="httpx.MockTransport", real_model_calls=0, simulated=counts)
        lines = [
            "# M7 桌面浏览器验收",
            "",
            (
                f"1440 × 960，{len(result['checks'])} 项检查通过。"
                f"浏览器向隔离 API 提交 {result['query_posts']} 次提问或反馈，"
                f"收到 {result['sse_responses']} 次 SSE 响应。"
            ),
            "",
            (
                "使用生产前端构建、一次性 PostgreSQL 测试库、临时原件、真实本机 HTTP 和 Worker。"
                "会议使用冻结资料 D、E，交付说明与损坏文件为虚构资料。"
            ),
            "",
            (
                f"真实模型调用 0 次。MockTransport 模拟请求 {len(measured)} 次，"
                f"其中入库向量 {counts['embedding']} 次，问题向量 {counts['query_embedding']} 次，"
                f"意图 {counts[INTENT]} 次，追问 {counts[FOLLOWUP]} 次，证据 {counts[EVIDENCE]} 次，归纳与转述核验各 {counts[WRITE]} 次。"
                "批次任务关闭云端总结。模拟结果仅验证接口与操作路径，"
                "不用于判断真实模型质量、Token 消耗或费用。"
            ),
            "",
            "[逐项记录](browser.json) · [模拟请求计量](usage.json)",
            "",
        ]
        for caption, name in zip(CAPTIONS, result["shots"], strict=True):
            path = output / name
            if path.parent != output or not path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError("桌面截图缺失")
            lines.extend([f"## {caption}", "", f"![{caption}]({name})", ""])
    except Exception as exc:
        # 不持久化浏览器错误堆栈、请求内容或页面正文。
        save(
            output / "browser.json",
            {
                "passed": False,
                "error_type": type(exc).__name__,
                "real_model_calls": 0,
                "simulated": sim.calls,
                "usage_rows": len(measured),
            },
        )
        (output / "summary.md").write_text(
            "# M7 桌面浏览器验收\n\n回放未通过，请检查终端报错和 [记录](browser.json)。"
            f"真实模型调用 0 次，模拟请求 {sum(sim.calls.values())} 次。\n",
            encoding="utf-8",
        )
        raise
    save(output / "browser.json", result)
    (output / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    print(output / "summary.md")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    run(parser.parse_args().output.resolve())
