// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import App from '../src/App'
import * as queries from '../src/query/api'
import * as api from '../src/shared/api'

const doc: api.DocumentEntry = {
  document_id: 'doc-1', version_id: 'newer', active_version_id: 'published', active_build_id: 'b1',
  processing_mode: 'local', index_status: 'failed', index_error: '新版本索引失败',
  chunk_count: 0, can_rollback: false, title: '项目.md', relative_path: '资料/项目.md',
  size_bytes: 65, status: 'received', space_id: 'team_a', uploaded_by: 'u1',
  uploaded_at: '2026-12-16T11:00:00+08:00', media_type: 'text/markdown',
}
const entry = {
  document_id: 'doc-1', version_id: 'published', build_id: 'b1',
  title: '联调记录', filename: '项目.md', project: '支付', kind: '开发日志',
  uploaded_at: doc.uploaded_at, business_date: '2026-12-12',
}
const hit = {
  ...entry, heading_path: ['联调'], ordinal: 1, body: 'API-204', start_line: 2, end_line: 2,
  start_char: 3, end_char: 10, keyword_rank: 1, dense_rank: null, score: 0.016,
}
const result = {
  mode: 'keyword', status: 'ok', timezone: 'Asia/Shanghai', count: 1, unknown_dates: 0,
  date_field: 'business_date', documents: [], hits: [hit], notice: null,
  diagnostics: {
    keyword_ran: true, dense_ran: false, keyword_count: 1, dense_count: 0,
    rerank_attempted: false, rerank_applied: false, reason: null, elapsed_ms: 10,
  },
}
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
  vi.spyOn(api, 'getCatalog').mockImplementation(async s => s.user_id === 'u1' ? [doc] : [])
  vi.stubGlobal('fetch', request.mockReset().mockImplementation(async () => Response.json(result)))
})

afterEach(() => {
  cleanup()
  sessionStorage.clear()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

async function openSearch() {
  render(<App />)
  await screen.findByLabelText('问题')
  fireEvent.click(screen.getByRole('button', { name: '检索' }))
}

function input(name: string, value: string) {
  fireEvent.change(screen.getByLabelText(name), { target: { value } })
}
const button = (name: string) => screen.getByRole('button', { name })
const search = () => fireEvent.click(button('检索片段'))
const sent = (n = 0) => JSON.parse(request.mock.calls[n][1].body)

it('空问题用工作日期、类型、项目和限定资料列清单，翻页只改变偏移', async () => {
  const first = {
    ...result, mode: 'catalog', count: 11, unknown_dates: 2, hits: [],
    documents: Array.from({ length: 10 }, (_, i) => ({ ...entry, document_id: 'id-' + i, title: '记录 ' + i })),
  }
  request.mockResolvedValueOnce(Response.json(first))
    .mockResolvedValueOnce(Response.json({ ...first, documents: [{ ...entry, title: '尾页' }] }))
  await openSearch()
  expect(request).not.toHaveBeenCalled()
  input('项目', '支付')
  input('资料类型', '开发日志')
  input('开始日期', '2026-12-12')
  input('结束日期', '2026-12-12')
  fireEvent.click(button('列出资料'))
  await screen.findByText('记录 0')
  expect(request.mock.calls[0][0]).toBe('/api/v1/search')
  expect(request.mock.calls[0][1]).toMatchObject({
    method: 'POST', headers: { Authorization: 'Bearer mock-u1', 'Content-Type': 'application/json' },
  })
  expect(sent()).toEqual({
    question: '', space_id: 'team_a', limit: 10, offset: 0, allow_cloud: false,
    scope: { project: '支付', kind: '开发日志', date_field: 'business_date', date_from: '2026-12-12', date_to: '2026-12-12' },
  })
  expect(screen.getByText(/日期不明.*2/)).toBeDefined()
  fireEvent.click(button('下一页'))
  await screen.findByText('尾页')
  expect(sent(1)).toEqual({ ...sent(), offset: 10 })
  expect((button('下一页') as HTMLButtonElement).disabled).toBe(true)
})

it('检索默认本地，限定上传人、上传日期及资料，按已发布版本回到原件并高亮原文', async () => {
  await openSearch()
  input('检索词', '接口超时')
  input('日期依据', 'uploaded_at')
  fireEvent.click(screen.getByLabelText('仅我上传'))
  fireEvent.click(screen.getByText(/限定资料/))
  fireEvent.click(screen.getByLabelText('资料/项目.md'))
  search()
  await screen.findByText('API-204')
  expect(sent()).toEqual({
    space_id: 'team_a', question: '接口超时', limit: 10, allow_cloud: false,
    scope: { document_ids: ['doc-1'], date_field: 'uploaded_at', uploaded_by_me: true },
  })
  expect(screen.getByText(/第 2 行/)).toBeDefined()
  request.mockResolvedValueOnce(new Response('\uFEFF📝\r\nAPI-204\r仅测试', { headers: { 'X-Document-Version': 'published' } }))
  fireEvent.click(button('核对原文'))
  await waitFor(() => expect(document.querySelector('mark')?.textContent).toBe('API-204'))
  expect(request.mock.calls[1][0]).toBe('/api/v1/documents/doc-1/content?version_id=published&build_id=b1')
  expect(request.mock.calls[1][1].headers.Authorization).toBe('Bearer mock-u1')
  expect(within(screen.getByRole('dialog')).getByText(/published/)).toBeDefined()
})

it('不按上传模式过滤，云端精排独立选择并在每次提交后重置，降级结果保留原因', async () => {
  await openSearch()
  input('检索词', '接口超时')
  expect(screen.queryByLabelText('仅限云端授权资料')).toBeNull()
  fireEvent.click(screen.getByLabelText('仅我上传'))
  expect(screen.queryByText(/百炼进行向量化/)).toBeNull()
  const consent = screen.getByLabelText('本次精排') as HTMLSelectElement
  expect(consent.value).toBe('off')
  input('本次精排', 'cloud')
  expect(screen.getByText(/硅基流动.*可能产生费用/)).toBeDefined()
  request.mockResolvedValueOnce(Response.json({ ...result, status: 'degraded', notice: '向量检索超时，本次仅使用关键词。' }))
  search()
  await screen.findByText(/向量检索超时/)
  expect(sent()).toMatchObject({allow_cloud: false, rerank_mode: 'cloud'})
  expect(sent().scope).not.toHaveProperty('cloud_only')
  expect(sent().scope.uploaded_by_me).toBe(true)
  expect(sent()).not.toHaveProperty('rerank')
  expect(consent.value).toBe('off')
  input('本次精排', 'cloud')
  input('检索词', '新问题')
  expect(consent.value).toBe('off')
  expect(screen.queryByText('API-204')).toBeNull()
  search()
  await screen.findByText('API-204')
  expect(sent(1).allow_cloud).toBe(false)
})

it('切换身份清除条件和结果，中止旧请求并拒绝迟到响应', async () => {
  let resolve!: (response: Response) => void
  request.mockReturnValueOnce(new Promise(done => { resolve = done }))
  await openSearch()
  input('检索词', '个人项目')
  search()
  const signal = request.mock.calls[0][1].signal
  input('切换演示账号', 'u2')
  expect(signal.aborted).toBe(true)
  await act(async () => { resolve(Response.json(result)) })
  await screen.findByText('team_x')
  fireEvent.click(button('检索'))
  expect(screen.queryByText('API-204')).toBeNull()
  expect((screen.getByLabelText('检索词') as HTMLInputElement).value).toBe('')
})

it('检索后撤权，打开原文时拒绝并清空旧目录和片段', async () => {
  await openSearch()
  input('检索词', '接口超时')
  search()
  await screen.findByText('API-204')
  request.mockResolvedValueOnce(Response.json({ message: '权限已失效。' }, { status: 403 }))
  fireEvent.click(button('核对原文'))
  await screen.findByText(/权限.*已清除/)
  expect(screen.queryByText('API-204')).toBeNull()
  expect(screen.queryByText('资料/项目.md')).toBeNull()
  expect(screen.queryByRole('dialog')).toBeNull()
})

it('服务中断不显示为零命中，范围已变化时不自动重发', async () => {
  await openSearch()
  input('检索词', '联调')
  request.mockResolvedValueOnce(Response.json({ message: '检索暂不可用。' }, { status: 503 }))
    .mockResolvedValueOnce(Response.json({ message: '范围已变化，请刷新。' }, { status: 409 }))
  search()
  await screen.findByText('检索暂不可用。')
  expect(screen.queryByText(/没有匹配/)).toBeNull()
  search()
  await screen.findByText(/范围已变化/)
  expect(request).toHaveBeenCalledTimes(2)
})

it('当前会话上传后可限定同批资料，切换身份不会复用批次 ID', async () => {
  vi.spyOn(api, 'createBatch').mockResolvedValue({ batch_id: 'batch-1', items: [{
    position: 1, relative_path: '示例.md', status: 'reused', document_id: 'doc-1', version_id: 'published',
    error_code: null, message: null, retryable: false,
  }] })
  render(<App />)
  await screen.findByLabelText('问题')
  fireEvent.change(screen.getByLabelText('选择文件'), { target: { files: [new File(['示例'], '示例.md')] } })
  fireEvent.click(button('确认上传 1 份'))
  await screen.findByText('上传结果')
  fireEvent.click(screen.getByLabelText('关闭上传窗口'))
  fireEvent.click(button('检索'))
  fireEvent.click(screen.getByLabelText('仅本次会话最近一批'))
  input('检索词', '接口')
  search()
  await screen.findByText('API-204')
  expect(sent().scope.batch_id).toBe('batch-1')
  input('切换演示账号', 'u2')
  await screen.findByText('team_x')
  fireEvent.click(button('检索'))
  expect(screen.queryByText('仅本次会话最近一批')).toBeNull()
})

it('限定历史 local 资料时仍可做本地混合检索，精排独立且展示分支排名', async () => {
  await openSearch()
  input('检索词', '接口超时')
  fireEvent.click(screen.getByLabelText(doc.relative_path))
  search()
  await screen.findByText('API-204')
  expect(sent().scope.document_ids).toEqual([doc.document_id])
  expect(sent().scope).not.toHaveProperty('cloud_only')
  expect(sent().allow_cloud).toBe(false)
  request.mockResolvedValueOnce(Response.json({
    ...result, mode: 'hybrid', hits: [{ ...hit, dense_rank: 2 }],
    diagnostics: { ...result.diagnostics, dense_ran: true, dense_count: 4 },
  }))
  input('本次精排', 'local')
  search()
  await screen.findByText('混合检索')
  expect(screen.getByText(/关键词排名 1.*向量排名 2/)).toBeDefined()
  expect(sent(1)).toMatchObject({allow_cloud: false, rerank_mode: 'local'})
  fireEvent.click(button('清空条件'))
  expect(screen.queryByText('API-204')).toBeNull()
  expect((screen.getByLabelText(doc.relative_path) as HTMLInputElement).checked).toBe(false)
})

it('原文返回错误版本时清除旧片段，不把另一版本显示为证据', async () => {
  await openSearch()
  input('检索词', '接口超时')
  search()
  await screen.findByText('API-204')
  request.mockResolvedValueOnce(new Response('另一版本', { headers: { 'X-Document-Version': 'newer' } }))
  fireEvent.click(button('核对原文'))
  await screen.findByText(/范围已变化/)
  expect(screen.queryByText('API-204')).toBeNull()
  expect(screen.queryByText('另一版本')).toBeNull()
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(api.getCatalog).toHaveBeenCalledTimes(2)
})

it('检索权限失效时中止仍在读取的目录，不显示迟到的旧文件名', async () => {
  let resolve!: (rows: api.DocumentEntry[]) => void
  vi.mocked(api.getCatalog).mockReturnValueOnce(new Promise(done => { resolve = done }))
  render(<App />)
  fireEvent.click(await screen.findByRole('button', { name: '检索' }))
  const old = vi.mocked(api.getCatalog).mock.calls[0][1]
  request.mockResolvedValueOnce(Response.json({ message: '权限已撤销' }, { status: 403 }))
  fireEvent.click(button('列出资料'))
  await screen.findByText(/权限.*已清除/)
  await act(async () => resolve([doc]))
  expect(screen.queryByText('项目.md')).toBeNull()
  expect(old.aborted).toBe(true)
})
