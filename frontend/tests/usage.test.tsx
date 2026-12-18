// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import App from '../src/App'
import * as queries from '../src/query/api'
import * as api from '../src/shared/api'

const stats = {
  calls: 3, succeeded: 1, failed: 1, unknown: 1, retries: 1,
  input_tokens: 1200, output_tokens: null, total_tokens: 1200, missing_tokens: 2,
  estimated_cny: 0.0000021, unpriced: 1, actual_cny: null, unbilled: 3,
  avg_latency_ms: 120,
}
const report = {
  summary: stats, groups: [{ ...stats, label: '示例向量模型' }],
  recent: [{
    event_id: 'test-1', started_at: '2026-12-16T01:02:03Z', provider: '演示供应商',
    model: '示例向量模型', operation: 'embedding', status: 'success', attempt: 2,
    latency_ms: 82.3, input_tokens: 1200, output_tokens: 0, total_tokens: 1200,
    estimated_cny: 0.0000021, actual_cny: 0, profile: 'profile-a', run_id: 'trial-v2', scope: 'app',
  }],
}
it('按模型显示本机 Qwen4 的用量和已包含的缓存命中', async () => {
  request.mockResolvedValueOnce(Response.json({ ...report, groups: [
    { ...stats, label: 'local/UD-Q4_K_M', cached_tokens: 704 },
  ] }))
  render(<App />)
  const panel = await openPanel()
  const table = await panel.findByRole('table', { name: '用量对比' })
  expect(table.textContent).toContain('Qwen4')
  expect(table.textContent).toContain('local/UD-Q4_K_M')
  expect(table.textContent).toContain('含缓存命中 704')
})

const request = vi.fn()

beforeEach(() => {
  vi.spyOn(queries, 'conversations').mockResolvedValue([])
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false }
  vi.spyOn(api, 'checkHealth').mockResolvedValue({ status: 'ok', database: true, storage: true })
  vi.spyOn(api, 'getModels').mockResolvedValue({ models: [], default_id: '1', default_configured: false })
  vi.stubGlobal('localStorage', window.sessionStorage)
  vi.spyOn(api, 'login').mockImplementation(async user_id => ({
    user_id, display_name: user_id, access_token: 'mock-' + user_id,
    space_id: user_id === 'u1' ? 'team_a' : 'team_x',
  }))
  vi.spyOn(api, 'getCatalog').mockResolvedValue([])
  vi.stubGlobal('fetch', request.mockReset().mockImplementation(async () => Response.json(report)))
})

afterEach(() => {
  cleanup()
  sessionStorage.clear()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

async function openPanel() {
  fireEvent.click(await screen.findByRole('button', { name: '模型用量' }))
  return within(screen.getByRole('dialog', { name: '模型用量' }))
}

it('按需查询当前空间的 30 天应用数据，分列未知、部分合计、实扣与估算', async () => {
  render(<App />)
  await screen.findByText('team_a')
  expect(request).not.toHaveBeenCalled()
  const panel = await openPanel()
  const table = await panel.findByRole('table', { name: '用量对比' })
  expect(request).toHaveBeenCalledTimes(1)
  expect(request).toHaveBeenCalledWith('/api/v1/usage?space_id=team_a&days=30&group_by=model&scope=app',
    expect.objectContaining({ headers: { Authorization: 'Bearer mock-u1' }, cache: 'no-store' }))
  expect(table.textContent).toContain('示例向量模型')
  const total = table.querySelector('tbody tr')!
  expect(total.textContent).toContain('1,200')
  expect(total.textContent).toContain('已知 1/3')
  expect(total.textContent).toContain('0.0000021')
  expect(total.textContent).toContain('已知 2/3')
  expect(total.lastElementChild?.textContent).toContain('未知')
  const summary = panel.getByText(/最近请求明细/)
  fireEvent.click(summary)
  const recent = panel.getByRole('table', { name: '请求明细' })
  expect(recent.textContent).toContain('09:02:03')
  expect(recent.textContent).toContain('第 2 次')
  expect(recent.textContent).toContain('trial-v2')
  expect(recent.textContent).toContain('profile-a')
  expect(recent.querySelector('tbody tr')?.lastElementChild?.textContent).toBe('0')
})

it('按操作区分意图判断和证据判读，保留实际供应商与模型', async () => {
  request.mockImplementation(async () => Response.json({
    ...report,
    groups: ['judge_intent', 'judge_evidence'].map(label => ({ ...stats, label })),
    recent: [{ ...report.recent[0], provider: '百炼', model: 'qwen3.7-plus', operation: 'judge_evidence' }],
  }))
  render(<App />)
  const panel = await openPanel()
  fireEvent.change(panel.getByLabelText('分组对比'), { target: { value: 'operation' } })
  const table = await panel.findByRole('table', { name: '用量对比' })
  expect(table.textContent).toContain('意图判断')
  expect(table.textContent).toContain('证据判读')
  expect(table.textContent).not.toContain('本机')
  fireEvent.click(panel.getByText(/最近请求明细/))
  const recent = panel.getByRole('table', { name: '请求明细' })
  expect(recent.textContent).toContain('qwen3.7-plus')
  expect(recent.textContent).toContain('百炼')
  expect(recent.textContent).toContain('证据判读')
})

it('切换对比范围会取消旧请求，导出时按新条件重新鉴权', async () => {
  let resolve!: (response: Response) => void
  request.mockReturnValueOnce(new Promise(done => { resolve = done }))
  render(<App />)
  const panel = await openPanel()
  const oldSignal = request.mock.calls[0][1].signal
  fireEvent.change(panel.getByLabelText('统计时间'), { target: { value: '0' } })
  fireEvent.change(panel.getByLabelText('数据范围'), { target: { value: 'evaluation' } })
  fireEvent.change(panel.getByLabelText('分组对比'), { target: { value: 'run' } })
  await panel.findByRole('table', { name: '用量对比' })
  expect(oldSignal.aborted).toBe(true)
  await act(async () => {
    resolve(Response.json({ ...report, groups: [{ ...stats, label: '过期数据' }] }))
  })
  expect(screen.queryByText('过期数据')).toBeNull()
  const query = '?space_id=team_a&days=0&group_by=run&scope=evaluation'
  expect(request.mock.calls.at(-1)?.[0]).toBe('/api/v1/usage' + query)
  request.mockResolvedValueOnce(new Response('event_id,model\r\nx,示例向量模型', { headers: { 'Content-Type': 'text/csv' } }))
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  vi.stubGlobal('URL', class extends URL {
    static createObjectURL() { return 'blob:mock' }
    static revokeObjectURL() {}
  })
  fireEvent.click(panel.getByText('下载 CSV'))
  await waitFor(() => expect(click).toHaveBeenCalledTimes(1))
  expect(request).toHaveBeenLastCalledWith('/api/v1/usage/export' + query, expect.objectContaining({
    headers: { Authorization: 'Bearer mock-u1' }, cache: 'no-store',
  }))
  expect(click.mock.instances[0]).toMatchObject({ download: expect.stringMatching(/\.csv$/) })
})

it('切换身份销毁旧面板，重新打开只读取新空间，拒绝结果不显示为零', async () => {
  render(<App />)
  const panel = await openPanel()
  await panel.findByRole('table', { name: '用量对比' })
  request.mockResolvedValueOnce(Response.json({ message: '当前空间不可访问' }, { status: 403 }))
  fireEvent.change(screen.getByLabelText('切换演示账号'), { target: { value: 'u2' } })
  expect(screen.queryByRole('dialog')).toBeNull()
  const current = await openPanel()
  await current.findByText('当前空间不可访问')
  expect(request.mock.calls.at(-1)?.[0]).toContain('space_id=team_x')
  expect(request.mock.calls.at(-1)?.[1].headers.Authorization).toBe('Bearer mock-u2')
  expect(current.queryByRole('table')).toBeNull()
  expect(current.queryByText('暂无调用记录')).toBeNull()
})

it('无调用时显示空状态，切换天数和分组后再查', async () => {
  request.mockResolvedValueOnce(Response.json({ summary: { calls: 0 }, recent: [], groups: [] }))
  render(<App />)
  const panel = await openPanel()
  await panel.findByText('暂无调用记录')
  expect((panel.getByText('下载 CSV') as HTMLButtonElement).disabled).toBe(true)
  fireEvent.change(panel.getByLabelText('统计时间'), { target: { value: '7' } })
  fireEvent.change(panel.getByLabelText('分组对比'), { target: { value: 'day' } })
  await panel.findByRole('table', { name: '用量对比' })
  expect(request.mock.calls.at(-1)?.[0]).toContain('days=7&group_by=day&scope=app')
  fireEvent.change(panel.getByLabelText('统计时间'), { target: { value: '90' } })
  fireEvent.change(panel.getByLabelText('数据范围'), { target: { value: 'all' } })
  fireEvent.change(panel.getByLabelText('分组对比'), { target: { value: 'profile' } })
  await panel.findByRole('table', { name: '用量对比' })
  expect(request.mock.calls.at(-1)?.[0]).toContain('days=90&group_by=profile&scope=all')
})

it('导出发现权限变化时隐藏已加载的对比数据和明细', async () => {
  render(<App />)
  const panel = await openPanel()
  await panel.findByRole('table', { name: '用量对比' })
  request.mockResolvedValueOnce(Response.json({ message: '权限已变化' }, { status: 403 }))
  fireEvent.click(panel.getByText('下载 CSV'))
  await panel.findByText('权限已变化')
  expect(panel.queryByRole('table')).toBeNull()
  expect(panel.queryByText(/最近请求明细/)).toBeNull()
  expect((panel.getByText('下载 CSV') as HTMLButtonElement).disabled).toBe(true)
})
