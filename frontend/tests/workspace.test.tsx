// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import * as api from '../src/shared/api'
import App from '../src/App'
import * as queries from '../src/query/api'

const original: api.DocumentEntry = {
  title: '项目.md', relative_path: '资料/项目.md', size_bytes: 78,
  document_id: 'x', version_id: 'v1', active_version_id: null, status: 'received',
  processing_mode: 'local', index_status: 'queued', index_error: null,
  chunk_count: 0, active_build_id: null, can_rollback: false,
  space_id: 'team_a', uploaded_by: 'u1', uploaded_at: '2026-12-16T11:00:00+08:00', media_type: 'text/markdown',
}

const item = (position: number, status: api.UploadItem['status']): api.UploadItem => ({
  position, status, document_id: null, version_id: null,
  relative_path: position + '.md', message: null, retryable: false, error_code: null,
})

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
  vi.spyOn(api, 'getCatalog').mockImplementation(async session => session.user_id === 'u1' ? [original] : [])
})

afterEach(() => {
  cleanup()
  sessionStorage.clear()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

it('切换身份后立即隐藏原目录，旧请求晚到也不显示', async () => {
  let resolve!: (docs: api.DocumentEntry[]) => void
  vi.mocked(api.getCatalog).mockReturnValueOnce(new Promise(done => { resolve = done }))
  render(<App />)
  await waitFor(() => expect(api.getCatalog).toHaveBeenCalledTimes(1))
  fireEvent.change(screen.getByLabelText('切换演示账号'), { target: { value: 'u2' } })
  await waitFor(() => expect(api.getCatalog).toHaveBeenCalledTimes(2))
  resolve([original])
  await screen.findByText('team_x')
  expect(screen.queryByText('项目.md')).toBeNull()
})

it('预览原件保留文本，不执行 HTML，关闭后不残留正文', async () => {
  const text = '<img src="/unsafe" onerror="alert(1)">'
  const bytes = new TextEncoder().encode(text).buffer
  vi.spyOn(api, 'getOriginal').mockResolvedValue(bytes)
  vi.spyOn(api, 'getIndex').mockResolvedValue({ ...original, chunks: [] })
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  fireEvent.click(await screen.findByText('项目.md'))
  await screen.findByText(text)
  expect(document.querySelector('img[src="/unsafe"]')).toBeNull()
  fireEvent.click(screen.getByLabelText('关闭预览'))
  expect(screen.queryByText(text)).toBeNull()
})

it('上传默认 cloud，本机向量化，同名默认跳过，处理策略变化时重建幂等键', async () => {
  const batch = vi.spyOn(api, 'createBatch')
    .mockRejectedValueOnce(new api.ApiError('批次中断', 503, true))
    .mockResolvedValueOnce({ batch_id: 'batch', items: [item(1, 'skipped')] })
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  await screen.findByText('项目.md')
  const file = new File(['新内容'], '项目.md')
  Object.defineProperty(file, 'webkitRelativePath', { value: original.relative_path })
  const open = () => fireEvent.change(screen.getByLabelText('选择文件'), { target: { files: [file] } })
  open()
  const modes = () => within(screen.getByRole('dialog')).queryByRole('checkbox')
  expect(modes()).toBeNull()
  expect(within(screen.getByRole('dialog')).getByText(/向量化.*本机/)).toBeDefined()
  expect(screen.getByText(/是否复用.*版本.*索引配置/)).toBeDefined()
  const policy = screen.getByLabelText('资料/项目.md 的同名处理') as HTMLSelectElement
  expect(policy.value).toBe('skip')
  fireEvent.change(policy, { target: { value: 'replace' } })
  fireEvent.click(screen.getByText('确认上传 1 份'))
  await screen.findByText('批次中断')
  expect(batch.mock.calls[0][4]).toBe('cloud')
  expect(batch.mock.calls[0][1][0]).toMatchObject({ conflict_policy: 'replace', expected_version_id: 'v1' })
  fireEvent.change(policy, { target: { value: 'skip' } })
  expect(policy.value).toBe('skip')
  fireEvent.click(screen.getByText('确认上传 1 份'))
  await screen.findByText('上传结果')
  expect(batch.mock.calls[1][2]).not.toEqual(batch.mock.calls[0][2])
  expect(batch.mock.calls[1][4]).toBe('cloud')
  expect(batch.mock.calls[1][1][0].conflict_policy).toBe('skip')
  fireEvent.click(screen.getByLabelText('关闭上传窗口'))
  open()
  expect(modes()).toBeNull()
  expect((screen.getByLabelText('资料/项目.md 的同名处理') as HTMLSelectElement).value).toBe('skip')
})

it('重试时文件清单、路径及冲突策略不变则复用批次键', async () => {
  const batch = vi.spyOn(api, 'createBatch')
    .mockRejectedValueOnce(new api.ApiError('批次中断', 503, true))
    .mockResolvedValueOnce({ batch_id: 'b', items: [item(1, 'reused')] })
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  await screen.findByText('项目.md')
  fireEvent.change(screen.getByLabelText('选择文件'), { target: { files: [new File(['日志'], '日志.txt')] } })
  fireEvent.click(screen.getByText('确认上传 1 份'))
  await screen.findByText('批次中断')
  fireEvent.click(screen.getByText('确认上传 1 份'))
  await screen.findByText('上传结果')
  expect(batch.mock.calls[0][1]).toEqual(batch.mock.calls[1][1])
  expect(batch.mock.calls[0][2]).toEqual(batch.mock.calls[1][2])
  expect(batch.mock.calls.map(call => call[4])).toEqual(['cloud', 'cloud'])
})

it('不能解码时仍可点击下载，下载重新检查权限', async () => {
  const fetchOriginal = vi.spyOn(api, 'getOriginal')
    .mockResolvedValueOnce(new Uint8Array([255]).buffer)
    .mockRejectedValueOnce(new api.ApiError('权限已撤销', 403, false))
  vi.spyOn(api, 'getIndex').mockResolvedValue({ ...original, chunks: [] })
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  fireEvent.click(await screen.findByText('项目.md'))
  await screen.findByText(/无法以 UTF-8 展示/)
  fireEvent.click(screen.getByText('下载原件'))
  expect(fetchOriginal).toHaveBeenCalledTimes(2)
  expect(await screen.findByText('权限已撤销')).toBeDefined()
})

const indexed: api.DocumentEntry = {
  ...original, active_version_id: original.version_id, active_build_id: 'b1',
  index_status: 'ready', chunk_count: 1, can_rollback: true,
}

it.each([401, 403])('身份健康检查返回 %s 立即清除原件，不等匿名检查或自动登录', async status => {
  vi.useFakeTimers()
  vi.mocked(api.checkHealth).mockRestore()
  const ready = { status: 'ok', database: true, storage: true }
  let expired = false
  let complete!: (value: Response) => void
  vi.stubGlobal('fetch', vi.fn(async (_url, options) => {
    if (!expired) return Response.json(ready)
    if (options.headers) return Response.json({ message: '会话失效' }, { status })
    return new Promise<Response>(done => { complete = done })
  }))
  vi.mocked(api.getCatalog).mockResolvedValue([indexed])
  vi.spyOn(api, 'getIndex').mockResolvedValue({ ...indexed, chunks: [] })
  vi.spyOn(api, 'getOriginal').mockResolvedValue(new TextEncoder().encode('旧会话原件').buffer)
  await act(async () => { render(<App />) })
  fireEvent.click(screen.getByLabelText('我的文档'))
  await act(async () => { fireEvent.click(screen.getByText(indexed.title)) })
  expect(screen.getByText('旧会话原件')).toBeDefined()
  expired = true
  await act(async () => vi.advanceTimersByTimeAsync(30_000))
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(screen.queryByText('旧会话原件')).toBeNull()
  expect(screen.queryByText(indexed.title)).toBeNull()
  expect(screen.getByText(/会话已失效/)).toBeDefined()
  await act(async () => { complete(Response.json(ready)) })
  expect(api.login).toHaveBeenCalledTimes(1)
  expired = false
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '重新进入资料库' })) })
  expect(api.login).toHaveBeenCalledTimes(2)
  fireEvent.click(screen.getByLabelText('我的文档'))
  expect(screen.getByText(indexed.title)).toBeDefined()
  expect(screen.queryByText('旧会话原件')).toBeNull()
})

it('旧账号的健康检查迟到报错，不能撤掉新账号的工作区', async () => {
  let reject!: (error: Error) => void
  vi.mocked(api.checkHealth).mockImplementation(async (_, session) => session?.user_id === 'u1'
    ? new Promise<api.Health>((_ok, fail) => { reject = fail }) : { status: 'ok', database: true, storage: true })
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  await screen.findByText(original.title)
  fireEvent.change(screen.getByLabelText('切换演示账号'), { target: { value: 'u2' } })
  await screen.findByText('team_x')
  await act(async () => reject(new api.ApiError('已过期', 401, false)))
  expect(screen.getByText('team_x')).toBeDefined()
  expect(screen.queryByText(/会话已失效/)).toBeNull()
})

it('目录仅在处理期间自动刷新，完成后停止', async () => {
  vi.useFakeTimers()
  vi.mocked(api.getCatalog).mockResolvedValueOnce([original]).mockResolvedValue([indexed])
  await act(async () => { render(<App />) })
  fireEvent.click(screen.getByLabelText('我的文档'))
  expect(screen.getByText('等待处理')).toBeDefined()
  await act(() => vi.advanceTimersByTimeAsync(3000))
  expect(screen.getByText('已就绪')).toBeDefined()
  expect(screen.queryByText('仅本地检索')).toBeNull()
  expect(screen.getByText(/向量化均在本机/)).toBeDefined()
  await act(() => vi.advanceTimersByTimeAsync(10_000))
  expect(api.getCatalog).toHaveBeenCalledTimes(2)
})

it('片段定位按去 BOM 的 Unicode 码点截取，保留混合换行且拒绝错位片段', async () => {
  const body = '📝\r\n第一段\r下一行\n尾注'
  const doc = { ...indexed, chunk_count: 2 }
  const chunk = { ordinal: 1, text: '第一段\r下一行', start_line: 2, end_line: 3, start_char: 3, end_char: 10, heading_path: ['纪要'] }
  vi.mocked(api.getCatalog).mockResolvedValue([doc])
  vi.spyOn(api, 'getOriginal').mockResolvedValue(new TextEncoder().encode('\uFEFF' + body).buffer)
  vi.spyOn(api, 'getIndex').mockResolvedValue({ ...doc, chunks: [chunk, { ...chunk, ordinal: 2, text: '错误片段' }] })
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  fireEvent.click(await screen.findByText('项目.md'))
  const picker = await screen.findByLabelText('定位原文片段')
  expect(picker.textContent).toContain('第 2–3 行')
  fireEvent.change(picker, { target: { value: '1' } })
  expect(document.querySelector('pre')?.textContent).toBe(body)
  expect(document.querySelector('pre mark')?.textContent).toBe(chunk.text)
  fireEvent.change(picker, { target: { value: '2' } })
  expect(document.querySelector('pre mark')).toBeNull()
  expect(screen.getByText(/无法核对片段与原文/)).toBeDefined()
})

it('失败时提示旧版仍可查，重试绑定旧构建并刷新目录', async () => {
  const failed: api.DocumentEntry = {
    ...indexed, processing_mode: 'cloud', index_status: 'failed', index_error: '向量服务暂不可用',
    version_id: 'v2', can_rollback: false, chunk_count: 0,
  }
  vi.mocked(api.getCatalog).mockResolvedValue([failed])
  vi.spyOn(api, 'getOriginal').mockResolvedValue(new TextEncoder().encode('新资料').buffer)
  vi.spyOn(api, 'getIndex').mockResolvedValue({ ...failed, chunks: [] })
  const update = vi.spyOn(api, 'updateIndex').mockResolvedValue()
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  fireEvent.click(await screen.findByText('项目.md'))
  const modal = within(screen.getByRole('dialog'))
  expect(await modal.findByText(/向量服务暂不可用/)).toBeDefined()
  expect(modal.getByText(/旧版仍可查/)).toBeDefined()
  expect(modal.queryByLabelText('定位原文片段')).toBeNull()
  expect(modal.queryByText('回退索引')).toBeNull()
  fireEvent.click(modal.getByText('重试索引'))
  await waitFor(() => expect(api.getCatalog).toHaveBeenCalledTimes(2))
  expect(update).toHaveBeenCalledWith(expect.anything(), expect.objectContaining({
    version_id: 'v2', active_build_id: 'b1',
  }), 'retry', expect.any(AbortSignal))
})

it('回退前要求确认，取消操作不会发送请求', async () => {
  vi.mocked(api.getCatalog).mockResolvedValue([indexed])
  vi.spyOn(api, 'getOriginal').mockResolvedValue(new TextEncoder().encode('新资料').buffer)
  vi.spyOn(api, 'getIndex').mockResolvedValue({ ...indexed, chunks: [] })
  const update = vi.spyOn(api, 'updateIndex').mockResolvedValue()
  const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true)
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  fireEvent.click(await screen.findByText('项目.md'))
  const rollback = await screen.findByText('回退索引')
  fireEvent.click(rollback)
  expect(update).not.toHaveBeenCalled()
  fireEvent.click(rollback)
  expect(confirm).toHaveBeenCalledTimes(2)
  await waitFor(() => expect(api.getCatalog).toHaveBeenCalledTimes(2))
  expect(update.mock.calls[0][2]).toBe('rollback')
})

it('索引检查发现权限变化后不再展示已获取的原件', async () => {
  vi.mocked(api.getCatalog).mockResolvedValue([indexed])
  vi.spyOn(api, 'getOriginal').mockResolvedValue(new TextEncoder().encode('禁止展示').buffer)
  vi.spyOn(api, 'getIndex').mockRejectedValue(new api.ApiError('权限已失效', 403, false))
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  fireEvent.click(await screen.findByText('项目.md'))
  await screen.findByText('权限已失效')
  expect(screen.queryByText('禁止展示')).toBeNull()
  expect(screen.queryByText('回退索引')).toBeNull()
})

it('批次按位置分别接收、复用和失败，重试不重复提交已接收的原件', async () => {
  vi.spyOn(api, 'createBatch').mockResolvedValue({ batch_id: 'batch', items: [3, 1, 2].map(n => item(n, 'pending')) })
  const transfer = vi.spyOn(api, 'putFile').mockImplementation(async (_, batch, pos, file) => {
    expect(batch).toBe('batch')
    expect(file.name).toBe(pos + '.md')
    if (pos === 2) throw new api.ApiError('连接失败', 500, true)
    return item(pos, pos === 1 ? 'received' : 'reused')
  })
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  await screen.findByText('项目.md')
  const files = [1,2,3].map(i => new File(['资料'], i + '.md'))
  fireEvent.change(screen.getByLabelText('选择文件'), { target: { files } })
  fireEvent.click(await screen.findByRole('button', { name: /确认上传/ }))
  const retry = await screen.findByRole('button', { name: '重试 2.md' })
  expect(transfer).toHaveBeenCalledTimes(3)
  expect(screen.getByText('已复用')).toBeDefined()
  transfer.mockResolvedValueOnce(item(2, 'received'))
  fireEvent.click(retry)
  await waitFor(() => expect(screen.queryByRole('button', { name: '重试 2.md' })).toBeNull())
  expect(transfer).toHaveBeenCalledTimes(4)
  expect(transfer.mock.calls[3][2]).toBe(2)
})

it('依赖不可用时不请求目录、不允许上传，用户可主动重新检查', async () => {
  vi.mocked(api.checkHealth).mockResolvedValue({ status: 'unavailable', database: false, storage: true })
  render(<App />)
  await screen.findByRole('button', { name: '重新检查' })
  expect(api.getCatalog).not.toHaveBeenCalled()
  expect(screen.queryByText('上传文件')).toBeNull()
})

it('入库服务离线单独提示积压，仍允许上传与浏览已接收的原件', async () => {
  vi.mocked(api.checkHealth).mockResolvedValue({
    status: 'ok', database: true, storage: true,
    worker: { online: false, pending: 3, last_success: '2026-12-16T11:00:00+08:00' },
  })
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  await screen.findByText('项目.md')
  expect((screen.getByText('上传文件') as HTMLButtonElement).disabled).toBe(false)
  expect(screen.getByText('入库暂停')).toBeDefined()
  fireEvent.click(screen.getByLabelText('查看服务状态'))
  expect(screen.getByText(/待处理 3 项/)).toBeDefined()
  expect(screen.getByText(/最近成功.*11:00/)).toBeDefined()
})

it('没有授权范围内的统计时只展示在线状态', async () => {
  vi.mocked(api.checkHealth).mockResolvedValue({
    status: 'ok', database: true, storage: true, worker: { online: true, pending: null },
  })
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  await screen.findByText('项目.md')
  expect(api.checkHealth).toHaveBeenLastCalledWith(expect.any(AbortSignal), expect.objectContaining({ user_id: 'u1' }), 'authenticated')
  fireEvent.click(screen.getByLabelText('查看服务状态'))
  expect(screen.getByText('在线')).toBeDefined()
  expect(screen.queryByText(/待处理.*项/)).toBeNull()
  expect(screen.queryByText(/最近成功/)).toBeNull()
})

it('预览中轮询更新发布状态，同一版本无需重新下载，撤权后关闭原件', async () => {
  vi.useFakeTimers()
  const parsing: api.DocumentEntry = { ...original, index_status: 'parsing' }
  vi.mocked(api.getCatalog).mockResolvedValueOnce([original]).mockResolvedValueOnce([parsing]).mockResolvedValue([])
  const open = vi.spyOn(api, 'getOriginal').mockResolvedValue(new TextEncoder().encode('隐藏资料').buffer)
  vi.spyOn(api, 'getIndex').mockResolvedValueOnce({ ...original, chunks: [] }).mockResolvedValueOnce({ ...parsing, chunks: [] })
  await act(async () => { render(<App />) })
  fireEvent.click(screen.getByLabelText('我的文档'))
  await act(async () => { fireEvent.click(screen.getByText('项目.md')) })
  expect(screen.getByText('隐藏资料')).toBeDefined()
  await act(() => vi.advanceTimersByTimeAsync(2050))
  expect(within(screen.getByRole('dialog')).getByText('解析中')).toBeDefined()
  expect(open).toHaveBeenCalledTimes(1)
  await act(() => vi.advanceTimersByTimeAsync(2050))
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(screen.queryByText('隐藏资料')).toBeNull()
})

it('空文件保留真实批次位置，复制文档后显示服务端的最终副本名', async () => {
  const batch = vi.spyOn(api, 'createBatch').mockResolvedValue({ batch_id: 'batch', items: [
    { ...item(1, 'failed'), relative_path: 'empty.txt', message: '文件为空。' },
    { ...item(2, 'pending'), relative_path: '资料/项目.md' },
  ] })
  const transfer = vi.spyOn(api, 'putFile').mockResolvedValue({ ...item(2, 'received'), relative_path: '资料/项目 (2).md' })
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  await screen.findByText('项目.md')
  const copy = new File(['新版本'], '项目.md')
  Object.defineProperty(copy, 'webkitRelativePath', { value: '资料/项目.md' })
  fireEvent.change(screen.getByLabelText('选择文件'), { target: { files: [new File([], 'empty.txt'), copy] } })
  fireEvent.change(screen.getByLabelText('资料/项目.md 的同名处理'), { target: { value: 'copy' } })
  fireEvent.click(screen.getByRole('button', { name: '确认上传 1 份' }))
  await screen.findByText('文件为空。')
  expect(batch.mock.calls[0][1]).toMatchObject([
    { relative_path: 'empty.txt', size_bytes: 0 },
    { relative_path: '资料/项目.md', conflict_policy: 'copy' },
  ])
  expect(transfer).toHaveBeenCalledTimes(1)
  expect(transfer.mock.calls[0][2]).toBe(2)
  await screen.findByText('资料/项目 (2).md')
})

it('仅选择空文件时显示明确的无法上传提醒，不发起批次', async () => {
  const batch = vi.spyOn(api, 'createBatch')
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  await screen.findByText('项目.md')
  fireEvent.change(screen.getByLabelText('选择文件'), { target: { files: [new File([], 'empty.txt')] } })
  expect(screen.getByText('没有可上传的文件')).toBeDefined()
  expect(screen.queryByRole('button', { name: /确认上传/ })).toBeNull()
  expect(batch).not.toHaveBeenCalled()
})

it('刷新目录时切换账号会中止旧请求，页面重载只记住演示账号', async () => {
  const writes = vi.spyOn(Object.getPrototypeOf(sessionStorage), 'setItem')
  const first = render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  await screen.findByText('项目.md')
  vi.mocked(api.getCatalog).mockReturnValueOnce(new Promise(() => {}))
  fireEvent.click(screen.getByLabelText('刷新目录'))
  await waitFor(() => expect(api.getCatalog).toHaveBeenCalledTimes(2))
  const oldRequest = vi.mocked(api.getCatalog).mock.calls[1][1]
  fireEvent.change(screen.getByLabelText('切换演示账号'), { target: { value: 'u2' } })
  expect(oldRequest.aborted).toBe(true)
  expect(screen.queryByText('项目.md')).toBeNull()
  await screen.findByText('team_x')
  first.unmount()
  render(<App />)
  await screen.findByText('team_x')
  expect(vi.mocked(api.login).mock.calls.map(([id]) => id)).toEqual(['u1','u2','u2'])
  expect(Object.values(sessionStorage)).toEqual(['u2'])
  expect(writes.mock.calls).toEqual([['myrag.demo.user', 'u2']])
})

it('停止批次时中止正在传输的文件，排队项不再派发', async () => {
  const items = [1,2,3,4,5].map(i => item(i, 'pending'))
  vi.spyOn(api, 'createBatch').mockResolvedValue({ batch_id: 'b', items })
  const transfers = vi.spyOn(api, 'putFile').mockImplementation(async (_, __, ___, ____, signal) =>
    new Promise((_, reject) => signal.addEventListener('abort', () => reject(signal.reason))))
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  await screen.findByText('项目.md')
  const files = items.map(i => new File(['内容'], i.relative_path))
  fireEvent.change(screen.getByLabelText('选择文件'), { target: { files } })
  fireEvent.click(screen.getByRole('button', { name: /确认上传/ }))
  await waitFor(() => expect(transfers).toHaveBeenCalledTimes(3))
  fireEvent.click(screen.getByRole('button', { name: '停止上传' }))
  await screen.findByRole('button', { name: '重试 4.md' })
  expect(transfers.mock.calls.every(call => call[4].aborted)).toBe(true)
  expect(transfers).toHaveBeenCalledTimes(3)
})

it('快捷键聚焦搜索，筛选后可清除并显示全部文档', async () => {
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  await screen.findByText('项目.md')
  fireEvent.keyDown(document, { key: 'k', ctrlKey: true })
  const search = screen.getByLabelText('搜索文件名或路径')
  expect(document.activeElement).toBe(search)
  fireEvent.change(search, { target: { value: '未匹配' } })
  expect(screen.queryByText('项目.md')).toBeNull()
  fireEvent.click(screen.getByLabelText('清空搜索'))
  expect(screen.getByText('项目.md')).toBeDefined()
  expect(document.activeElement).toBe(search)
})
