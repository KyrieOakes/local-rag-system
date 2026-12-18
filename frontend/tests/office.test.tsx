// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import App from '../src/App'
import * as queries from '../src/query/api'
import AnswerView from '../src/query/AnswerView'
import QueryPanel from '../src/query/QueryPanel'
import ReadingPanel from '../src/query/ReadingPanel'
import SearchPage from '../src/library/SearchPage'
import * as api from '../src/shared/api'
import { asPicked, filterCatalog, planFiles, prepareManifest } from '../src/library/files'
import { eventStream, frame, models, result } from './answerFixture'

const ready: api.DocumentEntry = {
  document_id: 'test', version_id: 'v1', active_version_id: 'v1', active_build_id: 'b1',
  relative_path: '文件夹/验收.pdf', title: '验收.pdf', media_type: 'application/pdf',
  processing_mode: 'local', index_status: 'ready', index_error: null, can_rollback: false,
  size_bytes: 150, uploaded_by: 'u1', uploaded_at: '2026-12-16T01:02:03+08:00',
  space_id: 'team_a', status: 'received', chunk_count: 1,
}
const review: api.DocumentEntry = {
  ...ready, version_id: 'v2', index_status: 'needs_review', index_error: '第 2 页有金额冲突', chunk_count: 0,
}
const location = { page: 2, bbox: [0.1, 0.2, 0.8, 0.4] }
const range = { start_line: 2, end_line: 2, start_char: 3, end_char: 7 }
const chunk = {
  ordinal: 2, text: '收款三元', ...range, locator: location, heading_path: [], source: 'ocr' as const, confidence: 0.91,
}
const reference = {
  document_id: 'test', version_id: 'v1', build_id: 'b1', title: '模拟资料', filename: ready.title,
}
const session: api.Session = { user_id: 'u1', display_name: '演示一', access_token: 'mock-u1', space_id: 'team_a' }
const parsed = {
  ...reference, text: '📝表\n收款三元', quality: 'ready', review: [], metrics: {},
  pages: [{ page: 1, route: 'native' }, { page: 2, route: 'ocr' }],
  blocks: [{
    ordinal: 1, text: '📝表', start_line: 1, end_line: 1, start_char: 0, end_char: 2, locator: { page: 1 },
    kind: 'heading', source: 'native', confidence: null, heading_path: [], level: 1, cells: [],
  }, { ...chunk, kind: 'ocr', cells: [], level: null }],
}
const page = (build = 'b1', version = 'v1') => new Response(new Uint8Array([137,80,78,71]), {
  headers: { 'Content-Type': 'image/png', 'X-Document-Version': version, 'X-Build-Id': build },
})
const button = (name: string) => screen.getByRole('button', { name })
const request = vi.fn()
const revoke = vi.fn()
const url = vi.fn()
const upload = (name: string) => new File([new Uint8Array([255, 0, 254])], name)

beforeEach(() => {
  vi.spyOn(queries, 'conversations').mockResolvedValue([])
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false }
  vi.spyOn(api, 'checkHealth').mockResolvedValue({ status: 'ok', database: true, storage: true })
  vi.spyOn(api, 'login').mockImplementation(async user_id => ({
    user_id, display_name: user_id, access_token: 'mock-' + user_id,
    space_id: user_id === 'u1' ? 'team_a' : 'team_x',
  }))
  vi.spyOn(api, 'getModels').mockResolvedValue(models)
  vi.spyOn(api, 'getCatalog').mockImplementation(async s => s.user_id === 'u1' ? [ready] : [])
  vi.spyOn(api, 'getIndex').mockResolvedValue({ ...ready, chunks: [chunk] })
  vi.stubGlobal('localStorage', window.sessionStorage)
  vi.stubGlobal('fetch', request.mockReset())
  Object.defineProperties(URL, {
    createObjectURL: { configurable: true, value: url.mockReset().mockReturnValue('blob:preview') },
    revokeObjectURL: { configurable: true, value: revoke.mockReset() },
  })
})
afterEach(() => {
  cleanup()
  sessionStorage.clear()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

it('新格式按扩展名预检和筛选，旧 DOC 给出转换指引且不入批', () => {
  const names = ['记录.docx','甲.PDF','乙.png','丙.JPG','丁.JPEG','简报.DOC']
  const plan = planFiles(asPicked(names.map(upload)), [])
  expect(prepareManifest(plan, new Map()).map(i => i.relative_path)).toEqual(names.slice(0,5))
  expect(plan.at(-1)?.reason).toContain('另存为 .docx')
  const docs = names.map(title => ({ ...ready, title, relative_path: title }))
  for (const [kind, expected] of [['docx', [names[0]]],['pdf', [names[1]]],['image', names.slice(2,5)]] as const) {
    expect(filterCatalog(docs, '', { kind }, 'recent').map(d => d.title)).toEqual(expected)
  }
})

it('拖入混合文件显示明细，旧 DOC 被排除，用户可按文件类型筛选目录', async () => {
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  await screen.findByText(ready.title)
  const picker = screen.getByLabelText('选择文件') as HTMLInputElement
  expect(picker.accept.split(',')).toEqual(expect.arrayContaining(['.pdf','.docx','.png','.jpg','.jpeg']))
  fireEvent.drop(screen.getByRole('main'), { dataTransfer: { files: [upload('图.png'), upload('旧.doc')] } })
  expect(await screen.findByText(/另存为 \.docx/)).toBeDefined()
  expect(button('确认上传 1 份')).toBeDefined()
  fireEvent.click(screen.getByLabelText('关闭上传窗口'))
  fireEvent.click(screen.getByRole('button', { name: /图片/ }))
  expect(screen.queryByText(ready.title)).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: /PDF/ }))
  expect(screen.getByText(ready.title)).toBeDefined()
})

it('库内核对 PDF 使用受保护的原页与解析正文，不尝试解码原件，换页和关闭释放图片', async () => {
  request.mockResolvedValueOnce(Response.json(parsed)).mockResolvedValueOnce(page()).mockResolvedValueOnce(page())
  const original = vi.spyOn(api, 'getOriginal')
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  fireEvent.click(await screen.findByText(ready.title))
  expect(await screen.findByAltText('原件第 1 页')).toBeDefined()
  fireEvent.change(screen.getByLabelText('定位原文片段'), { target: { value: '2' } })
  await screen.findByAltText('原件第 2 页')
  expect(screen.getByRole('dialog').querySelector('mark')?.textContent).toBe(chunk.text)
  expect(screen.getByTestId('m5-bbox').style.left).toBe('10%')
  expect(screen.getByTestId('m5-bbox').style.top).toBe('20%')
  expect(screen.getByRole('dialog').textContent).toMatch(/OCR.*91%/)
  expect(original).not.toHaveBeenCalled()
  expect(request.mock.calls.map(c => c[0])).toEqual([
    '/api/v1/documents/test/parsed?version_id=v1', '/api/v1/documents/test/pages/1?version_id=v1',
    '/api/v1/documents/test/pages/2?version_id=v1',
  ])
  for (const [,options] of request.mock.calls) expect(options).toMatchObject({ headers: { Authorization: 'Bearer mock-u1' }, cache: 'no-store' })
  fireEvent.click(screen.getByLabelText('关闭预览'))
  expect(revoke).toHaveBeenCalledTimes(2)
})

it('DOCX 的表格按单元格预览，内嵌图按图号取原图，检索区间跨 emoji 仍能核对', async () => {
  const doc = { ...ready, title: '对账.docx', relative_path: '对账.docx' }
  vi.mocked(api.getCatalog).mockResolvedValue([doc])
  const figure = { ...chunk, locator: { figure: 3, paragraph: 2, bbox: location.bbox } }
  vi.mocked(api.getIndex).mockResolvedValue({ ...doc, chunks: [figure] })
  request.mockResolvedValueOnce(Response.json({
    ...parsed, pages: [], blocks: [
      { ...parsed.blocks[0], kind: 'table_row', locator: { table: 1, row: 1 }, cells: ['📝','表'] },
      { ...parsed.blocks[1], ...figure },
    ],
  })).mockResolvedValue(page())
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  fireEvent.click(await screen.findByText(doc.title))
  fireEvent.change(await screen.findByLabelText('定位原文片段'), { target: { value: '2' } })
  await screen.findByAltText('原件内嵌图 3')
  const dialog = screen.getByRole('dialog')
  expect(dialog.textContent).toContain('表 1')
  expect(dialog.textContent).toContain('第 2 段')
  expect(within(dialog).getByRole('cell', { name: '表' })).toBeDefined()
  expect(dialog.querySelector('mark')?.textContent).toBe(chunk.text)
  expect(request.mock.calls.at(-1)?.[0]).toContain('/pages/3?version_id=v1')
})

function needsReview() {
  vi.mocked(api.getCatalog).mockResolvedValue([review])
  vi.mocked(api.getIndex).mockResolvedValue({ ...review, chunks: [] })
  request.mockResolvedValueOnce(Response.json({
    ...parsed, version_id: 'v2', build_id: 'b2', quality: 'needs_review', review: ['原图与文本金额不一致'],
  })).mockResolvedValue(page('b2', 'v2'))
}

it('待复核展示复核原因，允许预览和主动重试，仍用可查的旧构建作并发校验', async () => {
  needsReview()
  const update = vi.spyOn(api, 'updateIndex').mockResolvedValue()
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  fireEvent.click(await screen.findByText(ready.title))
  await screen.findByAltText('原件第 1 页')
  const modal = screen.getByRole('dialog')
  expect(modal.textContent).toMatch(/旧版仍可查/)
  expect(modal.textContent).toContain('第 2 页有金额冲突')
  expect(modal.textContent).toContain('原图与文本金额不一致')
  fireEvent.change(screen.getByLabelText('原件页码'), { target: { value: '2' } })
  expect(modal.textContent).toContain('识别候选，待复核')
  expect(modal.textContent).not.toContain('置信度 91%')
  expect(screen.queryByLabelText('定位原文片段')).toBeNull()
  expect(update).not.toHaveBeenCalled()
  fireEvent.click(button('重试索引'))
  await waitFor(() => expect(update).toHaveBeenCalledWith(expect.anything(),
    { document_id: 'test', version_id: 'v2', active_build_id: 'b1' }, 'retry', expect.any(AbortSignal)))
})

it('替换修正版二次确认，路径与待复核版本绑定，选择跳过不会自动覆盖', async () => {
  needsReview()
  const batch = vi.spyOn(api, 'createBatch').mockRejectedValue(new api.ApiError('文件已改变', 409, false))
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  fireEvent.click(await screen.findByText(ready.title))
  await screen.findByAltText('原件第 1 页')
  fireEvent.change(screen.getByLabelText('选择修正版'), { target: { files: [upload('修订.pdf')] } })
  expect(await screen.findByText(/修订\.pdf/)).toBeDefined()
  expect(batch).not.toHaveBeenCalled()
  const picker = screen.getByLabelText('文件夹/验收.pdf 的同名处理') as HTMLSelectElement
  expect(picker.value).toBe('replace')
  fireEvent.change(picker, { target: { value: 'skip' } })
  expect(picker.value).toBe('skip')
  expect(batch).not.toHaveBeenCalled()
  fireEvent.change(picker, { target: { value: 'replace' } })
  fireEvent.click(button('确认上传 1 份'))
  await screen.findByText('文件已改变')
  expect(batch.mock.calls[0][1]).toEqual([{
    relative_path: ready.relative_path, expected_version_id: 'v2', conflict_policy: 'replace', size_bytes: 3,
  }])
})

it('检索核对使用已发布的版本和构建，原页撤权后关闭结果和正文', async () => {
  vi.mocked(api.getCatalog).mockResolvedValue([review])
  request.mockResolvedValueOnce(Response.json({
    mode: 'keyword', status: 'ok', date_field: 'business_date', count: 1, documents: [], unknown_dates: 0,
    hits: [{ ...reference, ...chunk, body: chunk.text, keyword_rank: 1, dense_rank: null, score: 0.01 }],
    diagnostics: { keyword_ran: true, keyword_count: 1, dense_count: 0, elapsed_ms: 5 },
  })).mockResolvedValueOnce(Response.json(parsed)).mockResolvedValueOnce(Response.json({ message: '撤权' }, { status: 403 }))
  render(<App />)
  fireEvent.click(await screen.findByRole('button', { name: '检索' }))
  fireEvent.change(screen.getByLabelText('检索词'), { target: { value: '收款' } })
  fireEvent.click(button('检索片段'))
  await screen.findByText(chunk.text)
  expect(document.body.textContent).toMatch(/第 2 页.*OCR/)
  fireEvent.click(button('核对原文'))
  await screen.findByText(/已清除当前条件/)
  expect(request.mock.calls[2][0]).toBe('/api/v1/documents/test/pages/2?version_id=v1&build_id=b1')
  expect(screen.queryByText(chunk.text)).toBeNull()
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(url).not.toHaveBeenCalled()
})

it('问答引文取原页时校验版本、构建与原句，切换账号立即释放', async () => {
  request.mockImplementationOnce(async (_: string, init: RequestInit) => {
    const { request_id } = JSON.parse(String(init.body))
    const citation = { ...reference, id: 's1', locator: { ...range, ...location }, quote: chunk.text, source: 'ocr', confidence: 0.91 }
    return eventStream(frame(request_id, 1, 'done', { result: {
      ...result(request_id), documents: [reference], sources: [citation],
    } }))
  }).mockResolvedValueOnce(Response.json(parsed)).mockResolvedValueOnce(page())
  render(<App />)
  await screen.findByLabelText('问题')
  fireEvent.change(screen.getByLabelText('问题'), { target: { value: '收款多少？' } })
  fireEvent.click(screen.getByTestId('m4-submit'))
  fireEvent.click(await screen.findByRole('button', { name: /引用 1/ }))
  await screen.findByAltText('原件第 2 页')
  expect(request.mock.calls[1][0]).toBe('/api/v1/documents/test/parsed?version_id=v1&build_id=b1')
  expect(screen.getByRole('dialog').querySelector('mark')?.textContent).toBe(chunk.text)
  expect(screen.getByTestId('m5-bbox')).toBeDefined()
  fireEvent.change(screen.getByLabelText('切换演示账号'), { target: { value: 'u2' } })
  await screen.findByText('team_x')
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(revoke).toHaveBeenCalledWith('blob:preview')
})

it.each([page('b-other'),page('b1','v-other')])('页图版本或构建不一致时禁止显示原页和正文', async response => {
  request.mockResolvedValueOnce(Response.json(parsed)).mockResolvedValueOnce(response)
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  fireEvent.click(await screen.findByText(ready.title))
  await screen.findByRole('alert')
  expect(url).not.toHaveBeenCalled()
  expect(screen.queryByText('📝表')).toBeNull()
})

it('换账号后原页迟到时不创建残留的对象地址', async () => {
  let send!: (r: Response) => void
  request.mockResolvedValueOnce(Response.json(parsed)).mockReturnValueOnce(new Promise(done => { send = done }))
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  fireEvent.click(await screen.findByText(ready.title))
  await waitFor(() => expect(request.mock.calls).toHaveLength(2))
  fireEvent.change(screen.getByLabelText('切换演示账号'), { target: { value: 'u2' } })
  await act(async () => send(page()))
  expect(url).not.toHaveBeenCalled()
  expect(screen.queryByRole('dialog')).toBeNull()
})

it('本机图片展示原图与 OCR，下载重新取得原件，不用预览图片替代原件', async () => {
  const doc = { ...ready, title: '对账.JPEG', relative_path: '对账.JPEG', media_type: 'image/jpeg' }
  vi.mocked(api.getCatalog).mockResolvedValue([doc])
  const marker = { ...location, page: 1 }
  const image = { ...chunk, locator: marker, confidence: 0 }
  vi.mocked(api.getIndex).mockResolvedValue({ ...doc, chunks: [image] })
  request.mockResolvedValueOnce(Response.json({
    ...parsed, pages: [{ page: 1, route: 'page_ocr', reason: '独立图片' }],
    blocks: [parsed.blocks[0], { ...parsed.blocks[1], ...image }],
  })).mockResolvedValueOnce(page()).mockResolvedValueOnce(new Response(new Uint8Array([255,216,255]), {
    headers: { 'X-Document-Version': 'v1' },
  }))
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  fireEvent.click(await screen.findByText(doc.title))
  await screen.findByAltText('原件第 1 页')
  expect(screen.getByRole('dialog').textContent).toContain('整页 OCR')
  fireEvent.change(screen.getByLabelText('定位原文片段'), { target: { value: '2' } })
  expect(screen.getByRole('dialog').textContent).toContain('置信度 0%')
  expect(screen.getByTestId('m5-bbox')).toBeDefined()
  fireEvent.click(button('下载原件'))
  await waitFor(() => expect(click).toHaveBeenCalledTimes(1))
  expect(request.mock.calls.at(-1)?.[0]).toBe('/api/v1/documents/test/content?version_id=v1')
  expect((click.mock.instances[0] as unknown as HTMLAnchorElement).download).toBe(doc.title)
})

it('复核版本无可预览结果也保留下载、替换和重试入口，错格式不能替换', async () => {
  vi.mocked(api.getCatalog).mockResolvedValue([review])
  vi.mocked(api.getIndex).mockResolvedValue({ ...review, chunks: [] })
  request.mockResolvedValueOnce(Response.json({ code: 'preview_unavailable', message: '暂时无法预览' }, { status: 409 }))
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  fireEvent.click(await screen.findByText(ready.title))
  await screen.findByText('暂时无法预览')
  expect((button('下载原件') as HTMLButtonElement).disabled).toBe(false)
  expect(button('重试索引')).toBeDefined()
  fireEvent.change(screen.getByLabelText('选择修正版'), { target: { files: [upload('修正.docx')] } })
  expect(await screen.findByText(/请提供同格式/)).toBeDefined()
  expect(screen.queryByText('确认上传 1 份')).toBeNull()
})

it('同一表格行有重复值时，只高亮所引单元格及对应的原图位置', async () => {
  const locator = {
    ...location, table: 1, row: 1,
    cell_boxes: [[0.1,0.2,0.3,0.4],[0.45,0.2,0.8,0.4]],
  }
  const row = { ...parsed.blocks[1], ...chunk, text: '三元 | 三元', kind: 'table_row', end_char: 10, cells: ['三元','三元'], locator }
  const part = { ...chunk, text: '三元', start_char: 8, end_char: 10, locator }
  vi.mocked(api.getIndex).mockResolvedValue({ ...ready, chunks: [part] })
  request.mockResolvedValueOnce(Response.json({
    ...parsed, text: '📝表\n' + row.text, blocks: [parsed.blocks[0], row],
  })).mockResolvedValueOnce(page()).mockResolvedValueOnce(page())
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  fireEvent.click(await screen.findByText(ready.title))
  await screen.findByAltText('原件第 1 页')
  fireEvent.change(screen.getByLabelText('定位原文片段'), { target: { value: '2' } })
  await screen.findByAltText('原件第 2 页')
  const cells = within(screen.getByRole('dialog')).getAllByRole('cell')
  expect(cells[0].querySelector('mark')).toBeNull()
  expect(cells[1].querySelector('mark')?.textContent).toBe('三元')
  expect(screen.getByTestId('m5-bbox').style.left).toBe('45%')
})

it.each([
  { ...chunk, text: '收款五元' },
  { ...chunk, locator: { ...location, page: 1 } },
  { ...chunk, locator: { ...location, bbox: [-1,0.1,1,1] } },
])('引文或位置不一致则警示，绝不显示错位高亮', async part => {
  vi.mocked(api.getIndex).mockResolvedValue({ ...ready, chunks: [part] })
  request.mockResolvedValueOnce(Response.json(parsed)).mockResolvedValueOnce(page())
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  fireEvent.click(await screen.findByText(ready.title))
  await screen.findByAltText('原件第 1 页')
  fireEvent.change(screen.getByLabelText('定位原文片段'), { target: { value: '2' } })
  expect(screen.getByRole('alert').textContent).toContain('无法核对')
  expect(screen.queryByTestId('m5-bbox')).toBeNull()
  expect(document.querySelector('mark')).toBeNull()
})

it('切换问答筛选条件的同时撤下旧范围证据和进行中的原文请求', async () => {
  let respond!: (r: Response) => void
  request.mockImplementationOnce(async (_: string, init: RequestInit) => {
    const { request_id } = JSON.parse(String(init.body))
    return eventStream(frame(request_id, 1, 'done', { result: {
      ...result(request_id), documents: [reference], sources: [
        { ...reference, id: 's1', locator: { ...range, ...location }, quote: chunk.text, source: 'ocr', confidence: 0.91 },
      ],
    } }))
  }).mockReturnValueOnce(new Promise(done => { respond = done }))
  render(<App />)
  await screen.findByLabelText('问题')
  fireEvent.change(screen.getByLabelText('问题'), { target: { value: '收款多少？' } })
  fireEvent.click(screen.getByTestId('m4-submit'))
  fireEvent.click(await screen.findByRole('button', { name: /引用 1/ }))
  const { signal } = request.mock.calls[1][1]
  fireEvent.click(button('限定范围'))
  fireEvent.click(screen.getByLabelText('仅我上传'))
  await act(async () => respond(Response.json(parsed)))
  expect(signal.aborted).toBe(true)
  expect(screen.queryByTestId('m4-source')).toBeNull()
  expect(screen.queryByRole('dialog')).toBeNull()
})

it('遇到待复核任务可处理同一版，重新入库后刷新原任务，不以同名新版本替代', async () => {
  const stored = 'myrag.reading.u1.team_a'
  window.localStorage.setItem(stored, '["office-task"]')
  const fixed = { ...ready, version_id: 'v2', active_version_id: 'v2', active_build_id: 'b2' }
  const item = { position: 1, status: 'failed', filename: review.title, message: '待复核', needs_review: true, document_id: 'test', version_id: 'v2' }
  const task = {
    status: 'partial', task_id: 'office-task', batch_id: 'origin-batch', items: [item, { ...item, position: 2, version_id: 'old' }],
    result: { ...result('origin'), sources: [], claims: [], documents: [] },
  }
  vi.mocked(api.getCatalog).mockResolvedValueOnce([review]).mockResolvedValue([fixed])
  vi.mocked(api.getIndex).mockResolvedValue({ ...review, chunks: [] })
  const retry = vi.spyOn(api, 'updateIndex').mockResolvedValue()
  request.mockResolvedValueOnce(Response.json(task))
    .mockResolvedValueOnce(Response.json({ ...parsed, version_id: 'v2', build_id: 'b2' }))
    .mockResolvedValueOnce(page('b2', 'v2'))
    .mockResolvedValueOnce(Response.json({ ...task, items: [{ ...item, status: 'read', message: '重新入库完成', needs_review: false }] }))
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  await screen.findByText(ready.title)
  fireEvent.click(screen.getByRole('button', { name: /总结任务/ }))
  await screen.findByText(/其中待复核 2/)
  expect(screen.getAllByRole('button', { name: '查看并处理' })).toHaveLength(1)
  fireEvent.click(button('查看并处理'))
  await screen.findByAltText('原件第 1 页')
  fireEvent.click(button('重试索引'))
  expect(retry).toHaveBeenCalledTimes(1)
  await screen.findByText('重新入库完成')
  expect(request.mock.calls.at(-1)?.[0]).toBe('/api/v1/reading-tasks/office-task')
  expect(request.mock.calls.some(c => c[1].method === 'POST')).toBe(false)
  expect(window.localStorage.getItem(stored)).toBe('["office-task"]')
})

it('原页完整性检查失败时，不再展示已取得的解析文字', async () => {
  request.mockResolvedValueOnce(Response.json(parsed))
    .mockResolvedValueOnce(Response.json({ code: 'integrity_error', message: '原件校验失败。' }, { status: 503 }))
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  fireEvent.click(await screen.findByText(ready.title))
  await screen.findByRole('alert')
  expect(screen.queryByText('📝表')).toBeNull()
  expect(url).not.toHaveBeenCalled()
})

it('撤权后先前拖入的文件夹即使迟到也不能重新打开上传清单', async () => {
  let send!: (file: File) => void
  const entry = { isFile: true, name: '旧资料.png', file: (done: (f: File) => void) => { send = done } }
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  await screen.findByText(ready.title)
  fireEvent.drop(screen.getByRole('main'), {
    dataTransfer: { items: [{ kind: 'file', webkitGetAsEntry: () => entry }] },
  })
  vi.mocked(api.getCatalog).mockRejectedValueOnce(new api.ApiError('权限已失效', 403, false))
  fireEvent.click(button('刷新目录'))
  await screen.findByText(/已清除当前条件/)
  await act(async () => { send(upload(entry.name)) })
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(document.body.textContent).not.toContain(entry.name)
})

it('任务刷新撤下引文时同步关闭原页，释放对象地址', async () => {
  const current = { ...result('origin'), sources: [{
    ...reference, id: 's1', locator: { ...range, ...location }, quote: chunk.text, source: 'ocr' as const, confidence: 0.91,
  }] }
  const failed = { ...current, sources: [], claims: [], documents: [] }
  const show = (answer: typeof current | typeof failed) =>
    <AnswerView session={session} answer={answer} result={answer} onInvalid={vi.fn()} />
  request.mockResolvedValueOnce(Response.json(parsed)).mockResolvedValueOnce(page())
  const { rerender } = render(show(current))
  fireEvent.click(screen.getByRole('button', { name: /引用 1/ }))
  await screen.findByAltText('原件第 2 页')
  rerender(show(failed))
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(revoke).toHaveBeenCalledWith('blob:preview')
})

it('长 Word 文档按区段展示，选中靠后片段时显示对应区段', async () => {
  const doc = { ...ready, title: '长文.docx', relative_path: '长文.docx' }
  const blocks = Array.from({ length: 450 }, (_, index) => ({
    ...parsed.blocks[0], text: '文' + String(index + 1).padStart(3, '0'), kind: 'paragraph',
    start_char: 5 * index, end_char: 5 * index + 4, start_line: index + 1, end_line: index + 1,
    ordinal: index + 1, locator: { paragraph: index + 1 },
  }))
  vi.mocked(api.getCatalog).mockResolvedValue([doc])
  vi.mocked(api.getIndex).mockResolvedValue({ ...doc, chunks: [{ ...blocks[449], source: 'native' }] })
  request.mockResolvedValueOnce(Response.json({ ...parsed, pages: [], blocks, text: blocks.map(b => b.text).join('\n') }))
  render(<App />)
  fireEvent.click(await screen.findByLabelText('我的文档'))
  fireEvent.click(await screen.findByText(doc.title))
  await screen.findByText('文001')
  expect(screen.queryByText('文450')).toBeNull()
  fireEvent.change(screen.getByLabelText('定位原文片段'), { target: { value: '450' } })
  expect(screen.getByRole('dialog').querySelector('mark')?.textContent).toBe('文450')
  fireEvent.change(screen.getByLabelText('文字区段'), { target: { value: '0' } })
  expect(screen.getByText('文001')).toBeDefined()
  expect(screen.queryByText('文450')).toBeNull()
})

it('只在可检索的构建中打开问答解析结果，不接受未复核版本或跨文件结果', async () => {
  for (const invalid of [{ quality: 'needs_review' }, { document_id: 'other' }, { build_id: 'b2' }]) {
    request.mockResolvedValueOnce(Response.json({ ...parsed, ...invalid }))
    await expect(api.getParsed(session, reference, new AbortController().signal)).rejects.toMatchObject({ status: 409 })
  }
})

const newer: api.DocumentEntry = { ...ready, version_id: 'v2', active_version_id: 'v2', active_build_id: 'b2' }
const hit = { ...reference, ...chunk, body: chunk.text, keyword_rank: 1, dense_rank: null, score: 0.01 }
const report = {
  mode: 'keyword', status: 'ok', date_field: 'business_date', count: 1, documents: [], unknown_dates: 0, hits: [hit],
  diagnostics: { keyword_ran: true, keyword_count: 1, dense_count: 0, elapsed_ms: 5 },
}

function runSearch() {
  const page = (docs: api.DocumentEntry[]) => <SearchPage session={session} docs={docs} inputRef={{ current: null }}
    lastBatch="" onAccessLost={vi.fn()} onRefresh={vi.fn()} />
  const { rerender } = render(page([ready]))
  fireEvent.change(screen.getByLabelText('检索词'), { target: { value: '收款' } })
  fireEvent.click(button('检索片段'))
  return (docs: api.DocumentEntry[]) => rerender(page(docs))
}

it.each([[newer], [{ ...ready, active_build_id: 'other' }], []] as api.DocumentEntry[][])
('目录切换发布版本、构建或撤下资料时清除旧检索，待复核且旧版可查时保留高亮', async (...rows) => {
  request.mockResolvedValueOnce(Response.json(report)).mockResolvedValueOnce(Response.json(parsed)).mockResolvedValueOnce(page())
  const publish = runSearch()
  fireEvent.click(await screen.findByRole('button', { name: '核对原文' }))
  await screen.findByAltText('原件第 2 页')
  publish([review, { ...newer, document_id: 'unrelated' }])
  expect(screen.getByRole('dialog').querySelector('mark')?.textContent).toBe(chunk.text)
  expect(revoke).not.toHaveBeenCalled()
  publish(rows)
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(screen.queryByText(chunk.text)).toBeNull()
  expect(revoke).toHaveBeenCalledWith('blob:preview')
  expect(request).toHaveBeenCalledTimes(3)
})

it('目录更新后迟到的旧检索不能重显，新版本结果仍可用', async () => {
  let answer!: (r: Response) => void
  request.mockReturnValueOnce(new Promise(done => { answer = done }))
  const publish = runSearch()
  publish([newer])
  await act(async () => answer(Response.json(report)))
  expect(screen.queryByText(chunk.text)).toBeNull()
  expect(screen.getByText(/版本已变化/)).toBeDefined()
  cleanup()
  request.mockReturnValueOnce(new Promise(done => { answer = done }))
  runSearch()([newer])
  await act(async () => answer(Response.json({ ...report, hits: [{ ...hit, version_id: 'v2', build_id: 'b2' }] })))
  expect(screen.getByText(chunk.text)).toBeDefined()
})

it('原文请求未结束时撤下构建，中止请求并忽略迟到的解析块', async () => {
  let respond!: (r: Response) => void
  request.mockResolvedValueOnce(Response.json(report)).mockReturnValueOnce(new Promise(done => { respond = done }))
  const publish = runSearch()
  fireEvent.click(await screen.findByRole('button', { name: '核对原文' }))
  const signal = request.mock.calls[1][1].signal
  publish([newer])
  expect(signal.aborted).toBe(true)
  await act(async () => respond(Response.json(parsed)))
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(request).toHaveBeenCalledTimes(2)
})

it('问答等待期间目录变化，流中迟到的旧版证据不能恢复到页面', async () => {
  const panel = (doc: api.DocumentEntry) => <QueryPanel session={session} docs={[doc]} lastBatch=""
    models={{ registry: models, loading: false, blocked: false, choose: vi.fn(), id: '1', model: models.models[0] }}
    onAccessLost={vi.fn()} onRefresh={vi.fn()} />
  let respond!: (r: Response) => void
  request.mockReturnValueOnce(new Promise(done => { respond = done }))
  const { rerender } = render(panel(ready))
  fireEvent.change(screen.getByLabelText('问题'), { target: { value: '收款多少？' } })
  fireEvent.click(screen.getByTestId('m4-submit'))
  rerender(panel(newer))
  const { request_id } = JSON.parse(request.mock.calls[0][1].body)
  const citation = { ...reference, id: 's1', locator: { ...range, ...location }, quote: chunk.text }
  await act(async () => respond(eventStream(frame(request_id, 1, 'source', { source: citation }) +
    frame(request_id, 2, 'done', { result: { ...result(request_id), documents: [reference], sources: [citation] } }))))
  expect(screen.queryByTestId('m4-source')).toBeNull()
  expect(screen.getByText(/版本已变化/)).toBeDefined()
})

it('总结任务完成后目录仍可能换版，待复核保留旧版，发布新版后撤掉旧引文', async () => {
  const panel = (doc: api.DocumentEntry) => <ReadingPanel session={session} docs={[doc]} lastBatch=""
    models={{ registry: models, loading: false, blocked: false, choose: vi.fn(), id: '1', model: models.models[0] }}
    tasks={{ ids: ['t'], selected: 't', revision: 0, select: vi.fn(), remember: vi.fn() }}
    onOpen={vi.fn()} onAccessLost={vi.fn()} />
  request.mockResolvedValueOnce(Response.json({
    task_id: 't', batch_id: 'b', status: 'completed', items: [],
    result: { ...result('t'), documents: [reference], sources: [
      { ...reference, id: 's1', locator: { ...range, ...location }, quote: chunk.text },
    ] },
  }))
  const { rerender } = render(panel(ready))
  await screen.findByText(chunk.text)
  rerender(panel(review))
  expect(screen.getByText(chunk.text)).toBeDefined()
  rerender(panel(newer))
  expect(screen.queryByText(chunk.text)).toBeNull()
  expect(screen.getByText(/版本已变化/)).toBeDefined()
  expect(request).toHaveBeenCalledTimes(1)
})
