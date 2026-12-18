"""M7.5 真实桌面小样。--live 会调用本机 LM Studio 和 DeepSeek 官网。"""

import argparse
import json
import os
import shutil
from collections import Counter
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from pypdf import PdfReader

from backend.app.judge import EVIDENCE, FOLLOWUP, INTENT, VERIFY, WRITE
from backend.app.local_index import MATCH, index_batch
from backend.app.models import LOCAL_MODEL, load_local_embedding
from backend.testing import isolated_settings, live_server
from backend.worker import run_once
from tests.m1 import Upload, authenticated, directory
from tests.m4 import exact_quote
from tests.m5_demo import _binary
from tests.office_collect import ledger
from tests.office_judge import totals
from tests.office_source import ROOT, save, sha
from tests.run_e4 import browser
from tests.run_m61_cloud import client, target_for

MEETING = Upload(
    "星帆会议纪要.md",
    "# 星帆会议纪要\n2026-12-15 · 会议纪要\n星帆展台布置由会务组负责。\n".encode(),
)
RECEIPT = Upload(
    "北仓收货凭证.md",
    "# 北仓收货凭证\n北仓本批实收青瓷杯三十六只。\n这批青瓷杯由质检二组负责验收。\n".encode(),
)
TURNS = [
    ("首问", "北仓本批实收了多少只青瓷杯？", "三十六只"),
    ("追问", "那这批杯子由哪个小组负责验收？", "质检二组"),
]

# 单步调用共享同一个浏览器会话，给首次本机编码和两轮问答各自的等待时间。
# 浏览器只带回检查状态及恢复所需的编号。题面与原文不写入报告。
SCRIPT = r"""
async page => {
  const data = __DATA__, checks = {}
  const btn = name => page.getByRole('button', {name, exact:true})
  const dialog = page.getByRole('dialog', {name:'核对原文'})
  const check = (key, ok) => {
    checks[key] = Boolean(ok)
    if (!ok) throw Error()
  }
  const result = {checks}
  page.setDefaultTimeout(12000)
  try {
    if (data.files) {
      await page.setViewportSize({width:1440, height:960})
      await page.getByLabel('选择文件',{exact:true}).setInputFiles(data.files)
      await btn('确认上传 2 份').click()
      await page.getByRole('dialog', {name:'上传结果'}).waitFor()
      await btn('关闭上传窗口').click()
      check('桌面确认上传', true)
    } else if (data.meeting) {
      await page.reload()
      await btn('我的文档').click()
      for (const name of [data.meeting, data.pdf]) {
        await page.getByRole('row').filter({has:btn('预览 ' + name)})
          .filter({hasText:/可检索|已就绪|已发布/}).waitFor()
      }
      await btn('检索').click()
      await page.getByLabel('检索词').fill('星帆展台布置')
      const [response] = await Promise.all([
        page.waitForResponse(r => r.url().endsWith('/api/v1/search'), {timeout:35000}),
        btn('检索片段').click()
      ])
      const report = await response.json()
      const d = report.diagnostics
      result.rrf_k = d.rrf_k
      check('混合检索未降级', report.mode === 'hybrid' && report.status === 'ok' &&
        d.keyword_ran && d.dense_ran && d.rrf_k > 0 && !d.rerank_attempted &&
        report.hits.some(h => h.filename === data.meeting && h.keyword_rank && h.dense_rank))
      const row = page.getByRole('article').filter({hasText:data.meeting}).first()
      await row.getByRole('button', {name:'核对原文'}).click()
      check('会议纪要原句', (await dialog.locator('mark').innerText()).includes('会务组'))
      await btn('关闭原文').click()
      await btn('新对话').click()
    } else {
      if (data.follow) await btn('继续追问').click()
      await page.waitForFunction(id => document.querySelector('[data-testid="m4-model"]')?.value === id, data.model)
      await page.getByTestId('m4-question').fill(data.question)
      const [stream] = await Promise.all([
        page.waitForResponse(r => r.url().endsWith('/api/v1/query/stream')),
        page.getByTestId('m4-submit').click()
      ])
      const body = stream.request().postDataJSON()
      result.request = body.request_id
      result.conversation = body.conversation_id
      check('云端提问与流式响应', stream.ok() && stream.headers()['content-type']?.startsWith('text/event-stream') &&
        body.answer_style === 'natural' && body.allow_cloud && body.model_id === data.model && !body.rerank_mode && !body.feedback &&
        !body.scope.clear && !body.scope.document_ids?.length)
      const active = page.locator('.asked')
      await active.getByRole('heading', {name:data.question, exact:true}).waitFor()
      const done = active.getByTestId('m4-done')
      await done.or(page.locator('.notice[role=alert]')).first().waitFor({timeout:45000})
      check('未出现请求错误', await done.isVisible())
      result.ui_status = await done.locator('strong').getAttribute('class')
      check('正常终态', result.ui_status === 'state-answered')
      const claim = active.getByTestId('m4-claim').filter({hasText:data.fact}).first()
      check('答案含对应事实', await claim.count() === 1)
      await claim.getByRole('button', {name:/引用/}).first().click()
      const image = dialog.getByAltText('原件第 1 页', {exact:true})
      await image.waitFor()
      await image.evaluate(img => img.decode())
      const box = dialog.getByTestId('m5-bbox').first()
      await box.waitFor()
      const a = await image.boundingBox(), b = await box.boundingBox()
      check('PDF 首页面内定位', a && b && b.width > 1 && b.height > 1 &&
        b.x >= a.x - 1 && b.y >= a.y - 1 && b.x+b.width <= a.x+a.width+1 &&
        b.y+b.height <= a.y+a.height+1)
      check('高亮对应事实', (await dialog.locator('mark').allTextContents()).join('').includes(data.fact))
      await btn('关闭原文').click()
    }
    result.ui_ok = true
  } catch (e) {
    result.error = e.name
  }
  return result
}
"""


def require(ok, name):
    if not ok:
        raise CheckFailed(name)


class CheckFailed(Exception):
    """仅允许本脚本编写的固定检查名称进入报告。"""


def exercise(folder, server, http, lm, model_id, recalls, rows, samples):
    session = "m75-" + uuid4().hex[:10]
    script = folder / "flow.js"

    def step(stage, **data):
        row = {"stage": stage}
        rows.append(row)
        script.write_text(SCRIPT.replace("__DATA__", json.dumps(data)), encoding="utf-8")
        raw = browser(session, "run-code", "--filename", str(script))
        try:
            result = json.loads(raw)
        except json.JSONDecodeError:
            raise CheckFailed("浏览器未返回结构化的操作结果") from None
        request = result.pop("request", None)
        conversation = result.pop("conversation", None)
        row.update(result)
        require(row.get("ui_ok"), "桌面操作")
        return conversation, request

    def dual(document_id):
        require(len(recalls) == 1, "单次检索观察")
        observed = recalls.pop()
        ranks = {
            path: next(
                (
                    i
                    for i, h in enumerate(observed[path], 1)
                    if str(h["document_id"]) == document_id
                ),
                None,
            )
            for path in ("keyword", "dense", "fused")
        }
        rows[-1]["target_rank"] = ranks
        require(all(ranks.values()), "目标资料必须同时命中关键词、向量和融合结果")

    pdf = _binary(RECEIPT, word=False)
    samples.mkdir(exist_ok=False)
    files = [samples / f.name for f in (MEETING, pdf)]
    for path, doc in zip(files, (MEETING, pdf), strict=True):
        path.write_bytes(doc.content)
    try:
        browser(session, "open", server.base_url.split("/api/")[0])
        browser(session, "resize", "1440", "960")
        step("上传", files=list(map(str, files)))
        rows.append({"stage": "Worker 发布与向量入库"})
        require(run_once(server.settings, lm) == 2, "上传文件未进入两项入库任务")
        while index_batch(server.settings, lm):
            pass
        docs = {d["relative_path"]: d for d in directory(http)}
        require(set(docs) == {MEETING.name, pdf.name}, "仅允许两件测试原件")
        require(all(d["index_status"] == "ready" for d in docs.values()), "入库状态")
        with server.connect() as conn:
            builds, chunks, vectors = conn.execute(
                f"""SELECT count(DISTINCT c.build_id), count(*),
                           count(*) FILTER (WHERE vector_dims(e.embedding)=2560)
                    FROM published_chunks c LEFT JOIN local_embeddings e ON {MATCH}""",
                {"profile": lm.profile},
            ).fetchone()
        rows[-1].update(builds=builds, chunks=chunks, vectors_2560=vectors)
        require(builds == 2 and chunks == vectors, "当前构建的向量维度、正文与配置")
        rows[-1]["ready"] = True
        step("会议资料检索", meeting=MEETING.name, pdf=pdf.name)
        dual(docs[MEETING.name]["document_id"])

        doc = docs[pdf.name]
        params = {"version_id": doc["active_version_id"], "build_id": doc["active_build_id"]}
        parsed = (
            http.get(f"documents/{doc['document_id']}/parsed", params=params)
            .raise_for_status()
            .json()
        )
        original = "".join(PdfReader(BytesIO(pdf.content)).pages[0].extract_text().split())
        conversation = previous = None
        for name, question, fact in TURNS:
            cid, rid = step(
                name, question=question, fact=fact, model=model_id, follow=bool(conversation)
            )
            require(
                cid and rid and rid != previous and cid == (conversation or cid), "会话及请求编号"
            )
            snapshot = (
                http.get(
                    f"query/requests/{rid}", params={"space_id": "team_a", "conversation_id": cid}
                )
                .raise_for_status()
                .json()
            )
            answer = snapshot["result"]
            rows[-1].update(status=answer["status"], operation=answer["operation"])
            require(snapshot["status"] == "done" and answer["status"] == "answered", "执行状态")
            if not previous or recalls:
                dual(doc["document_id"])
            if previous:
                require(
                    answer["scope"]["document_ids"] == [doc["document_id"]],
                    "追问没有继承本轮 PDF",
                )
            source = {s["id"]: s for s in answer["sources"]}
            verified = bool(source) and all(
                s["document_id"] == doc["document_id"]
                and all(s[k] == v for k, v in params.items())
                and s["source"] == "native"
                and s["locator"]["page"] == 1
                and exact_quote(parsed["text"], s)
                and "".join(s["quote"].split()) in original
                for s in source.values()
            )
            claims = answer["claims"]
            verified &= any(
                fact in c["text"] and any(fact in source[i]["quote"] for i in c["source_ids"])
                for c in claims
            ) and all(c["source_ids"] and all(i in source for i in c["source_ids"]) for c in claims)
            verified &= {i for c in claims for i in c["source_ids"]} == set(source)
            verified &= not any("归纳未通过" in w for w in answer["warnings"])
            rows[-1].update(exact_quotes=verified, sources=len(source))
            require(verified, "原件、解析字符区间与回答引用")
            conversation, previous = cid, rid
    finally:
        browser(session, "close")


def summary(output, report):
    lines = [
        "# M7.5 桌面全链路联调",
        "",
        "只用隔离库、合成原件与桌面构建。真实 LM Studio 和 DeepSeek 官网按请求计量。",
        "",
    ]
    for row in report["rows"]:
        outcome = row.get("ui_ok", row.get("ready", False))
        lines.append(f"- {row['stage']}　{'已执行' if outcome else '未完成'}")
    lines.extend(["", "结果　" + ("通过" if report["passed"] else "失败，见 " + report["error"])])
    if report["passed"]:
        lines += [
            "",
            "本次使用的虚构原件　"
            + " · ".join(f"[{name}](samples/{name})" for name in sorted(report["samples"])),
        ]
    lines.extend(["", "[桌面和定位断言](results.json) · [模型计量](usage.json)"])
    (output / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def run(output):
    output.mkdir(exist_ok=False, parents=True)
    rows, recalls, events = [], [], []
    tag = "M7.5-flow-" + uuid4().hex[:10]
    report = {"milestone": "M7.5", "run_id": tag, "passed": False, "rows": rows}
    try:
        require(
            shutil.which(os.getenv("PLAYWRIGHT_CLI") or "playwright-cli"), "缺少 Playwright CLI"
        )
        web = ".local/check-web" if os.getenv("MYRAG_CHECK_BUILD") == "1" else "frontend/dist"
        require((ROOT / web / "index.html").is_file(), "缺少生产前端构建")
        report["web"] = web
        chat = client()
        target = target_for(chat)
        require(target.provider == "deepseek", "默认模型应为 DeepSeek 官网")
        lm = load_local_embedding({"LOCAL_EMBEDDING_ENABLED": "true"})
        (ROOT / ".local").mkdir(exist_ok=True)
        with (
            TemporaryDirectory(dir=ROOT / ".local", prefix="m75-flow-") as tmp,
            isolated_settings() as settings,
            live_server(
                settings=replace(settings, run_id=tag),
                embedding=lm,
                chat=chat,
                search_observer=recalls.append,
                serve_web=True,
            ) as server,
            authenticated(server) as http,
        ):
            try:
                samples = output / "samples"
                exercise(Path(tmp), server, http, lm, target.model_id, recalls, rows, samples)
                report["samples"] = {f.name: sha(f) for f in samples.iterdir()}
            finally:
                events = ledger(server, 0)
        counts = Counter(e["operation"] for e in events)
        routes = {
            "embedding": ("lmstudio", LOCAL_MODEL),
            "query_embedding": ("lmstudio", LOCAL_MODEL),
            **{
                op: (target.provider, target.model)
                for op in (INTENT, FOLLOWUP, EVIDENCE, WRITE, VERIFY)
            },
        }
        require(
            all(counts[k] for k in routes)
            and counts[EVIDENCE] >= 2
            and counts[WRITE] == counts[VERIFY] == 2
            and counts["query_embedding"] >= 2
            and all(
                e["scope"] == "evaluation"
                and e["run_id"] == tag
                and e["status"] == "success"
                and routes.get(e["operation"]) == (e["provider"], e["model"])
                for e in events
            ),
            "模型路线与问答计量",
        )
        report["passed"] = True
    except Exception as exc:  # noqa: BLE001 不回显浏览器、HTTP 或供应商错误正文
        report["error"] = str(exc) if isinstance(exc, CheckFailed) else type(exc).__name__
    report.update(
        counts=Counter(e["operation"] for e in events),
        cloud=totals([e for e in events if e["provider"] == "deepseek"]),
    )
    save(output / "usage.json", events)
    save(output / "results.json", report)
    summary(output, report)
    print("M7.5 桌面联调", "通过" if report["passed"] else "失败", output / "results.json")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", required=True, action="store_true", help="启用真实模型并产生用量")
    parser.add_argument("--output", required=True, type=Path, help="新报告目录")
    raise SystemExit(run(parser.parse_args().output.resolve()))
