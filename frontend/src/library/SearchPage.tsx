import RerankChoice, { type RerankMode } from '../shared/RerankChoice'
import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react'
import { Search } from 'lucide-react'
import {
  ApiError, errorText, invalidSource, searchDocuments, type DocumentEntry, type SearchDocument,
  type SearchHit, type SearchResponse, type SearchScope, type Session,
} from '../shared/api'
import ScopeFields, { selectedScope } from './ScopeFields'
import SourcePreview, { readSource, sourceLabel, type LoadedSource } from './SourcePreview'
import { dateLabel } from './files'
import { publicationChanged } from './indexing'

interface Props {
  session: Session
  docs: DocumentEntry[]
  inputRef: RefObject<HTMLInputElement | null>
  lastBatch: string
  onAccessLost: () => void
  onRefresh: () => void
}

type Source = SearchDocument | SearchHit
type Filters = SearchScope & { question: string }
const initial: Filters = { question: '', date_field: 'business_date' }
const modes = { catalog: '资料清单', keyword: '关键词检索', hybrid: '混合检索' }
const limit = 10


function Details({ source }: { source: Source }) {
  if ('body' in source) return <>
    {!!source.heading_path.length && source.heading_path.join(' / ') !== source.title &&
      <small>{source.heading_path.join(' / ')}</small>}
    <p className="excerpt">{source.body}</p>
    <small>关键词排名 {source.keyword_rank ?? '—'}　向量排名 {source.dense_rank ?? '—'}　RRF 得分 {source.score.toFixed(4)}</small>
  </>
  return <small>
    {source.kind || '类型不明'} · {source.project || '项目不明'} · 工作日期 {source.business_date || '不明'}
    {' · 上传时间 ' + dateLabel(source.uploaded_at)}
  </small>
}

interface ResultProps {
  report: SearchResponse
  offset: number
  onPage: (offset: number) => void
  onOpen: (source: Source) => void
  busy: boolean
}

function Results({ report, offset, onPage, onOpen, busy }: ResultProps) {
  const { count, hits, documents, diagnostics: d, notice, mode } = report
  const catalog = mode === 'catalog'
  const rows = catalog ? documents : hits
  const matched = new Set(hits.map(hit => hit.document_id)).size
  return <section className="search-results">
    <h2>{modes[mode]}</h2>
    <p aria-live="polite">
      范围内 {count} 份{!catalog && ' · 命中 ' + matched + ' 份，展示 ' + hits.length + ' 个片段'}
      {' · ' + (report.date_field === 'business_date' ? '工作日期' : '上传时间') + '（上海）'}
      {report.unknown_dates > 0 && ' · 日期不明 ' + report.unknown_dates + ' 份'}
    </p>
    {!catalog && <small>
      BM25 {d.keyword_ran ? d.keyword_count + ' 段' : '未执行'} · 本地向量 {d.dense_ran ? d.dense_count + ' 段' : d.dense_attempted ? '请求失败' : '未执行'}
      {d.rrf_k && ' · RRF k=' + d.rrf_k}
      {d.dense_first_guard && ' · 向量首位保护'}
      {' · 精排' + (d.rerank_applied ? '已启用' : d.rerank_attempted ? '未生效' : '关闭')}
      {' · 耗时 ' + Math.round(d.elapsed_ms) + ' ms'}
    </small>}
    {(report.status === 'degraded' || notice) && <p className="notice" role="status">
      {report.status === 'degraded' && '已降级。'}{notice || '部分检索能力暂不可用，仅展示可用结果。'}
    </p>}
    {!rows.length && <p className="no-results">{count ? '没有匹配的片段。' : '当前范围没有已发布的资料。'}</p>}
    {rows.map(source => <article key={source.build_id + '-' + ('ordinal' in source ? source.ordinal : 'doc')}>
      <div className="grow">
        <strong title={source.filename}>{source.title || source.filename}</strong>
        <small title={source.version_id}>
          {source.title && source.title !== source.filename && source.filename + ' · '}{sourceLabel(source)}
        </small>
        <Details source={source} />
      </div>
      <button className="secondary" disabled={busy} onClick={() => onOpen(source)}>核对原文</button>
    </article>)}
    {catalog && count > limit && <div className="tools">
      <button className="secondary" disabled={busy || !offset} onClick={() => onPage(Math.max(0, offset - limit))}>上一页</button>
      <span>第 {Math.floor(offset / limit) + 1} / {Math.ceil(count / limit)} 页</span>
      <button className="secondary" disabled={busy || offset + limit >= count} onClick={() => onPage(offset + limit)}>下一页</button>
    </div>}
  </section>
}

export default function SearchPage({ session, docs, inputRef, lastBatch, onAccessLost, onRefresh }: Props) {
  const [filters, setFilters] = useState<Filters>(initial)
  const [rerank, setRerank] = useState<RerankMode>('off')
  const [result, setResult] = useState<{ report: SearchResponse; offset: number; catalog: DocumentEntry[] } | null>(null)
  const [preview, setPreview] = useState<LoadedSource | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const request = useRef<AbortController | null>(null)
  const question = filters.question.trim()
  const expired = !!result && publicationChanged(result.catalog, docs, result.report.hits, result.report.documents)

  useEffect(() => () => request.current?.abort(), [])
  useLayoutEffect(() => {
    if (!expired) return
    request.current?.abort()
    setResult(null)
    setPreview(null)
    setBusy(false)
    setError('资料版本已变化，请核对条件后重新检索。')
  }, [expired])

  function update(change: Partial<Filters>, reset = false) {
    request.current?.abort()
    setResult(null)
    setPreview(null)
    setBusy(false)
    setError('')
    setRerank('off')
    setFilters(reset ? initial : { ...filters, ...change })
  }

  function failed(err: unknown) {
    setPreview(null)
    if (err instanceof ApiError && [401,403,404].includes(err.status)) {
      onAccessLost()
    } else if (invalidSource(err)) {
      setResult(null)
      setError(err.code === 'integrity_error' ? err.message : '资料范围已变化，请核对条件后重新检索。')
      onRefresh()
    } else {
      setError(errorText(err))
    }
  }

  async function run(operation: (signal: AbortSignal) => Promise<void>) {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    setBusy(true)
    setError('')
    try {
      await operation(controller.signal)
    } catch (err) {
      if (!controller.signal.aborted) failed(err)
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }

  function submit(offset = 0) {
    if (busy) return
    const scope = selectedScope(filters)
    setRerank('off')
    setResult(null)
    void run(async signal => {
      const report = await searchDocuments(session, {
        question, scope, limit, offset: question && !offset ? undefined : offset, allow_cloud: false,
        rerank_mode: question && rerank !== 'off' ? rerank : undefined,
      }, signal)
      if (!signal.aborted) setResult({ report, offset, catalog: docs })
    })
  }

  function open(source: Source) {
    void run(async signal => {
      const loaded = await readSource(session, source, signal)
      if (!signal.aborted) setPreview(loaded)
    })
  }

  return <main className="search-page">
    <div className="heading">
      <div className="grow"><h1>检索</h1><p>检索已发布版本。检索词留空可按条件列出资料。</p></div>
      <button className="link" onClick={() => update({}, true)}>清空条件</button>
    </div>
    <form autoComplete="off" onSubmit={event => { event.preventDefault(); submit() }}>
      <div className="tools">
        <div className="search grow"><Search />
          <input aria-label="检索词" ref={inputRef} maxLength={2048} placeholder="输入关键词或编号，例如 API-204" value={filters.question}
            onChange={e => update({ question: e.target.value })} />
        </div>
        <button className="primary" disabled={busy}>{busy ? '请稍候…' : question ? '检索片段' : '列出资料'}</button>
      </div>
      <ScopeFields filters={filters} docs={docs} lastBatch={lastBatch} update={update} />
      <details className="search-advanced">
        <summary>高级设置{rerank !== 'off' && (rerank === 'local' ? ' · 本地精排' : ' · 云端精排')}</summary>
        <RerankChoice mode={rerank} disabled={!question || busy} onChange={setRerank} />
      </details>
    </form>
    {error && <div className="notice" role="alert">{error}</div>}
    {result && !expired && <Results {...result} busy={busy} onOpen={open} onPage={submit} />}
    {preview && !expired && <SourcePreview {...preview} session={session} onInvalid={failed} onClose={() => setPreview(null)} />}
  </main>
}
