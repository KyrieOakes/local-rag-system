// 仅使用独立服务的两份虚构记录。验证真实判读经过浏览器和 SSE 后的表现。
async page => {
  const folder = __OUT__
  const target = __TARGET__
  const checks = [], shots = [], errors = []
  const check = (ok, label) => {
    if (!ok) throw Error(label)
    checks.push(label)
  }
  const capture = async name => {
    const file = name + '.png'
    await page.screenshot({path: folder + '/' + file, animations: 'disabled'})
    shots.push(file)
  }
  const keys = []
  page.on('pageerror', e => errors.push(e.name))
  page.on('request', request => {
    if (request.url().endsWith('/query/stream')) {
      const body = request.postDataJSON()
      keys.push(body.allow_cloud === true && body.model_id === target.model_id &&
        !('local_judge' in body) && (!body.rerank_mode || body.rerank_mode === 'off'))
    }
  })
  page.setDefaultTimeout(15000)
  const button = name => page.getByRole('button', {name})
  const active = page.locator('.asked')
  const question = page.getByTestId('m4-question')
  const done = active.getByTestId('m4-done')
  const claims = active.getByTestId('m4-claim')
  const titles = active.getByTestId('m61-decision')
  const model = page.getByTestId('m4-model')
  const modelCheck = async () => {
    await titles.waitFor()
    check((await titles.locator('span').first().innerText()).trim() === target.label + ' · ' + target.model,
      '判读结果标明 ' + target.label + ' ' + target.model)
  }
  const result = () => active.locator('.answer-view').innerText()
  const ask = async text => {
    await question.fill(text)
    await page.getByTestId('m4-submit').click()
    await page.getByRole('heading', {name: text, exact: true}).waitFor()
    await done.waitFor({timeout:50000})
    await modelCheck()
  }
  await page.waitForFunction(id => document.querySelector('[data-testid="m4-model"]')?.value === id, target.model_id)
  const selected = await model.locator('option:checked').innerText()
  const hint = await page.getByTestId('m61-model').innerText()
  check(selected && hint.includes(selected) && hint.includes('可能产生费用') &&
    !await page.getByTestId('m4-cloud').count(), '默认使用 ' + target.label + '，提示所选模型与费用，无需手动勾选')
  check(await page.getByTestId('m61-toggle').count()===0, '不再提供本机判读开关')
  await ask('泡棉的单价多少？')
  check((await result()).includes('未找到证据') && !await claims.count() &&
    !await active.getByTestId('m4-source').count(), '缺少目标属性时不显示其他商品价格')
  await capture('01-absent')
  await ask('泡棉的数量和单价？')
  check((await result()).includes('部分结果') && (await claims.allTextContents()).join().includes('四箱') &&
    !(await result()).includes('钉子') && await claims.count() === 1, '部分结果仅引数量')
  await active.getByText(/查看原文证据/).click()
  check(await active.getByTestId('m4-source').count() === 1, '展开后只有选中的证据')
  await capture('02-partial')
  await button(/引用 1，打开 核对单甲.md/).click()
  const mark = page.getByRole('dialog').locator('mark')
  await mark.first().waitFor()
  check((await mark.allTextContents()).join('').includes('采购泡棉四箱'), '点击引用回到原件精确位置')
  await capture('03-source')
  await button('关闭原文').click()
  await ask('这两组最终定下来由谁签收？')
  const choices = active.getByTestId('m4-clarification')
  check(await choices.getByRole('button').count() === 3 && !await claims.count(), '责任人分歧展示两个依据和对比')
  await capture('04-clarify')
  await button('对比全部说法').click()
  await choices.waitFor({state:'hidden'})
  await done.waitFor()
  await modelCheck()
  check(await claims.count() === 2 && (await result()).includes('门岗') && (await result()).includes('仓管'),
    '选择对比保留双方原话且不循环提问')
  await capture('05-compare')
  await ask('我有几份文件？')
  const list = active.locator('.answer-files')
  check(await list.locator('.grow').count() === 2 && (await list.innerText()).includes('上传日') &&
    (await list.innerText()).includes('工作日') && !await claims.count(), '清单标出工作日期与上传日期')
  await capture('06-list')
  await ask('两组各想让谁签收，现在究竟按哪一方的方案办？')
  check(await choices.getByRole('button').count() === 3 && !await claims.count() &&
    (await choices.innerText()).includes('门岗') && (await choices.innerText()).includes('仓管'),
    '对比后追问最终裁决时保留两方依据，不能代替用户决定')
  await capture('07-compare-decision')
  check(keys.length === 6 && keys.every(Boolean), '请求与澄清恢复均使用所选的 ' + target.label + '，精排关闭')
  check(!errors.length, '未出现前端异常')
  return {target, checks, shots, viewport: page.viewportSize()}
}
