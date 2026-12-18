import { afterEach, expect, it, vi } from 'vitest'
import { ask, type QueryEvent } from '../src/query/api'
import { getModels, type Session } from '../src/shared/api'
import { frame, source, eventStream, models, result } from './answerFixture'

const session: Session = { user_id: 'u1', display_name: '演示', access_token: 'test-token', space_id: 'team_a' }
const request = { question: '何时上线？', request_id: 'r1', allow_cloud: false, model_id: '1' }
const accepted = frame('r1', 1, 'accepted', { message: '已受理' })
const completed = frame('r1', 3, 'done', { result: result('r1') })

afterEach(() => { vi.unstubAllGlobals() })

it('SSE 范围冲突保留错误码，不能当作可重试的服务故障', async () => {
  const failure = frame('r1', 2, 'error', { code: 'conflicting_scope', message: '范围冲突', retryable: false })
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(eventStream(accepted + failure)))
  await expect(ask(session, request, new AbortController().signal, vi.fn()))
    .rejects.toMatchObject({ code: 'conflicting_scope', status: 422, retryable: false })
})

it('仅向本地服务请求可选模型，保留后端确认的编号与状态', async () => {
  const fetch = vi.fn().mockResolvedValue(Response.json(models))
  vi.stubGlobal('fetch', fetch)
  expect(await getModels(session, new AbortController().signal)).toEqual(models)
  expect(fetch).toHaveBeenCalledWith('/api/v1/models', expect.objectContaining({
    headers: { Authorization: 'Bearer test-token' }, cache: 'no-store',
  }))
})

it('POST SSE 处理逐字节到达的中文、CRLF、心跳和重复帧，只显示一次核验后的原文', async () => {
  const evidence = frame('r1', 2, 'source', { source })
  const bytes = new TextEncoder().encode(accepted + ': ping\r\n\r\n' + evidence + evidence + completed)
  const body = new ReadableStream({ start(controller) {
    for (const byte of bytes) controller.enqueue(new Uint8Array([byte]))
    controller.close()
  } })
  const fetch = vi.fn().mockResolvedValue(eventStream(body))
  vi.stubGlobal('fetch', fetch)
  const events: QueryEvent[] = []
  await ask(session, request, new AbortController().signal, value => events.push(value))
  const [url, options] = fetch.mock.calls[0]
  expect(url).toBe('/api/v1/query/stream')
  expect(options.method).toBe('POST')
  expect(options.headers.Authorization).toBe('Bearer test-token')
  expect(JSON.parse(options.body)).toEqual({ ...request, space_id: 'team_a' })
  expect(events.map(e => e.type)).toEqual(['accepted', 'source', 'done'])
  expect(events[1]).toMatchObject({ source })
})

it.each([
  [accepted, '中断'],
  ['event: claim\ndata: <sensitive-unverified>\n\n', '格式'],
  [frame('another', 1, 'source', { source }), '一致'],
  [accepted + frame('r1', 2, 'done', { result: result('another') }), '一致'],
  [accepted + frame('r1', 2, 'error', { message: '请重新选择', code: 'scope_changed' }), '请重新选择'],
])('流式终止及异常不能误报完成 %#', async (body, message) => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(eventStream(body)))
  const events: QueryEvent[] = []
  await expect(ask(session, request, new AbortController().signal, value => events.push(value))).rejects.toThrow(message)
  expect(events.some(e => e.type === 'done' || e.type === 'source')).toBe(false)
})
