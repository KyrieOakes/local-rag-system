// 浏览器只访问本轮隔离服务。所有照片、表格、纪要均为虚构测试原件。
async page => {
  const files = __ASSETS__
  page.setDefaultTimeout(8000)
  const logs = [], checks = [], shots = []
  let queries = 0
  page.on('request', r => {
    if (r.method() === 'POST' && r.url().endsWith('/api/v1/query/stream')) queries++
  })
  const btn = name => page.getByRole('button', { name, exact: typeof name === 'string' })
  const click = name => btn(name).click()
  const check = (ok, name) => {
    if (!ok) throw Error(name)
    checks.push(name)
  }
  const shot = async name => {
    const file = name + '.png'
    await page.screenshot({ path: files.out + '/' + file, animations: 'disabled' })
    shots.push(file)
  }
  const body = () => page.locator('body').innerText()
  const see = text => page.getByText(text).first().waitFor()
  const question = page.getByTestId('m4-question')
  const claims = page.locator('.asked, .reading-task').getByTestId('m4-claim')
  const mark = page.getByRole('dialog').locator('mark')
  const boxes = page.getByTestId('m5-bbox')
  const ask = async (q, pattern) => {
    await question.fill(q)
    await page.getByTestId('m4-submit').click()
    await page.getByRole('heading', {name:q,exact:true}).waitFor()
    try {
      await claims.filter({hasText:pattern}).first().waitFor()
    } catch (error) {
      await shot('failed-claim')
      throw error
    }
    await page.locator('.asked').getByTestId('m4-done').waitFor()
  }
  const framed = async (alt, pattern, n=1) => {
    const img=page.getByAltText(alt,{exact:true})
    await img.waitFor()
    await img.evaluate(i => i.decode())
    await boxes.first().waitFor()
    const actual=(await mark.allTextContents()).join('').replace(/\s/g,'')
    check(pattern.test(actual), alt + '与高亮文字一致')
    const frame=await img.boundingBox()
    const all=await boxes.all()
    check(all.length===n,alt+'高亮数量 '+n)
    for (const box of all) {
      const r=await box.boundingBox()
      check(r.width>1 && r.height>1 && frame.x<=r.x+1 && frame.y<=r.y+1 &&
        r.x+r.width<=frame.x+frame.width+1 && r.y+r.height<=frame.y+frame.height+1,alt+'定位未越界')
    }
  }
  page.on('pageerror',e=>logs.push(e.name))
  page.on('response',r=>{
    if (r.status()>=400 && r.url().includes('/api/')) logs.push('HTTP '+r.status())
  })
  await ask('我 12 月 12 号好像有几个开发文档，都干了些啥？', /项目筛选/)
  const review=await body()
  check(review.includes('工作日期 2026-12-12') && review.includes('已读 2') && review.includes('独立重试') && await claims.count()===2,'工作日期锁定两份日志')
  await shot('01-review')
  await click(/引用 \d+，打开 B\.pdf/)
  await framed('原件第 1 页', /性能测试尚未完成/)
  await shot('02-native')
  await click('关闭原文')
  await click(/引用 \d+，打开 A\.docx/)
  await mark.first().waitFor()
  check((await mark.innerText()).includes('独立重试'),'Word 原段落')
  await click('关闭原文')
  if (files.m6) {
    await click('限定范围')
    await page.getByLabel('日期依据').selectOption('uploaded_at')
    await page.getByLabel('开始日期').fill('2026-12-12')
    await page.getByLabel('结束日期').fill('2026-12-12')
    await page.getByLabel('仅我上传').check()
    await click('完成')
    const q = '请按已选时间统计2026年12月12日的资料，有几份开发日志？'
    await question.fill(q)
    await page.getByTestId('m4-submit').click()
    await page.getByRole('heading', {name:q,exact:true}).waitFor()
    await page.locator('.asked').getByTestId('m4-done').waitFor()
    const selected = await page.locator('.answer-view').innerText()
    const names = await page.locator('.answer-files .grow').allTextContents()
    check(selected.includes('上传时间 2026-12-12') && selected.includes('仅我上传') &&
      selected.includes('命中 2') && names.sort().join(',')==='A.docx,C.pdf', '上传时间只计入对应的两份日志')
    await shot('02-upload-date')
    const conflict = '按工作日期统计2026年12月12日的资料，有几份开发日志？'
    const before = queries
    await question.fill(conflict)
    await page.getByTestId('m4-submit').click()
    await page.getByRole('alert').filter({hasText:'核对日期依据'}).waitFor()
    check(await question.inputValue()===conflict && !await claims.count() &&
      !await page.locator('.answer-files').count(),'时间口径冲突保留草稿并清除旧结果')
    check(await page.getByLabel('日期依据').inputValue()==='uploaded_at' &&
      await page.getByLabel('开始日期').inputValue()==='2026-12-12' &&
      await page.getByLabel('结束日期').inputValue()==='2026-12-12' &&
      await page.getByLabel('仅我上传').isChecked(), '展开原筛选且不放宽条件')
    await shot('02-conflict')
    await page.getByLabel('日期依据').selectOption('business_date')
    await click('完成')
    check(queries===before+1 && !await page.getByRole('alert').count(),'修改条件不会自动重试')
    await page.getByTestId('m4-submit').click()
    await page.locator('.asked').getByTestId('m4-done').waitFor()
    const adjusted=await page.locator('.answer-files .grow').allTextContents()
    check(queries===before+2 && adjusted.sort().join(',')==='A.docx,B.pdf','确认工作日期重新提问后只命中 A、B')
    await click('已限定范围')
    await click('清除条件')
    await click('完成')
  }
  const pick=page.locator('[aria-label="选择文件"]')
  await pick.setInputFiles(files.batch)
  await click('上传并总结')
  await see(/本批 5 份，已读 4 份，待处理 0 份，失败 1 份/)
  const batch=await body()
  check(batch.includes('排期有分歧') && batch.includes('待复核 1 份') && !batch.includes('601.80') && !batch.includes('周三上线'),'批次范围与待复核隔离')
  await shot('03-batch')
  await claims.filter({hasText:/19\s*台/}).getByRole('button').click()
  await framed('原件第 3 页',/通过19台，待复核3台/)
  await shot('04-region')
  await click('上一页')
  await page.getByAltText('原件第 2 页').waitFor()
  check(await boxes.count()===0,'翻页移除前页标记')
  await click('回到定位')
  await framed('原件第 3 页',/待复核3台/)
  await click('关闭原文')
  await click('查看并处理')
  await see(/识别候选，待复核/)
  check(!await page.getByLabel('定位原文片段').count(),'待复核无已发布片段')
  const preview=page.getByAltText('原件第 1 页',{exact:true})
  await preview.waitFor()
  await preview.evaluate(i=>i.decode())
  check(await preview.evaluate(i=>i.naturalWidth===1400 && i.naturalHeight===920),'复核区显示未裁切原件')
  await shot('05-review-gate')
  await click('关闭预览')
  await click('我的文档')
  await pick.setInputFiles(files.other)
  await click('确认上传 3 份')
  await page.getByRole('dialog',{name:'上传结果'}).waitFor()
  await click('关闭上传窗口')
  for(const name of ['PARSE-07.pdf','PARSE-08.docx','PARSE-09.png']){
    await page.getByRole('row').filter({has:btn('预览 '+name)}).filter({hasText:/可检索|已就绪|已发布/}).waitFor({timeout:15000})
  }
  await click('新对话')
  await ask('工单 QH-052 待补发几台？',/待补发\s*5\s*台/)
  await click(/引用 \d+，打开 PARSE-08\.docx/)
  await framed('原件内嵌图 1',/QH-052待补发5台/,2)
  check((await page.getByRole('dialog').innerText()).includes('第 4 段'),'内嵌截图所属段落')
  await shot('06-word')
  await click('关闭原文')
  await ask('调拨单 DB-781 余下几件未签收？',/余下\s*4\s*件/)
  await click(/引用 \d+，打开 PARSE-09\.png/)
  await framed('原件第 1 页',/余下4件未签收/,3)
  await shot('07-rotation')
  await click('关闭原文')
  await click('检索')
  await page.getByLabel('检索词',{exact:true}).fill('4,331.00')
  await click('检索片段')
  await page.getByRole('article').filter({hasText:'4,331.00'}).getByRole('button',{name:'核对原文'}).click()
  await framed('原件第 1 页',/4,331\.00/)
  const row=page.locator('article.selected-block td')
  check(await row.count()===4 && await row.nth(2).innerText()==='','采购表空列保留')
  await shot('08-table')
  await click('关闭原文')
  await page.getByLabel('切换演示账号').selectOption('u2')
  await see('team_x')
  check(!(await body()).includes('4,331.00') && !await boxes.count(),'切换账号清空原图和片段')
  check(!logs.length,'无前端或接口错误')
  return {passed:true, checks, shots, viewport:page.viewportSize()}
}
