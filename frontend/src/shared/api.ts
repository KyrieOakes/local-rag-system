export interface Session {
  user_id: 'u1' | 'u2'
  space_id: string
  display_name: string
  access_token: string
}

export interface Health {
  status: 'ok' | 'unavailable'
  database: boolean
  storage: boolean
  worker?: { online: boolean; pending?: number | null; last_success?: string | null }
}

export type ProcessingMode = 'local' | 'cloud'
export type IndexStatus = 'queued' | 'parsing' | 'indexing' | 'validating' | 'ready' | 'failed' | 'needs_review' | 'rolled_back'

export interface IndexState {
  version_id: string
  active_version_id: string | null
  active_build_id: string | null
  processing_mode: ProcessingMode
  index_status: IndexStatus
  index_error: string | null
  chunk_count: number
  can_rollback: boolean
}

export interface Locator {
  page?: number
  bbox?: number[]
  cell_boxes?: number[][]
  paragraph?: number
  table?: number
  row?: number
  column?: number
  figure?: number
}

export interface Origin {
  locator?: Locator
  source?: 'native' | 'ocr'
  confidence?: number | null
}

export interface Chunk extends Origin {
  ordinal: number
  text: string
  start_line: number
  end_line: number
  start_char: number
  end_char: number
  heading_path: string[]
}

export interface ParsedBlock extends Chunk {
  kind: string
  locator: Locator
  cells: string[]
  level: number | null
}

export interface ParsedDocument extends Version {
  build_id: string
  text: string
  blocks: ParsedBlock[]
  pages: { page: number; route: string; reason?: string }[]
  quality: string
  review: string[]
  metrics: { figures?: { figure: number; route: string; reason?: string }[] }
}

export interface DocumentIndex extends IndexState {
  chunks: Chunk[]
}

export interface DocumentEntry extends IndexState {
  document_id: string
  title: string
  relative_path: string
  size_bytes: number
  uploaded_at: string
  uploaded_by: string
  space_id: string
  status: 'received'
  media_type: string
}

export type Policy = 'skip' | 'copy' | 'replace'

export interface ManifestEntry {
  relative_path: string
  size_bytes: number
  conflict_policy: Policy
  expected_version_id?: string
}

export interface UploadItem {
  position: number
  relative_path: string
  status: 'pending' | 'received' | 'reused' | 'failed' | 'skipped'
  document_id: string | null
  version_id: string | null
  error_code: string | null
  message: string | null
  retryable: boolean
}

export interface Batch {
  batch_id: string
  items: UploadItem[]
}

const prefix = '/api/v1'
export const auth = (session: Session) => ({ Authorization: 'Bearer ' + session.access_token })

export class ApiError extends Error {
  constructor(message: string, readonly status: number, readonly retryable: boolean, readonly code?: string) {
    super(message)
  }
}

export function errorText(error: unknown) {
  return error instanceof ApiError ? error.message : '无法连接本地服务，请检查服务状态后重试。'
}

export function invalidSource(error: unknown): error is ApiError {
  return error instanceof ApiError && ([401,403,404,409].includes(error.status) || error.code === 'integrity_error')
}

function failure(status: number, body?: { message?: string; retryable?: boolean; code?: string } | null) {
  const message = status === 401 ? '会话已失效，请重新进入资料库。' : '请求失败，请稍后重试。'
  return new ApiError(body?.message || message, status, body?.retryable ?? (status === 0 || status >= 500), body?.code)
}

export async function request(path: string, options: RequestInit = {}): Promise<Response> {
  const response = await fetch(prefix + path, { cache: 'no-store', ...options })
  if (!response.ok) throw failure(response.status, await response.json().catch(() => null))
  return response
}

export const splashModel = 'local/UD-Q4_K_M'

export interface ModelRegistry {
  windows?: Record<string, { limit: number; target: number }>
  default_id: string
  default_configured: boolean
  models: { id: string; display_name: string; configured: boolean; local?: boolean }[]
}

export async function getModels(session: Session, signal: AbortSignal): Promise<ModelRegistry> {
  const response = await request('/models', { headers: auth(session), signal })
  const result: ModelRegistry = await response.json()
  if (!Array.isArray(result.models) || !result.models.every(m => typeof m.id === 'string' &&
      /^[1-9][0-9]*$/.test(m.id) && typeof m.display_name === 'string' && typeof m.configured === 'boolean')) {
    throw new ApiError('无法确认模型配置，请重新检查服务状态。', 0, true)
  }
  return result
}

export async function login(user_id: Session['user_id'], signal: AbortSignal): Promise<Session> {
  const response = await request('/auth/demo', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ user_id }), signal,
  })
  const session: Session = await response.json()
  if (session.user_id !== user_id || !session.space_id || !session.access_token) {
    throw new ApiError('返回的身份与当前账号不符，请重新进入资料库。', 403, false)
  }
  return session
}

export async function checkHealth(
  signal: AbortSignal, session?: Session | null, policy: 'public-fallback' | 'authenticated' = 'public-fallback',
): Promise<Health> {
  const response = await fetch(prefix + '/health/ready', {
    signal, cache: 'no-store', headers: session ? auth(session) : undefined,
  })
  if (session && policy === 'public-fallback' && [401,403].includes(response.status)) return checkHealth(signal)
  if (!response.ok && response.status !== 503) throw failure(response.status)
  const result: Health = await response.json()
  if (!response.ok || !result.database || !result.storage) result.status = 'unavailable'
  return result
}

export interface UsageQuery {
  days: 7 | 30 | 90 | 0
  group_by: 'model' | 'day' | 'operation' | 'profile' | 'run'
  scope: 'app' | 'evaluation' | 'all'
  trace_id?: string
}

export interface UsageTotals {
  input_tokens: number | null
  cached_tokens?: number | null
  output_tokens: number | null
  total_tokens: number | null
  estimated_cny: number | null
  actual_cny: number | null
}

export interface UsageStats extends UsageTotals {
  calls: number
  succeeded: number
  failed: number
  unknown: number
  retries: number
  missing_tokens: number
  unpriced: number
  unbilled: number
  avg_latency_ms: number | null
}

export interface UsageEvent extends UsageTotals {
  event_id: string
  trace_id?: string | null
  started_at: string
  provider: string
  model: string
  operation: string
  status: 'success' | 'failed' | 'pending' | 'unknown'
  attempt: number
  latency_ms: number | null
  profile: string
  run_id: string
  scope: 'app' | 'evaluation'
}

export interface UsageReport {
  summary: UsageStats
  groups: (UsageStats & { label: string })[]
  recent: UsageEvent[]
}

function usageRequest(session: Session, query: UsageQuery, signal: AbortSignal, path: '/usage' | '/usage/export') {
  const params = new URLSearchParams({
    space_id: session.space_id, days: String(query.days), group_by: query.group_by, scope: query.scope,
  })
  if (query.trace_id) params.set('trace_id', query.trace_id)
  return request(path + '?' + params, { headers: auth(session), signal })
}

export async function getUsage(session: Session, query: UsageQuery, signal: AbortSignal): Promise<UsageReport> {
  return (await usageRequest(session, query, signal, '/usage')).json()
}

export async function exportUsage(session: Session, query: UsageQuery, signal: AbortSignal): Promise<Blob> {
  return (await usageRequest(session, query, signal, '/usage/export')).blob()
}

export async function getCatalog(session: Session, signal: AbortSignal): Promise<DocumentEntry[]> {
  const docs = new Map<string, DocumentEntry>()
  let offset = 0
  // 目录只含元数据。按页读取供本地筛选和上传前冲突提示，最终由服务端复核。
  while (true) {
    const query = new URLSearchParams({ space_id: session.space_id, limit: '100', offset: String(offset) })
    const response = await request('/documents?' + query, { headers: auth(session), signal })
    const page: { items: DocumentEntry[]; total: number } = await response.json()
    for (const doc of page.items) {
      if (doc.space_id !== session.space_id) throw new ApiError('空间已变化，请重新获取目录。', 403, false)
      docs.set(doc.document_id, doc)
    }
    offset += page.items.length
    if (offset >= page.total || page.items.length === 0) return Array.from(docs.values())
  }
}

type Version = Pick<DocumentEntry, 'document_id' | 'version_id'>

export interface SearchScope {
  date_field: 'business_date' | 'uploaded_at'
  date_from?: string
  date_to?: string
  upload_from?: string
  upload_to?: string
  kind?: string
  project?: string
  uploaded_by_me?: boolean
  document_ids?: string[]
  batch_id?: string
}

export interface SearchRequest {
  question: string
  scope: SearchScope
  allow_cloud: boolean
  rerank_mode?: 'off' | 'local' | 'cloud'
  limit: number
  offset?: number
}

interface SearchSource extends Version {
  title: string
  filename: string
  build_id: string
}

export interface SearchDocument extends SearchSource {
  kind: string | null
  project: string | null
  business_date: string | null
  uploaded_at: string
}

export interface SearchHit extends SearchSource, Omit<Chunk, 'text'> {
  body: string
  keyword_rank: number | null
  dense_rank: number | null
  score: number
}

export interface SearchResponse {
  mode: 'catalog' | 'keyword' | 'hybrid'
  status: 'ok' | 'degraded' | 'empty'
  date_field: SearchScope['date_field']
  timezone: string
  count: number
  unknown_dates: number
  documents: SearchDocument[]
  hits: SearchHit[]
  diagnostics: {
    keyword_ran: boolean
    dense_attempted?: boolean
    dense_ran: boolean
    keyword_count: number
    dense_count: number
    rrf_k?: number
    dense_first_guard?: boolean
    rerank_attempted: boolean
    rerank_applied: boolean
    reason: string | null
    elapsed_ms: number
  }
  notice: string | null
}

export async function searchDocuments(session: Session, query: SearchRequest, signal: AbortSignal): Promise<SearchResponse> {
  const response = await request('/search', {
    method: 'POST', headers: { ...auth(session), 'Content-Type': 'application/json' }, signal,
    body: JSON.stringify({ ...query, space_id: session.space_id }),
  })
  return response.json()
}

type Target = Version & { build_id?: string; historical?: boolean }

function versionPath(doc: Target, path: string) {
  return '/documents/' + encodeURIComponent(doc.document_id) +
    '/' + path + '?version_id=' + encodeURIComponent(doc.version_id) +
    (doc.build_id ? '&build_id=' + encodeURIComponent(doc.build_id) : '') +
    (doc.build_id && doc.historical === true ? '&historical=true' : '')
}

export async function getOriginal(session: Session, doc: Target, signal: AbortSignal) {
  const response = await request(versionPath(doc, 'content'), { headers: auth(session), signal })
  if (response.headers.get('X-Document-Version') !== doc.version_id) {
    throw new ApiError('原件版本与目录不符，请关闭预览并刷新目录。', 409, false)
  }
  return response.arrayBuffer()
}

export async function getParsed(session: Session, doc: Target, signal: AbortSignal): Promise<ParsedDocument> {
  const response = await request(versionPath(doc, 'parsed'), { headers: auth(session), signal })
  const data: ParsedDocument = await response.json()
  if (!data || data.document_id !== doc.document_id || data.version_id !== doc.version_id ||
      !data.build_id || (doc.build_id && (data.build_id !== doc.build_id || data.quality === 'needs_review'))) {
    throw new ApiError('解析版本已变化，请关闭预览并刷新目录。', 409, false)
  }
  if (typeof data.text !== 'string' || !Array.isArray(data.pages) || !Array.isArray(data.blocks) ||
      !data.metrics || (data.metrics.figures && !Array.isArray(data.metrics.figures)) ||
      !data.blocks.every(block => block?.locator && typeof block.text === 'string') ||
      !Array.isArray(data.review) || !data.review.every(reason => typeof reason === 'string')) {
    throw new ApiError('无法读取解析结果，请稍后重试。', 502, true)
  }
  return data
}

// 库内可读待复核版本，引用只允许读取已发布构建。两类请求都核对解析结果和页图是否属于同一次构建。
export async function getPage(
  session: Session, doc: Target, page: number, expectedBuild: string, signal: AbortSignal,
) {
  if (!Number.isSafeInteger(page) || page < 1) throw new ApiError('原页位置无效。', 409, false)
  const response = await request(versionPath(doc, 'pages/' + page), { headers: auth(session), signal })
  if (response.headers.get('X-Document-Version') !== doc.version_id ||
      response.headers.get('X-Build-Id') !== expectedBuild) {
    throw new ApiError('原页与解析版本不一致，请刷新后重试。', 409, false)
  }
  if (response.headers.get('Content-Type')?.split(';')[0].trim() !== 'image/png') {
    throw new ApiError('未能读取原页图片，请稍后重试。', 502, true)
  }
  return response.blob()
}

export async function getIndex(session: Session, doc: Version, signal: AbortSignal): Promise<DocumentIndex> {
  const path = '/documents/' + encodeURIComponent(doc.document_id) +
    '/index?version_id=' + encodeURIComponent(doc.version_id)
  const response = await request(path, { headers: auth(session), signal })
  const index: DocumentIndex = await response.json()
  if (index.version_id !== doc.version_id ||
      (index.chunks.length && (index.active_version_id !== doc.version_id || index.index_status !== 'ready'))) {
    throw new ApiError('索引版本与原件不符，请关闭预览并刷新目录。', 409, false)
  }
  return index
}

export async function updateIndex(
  session: Session, doc: Version & { active_build_id: string | null }, action: 'retry' | 'rollback', signal: AbortSignal,
) {
  const path = '/documents/' + encodeURIComponent(doc.document_id) + '/' + action
  await request(path, {
    method: 'POST', headers: { ...auth(session), 'Content-Type': 'application/json' }, signal,
    body: JSON.stringify({ expected_version_id: doc.version_id, expected_build_id: doc.active_build_id }),
  })
}

export async function createBatch(
  session: Session, items: ManifestEntry[], idempotency_key: string, signal: AbortSignal, processing_mode: ProcessingMode = 'cloud',
): Promise<Batch> {
  const response = await request('/uploads', {
    method: 'POST', headers: { ...auth(session), 'Content-Type': 'application/json' },
    body: JSON.stringify({ space_id: session.space_id, idempotency_key, items, processing_mode }), signal,
  })
  return response.json()
}

// 原生 XHR 提供逐项传输进度。传输到 100% 仍需等服务端确认接收。
export function putFile(
  session: Session, batchId: string, position: number, file: File,
  signal: AbortSignal, onProgress: (fraction: number) => void,
): Promise<UploadItem> {
  return new Promise((resolve, reject) => {
    signal.throwIfAborted()
    const xhr = new XMLHttpRequest()
    const abort = () => xhr.abort()
    xhr.open('PUT', prefix + '/uploads/' + encodeURIComponent(batchId) + '/items/' + position)
    xhr.responseType = 'json'
    xhr.setRequestHeader('Authorization', auth(session).Authorization)
    xhr.upload.onprogress = event => {
      if (event.lengthComputable && event.total) onProgress(event.loaded / event.total)
    }
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300 && xhr.response?.position === position) {
        resolve(xhr.response)
      } else {
        reject(failure(xhr.status, xhr.response))
      }
    }
    xhr.timeout = 120_000
    xhr.ontimeout = xhr.onerror = () => reject(new ApiError('传输中断，可重试此文件。', 0, true))
    xhr.onabort = () => reject(signal.reason)
    xhr.onloadend = () => signal.removeEventListener('abort', abort)
    signal.addEventListener('abort', abort, { once: true })
    const body = new FormData()
    body.append('file', file)
    xhr.send(body)
  })
}
