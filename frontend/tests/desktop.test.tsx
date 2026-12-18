// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import App from '../src/App'
import * as api from '../src/shared/api'
import * as queries from '../src/query/api'
import { models, result, source, claim } from './answerFixture'

beforeEach(() => {
  vi.spyOn(api, 'checkHealth').mockResolvedValue({ status: 'ok', database: true, storage: true })
  vi.spyOn(api, 'login').mockResolvedValue({ user_id: 'u1', display_name: 'u1', access_token: 'mock', space_id: 'team_a' })
  vi.spyOn(api, 'getCatalog').mockResolvedValue([])
  vi.spyOn(api, 'getModels').mockResolvedValue(models)
  vi.spyOn(queries, 'conversations').mockResolvedValue([])
  vi.stubGlobal('localStorage', window.sessionStorage)
})
afterEach(() => {
  cleanup()
  sessionStorage.clear()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

it('首页只展示问答，收起侧栏、打开高级设置与切换模型均保留草稿', async () => {
  render(<App />)
  const field = await screen.findByLabelText('问题') as HTMLTextAreaElement
  expect(screen.queryByText(/拖放文件或文件夹/)).toBeNull()
  fireEvent.change(field, { target: { value: '保留文本' } })
  fireEvent.click(screen.getByLabelText('收起侧栏'))
  fireEvent.click(screen.getByLabelText('展开侧栏'))
  expect(screen.queryByRole('checkbox', { name: '选择性复核' })).toBeNull()
  fireEvent.click(screen.getByLabelText('高级设置'))
  expect((screen.getByLabelText('选择性复核') as HTMLInputElement).checked).toBe(false)
  expect((screen.getByLabelText('本次精排') as HTMLSelectElement).value).toBe('off')
  fireEvent.keyDown(document, { key: 'Escape' })
  fireEvent.change(screen.getByLabelText('回答模型'), { target: { value: '6' } })
  expect(field.value).toBe('保留文本')
})

it('历史按上海日期分组，翻页不重发提问', async () => {
  const item = (n: number) => ({ conversation_id: String(n), title: '问答 ' + n, turn_count: 1,
    updated_at: new Date(Date.now() - n * 86400000).toISOString() })
  vi.mocked(queries.conversations).mockResolvedValueOnce(Array.from({ length: 40 }, (_, n) => item(n)))
    .mockResolvedValueOnce([item(40)])
  const ask = vi.spyOn(queries, 'ask')
  render(<App />)
  await screen.findByText('今天')
  expect(screen.getByText('昨天')).toBeDefined()
  fireEvent.click(screen.getByText('更早的会话'))
  await screen.findByText('问答 40')
  expect(ask).not.toHaveBeenCalled()
})

it('连续追问保留前文，Markdown 按表格和列表排版，阅读原句与输入互不遮挡', async () => {
  const markdown = '**安排**\n\n- 周五\n\n|人员|状态|\n|---|---|\n|一组|待确认|\n\n![外链](https://invalid.test/a.png)'
  vi.spyOn(queries, 'ask').mockImplementation(async (_, query, _signal, emit) =>
    emit({ type: 'done', result: { ...result(query.request_id),
      sources: [{ ...source, business_date: '2026-12-01' }], claims: [{ ...claim, text: markdown }] } }))
  vi.spyOn(api, 'getOriginal').mockResolvedValue(new TextEncoder().encode('📝\r\n建议周五上线。').buffer)
  render(<App />)
  const field = await screen.findByLabelText('问题') as HTMLTextAreaElement
  for (const question of ['何时上线？', '谁负责？']) {
    fireEvent.change(field, { target: { value: question } })
    await act(async () => { fireEvent.click(screen.getByTestId('m4-submit')) })
    expect(field.value).toBe('')
  }
  expect(screen.getByText('何时上线？')).toBeDefined()
  expect(screen.getAllByRole('table')).toHaveLength(2)
  expect(screen.getAllByRole('listitem')).toHaveLength(2)
  expect(document.querySelector('img[src*="invalid.test"]')).toBeNull()
  fireEvent.change(field, { target: { value: '我的草稿' } })
  fireEvent.click(screen.getAllByLabelText(/引用 1/)[0])
  const panel = await screen.findByRole('dialog', { name: '核对原文' })
  expect(panel.tagName).not.toBe('DIALOG')
  expect(panel.textContent).toContain('2026-12-01')
  expect(panel.querySelector('mark')?.textContent).toBe(source.quote)
  fireEvent.click(within(panel).getByLabelText('关闭原文'))
  expect(field.value).toBe('我的草稿')
  expect(screen.queryByRole('dialog')).toBeNull()
})
