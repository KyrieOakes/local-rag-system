// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import * as api from '../src/shared/api'
import App from '../src/App'
import * as queries from '../src/query/api'
import { claim, coverage, eventStream, frame, models, result, source, task } from './answerFixture'

const { conversations } = queries
const fetch = vi.fn()
const button = (name: string) => screen.getByRole('button', { name })
const input = (name: string, value: string) => fireEvent.change(screen.getByLabelText(name), { target: { value } })
const sent = (index = 0) => JSON.parse(fetch.mock.calls[index][1].body)
const current = (name: string) => screen.getByTestId('m4-' + name)
const submit = () => fireEvent.click(current('submit'))
const draft = '何时上线？'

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
  vi.spyOn(api, 'getCatalog').mockResolvedValue([])
  // Node 26 默认没有持久化文件，使用 jsdom 的存储区模拟同一浏览器的重新打开。
  vi.stubGlobal('localStorage', window.sessionStorage)
  vi.stubGlobal('fetch', fetch.mockReset())
})

afterEach(() => {
  cleanup()
  sessionStorage.clear()
  window.localStorage.clear()
  history.replaceState({}, '', '/')
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

async function setup() {
  render(<App />)
  await screen.findByRole('option', { name: '千问 A' })
  input('问题', draft)
}

function controlledStream() {
  let controller!: ReadableStreamDefaultController<Uint8Array>
  let seq = 0
  const stream = new ReadableStream<Uint8Array>({ start(c) { controller = c } })
  fetch.mockResolvedValueOnce(eventStream(stream))
  return async (name: string, data: object, index = 0) => {
    await act(async () => {
      controller.enqueue(new TextEncoder().encode(frame(sent(index).request_id, ++seq, name, data)))
    })
  }
}

it('上下文按单次峰值展示，展开时只读，压缩绑定当前会话与轮次', async () => {
  const push = controlledStream()
  await setup()
  fireEvent.click(button('上下文'))
  expect(screen.getByText(/暂无可继承的对话/)).toBeDefined()
  expect(fetch).not.toHaveBeenCalled()
  fireEvent.click(button('上下文'))
  submit()
  await push('done', { result: { ...result(sent().request_id), window: {
    limit: 32768, target: 16384, peak_tokens: 4096, peak_reserved: 8192, calls: 5, missing: 0,
    history_turns: 0, compressed: 0,
  } } })
  const view = { tokens: 90, turn_limit: 4, items: [{ question: draft }], compressed: 0, request_id: sent().request_id }
  fetch.mockResolvedValueOnce(Response.json(view))
  expect(button('上下文').textContent).toContain('25%')
  fireEvent.click(button('上下文'))
  const compress = await screen.findByText('立即压缩')
  expect(fetch.mock.calls[1][0]).toContain('/conversations/' + sent().conversation_id + '/context?space_id=team_a')
  expect(fetch.mock.calls[1][1].method).toBe('GET')
  fetch.mockResolvedValueOnce(Response.json({ ...view, compressed: 1, tokens: 30 }))
  fireEvent.click(compress)
  expect(await screen.findByText('已压缩')).toBeDefined()
  expect(fetch.mock.calls[2][0]).toContain('/context/compress?space_id=team_a&request_id=' + sent().request_id)
  expect(fetch.mock.calls[2][1].method).toBe('POST')
  expect(fetch).toHaveBeenCalledTimes(3)
})

it('首页保留模型切换前的草稿，受理后展示进度、证据、增量结论，完成时按 ID 去重', async () => {
  const push = controlledStream()
  const getOriginal = vi.spyOn(api, 'getOriginal').mockResolvedValue(new TextEncoder().encode('📝\r\n建议周五上线。').buffer)
  await setup()
  expect(screen.getByTestId('m61-model').textContent).toContain('千问 A 处理问题与证据，可能产生费用')
  expect(screen.queryByTestId('m4-cloud')).toBeNull()
  expect((screen.getByRole('option', { name: /未配置模型/ }) as HTMLOptionElement).disabled).toBe(true)
  input('回答模型', '6')
  expect((current('question') as HTMLTextAreaElement).value).toBe(draft)
  input('本次精排', 'local')
  submit()
  expect(sent()).toMatchObject({ question: draft, space_id: 'team_a', allow_cloud: true, model_id: '6', rerank_mode: 'local' })
  expect((screen.getByLabelText('本次精排') as HTMLSelectElement).value).toBe('off')
  expect((current('model') as HTMLSelectElement).disabled).toBe(true)
  await push('accepted', { message: '受理' })
  expect(current('cancel')).toBeDefined()
  expect(screen.queryByTestId('m4-progress')).toBeNull()
  await push('progress', { message: '正在核验原文' })
  expect(current('progress').textContent).toContain('正在核验原文')
  await push('coverage', { coverage })
  await push('source', { source })
  expect(current('source').textContent).toContain(source.quote)
  expect(screen.queryByText(claim.text)).toBeNull()
  fireEvent.click(within(current('source')).getByRole('button', { name: /核对原文/ }))
  const dialog = await screen.findByRole('dialog', { name: '核对原文' })
  expect(dialog.querySelector('mark')?.textContent).toBe(source.quote)
  expect(getOriginal).toHaveBeenCalledWith(expect.objectContaining({ user_id: 'u1' }),
    expect.objectContaining({ document_id: 'log', build_id: 'index1', version_id: 'published' }), expect.any(AbortSignal))
  fireEvent.click(screen.getByLabelText('关闭原文'))
  expect(fetch.mock.calls[0][1].signal.aborted).toBe(false)
  await push('claim', { claim })
  expect(current('claim').textContent).toContain(claim.text)
  expect(screen.queryByTestId('m4-done')).toBeNull()
  await push('done', { result: { ...result(sent().request_id), model_id: '6' } })
  expect(screen.getAllByTestId('m4-source')).toHaveLength(1)
  expect(screen.getAllByTestId('m4-claim')).toHaveLength(1)
  expect(current('done').textContent).toContain('部分')
  expect(screen.getByText('第二份暂时无法读取。')).toBeDefined()
  expect(document.body.textContent).toMatch(/命中\s*2.*已读\s*1.*支持\s*1.*失败\s*1/s)
  expect(screen.queryByTestId('m4-cancel')).toBeNull()
})

it('同一会话可切到本机 Qwen4 再切回云端，已答轮次保留原来的模型', async () => {
  vi.mocked(api.getModels).mockResolvedValue({ ...models, models: [
    ...models.models, { id: '2', display_name: 'Qwen4', configured: true, local: true },
  ] })
  await setup()
  const modelInComposer = () => within(current('question').closest('form')!)
    .getByRole('combobox', { name: '回答模型' }) as HTMLSelectElement
  expect(modelInComposer()).toBe(current('model'))
  input('回答模型', '2')
  expect(screen.getByTestId('m61-model').textContent).toContain('Qwen4 在本机')
  const first = controlledStream()
  submit()
  expect(sent().model_id).toBe('2')
  await first('done', { result: {
    ...result(sent().request_id), model_id: '2', judgment: { model: 'local/UD-Q4_K_M', action: 'answer' },
  } })
  expect(modelInComposer().value).toBe('2')
  input('回答模型', '1')
  expect(screen.getByTestId('m61-decision').textContent).toContain('本机 Qwen4')
  const next = controlledStream()
  input('问题', '还有呢？')
  submit()
  expect(sent(1)).toMatchObject({ conversation_id: sent().conversation_id, model_id: '1' })
  await next('done', { result: result(sent(1).request_id) }, 1)
})

it('默认使用百炼千问，精排默认关闭，显示实际判读模型、筛选计数和引用', async () => {
  const push = controlledStream()
  await setup()
  expect(screen.queryByTestId('m61-toggle')).toBeNull()
  expect((screen.getByLabelText('本次精排') as HTMLSelectElement).value).toBe('off')
  expect((current('question') as HTMLTextAreaElement).value).toBe(draft)
  submit()
  expect(sent()).toEqual({ request_id: expect.any(String), conversation_id: expect.any(String), question: draft, space_id: 'team_a',
    scope: { date_field: 'business_date' }, model_id: '1', allow_cloud: true, answer_style: 'natural' })
  expect((screen.getByLabelText('本次精排') as HTMLSelectElement).disabled).toBe(true)
  await push('done', { result: {
    ...result(sent().request_id), judgment: { model: 'qwen3.7-plus', action: 'answer', candidates: 9 },
  } })
  expect(screen.getByTestId('m61-decision').textContent).toContain('百炼 · qwen3.7-plus')
  expect(screen.getByTestId('m61-decision').textContent).toContain('9 段中选用 1 段')
  expect(screen.getByRole('button', { name: /引用 1/ })).toBeDefined()
  expect(current('source').closest('details')?.open).toBe(false)
  fireEvent.click(screen.getByText(/查看原文证据/))
  expect(current('source').closest('details')?.open).toBe(true)
})

const catalogDoc: api.DocumentEntry = {
  document_id: 'log', title: '开发记录', relative_path: '历史/开发.md', size_bytes: 120,
  space_id: 'team_a', uploaded_by: 'u1', uploaded_at: '2026-12-16T10:00:00+08:00',
  version_id: 'published', media_type: 'text/markdown', status: 'received', processing_mode: 'local',
  index_status: 'ready', index_error: null, active_version_id: 'published', active_build_id: 'index1',
  chunk_count: 1, can_rollback: false,
}

it('M7 追问沿用会话，清除条件显式放弃继承，新建会话更换编号', async () => {
  await setup()
  const push = controlledStream()
  fireEvent.click(screen.getByLabelText('选择性复核'))
  submit()
  expect(sent().review_mode).toBe('selective')
  await push('done', { result: result(sent().request_id) })
  const next = controlledStream()
  fireEvent.click(screen.queryByLabelText('已限定范围') ?? button('限定范围'))
  fireEvent.click(button('清除条件'))
  input('问题', '另一个项目呢？')
  submit()
  expect(sent(1).conversation_id).toBe(sent().conversation_id)
  expect(sent(1).scope.clear).toBe(true)
  expect(sent(1).request_id).not.toBe(sent().request_id)
  await next('done', { result: result(sent(1).request_id) }, 1)
  fireEvent.click(button('新对话'))
  expect(screen.queryByText(claim.text)).toBeNull()
  input('问题', '换一个问题')
  controlledStream()
  submit()
  expect(sent(2).conversation_id).not.toBe(sent().conversation_id)
  expect(sent(2).scope.clear).toBeUndefined()
})

const recovered = {
  conversation_id: 'past', request_id: 'saved', question: draft, status: 'done',
  model_id: '6', allow_cloud: true, rerank_mode: 'cloud', review_mode: 'selective',
  scope: { date_field: 'business_date', project: '示例项目' }, result: result('saved'),
}

async function showHistory(turns: object[], has_more = false) {
  fetch.mockResolvedValueOnce(Response.json({ items: [{ conversation_id: 'past', title: '上次进展', turn_count: turns.length }] }))
    .mockResolvedValueOnce(Response.json({ conversation_id: 'past', turns, has_more }))
  vi.mocked(queries.conversations).mockImplementationOnce(conversations)
  fireEvent.click(button('刷新历史对话'))
  fireEvent.click(await screen.findByRole('button', { name: /上次进展/ }))
  expect(fetch.mock.calls[0][0]).toBe('/api/v1/conversations?space_id=team_a')
  expect(fetch.mock.calls[1][0]).toBe('/api/v1/conversations/past?space_id=team_a')
}

it('M7 恢复会话只读历史，旧澄清不可用，最新反馈沿用原模型、范围及会话', async () => {
  await setup()
  const clarification = { id: 'choose', revision: 2, question: '哪一年？', options: [{ id: '2', label: '选择今年' }] }
  await showHistory([
    { ...recovered, request_id: 'earlier', question: '第一轮', result: { ...result('earlier'), status: 'clarify', clarification: null } },
    { ...recovered, result: { ...recovered.result, status: 'clarify', clarification } },
  ])
  await screen.findByText('哪一年？')
  expect(document.body.textContent).toContain('第一轮')
  expect(fetch).toHaveBeenCalledTimes(2)
  controlledStream()
  fireEvent.click(button('选择今年'))
  const { result: _, request_id, status: _status, ...settings } = recovered
  expect(sent(2)).toMatchObject({ ...settings, feedback: { id: 'choose', revision: 2, option_id: '2' } })
  expect(sent(2).request_id).not.toBe(request_id)
})

it('M7 提交选项后中断，只恢复服务端仍允许选择的卡片', async () => {
  await setup()
  const clarification = { id: 'choice', revision: 1, question: '看哪一场？', options: [{ id: '1', label: '第一场会议' }] }
  await showHistory([
    { ...recovered, result: { ...recovered.result, status: 'clarify', clarification } },
    { ...recovered, request_id: 'interrupted', status: 'interrupted', result: null },
  ])
  await screen.findByText(/已恢复可用的选项/)
  expect(fetch).toHaveBeenCalledTimes(2)
  controlledStream()
  fireEvent.click(button('第一场会议'))
  expect(sent(2).feedback).toMatchObject({ id: 'choice', revision: 1, option_id: '1' })
})

it('M7 恢复会话时范围已失效，移除旧问题、结论、引用与选择', async () => {
  await setup()
  const push = controlledStream()
  submit()
  await push('done', { result: result(sent().request_id) })
  fetch.mockClear()
  await showHistory([{ ...recovered, status: 'scope_changed', result: null, question: '' }])
  await screen.findByText(/资料范围已变化/)
  expect(screen.queryByTestId('m4-source')).toBeNull()
  expect(screen.queryByTestId('m4-done')).toBeNull()
  expect((current('question') as HTMLTextAreaElement).value).toBe('')
})

it('M7 最新请求中断时可打开之前的已授权记录，并按游标找回更早的会话轮次', async () => {
  await setup()
  await showHistory([
    { ...recovered, seq: 21, question: '上轮回顾' },
    { ...recovered, seq: 22, request_id: 'later', status: 'interrupted', question: '', result: null },
  ], true)
  await screen.findByText(/本次回答已中断/)
  expect(screen.getByText('上轮回顾')).toBeDefined()
  fetch.mockResolvedValueOnce(Response.json({ conversation_id: 'past', has_more: false, turns: [{
    ...recovered, seq: 20, request_id: 'early', question: '更早的问题',
    result: { ...result('early'), status: 'clarify', clarification: null },
  }] }))
  fireEvent.click(button('更早的提问'))
  await screen.findByText('更早的问题')
  expect(screen.getByText('选择已结束')).toBeDefined()
  expect(fetch.mock.calls[2][0]).toBe('/api/v1/conversations/past?space_id=team_a&before=21')
  expect(screen.queryByRole('button', { name: '更早的提问' })).toBeNull()
  expect(fetch.mock.calls.every(([, options]) => !options.body)).toBe(true)
})

it('M7 断流只按请求和会话读取最终快照，不重复提交生成', async () => {
  await setup()
  fetch.mockResolvedValueOnce(eventStream('')).mockImplementationOnce(async () => {
    const { request_id, conversation_id } = sent()
    return Response.json({ ...recovered, request_id, conversation_id, result: result(request_id) })
  })
  submit()
  await screen.findByText(claim.text)
  expect(fetch).toHaveBeenCalledTimes(2)
  expect(fetch.mock.calls[1][0]).toBe('/api/v1/query/requests/' + sent().request_id +
    '?space_id=team_a&conversation_id=' + sent().conversation_id)
  expect(fetch.mock.calls[1][1].body).toBeUndefined()
})

it('M7 已恢复答案在回到页面时重新授权，撤权后原文弹窗和结论一起消失', async () => {
  await setup()
  await showHistory([recovered])
  vi.spyOn(api, 'getOriginal').mockResolvedValue(new TextEncoder().encode('📝\r\n建议周五上线。').buffer)
  fireEvent.click(await screen.findByRole('button', { name: /引用 1/ }))
  await screen.findByRole('dialog', { name: '核对原文' })
  fetch.mockResolvedValueOnce(Response.json({ code: 'forbidden' }, { status: 403 }))
  fireEvent.focus(window)
  await screen.findByText(/权限或资料范围发生变化/)
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(screen.queryByText(claim.text)).toBeNull()
  expect(screen.queryByTestId('m4-source')).toBeNull()
  expect(document.body.textContent).not.toContain(draft)
})

it('M7 继续追问沿用服务端会话，失效选项对应的历史问题不在输入框残留', async () => {
  await setup()
  await showHistory([recovered])
  fireEvent.click(await screen.findByRole('button', { name: '继续追问' }))
  expect((current('question') as HTMLTextAreaElement).value).toBe('')
  input('问题', '为什么推迟？')
  const push = controlledStream()
  submit()
  expect(sent(2)).toMatchObject({ conversation_id: 'past', question: '为什么推迟？' })
  expect(sent(2).scope.clear).toBeUndefined()
  await push('error', { code: 'scope_changed', message: '历史选择已失效。' }, 2)
  await screen.findByText('历史选择已失效。')
  expect(screen.queryByTestId('m4-source')).toBeNull()
  expect((current('question') as HTMLTextAreaElement).value).toBe('')
})

it('M7 比较同一文档两个已发布版本，不混入旧筛选，历史原文单独带历史标志', async () => {
  vi.mocked(api.getCatalog).mockResolvedValue([catalogDoc])
  await setup()
  fireEvent.click(button('限定范围'))
  fireEvent.click(screen.getByLabelText('历史/开发.md'))
  const old = { ...source, version_id: 'older', build_id: 'index0', historical: true }
  fetch.mockResolvedValueOnce(Response.json({ versions: [
    { ...source, current: true, uploaded_at: '2026-12-16' }, { ...old, current: false, uploaded_at: '2026-12-14' },
  ] }))
  fireEvent.click(button('版本比较'))
  const compare = await screen.findByRole('button', { name: '比较所选版本' })
  expect(fetch.mock.calls[0][0]).toBe('/api/v1/documents/log/versions?space_id=team_a')
  const next = controlledStream()
  fireEvent.click(compare)
  expect(sent(1).scope).toEqual({ clear: true, version_refs: [
    { document_id: 'log', version_id: 'published', build_id: 'index1' },
    { document_id: 'log', version_id: 'older', build_id: 'index0' },
  ] })
  await next('done', { result: {
    ...result(sent(1).request_id), operation: 'compare', sources: [old], documents: [source, old],
  } }, 1)
  fetch.mockResolvedValueOnce(new Response('📝\r\n建议周五上线。', { headers: { 'X-Document-Version': 'older' } }))
  fireEvent.click(screen.getByRole('button', { name: /引用 1/ }))
  expect((await screen.findByRole('dialog', { name: '核对原文' })).querySelector('mark')?.textContent).toBe(old.quote)
  expect(fetch.mock.calls[2][0]).toBe('/api/v1/documents/log/content?version_id=older&build_id=index0&historical=true')
})

it('M7 从服务端找回任务，只重试允许重试的失败项，通过进度修订恢复并显示本轮新增结果', async () => {
  await setup()
  fireEvent.click(screen.getByRole('button', { name: /总结任务/ }))
  const partial = { ...task(), status: 'partial', revision: 3, retryable_count: 1,
    items: [task().items[0], { ...task().items[1], retryable: true }] }
  const finished = { ...partial, status: 'completed', revision: 6, retryable_count: 0,
    items: [task().items[0], { ...task().items[1], status: 'read', message: '', added: true }] }
  fetch.mockResolvedValueOnce(Response.json({ items: [{ ...partial, coverage }], total: 1 }))
    .mockResolvedValueOnce(Response.json(partial))
    .mockResolvedValueOnce(Response.json({ ...task(), revision: 4 }))
    .mockResolvedValueOnce(eventStream(frame('task-a', 6, 'done', { result: finished })))
  fireEvent.click(button('从服务器恢复任务'))
  fireEvent.click(await screen.findByRole('button', { name: /task-a/ }))
  expect(await screen.findByText(/部分完成/)).toBeDefined()
  fireEvent.click(button('重试失败项'))
  await screen.findByText('本轮新增')
  expect(fetch.mock.calls[0][0]).toBe('/api/v1/reading-tasks?space_id=team_a&limit=20&offset=0')
  expect(fetch.mock.calls[2][0]).toBe('/api/v1/reading-tasks/task-a/retry')
  expect(sent(2)).toEqual({ revision: 3 })
  expect(fetch.mock.calls[3][0]).toBe('/api/v1/reading-tasks/task-a/events?after=4')
  expect(screen.queryByRole('button', { name: '重试失败项' })).toBeNull()
})

it('M7 重试遇到修订冲突，只刷新任务，不重复发起重试', async () => {
  window.localStorage.setItem('myrag.reading.u1.team_a', JSON.stringify(['task-a']))
  fetch.mockResolvedValueOnce(Response.json({ ...task(), status: 'partial', revision: 2, retryable_count: 1 }))
    .mockResolvedValueOnce(Response.json({ code: 'reading_stale', message: '任务已更新。' }, { status: 409 }))
    .mockResolvedValueOnce(Response.json({ ...task(), status: 'scope_changed', revision: 3 }))
  await setup()
  fireEvent.click(screen.getByRole('button', { name: /总结任务/ }))
  fireEvent.click(await screen.findByRole('button', { name: '重试失败项' }))
  await screen.findByText(/已停止显示旧结果/)
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([
    '/api/v1/reading-tasks/task-a', '/api/v1/reading-tasks/task-a/retry', '/api/v1/reading-tasks/task-a',
  ])
  expect(screen.queryByText(claim.text)).toBeNull()
  expect(screen.queryByTestId('m4-source')).toBeNull()
})

it('指明历史 local 资料时，百炼请求仍限定当前空间和选中的已发布文档', async () => {
  vi.mocked(api.getCatalog).mockResolvedValue([catalogDoc])
  const push = controlledStream()
  await setup()
  fireEvent.click(button('限定范围'))
  fireEvent.click(screen.getByLabelText('历史/开发.md'))
  fireEvent.click(screen.getByLabelText('仅我上传'))
  submit()
  expect(sent()).toMatchObject({ allow_cloud: true, space_id: 'team_a', model_id: '1' })
  expect(sent().scope).toEqual({ date_field: 'business_date', document_ids: ['log'], uploaded_by_me: true })
  await push('done', { result: result(sent().request_id) })
  expect(current('claim').textContent).toContain(claim.text)
})

it.each(['问题', '回答模型', '本次精排'])('修改%s后旧澄清失效，不能用旧选项恢复', async field => {
  const push = controlledStream()
  await setup()
  submit()
  const clarification = { id: 'c', revision: 1, question: '按哪份查看？', options: [{ id: '1', label: '原依据' }] }
  await push('done', { result: {
    ...result(sent().request_id), status: 'clarify', clarification, claims: [],
  } })
  expect(sent().allow_cloud).toBe(true)
  expect(button('原依据')).toBeDefined()
  input(field, field === '问题' ? '下一份呢' : field === '回答模型' ? '6' : 'cloud')
  expect(screen.queryByTestId('m4-clarification')).toBeNull()
  expect(screen.queryByRole('button', { name: '原依据' })).toBeNull()
  expect(fetch).toHaveBeenCalledTimes(1)
})

it('判读澄清沿用原设置，清单分别标明上传和工作日期', async () => {
  const push = controlledStream()
  await setup()
  input('本次精排', 'cloud')
  submit()
  expect(sent()).toMatchObject({ allow_cloud: true, rerank_mode: 'cloud', model_id: '1' })
  expect((screen.getByLabelText('本次精排') as HTMLSelectElement).value).toBe('off')
  const clarification = { id: 'c', revision: 1, question: '采用哪条说法？', options: [{ id: '1', label: '按甲查看' }] }
  await push('done', { result: {
    ...result(sent().request_id), status: 'clarify', clarification, claims: [],
    judgment: { model: 'qwen3.7-plus', action: 'clarify', candidates: 4 },
  } })
  expect(current('clarification').textContent).toContain('硅基流动')
  const next = controlledStream()
  fireEvent.click(button('按甲查看'))
  expect(sent(1)).toMatchObject({ ...sent(), request_id: expect.any(String), feedback: { id: 'c', revision: 1, option_id: '1' } })
  expect(sent(1).request_id).not.toBe(sent().request_id)
  await next('done', { result: {
    ...result(sent(1).request_id), status: 'answered', operation: 'catalog', claims: [], sources: [],
    documents: [{ ...source, business_date: '2026-01-02', uploaded_at: '2026-01-03T16:42:00+08:00' }],
  } }, 1)
  expect(screen.getByText(/工作日 2026-01-02.*上传日 2026-01-03/)).toBeDefined()
})

it('遇到时间歧义先澄清，选择后沿用原问题和已锁定范围，并提交编号、修订号和新请求 ID', async () => {
  const clarification = { id: 'cl', revision: 3, question: '哪一年？', options: [{ id: '2', label: '2026 年' }] }
  const push = controlledStream()
  await setup()
  submit()
  await push('clarification', { clarification })
  await push('done', { result: {
    ...result(sent().request_id), status: 'clarify', claims: [], sources: [], message: '', clarification,
    coverage: { matched: 0, read: 0, supported: 0, failed: 0, pending: 0, skipped: 0 },
  } })
  expect(current('clarification').textContent).toContain('哪一年？')
  expect(screen.queryByText('命中 0')).toBeNull()
  expect(current('clarification').textContent).toContain('尚未读取正文')
  fetch.mockResolvedValueOnce(Response.json({ message: '范围已变化' }, { status: 409 }))
  fireEvent.click(button('2026 年'))
  expect(sent(1)).toMatchObject({
    model_id: sent().model_id, question: draft, scope: sent().scope,
    feedback: { id: 'cl', revision: 3, option_id: '2' },
  })
  expect(sent(1).request_id).not.toBe(sent().request_id)
  await screen.findByText(/范围已变化/)
  expect(screen.queryByText('哪一年？')).toBeNull()
})

it('取消停止网络和渲染，身份切换不恢复草稿和旧会话', async () => {
  const push = controlledStream()
  await setup()
  submit()
  await push('source', { source })
  const cancel = current('cancel')
  expect(cancel.textContent).toContain('取消')
  expect(fireEvent.click(cancel)).toBe(false)
  expect(cancel).not.toBe(current('submit'))
  expect(fetch).toHaveBeenCalledTimes(1)
  expect(fetch.mock.calls[0][1].signal.aborted).toBe(true)
  expect(screen.getByText(/已取消/)).toBeDefined()
  expect(current('source').textContent).toContain(source.quote)
  expect(screen.queryByTestId('m4-done')).toBeNull()
  input('切换演示账号', 'u2')
  await screen.findByText('team_x')
  expect(screen.queryByText(source.quote)).toBeNull()
  expect((current('question') as HTMLTextAreaElement).value).toBe('')
  expect(Object.values(window.localStorage).join('')).not.toContain(draft)
})

it('权限失效使已展示的来源与结论立即失效，不留下终态或原文', async () => {
  const push = controlledStream()
  await setup()
  submit()
  await push('source', { source })
  await push('claim', { claim })
  await push('error', { code: 'scope_changed', message: '原文版本已失效。' })
  await screen.findByText(/已失效/)
  expect(screen.queryByText(claim.text)).toBeNull()
  expect(screen.queryByText(source.quote)).toBeNull()
  expect(screen.queryByTestId('m4-done')).toBeNull()
})

it('目录统计不暗示读取全文，本地寒暄不显示资料计数', async () => {
  const push = controlledStream()
  await setup()
  submit()
  await push('done', { result: {
    ...result(sent().request_id), status: 'answered', operation: 'catalog', claims: [], sources: [], warnings: [],
    message: '按上传时间统计有 1 份。', scope: { date_field: 'uploaded_at' },
    coverage: { matched: 1, read: 0, supported: 0, failed: 0, pending: 0, skipped: 0 },
  } })
  expect(screen.getByText('按上传时间统计有 1 份。')).toBeDefined()
  expect(screen.getByText('已读 0')).toBeDefined()
  const next = controlledStream()
  input('问题', '谢谢！')
  submit()
  await next('done', { result: {
    ...result(sent(1).request_id), status: 'answered', operation: 'quick', route: 'quick', claims: [],
    sources: [], warnings: [], documents: [], message: '不客气！',
  } }, 1)
  expect(screen.getByText('不客气！')).toBeDefined()
  expect(within(screen.getByText('不客气！').closest('.asked') as HTMLElement).queryByText('已读 0')).toBeNull()
  expect(screen.getByLabelText('之前的提问').textContent).toContain('已读 0')
})

it('后台刷新改变默认模型编号时按新配置提问', async () => {
  await setup()
  vi.mocked(api.getModels).mockResolvedValue({ ...models, default_id: '6' })
  fireEvent.click(screen.getByLabelText('查看服务状态'))
  fireEvent.click(button('重新检查'))
  await waitFor(() => expect((current('model') as HTMLSelectElement).value).toBe('6'))
  fireEvent.click(screen.getByLabelText('关闭'))
  const push = controlledStream()
  submit()
  expect(sent()).toMatchObject({ model_id: '6', allow_cloud: true })
  await push('done', { result: { ...result(sent().request_id), model_id: '6' } })
})

it('本机配置撤下后阻止静默转到云端，直到用户重新选定模型', async () => {
  vi.mocked(api.getModels).mockResolvedValue({ ...models, models: [
    ...models.models, { id: '2', display_name: 'Qwen4', configured: true, local: true },
  ] })
  await setup()
  input('回答模型', '2')
  vi.mocked(api.getModels).mockResolvedValue(models)
  fireEvent.click(screen.getByLabelText('查看服务状态'))
  fireEvent.click(button('重新检查'))
  await waitFor(() => expect(screen.getByTestId('m61-model').textContent).toContain('请重新选择'))
  fireEvent.click(screen.getByLabelText('关闭'))
  submit()
  expect(fetch).not.toHaveBeenCalled()
  input('回答模型', '1')
  const push = controlledStream()
  submit()
  expect(sent()).toMatchObject({ model_id: '1', question: draft })
  await push('done', { result: result(sent().request_id) })
})

it('已选模型停用后界面和请求同步回到默认配置', async () => {
  await setup()
  input('回答模型', '6')
  vi.mocked(api.getModels).mockResolvedValue({
    ...models, models: models.models.map(m => m.id === '6' ? { ...m, configured: false } : m),
  })
  fireEvent.click(screen.getByLabelText('查看服务状态'))
  fireEvent.click(button('重新检查'))
  await waitFor(() => expect((current('model') as HTMLSelectElement).value).toBe('1'))
  fireEvent.click(screen.getByLabelText('关闭'))
  const push = controlledStream()
  submit()
  expect(sent()).toMatchObject({ model_id: '1', allow_cloud: true })
  await push('done', { result: result(sent().request_id) })
})

it('相同编号但模型名称变更后不恢复旧澄清，新问题继续使用百炼', async () => {
  const first = controlledStream()
  await setup()
  submit()
  const clarification = { id: 'c', revision: 1, question: '采用哪条？', options: [{ id: 'a', label: '先前选项' }] }
  await first('done', { result: { ...result(sent().request_id), status: 'clarify', clarification, claims: [] } })
  expect(button('先前选项')).toBeDefined()
  vi.mocked(api.getModels).mockResolvedValue({
    ...models, models: models.models.map(m => ({ ...m, display_name: '刷新后 ' + m.display_name })),
  })
  fireEvent.click(screen.getByLabelText('查看服务状态'))
  fireEvent.click(button('重新检查'))
  await screen.findByRole('option', { name: '刷新后 千问 A' })
  fireEvent.click(screen.getByLabelText('关闭'))
  expect(screen.queryByTestId('m4-clarification')).toBeNull()
  const push = controlledStream()
  submit()
  expect(sent(1)).toMatchObject({ allow_cloud: true, model_id: '1' })
  expect(sent(1).feedback).toBeUndefined()
  await push('done', { result: result(sent(1).request_id) }, 1)
})

it('已限定最近批次时再上传，旧澄清失效，不静默改用新批次', async () => {
  const items = [{ position: 1, relative_path: '开发.md', status: 'reused' as const, document_id: 'doc',
    version_id: 'ver', error_code: null, retryable: false, message: null }]
  vi.spyOn(api, 'createBatch').mockResolvedValueOnce({ batch_id: 'first', items }).mockResolvedValueOnce({ batch_id: 'second', items })
  async function upload() {
    fireEvent.change(screen.getByLabelText('选择文件'), { target: { files: [new File(['说明'], '开发.md')] } })
    fireEvent.click(button('确认上传 1 份'))
    await screen.findByText('上传结果')
    fireEvent.click(screen.getByLabelText('关闭上传窗口'))
  }
  await setup()
  await upload()
  fireEvent.click(button('限定范围'))
  fireEvent.click(screen.getByLabelText('仅本次会话最近一批'))
  const push = controlledStream()
  submit()
  expect(sent().scope.batch_id).toBe('first')
  const clarification = { id: 'c', revision: 1, question: '采用哪条？', options: [{ id: 'a', label: '第一批' }] }
  await push('done', { result: { ...result(sent().request_id), status: 'clarify', clarification, claims: [] } })
  expect(button('第一批')).toBeDefined()
  await upload()
  expect(screen.queryByTestId('m4-clarification')).toBeNull()
  expect((current('submit') as HTMLButtonElement).disabled).toBe(true)
  expect(screen.getByText(/最近上传的批次已改变/)).toBeDefined()
  expect(fetch).toHaveBeenCalledTimes(1)
  fireEvent.click(screen.queryByLabelText('已限定范围') ?? button('限定范围'))
  fireEvent.click(button('清除条件'))
  expect((current('submit') as HTMLButtonElement).disabled).toBe(false)
})

it.each(['HTTP', 'SSE'])('%s 范围冲突后保留问题和筛选，不自动重查或复用精排', async mode => {
  const question = '按工作日期查2026年10月5日的资料'
  const error = { code: 'conflicting_scope', message: '范围冲突', retryable: false }
  fetch.mockImplementationOnce(async (_, init) => mode === 'HTTP'
    ? Response.json(error, { status: 422 })
    : eventStream(frame(JSON.parse(init.body).request_id, 1, 'error', error)))
  await setup()
  input('问题', question)
  fireEvent.click(button('限定范围'))
  input('日期依据', 'uploaded_at')
  input('开始日期', '2026-10-05')
  fireEvent.click(screen.getByLabelText('仅我上传'))
  input('本次精排', 'local')
  submit()
  expect((await screen.findByRole('alert')).textContent).toContain('核对日期依据')
  expect((current('question') as HTMLTextAreaElement).value).toBe(question)
  expect((screen.getByLabelText('日期依据') as HTMLSelectElement).value).toBe('uploaded_at')
  expect((screen.getByLabelText('开始日期') as HTMLInputElement).value).toBe('2026-10-05')
  expect((screen.getByLabelText('仅我上传') as HTMLInputElement).checked).toBe(true)
  expect(sent()).toMatchObject({ allow_cloud: true, rerank_mode: 'local' })
  expect((screen.getByLabelText('本次精排') as HTMLSelectElement).value).toBe('off')
  input('日期依据', 'business_date')
  expect(screen.queryByRole('alert')).toBeNull()
  expect(fetch).toHaveBeenCalledTimes(1)
})

it.each(['json', 'progress'])('E4 仅在开发模式启用 %s，正常请求不受影响', async mode => {
  history.replaceState({}, '', '?e4=' + mode)
  fetch.mockImplementationOnce(async (_, init) => {
    const id = JSON.parse(init.body).request_id
    return mode === 'json' ? Response.json(result(id)) : eventStream(frame(id, 1, 'done', { result: result(id) }))
  })
  await setup()
  submit()
  await screen.findByTestId('m4-done')
  expect(fetch.mock.calls[0][0]).toBe('/api/v1/query' + (mode === 'json' ? '' : '/stream'))
  expect(fetch.mock.calls[0][1].headers['X-E4-Mode']).toBe(mode === 'json' ? undefined : 'progress')
})

it('默认模型缺少配置时提示摘录，改选已配置模型直接使用百炼，服务状态不发探测请求', async () => {
  vi.mocked(api.getModels).mockResolvedValue({ ...models, default_id: '3', default_configured: false })
  await setup()
  expect(screen.getByTestId('m61-model').textContent).toContain('摘录原文')
  fireEvent.click(screen.getByLabelText('查看服务状态'))
  expect(screen.getByRole('dialog').textContent).toMatch(/默认.*未配置/)
  expect(fetch).not.toHaveBeenCalled()
  fireEvent.click(screen.getByLabelText('关闭'))
  input('回答模型', '6')
  expect(screen.getByTestId('m61-model').textContent).toContain('千问 B')
  input('问题', '不同的问题')
  const push = controlledStream()
  submit()
  expect(sent()).toMatchObject({ allow_cloud: true, model_id: '6', question: '不同的问题' })
  await push('done', { result: { ...result(sent().request_id), model_id: '6' } })
})

it('缺少百炼配置时仍可提问，保留后端返回的警告与核验摘录，不冒充云端判读', async () => {
  vi.mocked(api.getModels).mockResolvedValue({ ...models, default_id: '3', default_configured: false })
  const push = controlledStream()
  await setup()
  submit()
  expect(sent().model_id).toBeUndefined()
  expect(sent().allow_cloud).toBe(true)
  await push('done', { result: {
    ...result(sent().request_id), model_id: null, warnings: ['未配置百炼，仅展示核验摘录。'], claims: [],
  } })
  expect(screen.getByText('未配置百炼，仅展示核验摘录。')).toBeDefined()
  expect(current('source').textContent).toContain(source.quote)
  expect(screen.queryByTestId('m61-decision')).toBeNull()
  expect(screen.queryByText(/所选模型/)).toBeNull()
})

it('本次用量以服务端追踪编号关联各步骤，导出复用同一范围，不发送问题或原文，撤权后撤下答案', async () => {
  const push = controlledStream()
  const trace_id = '91c05c64-b5d7-49ad-bd12-c7fd01ccedd1'
  const totals = {
    calls: 2, succeeded: 2, failed: 0, unknown: 0, retries: 0, input_tokens: 45, output_tokens: 8, total_tokens: 53,
    missing_tokens: 0, estimated_cny: 0.00013, actual_cny: null, unpriced: 0, unbilled: 2, avg_latency_ms: 12,
  }
  fetch.mockResolvedValueOnce(Response.json({ summary: totals, groups: [{ ...totals, label: 'query.answer' }], recent: [] }))
  await setup()
  submit()
  await push('done', { result: { ...result(sent().request_id), trace_id } })
  fireEvent.click(button('本次用量'))
  const table = await screen.findByRole('table', { name: '用量对比' })
  expect(table.textContent).toContain('53')
  expect(table.textContent).toContain('0.00013')
  expect(table.textContent).toContain('未知')
  const [url, options] = fetch.mock.calls[1]
  expect(url).toBe('/api/v1/usage?space_id=team_a&days=0&group_by=operation&scope=all&trace_id=' + trace_id)
  expect(options.headers.Authorization).toBe('Bearer mock-u1')
  expect(options.body).toBeUndefined()
  fetch.mockResolvedValueOnce(Response.json({ message: '权限失效' }, { status: 403 }))
  fireEvent.click(button('下载 CSV'))
  await screen.findByText(/权限.*已清除/)
  expect(fetch.mock.calls[2][0]).toBe(url.replace('/usage?', '/usage/export?'))
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(screen.queryByText(claim.text)).toBeNull()
})

it('上传并总结绑定本批，先登记任务再传文件，恢复时仅保存任务编号、重新鉴权且可以取消', async () => {
  const pending = { position: 1, relative_path: '开发.md', status: 'pending' as const, document_id: null,
    version_id: null, error_code: null, retryable: false, message: null }
  vi.spyOn(api, 'createBatch').mockResolvedValue({ batch_id: 'only-batch', items: [pending] })
  const put = vi.spyOn(api, 'putFile').mockResolvedValue({ ...pending, status: 'received' })
  fetch.mockImplementation(async (url: string) => Response.json(
    url.endsWith('/cancel') ? { ...task(), status: 'cancelled' } : task()
  ))
  await setup()
  fireEvent.change(screen.getByLabelText('选择文件'), { target: { files: [new File(['说明'], '开发.md')] } })
  fireEvent.click(button('上传并总结'))
  await waitFor(() => expect(put).toHaveBeenCalled())
  expect(fetch.mock.calls[0][0]).toBe('/api/v1/reading-tasks')
  expect(sent()).toMatchObject({ space_id: 'team_a', batch_id: 'only-batch', allow_cloud: true, model_id: '1' })
  expect(fetch.mock.invocationCallOrder[0]).toBeLessThan(put.mock.invocationCallOrder[0])
  expect(Object.values(window.localStorage).join('')).toContain('task-a')
  expect(Object.values(window.localStorage).join('')).not.toContain('开发.md')
  cleanup()
  render(<App />)
  fireEvent.click(await screen.findByRole('button', { name: /总结任务/ }))
  await screen.findByText('空文件无法读取')
  expect(fetch.mock.calls.at(-1)?.[0]).toBe('/api/v1/reading-tasks/task-a')
  expect(fetch.mock.calls.at(-1)?.[1].headers.Authorization).toBe('Bearer mock-u1')
  fireEvent.click(button('取消总结'))
  await screen.findByText(/已取消/)
  expect(fetch.mock.calls.at(-1)?.[0]).toBe('/api/v1/reading-tasks/task-a/cancel')
  input('切换演示账号', 'u2')
  await screen.findByText('team_x')
  fireEvent.click(screen.getByRole('button', { name: /总结任务/ }))
  expect(screen.queryByText('空文件无法读取')).toBeNull()
})

it.each([401, 403])('再次创建最近批次总结遇到 %s 时清除已有的结论与引用', async status => {
  vi.spyOn(api, 'createBatch').mockResolvedValue({ batch_id: 'only-batch', items: [{
    position: 1, relative_path: '开发.md', status: 'reused', document_id: 'doc', version_id: 'ver',
    error_code: null, retryable: false, message: null,
  }] })
  fetch.mockImplementation(async () => Response.json({ ...task(), status: 'completed' }))
  await setup()
  fireEvent.change(screen.getByLabelText('选择文件'), { target: { files: [new File(['说明'], '开发.md')] } })
  fireEvent.click(button('上传并总结'))
  await screen.findByText(claim.text)
  expect(screen.getByText(source.quote)).toBeDefined()
  fireEvent.click(screen.getByText('总结最近一批上传'))
  fireEvent.click(screen.getByLabelText('仅总结已就绪资料，跳过其余文件'))
  input('总结模型', '6')
  fetch.mockResolvedValueOnce(Response.json({ message: '已撤权' }, { status }))
  await act(async () => { fireEvent.click(button('创建总结')) })
  expect(sent(fetch.mock.calls.length - 1)).toMatchObject({
    batch_id: 'only-batch', model_id: '6', ready_only: true, allow_cloud: true,
  })
  expect(screen.getByText(/权限.*已清除/)).toBeDefined()
  expect(screen.queryByText(claim.text)).toBeNull()
  expect(screen.queryByText(source.quote)).toBeNull()
})

it.each(['1', '6'])('上传并总结默认使用百炼，支持选择模型 %s，资料版本失效后撤下旧结果', async model => {
  const batch = vi.spyOn(api, 'createBatch').mockResolvedValue({ batch_id: 'only-batch', items: [{
    position: 1, relative_path: '开发.md', status: 'reused', document_id: 'doc', version_id: 'ver',
    error_code: null, retryable: false, message: null,
  }] })
  fetch.mockImplementation(async () => Response.json({ ...task(), status: 'completed' }))
  await setup()
  fireEvent.change(screen.getByLabelText('选择文件'), { target: { files: [new File(['说明'], '开发.md')] } })
  expect(within(screen.getByRole('dialog')).queryByRole('checkbox')).toBeNull()
  expect(screen.getByText(/千问 A.*全文.*费用/)).toBeDefined()
  if (model !== '1') input('总结模型', model)
  fireEvent.click(button('上传并总结'))
  await screen.findByText('空文件无法读取')
  expect(batch.mock.calls[0][4]).toBe('cloud')
  expect(sent()).toMatchObject({ allow_cloud: true, model_id: model })
  fetch.mockResolvedValueOnce(Response.json({ message: '版本过期' }, { status: 409 }))
  fireEvent.click(button('刷新总结'))
  await screen.findByText('版本过期')
  expect(screen.queryByText('空文件无法读取')).toBeNull()
  expect(screen.queryByText(claim.text)).toBeNull()
})

it('M7.5 同时标出上传范围和原文工作日，UTC 跨日按上海时间展示', async () => {
  const push = controlledStream()
  await setup()
  submit()
  await push('accepted', { message: '受理' })
  await push('scope', { scope: {
    date_field: 'business_date', date_from: '2026-10-06', date_to: '2026-10-06',
    upload_from: '2026-10-08', upload_to: '2026-10-12',
  } })
  await push('source', { source: { ...source,
    business_date: '2026-10-06', uploaded_at: '2026-10-08T21:00:00Z',
  } })
  expect(screen.getByText(/工作日期 2026-10-06.*上传时间 2026-10-08 至 2026-10-12/)).toBeDefined()
  expect(current('source').textContent).toContain('工作日 2026-10-06 · 上传日 2026-10-09')
})
