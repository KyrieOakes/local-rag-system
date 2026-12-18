"""桌面自然回答、两种原文视图及后台继续，使用虚构资料和协议回放。"""

import json
import time
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from zoneinfo import ZoneInfo

from tests.core_samples import QUESTION, library, logs
from tests.m1 import Upload
from tests.run_e4 import browser

SCRIPT = r"""
async page => {
  const data = __DATA__
  const checks = []
  const expect = (ok, name) => { if(!ok) throw Error(name); checks.push(name) }
  const shot = name => page.screenshot({path:data.out + '/' + name + '.png', animations:'disabled'})
  const ask = async () => {
    await page.getByTestId('m4-question').fill(data.question)
    await page.getByTestId('m4-submit').click()
  }
  const btn = name => page.getByRole('button', {name,exact:true})
  const done = page.getByTestId('m4-done')
  const bar = page.getByRole('progressbar',{name:'资料阅读进度'})
  const errors = []
  page.on('pageerror', e => errors.push(e.name))
  page.setDefaultTimeout(18000)
  await page.setViewportSize({width:1280,height:860})
  await ask()
  await bar.waitFor()
  await page.waitForFunction(()=>document.querySelector('progress')?.value > 0)
  expect((await bar.getAttribute('max'))==='14','14 份实时报数')
  await shot('01-progress')
  await done.waitFor()
  const claims=page.getByTestId('m4-claim')
  expect((await claims.innerText()).includes('还没完成'),'归纳后保留未完成')
  await shot('02-answer')
  await claims.locator('.more-citations').click()
  expect(await claims.locator('.citation:not(.more-citations)').count()===14,'展开全部引用')
  await claims.getByRole('button',{name:/引用 1，/}).click()
  const reader=page.locator('.reader-slot')
  const mark=reader.locator('mark')
  await mark.waitFor()
  expect((await mark.innerText()).includes('尚未完成') && await reader.locator('h1').count()===1,'阅读模式定位末行')
  expect(await reader.getByRole('table').count()===1 && await reader.locator('img').count()===0,'表格渲染与图片拦截')
  await shot('03-reader')
  await btn('源码').click()
  expect((await reader.locator('pre mark').innerText()).includes('尚未完成'),'源码精确定位')
  await btn('阅读').click()
  await page.setViewportSize({width:960,height:760})
  await reader.locator('h1').scrollIntoViewIfNeeded()
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'窄桌面无横向溢出')
  await shot('04-narrow')
  await btn('关闭原文').click()
  await page.setViewportSize({width:1280,height:860})
  await btn('新对话').click()
  await ask()
  await bar.waitFor()
  await btn('转到后台').click()
  await btn('恢复回答').waitFor()
  await shot('05-background')
  await done.waitFor()
  expect((await claims.innerText()).includes('还没完成') && !errors.length,'转后台后恢复相同结论')
  return checks
}
"""


def run():
    stamp = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d-%H%M%S")
    out = Path("reports/M7.5") / (stamp + "-核心桌面")
    out.mkdir(parents=True)
    print(out, flush=True)

    def slow(data, items):
        time.sleep(0.25)

    table = "## 模块巡检\n\n|项目|结果|\n|---|---|\n|导入|通过|\n|性能测试|待办|\n\n![图示](https://invalid.test/i)\n\n"
    files = [
        Upload(f.name, f.content.replace("## 例行记录".encode(), (table + "## 例行记录").encode()))
        for f in logs()
    ]
    session = "core-" + uuid4().hex[:8]
    with (
        TemporaryDirectory(dir=".local") as tmp,
        library(files, slow, serve_web=True) as (_, calls, server),
    ):
        script = Path(tmp) / "check.js"
        script.write_text(
            SCRIPT.replace("__DATA__", json.dumps({"out": str(out), "question": QUESTION}))
        )
        try:
            browser(session, "open", server.base_url.split("/api/")[0])
            checks = json.loads(browser(session, "run-code", "--filename", str(script)))
            assert sum("documents" not in c for c in calls) == 2 and len(checks) == 8
            (out / "checks.json").write_text(
                json.dumps(
                    {"checks": checks, "simulated_calls": len(calls)}, ensure_ascii=False, indent=2
                )
            )
            print(checks)
        finally:
            browser(session, "close")


if __name__ == "__main__":
    run()
