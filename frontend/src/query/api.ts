import { ApiError, auth, request, type Chunk, type Origin, type Locator, type SearchScope, type Session } from '../shared/api'

export interface QueryRequest {
  request_id: string
  conversation_id?: string
  question: string
  scope?: Partial<SearchScope> & { version_refs?: VersionRef[]; clear?: boolean }
  model_id?: string
  allow_cloud: boolean
  rerank_mode?: 'off' | 'local' | 'cloud'
  answer_style?: 'natural' | 'extract'
  review_mode?: 'basic' | 'rules' | 'selective'
  feedback?: { id: string; revision: number; option_id: string }
}

export interface VersionRef {
  document_id: string
  version_id: string
  build_id: string
}

export interface DocumentRef extends VersionRef {
  historical?: boolean
  version_label?: string
  filename: string
  title: string
  business_date?: string | null
  uploaded_at?: string
}

export interface Source extends DocumentRef, Origin {
  id: string
  quote: string
  locator: Pick<Chunk, 'start_line' | 'end_line' | 'start_char' | 'end_char'> & Locator
}

export interface Claim { id: string; text: string; source_ids: string[] }
export interface Coverage {
  matched: number
  read: number
  supported: number
  failed: number
  pending: number
  skipped: number
}

export interface Clarification {
  id: string
  revision: number
  question: string
  options: { id: string; label: string; year?: number }[]
}

export interface Answer {
  scope?: SearchScope
  coverage?: Coverage
  claims: Claim[]
  sources: Source[]
  warnings: string[]
  clarification?: Clarification | null
}

export interface WindowStats {
  limit: number
  target: number
  peak_tokens: number | null
  peak_reserved: number
  calls: number
  missing: number
  history_turns: number
  compressed: number
}

export interface ContextView {
  items: { question: string; titles?: string[]; answer?: string }[]
  compressed: number
  tokens: number
  turn_limit: number
  request_id: string | null
}

export async function conversationContext(session: Session, id: string, signal: AbortSignal,
  compressId?: string): Promise<ContextView> {
  const params = new URLSearchParams({ space_id: session.space_id })
  if (compressId) params.set('request_id', compressId)
  const path = '/conversations/' + encodeURIComponent(id) + '/context' + (compressId ? '/compress' : '')
  const res = await request(path + '?' + params, { method: compressId ? 'POST' : 'GET', headers: auth(session), signal })
  return res.json()
}

export interface QueryResult extends Answer {
  window?: WindowStats
  request_id: string
  trace_id?: string | null
  status: 'answered' | 'partial' | 'clarify' | 'no_evidence' | 'denied' | 'unavailable' | 'scope_changed' | 'cancelled'
  route: 'quick' | 'knowledge'
  judgment?: {
    model: string
    action: string
    candidates?: number
  }
  operation: 'quick' | 'overview' | 'topic' | 'catalog' | 'compare' | 'summary'
  model_id: string | null
  matched_ids: string[]
  read_ids: string[]
  documents: DocumentRef[]
  message: string
}

export type QueryEvent =
  | { type: 'accepted' | 'progress' | 'warning'; message: string }
  | { type: 'scope'; scope: SearchScope }
  | { type: 'coverage'; coverage: Coverage }
  | { type: 'source'; source: Source }
  | { type: 'claim'; claim: Claim }
  | { type: 'clarification'; clarification: Clarification }
  | { type: 'done'; result: QueryResult }

const malformed = () => new ApiError('回答格式异常，请重新提问。', 0, true)
const mismatch = () => new ApiError('响应与当前请求不一致，已中止显示。', 409, true)

function checkResult(result: QueryResult, id: string) {
  if (!result || result.request_id !== id) throw mismatch()
  if (!Array.isArray(result.claims) || !Array.isArray(result.sources) || !Array.isArray(result.warnings)) throw malformed()
  if (result.status === 'scope_changed') throw new ApiError(result.message || '资料范围已变化。', 409, false, result.status)
  return result
}

// 与 fetch 共用身份及取消信号。用增量解码器保留跨网络分片的中文与 CRLF。
async function* frames(body: ReadableStream<Uint8Array>, signal: AbortSignal) {
  const reader = body.getReader()
  const decoder = new TextDecoder('utf-8', { fatal: true })
  const stop = () => { void reader.cancel().catch(() => {}) }
  signal.addEventListener('abort', stop, { once: true })
  let buffer = ''
  try {
    while (true) {
      signal.throwIfAborted()
      const { done, value } = await reader.read()
      signal.throwIfAborted()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      const parts = buffer.split(/\r?\n\r?\n/)
      buffer = parts.pop()!
      for (const part of parts) {
        const lines = part.split(/\r?\n/)
        const type = lines.find(line => line.startsWith('event:'))?.slice(6).trim()
        const data = lines.filter(line => line.startsWith('data:')).map(line => line.slice(5).trimStart()).join('\n')
        if (type && data) yield { type, data }
      }
    }
  } finally {
    signal.removeEventListener('abort', stop)
    stop()
    reader.releaseLock()
  }
}

export async function controlQuery(session: Session, conversationId: string, id: string,
  action: 'background' | 'cancel', signal: AbortSignal) {
  const params = new URLSearchParams({ space_id: session.space_id, conversation_id: conversationId })
  const response = await request('/query/requests/' + encodeURIComponent(id) + '/' + action + '?' + params,
    { method: 'POST', headers: auth(session), signal })
  const result = await response.json()
  if (result.request_id !== id || result.action !== action) throw mismatch()
}

export async function ask(session: Session, query: QueryRequest, signal: AbortSignal, emit: (event: QueryEvent) => void) {
  // 只有开发服务可切换 E4 对照组。构建产物始终走完整 SSE。
  const mode = import.meta.env.DEV && typeof window !== 'undefined'
    ? new URLSearchParams(window.location.search).get('e4') : null
  const json = mode === 'json'
  const response = await request(json ? '/query' : '/query/stream', {
    method: 'POST', signal, body: JSON.stringify({ ...query, space_id: session.space_id }),
    headers: {
      ...auth(session), 'Content-Type': 'application/json', Accept: json ? 'application/json' : 'text/event-stream',
      ...(mode === 'progress' ? { 'X-E4-Mode': 'progress' } : {}),
    },
  })
  signal.throwIfAborted()
  if (json) {
    const result = await response.json()
    signal.throwIfAborted()
    emit({ type: 'done', result: checkResult(result, query.request_id) })
    return
  }
  if (!response.body || !response.headers.get('content-type')?.startsWith('text/event-stream')) throw malformed()
  let previous = -1
  for await (const { type, data } of frames(response.body, signal)) {
    signal.throwIfAborted()
    const payload = parseEvent(data)
    if (payload.request_id !== query.request_id) throw mismatch()
    if (!Number.isSafeInteger(payload.seq) || payload.seq < 0) throw malformed()
    if (payload.seq <= previous) continue
    previous = payload.seq
    switch (type) {
      case 'error': {
        if (payload.code === 'conflicting_scope') {
          throw new ApiError(payload.message || '问题与已选范围不一致。', 422, false, payload.code)
        }
        const status = payload.code === 'scope_changed' ? 409 : ['forbidden', 'unauthorized'].includes(payload.code) ? 403 : 503
        throw new ApiError(payload.message || '回答服务暂不可用。', status, status === 503, payload.code)
      }
      case 'done':
        emit({ type, result: checkResult(payload.result, query.request_id) })
        return
      case 'accepted':
      case 'progress':
      case 'warning':
        if (typeof payload.message !== 'string') throw malformed()
        emit({ type, message: payload.message })
        break
      case 'source':
        if (!payload.source?.id || !payload.source?.build_id || !payload.source?.version_id ||
            !payload.source?.locator || typeof payload.source.quote !== 'string') throw malformed()
        emit({ type, source: payload.source })
        break
      case 'claim':
        if (!payload.claim?.id || !Array.isArray(payload.claim.source_ids) || typeof payload.claim.text !== 'string') throw malformed()
        emit({ type, claim: payload.claim })
        break
      case 'scope': emit({ type, scope: payload.scope }); break
      case 'coverage': emit({ type, coverage: payload.coverage }); break
      case 'clarification': emit({ type, clarification: payload.clarification }); break
      // 心跳及非公开业务事件永远不进入展示层。
    }
  }
  throw new ApiError('回答连接中断，可从历史会话恢复。', 0, true, 'stream_interrupted')
}

function parseEvent(data: string) {
  try {
    const payload = JSON.parse(data)
    if (!payload || typeof payload !== 'object') throw malformed()
    return payload
  } catch {
    throw malformed()
  }
}

export type DocumentVersion = DocumentRef & { current: boolean; uploaded_at: string }
export interface Conversation {
  conversation_id: string
  title: string
  updated_at: string
  turn_count: number
}

export interface QueryTurn extends QueryRequest {
  conversation_id: string
  seq: number
  created_at: string
  status: string
  result: QueryResult | null
}

async function inSpace(session: Session, path: string, signal: AbortSignal, params: Record<string, string> = {}) {
  const search = new URLSearchParams({ space_id: session.space_id, ...params })
  const response = await request(path + '?' + search, { headers: auth(session), signal })
  const value = await response.json()
  signal.throwIfAborted()
  return value
}

export async function versions(session: Session, documentId: string, signal: AbortSignal): Promise<DocumentVersion[]> {
  const data = await inSpace(session, '/documents/' + encodeURIComponent(documentId) + '/versions', signal)
  if (!Array.isArray(data.versions) || !data.versions.every((item: DocumentVersion) =>
    item.document_id === documentId && item.version_id && item.build_id)) throw mismatch()
  return data.versions
}

export const conversationPageSize = 40
export async function conversations(session: Session, signal: AbortSignal, offset: number): Promise<Conversation[]> {
  const data = await inSpace(session, '/conversations', signal, offset ? { offset: String(offset) } : {})
  if (!Array.isArray(data.items) || !data.items.every((item: Conversation) => item.conversation_id)) throw malformed()
  return data.items
}

function checkTurn(turn: QueryTurn, conversationId: string, requestId: string): QueryTurn {
  if (!requestId || turn.request_id !== requestId || (turn.conversation_id && turn.conversation_id !== conversationId)) {
    throw mismatch()
  }
  if (turn.status === 'scope_changed') return { ...turn, conversation_id: conversationId, question: '', result: null }
  if (turn.result) checkResult(turn.result, requestId)
  return { ...turn, conversation_id: conversationId }
}

export async function conversation(session: Session, id: string, signal: AbortSignal, before?: number) {
  const data = await inSpace(session, '/conversations/' + encodeURIComponent(id), signal, before ? { before: String(before) } : {})
  if (data.conversation_id !== id || !Array.isArray(data.turns)) throw mismatch()
  const turns: QueryTurn[] = data.turns.map((turn: QueryTurn) => checkTurn(turn, id, turn.request_id))
  if (before && turns.some(turn => !Number.isSafeInteger(turn.seq) || turn.seq >= before)) throw mismatch()
  return { turns, hasMore: data.has_more === true }
}

export async function recoverTurn(session: Session, conversationId: string, requestId: string, signal: AbortSignal) {
  const turn: QueryTurn = await inSpace(session, '/query/requests/' + encodeURIComponent(requestId), signal,
    { conversation_id: conversationId })
  if (turn.conversation_id !== conversationId) throw mismatch()
  return checkTurn(turn, conversationId, requestId)
}

export interface ReadingRequest {
  batch_id: string
  model_id?: string
  allow_cloud: boolean
  ready_only?: boolean
}
export interface ReadingTask {
  task_id: string
  batch_id: string
  revision?: number
  retryable_count?: number
  status: 'queued' | 'running' | 'completed' | 'partial' | 'cancelled' | 'scope_changed' | 'failed'
  result: QueryResult
  items: {
    position: number
    filename: string
    trace_id?: string | null
    status: 'pending' | 'read' | 'failed' | 'skipped' | 'cancelled'
    needs_review?: boolean
    retryable?: boolean
    added?: boolean
    document_id?: string
    version_id?: string
    message: string
  }[]
}

export async function createReading(session: Session, plan: ReadingRequest, signal: AbortSignal): Promise<ReadingTask> {
  const response = await request('/reading-tasks', {
    method: 'POST', headers: { ...auth(session), 'Content-Type': 'application/json' },
    body: JSON.stringify({ ...plan, space_id: session.space_id }), signal,
  })
  const task: ReadingTask = await response.json()
  if (task.batch_id !== plan.batch_id || !task.task_id) throw mismatch()
  return task
}

export async function reading(session: Session, id: string, signal: AbortSignal, cancel = false): Promise<ReadingTask> {
  const response = await request('/reading-tasks/' + encodeURIComponent(id) + (cancel ? '/cancel' : ''), {
    headers: auth(session), signal, method: cancel ? 'POST' : 'GET',
  })
  return checkTask(await response.json(), id)
}

function checkTask(task: ReadingTask, id: string) {
  if (task?.task_id !== id || !Array.isArray(task.items) || !task.result) throw mismatch()
  return task
}

export interface ReadingList {
  items: (Omit<ReadingTask, 'result' | 'items'> & { coverage: Coverage; updated_at: string })[]
  total: number
}

export const readingPageSize = 20

export async function readingList(session: Session, offset: number, signal: AbortSignal): Promise<ReadingList> {
  const page: ReadingList = await inSpace(session, '/reading-tasks', signal,
    { limit: String(readingPageSize), offset: String(offset) })
  if (!Array.isArray(page.items) || !page.items.every(item => item.task_id && item.coverage)) throw malformed()
  return page
}

export async function retryReading(session: Session, id: string, revision: number, signal: AbortSignal) {
  const response = await request('/reading-tasks/' + encodeURIComponent(id) + '/retry', {
    headers: { ...auth(session), 'Content-Type': 'application/json' }, signal,
    method: 'POST', body: JSON.stringify({ revision }),
  })
  return checkTask(await response.json(), id)
}

export async function watchReading(
  session: Session, id: string, after: number, signal: AbortSignal, show: (task: ReadingTask) => void,
) {
  const response = await request('/reading-tasks/' + encodeURIComponent(id) + '/events?after=' + after, {
    headers: { ...auth(session), Accept: 'text/event-stream' }, signal,
  })
  if (!response.body || !response.headers.get('content-type')?.startsWith('text/event-stream')) throw malformed()
  for await (const { type, data } of frames(response.body, signal)) {
    signal.throwIfAborted()
    if (type !== 'progress' && type !== 'done' && type !== 'error') continue
    const payload = parseEvent(data)
    if (payload.request_id !== id || (payload.task_id && payload.task_id !== id)) throw mismatch()
    if (type === 'error') {
      const status = ['forbidden', 'unauthorized'].includes(payload.code) ? 403 : 409
      throw new ApiError(payload.message || '总结任务不可用，请刷新。', status, false, payload.code)
    }
    const task = checkTask(payload.result, id)
    if (!Number.isSafeInteger(payload.seq) || task.revision !== payload.seq) throw mismatch()
    if (payload.seq < after || (payload.seq === after && type === 'progress')) continue
    after = payload.seq
    show(task)
    if (type === 'done') return
  }
  throw new ApiError('总结连接中断，可刷新恢复进度。', 0, true, 'stream_interrupted')
}
