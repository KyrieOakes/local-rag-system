// 以桌面网页的时间为准。此函数由 Playwright CLI 在每次独立回放时执行。
async page => {
  const mode = new URL(page.url()).searchParams.get('e4')
  await page.getByTestId('m4-question').fill('12 月 12 日的两份开发日志做了什么？')
  await page.getByTestId('m61-model').waitFor()
  await page.evaluate(() => {
    const t = { events: [], dom: {}, changes: [], requests: 0 }
    window.e4Timings = t
    let start = null
    const ms = () => Math.round(performance.now() - start)
    const el = key => document.querySelector('[data-testid="m4-' + key + '"]')
    const first = key => { if (!(key in t.dom)) t.dom[key] = ms() }
    let prev = ''
    const watch = new MutationObserver(() => {
      if (start === null) return
      for (const name of ['accepted', 'progress', 'source', 'claim', 'done', 'cancel']) {
        const node = el(name)
        if (node && node.getBoundingClientRect().height && node.textContent.trim()) first(name)
      }
      const sources = document.querySelectorAll('[data-testid="m4-source"]').length
      const claims = document.querySelectorAll('[data-testid="m4-claim"]').length
      if (claims >= 2) first('second')
      const current = JSON.stringify([el('accepted')?.textContent, el('progress')?.textContent, sources, claims, !!el('done')])
      if (current !== prev) {
        prev = current
        t.changes.push(ms())
      }
    })
    watch.observe(document.body, { subtree: true, childList: true, characterData: true })
    el('submit').addEventListener('click', () => { start = performance.now() }, { capture: true, once: true })
    const original = window.fetch
    window.fetch = async (...args) => {
      const url = String(args[0]?.url ?? args[0])
      if (/\/api\/v1\/query(?:\/stream)?$/.test(url)) t.requests++
      const result = await original.apply(window,args)
      if (!/\/api\/v1\/query(?:\/stream)?$/.test(result.url)) return result
      const streaming = result.url.endsWith('/stream')
      const reader = result.clone().body.getReader()
      const decoder = new TextDecoder()
      let buf = ''
      window.e4Read = (async () => {
        try {
          while (true) {
            const { value, done } = await reader.read()
            if (done) break
            if (!streaming) continue
            buf += decoder.decode(value, { stream: true })
            buf = buf.replace(/\r\n/g, '\n')
            const parts = buf.split('\n\n')
            buf = parts.pop()
            for (const block of parts) {
              const event = block.match(/^event: *(.*)$/m)?.[1]
              const data = block.match(/^data: *(.*)$/m)?.[1]
              if (event && data) t.events.push({ event, seq: JSON.parse(data).seq, ms: ms() })
            }
          }
          if (!streaming) t.events.push({ event: 'done', seq: 1, ms: ms() })
        } catch { t.aborted = true }
      })()
      return result
    }
  })
  await page.getByTestId('m4-submit').click()
  if (mode === 'cancel') {
    await page.getByTestId('m4-source').first().waitFor({ timeout: 10000 })
    await page.waitForTimeout(300)
    await page.getByTestId('m4-cancel').click()
    await page.getByTestId('m4-submit').waitFor({timeout:5000})
    await page.waitForTimeout(150)
    return await page.evaluate(() => window.e4Timings)
  }
  await page.getByTestId('m4-done').first().waitFor({ timeout: 45000 })
  return await page.evaluate(async () => {
    await window.e4Read
    return window.e4Timings
  })
}
