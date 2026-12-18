import { createPortal } from 'react-dom'
import { ChatReader } from './ChatReader'
import Markdown from './Markdown'
import { useContext, useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { ChevronRight, FileText } from 'lucide-react'
import { type ApiError, type DocumentEntry, errorText, invalidSource, type SearchScope, type Session, splashModel } from '../shared/api'
import SourcePreview, { readSource, sourceLabel, type LoadedSource } from '../library/SourcePreview'
import { TraceUsage } from '../Usage'
import type { Answer, DocumentRef, QueryResult, Source } from './api'

const uploadDay = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
})

function dateRange(start?: string, end?: string) {
  if (!start && !end) return ''
  return start && start === end ? start : (start ?? '不限') + ' 至 ' + (end ?? '不限')
}

export function scopeText(scope?: SearchScope) {
  if (!scope) return ''
  const dates = dateRange(scope.date_from, scope.date_to)
  const uploads = dateRange(scope.upload_from, scope.upload_to)
  return [
    scope.project, scope.kind, dates || scope.date_field === 'uploaded_at'
      ? (scope.date_field === 'uploaded_at' ? '上传时间' : '工作日期') + (dates ? ' ' + dates : '') : null,
    uploads && '上传时间 ' + uploads,
    scope.batch_id && '仅所选批次', scope.uploaded_by_me && '仅我上传',
    scope.document_ids?.length ? '指定 ' + scope.document_ids.length + ' 份' : null,
  ].filter(Boolean).join(' · ')
}

const states = {
  answered: '已完成', partial: '部分结果', clarify: '待确认', no_evidence: '未找到证据', denied: '超出授权范围',
  unavailable: '服务暂不可用', cancelled: '已取消', scope_changed: '资料范围已变化',
}

interface Props {
  session: Session
  answer: Answer
  result?: QueryResult
  onChoice?: (option: string) => void
  onInvalid: (reason: ApiError) => void
  choiceNotice?: string
  catalog?: DocumentEntry[]
}

function stillAvailable(ref: Source | DocumentRef, sources: Source[], result?: QueryResult) {
  const same = (entry: DocumentRef) => entry.document_id === ref.document_id &&
    entry.version_id === ref.version_id && entry.build_id === ref.build_id
  if (!('quote' in ref)) return !!result?.documents.some(same)
  return sources.some(s => same(s) && s.id === ref.id && s.quote === ref.quote &&
    s.locator.start_char === ref.locator.start_char && s.locator.end_char === ref.locator.end_char)
}

// 原文请求独立于回答请求。打开原文不会终止生成，也不会中止后续的权限复核。
export default function AnswerView({ session, answer, result, onChoice, onInvalid, choiceNotice, catalog }: Props) {
  const reader = useContext(ChatReader)
  const owner = useId()
  const { sources, claims, scope, coverage, warnings, clarification } = answer
  const [preview, setPreview] = useState<{ ref: Source | DocumentRef; loaded?: LoadedSource } | null>(null)
  const [error, setError] = useState('')
  const previewRequest = useRef<AbortController | null>(null)
  useEffect(() => () => previewRequest.current?.abort(), [])
  // 任务轮询可在打开原文期间撤回单条证据。此时不等待页图或下载完成。
  const visible = preview && (!reader || reader.selected === owner) && stillAvailable(preview.ref, sources, result)
  const select = reader?.select
  useLayoutEffect(() => {
    if (!select || !visible) return
    return () => select(id => id === owner ? '' : id)
  }, [select, visible, owner])
  useEffect(() => {
    if (visible === false) {
      previewRequest.current?.abort()
      setPreview(null)
    }
  }, [visible])

  async function open(ref: Source | DocumentRef, button: HTMLElement) {
    reader?.open(owner, button)
    previewRequest.current?.abort()
    const controller = new AbortController()
    previewRequest.current = controller
    setPreview({ ref })
    setError('')
    try {
      const source = 'quote' in ref ? { ...ref, ...ref.locator, body: ref.quote } : ref
      // 摘录模式可能没有日期。仅可从同一版本的目录补充上传时间。
      const uploaded_at = ref.uploaded_at ?? catalog?.find(doc =>
        doc.document_id === ref.document_id && doc.version_id === ref.version_id)?.uploaded_at
      const loaded = await readSource(session, { ...source, uploaded_at }, controller.signal)
      if (!controller.signal.aborted) setPreview({ ref, loaded })
    } catch (err) {
      if (controller.signal.aborted) return
      setPreview(null)
      if (invalidSource(err)) onInvalid(err)
      else setError(err instanceof TypeError ? '原文暂时无法打开，请检查本地服务或文件编码。' : errorText(err))
    }
  }

  const [expanded, setExpanded] = useState<string[]>([])
  const byId = new Map(sources.map((source, index) => [source.id, { source, number: index + 1 }]))
  const evidence = claims.filter(c => c.source_ids.length && c.source_ids.every(id => byId.has(id)))
  const judged = result?.judgment
  const read = new Set(result?.read_ids)
  const context = scopeText(scope)
  const unresolved = clarification && !coverage?.matched && !coverage?.read && !sources.length
  const originals = sources.map((source, index) => <article key={source.id} data-testid="m4-source">
    <span className="source-no">{index + 1}</span>
    <div className="grow">
      <strong>{source.filename}</strong>
      <small>{sourceLabel({ ...source, ...source.locator, body: source.quote })}</small>
      {source.uploaded_at && <small>工作日 {source.business_date ?? '未明确'} · 上传日 {uploadDay.format(new Date(source.uploaded_at))}</small>}
      <p>{source.quote}</p>
    </div>
    <button className="link" onClick={event => open(source, event.currentTarget)}>核对原文<ChevronRight /></button>
  </article>)
  const panel = visible && preview?.loaded && <SourcePreview
    docked inline={!!reader} session={session} {...preview.loaded} onInvalid={onInvalid} onClose={() => setPreview(null)} />
  return <div className="answer-view" data-state={result?.status}>
    {result && <div className="answer-title" data-testid="m4-done">
      <strong className={'state-' + result.status}>
        {result.status === 'clarify' && !clarification ? '选择已结束' : states[result.status]}
      </strong>
      {result.message && result.message !== clarification?.question && <div className="answer-message markdown"><Markdown text={result.message} /></div>}
      {result.trace_id && result.route !== 'quick' &&
        <TraceUsage session={session} traceId={result.trace_id} onInvalid={onInvalid} />}
    </div>}
    {!!warnings.length && <div className="notice answer-notes">{warnings.map((notice, index) => <span key={index}>{notice}</span>)}</div>}
    {error && <div role="alert" className="notice">{error}</div>}
    {clarification && <section className="clarify" data-testid="m4-clarification">
      <h3>{clarification.question}</h3>
      {unresolved && <small>资料范围待确认，尚未读取正文。</small>}
      {choiceNotice && <small>{choiceNotice}</small>}
      <div className="actions">{clarification.options.map(option =>
        <button className="secondary" key={option.id} disabled={!onChoice}
          onClick={() => onChoice?.(option.id)}>{option.label}</button>)}</div>
    </section>}
    {!!evidence.length && <section className="claims" aria-label="已核验结论">
      {evidence.map(claim => <div className="claim markdown" key={claim.id} data-testid="m4-claim">
        <Markdown text={claim.text} />
        {claim.source_ids.slice(0, claim.source_ids.length > 4 && !expanded.includes(claim.id) ? 3 : undefined).map(id => {
          const { source, number } = byId.get(id)!
          return <button key={id} className="citation" title={source.filename + ' · ' + source.quote}
            aria-label={'引用 ' + number + '，打开 ' + source.filename} onClick={event => open(source, event.currentTarget)}>{number}</button>
        })}
        {claim.source_ids.length > 4 && <button className="citation more-citations"
          aria-expanded={expanded.includes(claim.id)} onClick={() => setExpanded(ids => ids.includes(claim.id)
            ? ids.filter(id => id !== claim.id) : [...ids, claim.id])}>
          {expanded.includes(claim.id) ? '收起' : '另 ' + (claim.source_ids.length - 3) + ' 条'}
        </button>}
      </div>)}
    </section>}
    {evidence.length !== claims.length && <small>部分结论缺少对应引文，已暂时隐藏。</small>}
    {result?.route !== 'quick' && result?.status !== 'denied' && <>
      {judged && <div className="judge-outcome" data-testid="m61-decision">
        <span>{judged.model === splashModel ? '本机 Qwen4' : judged.model === 'deepseek-flash' ? 'DeepSeek 官网' : '百炼'} · {judged.model}</span>
        {judged.action === 'catalog' ? '已按目录去重' : judged.action === 'unavailable'
          ? '判读未完成' : judged.action === 'selected' ? '已重新核对所选原话'
            : judged.candidates != null && judged.candidates > 0
              ? (judged.candidates + ' 段中选用 ' + sources.length + ' 段') : null}
      </div>}
      {context && <p className="answer-scope">{context}</p>}
      {coverage && !unresolved && <div className="answer-coverage">
        <span>命中 {coverage.matched}</span><span>已读 {coverage.read}</span><span>支持 {coverage.supported}</span>
        <span>失败 {coverage.failed}</span><span>待处理 {coverage.pending}</span>
        {!!coverage.skipped && <span>跳过 {coverage.skipped}</span>}
        {result?.operation === 'topic' && <small>基于相关节选</small>}
      </div>}
    </>}
    {!!sources.length && <section className="answer-sources" aria-label="引用原文">
      {(judged && evidence.length > 0) || (!result && sources.length > 4) ? <details>
        <summary>查看原文证据（{sources.length} 条）</summary>
        <div className="evidence-list">{originals}</div>
      </details> : <>
        <h3>原文证据 <small>{sources.length} 条</small></h3>
        {originals}
      </>}
    </section>}
    {!!result?.documents.length && <details className="answer-files" open={result.operation === 'catalog'}>
      <summary>资料清单（{result.documents.length} 份）</summary>
      {result.documents.map(doc => <div key={doc.document_id + ':' + doc.version_id}>
        <FileText /><span className="grow">{doc.filename}</span>
        {(doc.historical || result.operation === 'compare') && <small>{sourceLabel(doc)}</small>}
        {doc.uploaded_at && <small>工作日 {doc.business_date ?? '未明确'} · 上传日 {uploadDay.format(new Date(doc.uploaded_at))}</small>}
        <small>{result.operation === 'compare' && result.status === 'partial'
          ? '请核对该版引用' : read.has(doc.document_id) ? (result.operation === 'topic' ? '已核对节选' : '已读') : '未全文阅读'}</small>
        <button className="link" onClick={event => open(doc, event.currentTarget)}>打开原件</button>
      </div>)}
    </details>}
    {visible && !preview?.loaded && (reader?.target
      ? createPortal(<small className="reader-loading" role="status">正在核对原件与版本…
        <button className="link" onClick={() => { previewRequest.current?.abort(); setPreview(null) }}>取消</button>
      </small>, reader.target)
      : <small role="status">正在核对原件与版本…</small>)}
    {reader?.target && panel ? createPortal(panel, reader.target) : panel}
  </div>
}
