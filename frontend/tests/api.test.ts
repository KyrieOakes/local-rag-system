import { afterEach, expect, it, vi } from 'vitest'
import { checkHealth, createBatch, getCatalog, getIndex, getOriginal, login, updateIndex, type Session } from '../src/shared/api'

const session: Session = { user_id: 'u1', space_id: 'team_a', display_name: '演示用户', access_token: 'mock' }
const signal = new AbortController().signal
afterEach(() => { vi.unstubAllGlobals() })

it('目录分页带空间和身份，按文档 ID 去重', async () => {
  const a = { document_id: 'a', space_id: 'team_a' }
  const b = { ...a, document_id: 'b' }
  const fetcher = vi.fn()
    .mockResolvedValueOnce(Response.json({ items: [a], total: 3 }))
    .mockResolvedValueOnce(Response.json({ items: [a, b], total: 3 }))
  vi.stubGlobal('fetch', fetcher)
  expect(await getCatalog(session, signal)).toEqual([a, b])
  expect(fetcher).toHaveBeenNthCalledWith(2, '/api/v1/documents?space_id=team_a&limit=100&offset=1', expect.objectContaining({
    headers: { Authorization: 'Bearer mock' }, cache: 'no-store', signal,
  }))
})

it('意外的跨空间返回不显示', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json({ items: [{ space_id: 'team_x' }], total: 1 })))
  await expect(getCatalog(session, signal)).rejects.toMatchObject({ status: 403 })
})

it('演示登录、原件版本和批次幂等键经由 API 提交', async () => {
  const fetcher = vi.fn()
    .mockResolvedValueOnce(Response.json(session))
    .mockResolvedValueOnce(new Response('内容', { headers: { 'X-Document-Version': 'ver+1' } }))
    .mockResolvedValueOnce(Response.json({ items: [], batch_id: 'ab' }, { status: 202 }))
  vi.stubGlobal('fetch', fetcher)
  expect(await login('u1', signal)).toEqual(session)
  const doc = { document_id: 'doc', version_id: 'ver+1' } as Parameters<typeof getOriginal>[1]
  expect(new TextDecoder().decode(await getOriginal(session, doc, signal))).toBe('内容')
  expect(fetcher.mock.calls[1][0]).toBe('/api/v1/documents/doc/content?version_id=ver%2B1')
  await createBatch(session, [], 'unique-1', signal)
  expect(JSON.parse(fetcher.mock.calls[2][1].body)).toEqual({
    space_id: 'team_a', items: [], idempotency_key: 'unique-1', processing_mode: 'cloud',
  })
})

it('兼容明确携带旧 local 标记的批次请求', async () => {
  const fetcher = vi.fn().mockResolvedValue(Response.json({ items: [], batch_id: 'ab' }, { status: 202 }))
  vi.stubGlobal('fetch', fetcher)
  await createBatch(session, [], 'unique-2', signal, 'local')
  expect(JSON.parse(fetcher.mock.calls[0][1].body).processing_mode).toBe('local')
})

it('按原件版本读取索引，拒绝错误版本或未生效的片段', async () => {
  const doc = { document_id: 'doc', version_id: 'ver+1' }
  const response = { index_status: 'ready', version_id: 'ver+1', active_version_id: 'ver+1', chunks: [{}] }
  const fetcher = vi.fn()
    .mockResolvedValueOnce(Response.json(response))
    .mockResolvedValueOnce(Response.json({ ...response, version_id: 'v2' }))
    .mockResolvedValueOnce(Response.json({ ...response, active_version_id: 'v0', index_status: 'failed' }))
  vi.stubGlobal('fetch', fetcher)
  expect(await getIndex(session, doc, signal)).toEqual(response)
  expect(fetcher).toHaveBeenNthCalledWith(1, '/api/v1/documents/doc/index?version_id=ver%2B1', expect.objectContaining({
    headers: { Authorization: 'Bearer mock' }, cache: 'no-store', signal,
  }))
  await expect(getIndex(session, doc, signal)).rejects.toMatchObject({ status: 409 })
  await expect(getIndex(session, doc, signal)).rejects.toMatchObject({ status: 409 })
})

it('回退与重试均由用户请求，绑定查看时的版本和当前构建', async () => {
  const doc = { document_id: 'doc', version_id: 'v2', active_build_id: 'build' }
  const fetcher = vi.fn()
    .mockResolvedValueOnce(Response.json({}, { status: 409 }))
    .mockResolvedValueOnce(Response.json({}, { status: 202 }))
  vi.stubGlobal('fetch', fetcher)
  await expect(updateIndex(session, doc, 'rollback', signal)).rejects.toMatchObject({ status: 409 })
  await updateIndex(session, { ...doc, active_build_id: null }, 'retry', signal)
  expect(fetcher).toHaveBeenCalledTimes(2)
  expect(fetcher.mock.calls.map(([url, options]) => [url, options.method, options.headers.Authorization, JSON.parse(options.body)])).toEqual([
    ['/api/v1/documents/doc/rollback', 'POST', 'Bearer mock', { expected_version_id: 'v2', expected_build_id: 'build' }],
    ['/api/v1/documents/doc/retry', 'POST', 'Bearer mock', { expected_version_id: 'v2', expected_build_id: null }],
  ])
})

it('原件响应缺少版本或版本不符时不提供正文', async () => {
  const doc = { document_id: 'doc', version_id: 'version-a' } as Parameters<typeof getOriginal>[1]
  vi.stubGlobal('fetch', vi.fn()
    .mockResolvedValueOnce(new Response('旧版本', { headers: { 'X-Document-Version': 'version-b' } }))
    .mockResolvedValueOnce(new Response('无版本')))
  await expect(getOriginal(session, doc, signal)).rejects.toMatchObject({ status: 409 })
  await expect(getOriginal(session, doc, signal)).rejects.toMatchObject({ status: 409 })
})

it('登录结果必须与所选用户一致', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(session)))
  await expect(login('u2', signal)).rejects.toMatchObject({ status: 403 })
})

it('服务 503 时保留依赖信息，错误响应不显示服务内部文本', async () => {
  vi.stubGlobal('fetch', vi.fn()
    .mockResolvedValueOnce(Response.json({ status: 'unavailable', database: false, storage: true }, { status: 503 }))
    .mockResolvedValueOnce(new Response('internal detail', { status: 500 })))
  expect(await checkHealth(signal)).toMatchObject({ status: 'unavailable', database: false, storage: true })
  await expect(login('u1', signal)).rejects.toMatchObject({ status: 500, message: '请求失败，请稍后重试。' })
})

it('已登录后用当前身份请求处理状态，令牌过期时仍可检查本机服务', async () => {
  const publicHealth = { status: 'ok', database: true, storage: true, worker: { online: true } }
  const fetcher = vi.fn().mockResolvedValueOnce(Response.json({}, { status: 401 }))
    .mockResolvedValueOnce(Response.json(publicHealth))
  vi.stubGlobal('fetch', fetcher)
  expect(await checkHealth(signal, session)).toEqual(publicHealth)
  expect(fetcher.mock.calls[0][1].headers).toEqual({ Authorization: 'Bearer mock' })
  expect(fetcher.mock.calls[1][1].headers).toBeUndefined()
})
