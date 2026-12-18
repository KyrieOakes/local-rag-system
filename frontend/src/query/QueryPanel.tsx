import RerankChoice, { type RerankMode } from '../shared/RerankChoice'
import { useEffect, useEffectEvent, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { ArrowUp, ArrowDown, ChevronDown, FileText, GitCompare, CalendarDays, LibraryBig, LoaderCircle,
  Plus, Search, SlidersHorizontal, Square, ShieldCheck, X } from 'lucide-react'
import { ApiError, errorText, type DocumentEntry, type SearchScope, type Session } from '../shared/api'
import ScopeFields, { selectedScope } from '../library/ScopeFields'
import { publicationChanged } from '../library/indexing'
import ContextPanel, { ContextButton } from './ContextPanel'
import AnswerView, { scopeText } from './AnswerView'
import ModelSelect, { modelNotice, type Models } from './Models'
import { ChatReader, useChatReader } from './ChatReader'
import VersionChoice from './VersionChoice'
import {
  ask, conversation, controlQuery, recoverTurn, type Answer, type QueryEvent, type QueryRequest, type QueryResult,
  type QueryTurn, type VersionRef,
} from './api'

interface Props {
  session: Session
  docs: DocumentEntry[]
  models: Models
  lastBatch: string
  uploadActions?: ReactNode
  restoreId?: string
  onConversation?: (id: string) => void
  onSaved?: () => void
  onAccessLost: () => void
  onRefresh: () => void
}

interface Run extends Answer {
  request: QueryRequest
  catalog: DocumentEntry[]
  modelName?: string
  started: number
  accepted?: string
  progress?: string
  result?: QueryResult
}

const initialScope: SearchScope = { date_field: 'business_date' }
const staleHistory = '资料范围已变化或选择已失效，旧问题和答案已隐藏。请重新选择资料。'

// 反馈沿用当轮的请求设置。不要把服务端返回的历史答案、时间戳或状态送回查询接口。
function savedRequest(turn: QueryTurn): QueryRequest {
  const { request_id, conversation_id, question, model_id, allow_cloud, scope, rerank_mode, review_mode } = turn
  return { request_id, conversation_id, question, answer_style: turn.answer_style, model_id: model_id ?? undefined, allow_cloud, scope, rerank_mode, review_mode }
}

const examples = [
  { icon: FileText, title: '总结文档', prompt: '请总结最近上传的文档，列出关键结论。' },
  { icon: Search, title: '查找会议决议', prompt: '最近的会议做出了哪些决议？' },
  { icon: CalendarDays, title: '回顾本周工作', prompt: '请回顾本周完成的工作和待办事项。' },
]

type PastTurn = Pick<QueryTurn, 'question' | 'request_id' | 'result'> & { seq?: number }

function append<T extends { id: string }>(array: T[], value: T) {
  return array.some(v => v.id === value.id) ? array.map(v => v.id === value.id ? value : v) : [...array, value]
}

function update(state: Run, event: QueryEvent): Run {
  switch (event.type) {
    case 'accepted': return { ...state, accepted: event.message }
    case 'progress': return { ...state, progress: event.message }
    case 'warning': return { ...state, warnings: [...state.warnings, event.message] }
    case 'source': return { ...state, sources: append(state.sources, event.source) }
    case 'claim': return { ...state, claims: append(state.claims, event.claim) }
    case 'coverage': return { ...state, coverage: event.coverage }
    case 'scope': return { ...state, scope: event.scope }
    case 'clarification': return { ...state, clarification: event.clarification }
    case 'done': return { ...state, result: event.result }
  }
}

function Elapsed({ started }: { started: number }) {
  const [seconds, setSeconds] = useState(0)
  useEffect(() => {
    const tick = window.setInterval(() => setSeconds(Math.floor((performance.now() - started) / 1000)), 500)
    return () => clearInterval(tick)
  }, [started])
  return <small>已等待 {seconds} 秒</small>
}

export default function QueryPanel({ session, docs, models, lastBatch, uploadActions, restoreId, onConversation, onSaved, onAccessLost, onRefresh }: Props) {
  const [conversationId] = useState<string>(() => restoreId || crypto.randomUUID())
  const reader = useChatReader()
  const [menu, setMenu] = useState<'upload' | 'advanced' | 'scope' | 'context' | null>(null)
  const expanded = menu === 'scope'
  const [below, setBelow] = useState(false)
  const firstTop = useRef<number | null>(null)
  const composer = useRef<HTMLFormElement>(null)
  const followScroll = useRef(true)
  const prependAt = useRef<number | null>(null)
  const [history, setHistory] = useState<{ prior: PastTurn[]; hasMore: boolean; catalog: DocumentEntry[] }>()
  const [restoring, setRestoring] = useState(false)
  const [recoverId, setRecoverId] = useState('')
  const [clearNext, setClearNext] = useState(false)
  const [selective, setSelective] = useState(false)
  const [compare, setCompare] = useState(false)
  const [question, setQuestion] = useState('')
  const [filters, setFilters] = useState(initialScope)
  const [rerank, setRerank] = useState<RerankMode>('off')
  const [pending, setPending] = useState(false)
  const [run, setRun] = useState<Run | null>(null)
  const [notice, setNotice] = useState('')
  const input = useRef<HTMLTextAreaElement>(null)
  const request = useRef<AbortController | null>(null)
  useEffect(() => () => request.current?.abort(), [])
  const scope = selectedScope(filters)
  const summary = scopeText(scope)
  const batchChanged = !!scope.batch_id && scope.batch_id !== lastBatch
  const missing = scope.document_ids?.some(id => !docs.some(doc =>
    doc.document_id === id && doc.active_version_id && doc.active_build_id))
  const busy = pending || restoring
  const canSubmit = !!question.trim() && !busy && !models.blocked && !recoverId && !missing && !batchChanged && !compare
  const selectedId = scope.document_ids?.length === 1 ? scope.document_ids[0] : null
  const selectedDoc = selectedId
    ? docs.find(doc => doc.document_id === selectedId) : docs.length === 1 ? docs[0] : null

  function discardChoice() {
    if (run?.result?.clarification) stop()
  }

  function edit(text: string) {
    discardChoice()
    setQuestion(text)
    setRerank('off')
    if (!recoverId) setNotice('')
  }

  function changeScope(next: SearchScope) {
    if (run || history || recoverId) stop()
    setMenu('scope')
    setCompare(false)
    setNotice('')
    setFilters(next)
    setRerank('off')
  }

  function stop(keepVerified = false) {
    request.current?.abort()
    request.current = null
    setPending(false)
    setRestoring(false)
    setHistory(undefined)
    setRecoverId('')
    setMenu(null)
    setCompare(false)
    const retained = keepVerified && run && run.sources.length ? { ...run, clarification: null } : null
    setRun(retained)
    setRerank('off')
  }

  function fail(error: unknown, submitted?: string) {
    stop()
    if (error instanceof ApiError && [401, 403].includes(error.status)) {
      onAccessLost()
      return
    }
    if (submitted && !(error instanceof ApiError && [404, 409].includes(error.status))) {
      setQuestion(submitted)
    }
    if (error instanceof ApiError && error.code === 'conflicting_scope') {
      setMenu('scope')
      setNotice('问题与已选范围不一致。请核对日期依据、起止日期、项目和资料类型，修改问题或筛选条件后再提问。')
      return
    }
    if (error instanceof ApiError && error.code === 'scope_changed') {
      setQuestion('')
      setFilters(initialScope)
      setClearNext(true)
    }
    setNotice(errorText(error))
    if (error instanceof ApiError && [404, 409].includes(error.status)) onRefresh()
  }

  async function restore(id: string, requestId?: string, recheck = false) {
    stop()
    const controller = new AbortController()
    request.current = controller
    setNotice('')
    setRestoring(true)
    if (!requestId && !recheck) {
      setQuestion('')
      setMenu(null)
      setFilters(initialScope)
      setClearNext(false)
      setSelective(false)
    }
    try {
      // 断线时仅取已保存的请求，不自动重发问题、精排或模型调用。
      const { turns, hasMore } = requestId
        ? { turns: [await recoverTurn(session, id, requestId, controller.signal)], hasMore: false }
        : await conversation(session, id, controller.signal)
      if (controller.signal.aborted) return
      let activeIndex = turns.length - 1
      if (!requestId && turns.at(-1)?.status === 'interrupted') {
        // 服务端只为尚未消费且仍有效的选项保留卡片。用户重新点选前不发送任何请求。
        const pendingChoice = turns.findIndex(t => t.result?.clarification)
        if (pendingChoice >= 0) {
          activeIndex = pendingChoice
          setNotice('上次提交已中断。已恢复可用的选项，请重新选择。')
        }
      }
      const turn = turns[activeIndex]
      if (turn && activeIndex > 0 && turn.status !== 'scope_changed') {
        setHistory({ prior: turns.slice(0, activeIndex), hasMore, catalog: docs })
      }
      if (!turn?.result) {
        if (turn?.status === 'running') {
          setRecoverId(turn.request_id)
          setNotice('完成后会自动显示回答。也可以稍后从历史记录查看。')
        } else if (turn?.status === 'interrupted' || turn?.status === 'cancelled') {
          setNotice('本次回答已中断，没有可恢复的结果。如需继续，请重新提问。')
        } else {
          setQuestion('')
          setClearNext(true)
          setNotice(staleHistory)
        }
        return
      }
      if (!recheck && !requestId) {
        setQuestion('')
        setSelective(turn.review_mode === 'selective')
        if (turn.model_id && models.registry?.models.some(model => model.id === turn.model_id && model.configured)) {
          models.choose(turn.model_id)
        }
      }
      const modelName = models.registry?.models.find(model => model.id === turn.model_id)?.display_name
      setRun({ request: savedRequest(turn), result: turn.result, catalog: docs, modelName,
        started: performance.now(), claims: [], sources: [], warnings: [] })
      onConversation?.(id)
      if (requestId && !recheck) onSaved?.()
      setClearNext(false)
    } catch (err) {
      if (controller.signal.aborted) return
      fail(err)
      if (requestId && (err instanceof TypeError || (err instanceof ApiError && err.retryable))) setRecoverId(requestId)
      else if (err instanceof ApiError && [404, 409].includes(err.status)) {
        setQuestion('')
        setClearNext(true)
        setNotice(staleHistory)
      }
    } finally {
      if (!controller.signal.aborted) setRestoring(false)
    }
  }

  async function earlier() {
    if (busy || !history?.hasMore || !history.prior[0]?.seq) return
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    setRestoring(true)
    try {
      const { turns, hasMore } = await conversation(session, conversationId, controller.signal, history.prior[0].seq)
      if (controller.signal.aborted) return
      const scroll = reader.scroller.current
      if (scroll) prependAt.current = scroll.scrollHeight - scroll.scrollTop
      setHistory({ ...history, prior: [...turns, ...history.prior], hasMore })
    } catch (err) {
      if (!controller.signal.aborted) fail(err)
    } finally {
      if (!controller.signal.aborted) setRestoring(false)
    }
  }

  // 页面切回前台时重新核对授权。核验完成前先撤下旧证据和原件。
  const recheck = useEffectEvent(() => {
    if (busy) return
    if (history || run?.result) void restore(conversationId, history ? undefined : run?.request.request_id, true)
    else if (compare || run) stop()
  })
  useEffect(() => {
    window.addEventListener('focus', recheck)
    return () => window.removeEventListener('focus', recheck)
  }, [])

  // 侧栏切换会创建新面板，只在进入该会话时读取一次快照。
  useEffect(() => { if (restoreId) void restore(restoreId) }, [restoreId])

  // 后台只查询已存进度，不能重发提问。离开会话后即停止轮询。
  useEffect(() => {
    if (!recoverId || restoring) return
    const controller = new AbortController()
    let timer: number
    async function poll() {
      try {
        const turn = await recoverTurn(session, conversationId, recoverId, controller.signal)
        if (controller.signal.aborted) return
        if (turn.status !== 'running') {
          void restore(conversationId, recoverId)
          return
        }
      } catch (err) {
        if (controller.signal.aborted) return
        if (err instanceof ApiError && [401, 403, 404, 409].includes(err.status)) {
          fail(err)
          return
        }
      }
      timer = window.setTimeout(poll, 4000)
    }
    timer = window.setTimeout(poll, 3000)
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [recoverId, restoring, conversationId, session])

  async function send(query: QueryRequest) {
    if (busy) return
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    if (!run && !history && composer.current) firstTop.current = composer.current.getBoundingClientRect().top
    if (run?.result) {
      const past = { request_id: run.request.request_id, question: run.request.question, result: run.result }
      setHistory({ prior: [...(history?.prior ?? []), past], hasMore: !!history?.hasMore, catalog: docs })
    }
    followScroll.current = true
    setQuestion('')
    setRecoverId('')
    setCompare(false)
    setNotice('')
    setPending(true)
    setRerank('off')
    setMenu(null)
    const modelName = models.registry?.models.find(model => model.id === query.model_id)?.display_name
    setRun({ request: query, catalog: docs, modelName, started: performance.now(), claims: [], sources: [], warnings: [] })
    onConversation?.(conversationId)
    try {
      await ask(session, query, controller.signal, event => {
        if (controller.signal.aborted) return
        if (event.type === 'done') { setClearNext(false); onSaved?.() }
        setRun(prev => prev && prev.request.request_id === query.request_id ? update(prev, event) : prev)
      })
    } catch (err) {
      if (controller.signal.aborted) return
      if (err instanceof TypeError || (err instanceof ApiError && err.code === 'stream_interrupted')) {
        void restore(conversationId, query.request_id)
      } else fail(err, query.question)
    } finally {
      if (!controller.signal.aborted) setPending(false)
    }
  }

  async function control(id: string, action: 'background' | 'cancel') {
    const current = request.current
    if (!current) return
    try {
      await controlQuery(session, conversationId, id, action, current.signal)
      if (current.signal.aborted) return
      stop()
      if (action === 'background') {
        request.current = new AbortController()
        setRecoverId(id)
        setNotice('完成后会自动显示回答。也可以切换会话，稍后从历史记录查看。')
      } else setNotice('已停止本次整理。')
      onSaved?.()
    } catch (err) {
      if (current.signal.aborted) return
      if (err instanceof ApiError && [404, 409].includes(err.status)) void restore(conversationId, id)
      else if (err instanceof ApiError && [401, 403].includes(err.status)) fail(err)
      else setNotice('未能更改任务状态，请稍后重试。')
    }
  }

  function submit(refs?: VersionRef[]) {
    if (busy || models.blocked || (!refs && !canSubmit)) return
    const fallback = refs?.length === 2 ? '请比较这两个版本的差异。' : '请概述这个版本的内容。'
    if (refs) {
      setFilters(initialScope)
    }
    void send({
      question: question.trim() || fallback, conversation_id: conversationId,
      scope: refs ? { clear: true, version_refs: refs } : clearNext ? { ...scope, clear: true } : scope,
      model_id: models.id, allow_cloud: true, answer_style: 'natural', review_mode: selective ? 'selective' : undefined,
      rerank_mode: rerank === 'off' ? undefined : rerank,
      request_id: crypto.randomUUID(),
    })
  }

  function resume(option_id: string) {
    const card = run?.result?.clarification
    if (!run || !card || busy || models.loading || staleChoice) return
    void send({
      ...run.request, request_id: crypto.randomUUID(),
      feedback: { id: card.id, revision: card.revision, option_id },
    })
  }

  const active = run?.result ?? run
  const expired = (!!run && publicationChanged(
    run.catalog, docs, run.result?.sources ?? run.sources, run.result?.documents ?? [],
  )) || !!history?.prior.some(turn => turn.result &&
    publicationChanged(history.catalog, docs, turn.result.sources, turn.result.documents))
  const staleVersion = compare && (!selectedDoc?.active_build_id || !selectedDoc.active_version_id)
  const staleChoice = !!run?.result?.clarification && (batchChanged || !!missing ||
    run.request.model_id !== models.id || run.modelName !== (models.id ? models.model?.display_name : undefined))
  useLayoutEffect(() => {
    if (!expired && !staleChoice && !staleVersion) return
    if (staleChoice && !expired && run) setQuestion(run.request.question)
    stop()
    setNotice(expired || staleVersion ? '资料版本已变化，请核对范围后重新提问。' : '模型或资料范围已变化，请重新提问。')
  }, [expired, staleChoice, staleVersion])

  const chatting = !!(run || history || restoring || recoverId)
  function toBottom() {
    const el = reader.scroller.current
    if (el) el.scrollTop = el.scrollHeight
    followScroll.current = true
    setBelow(false)
  }
  useLayoutEffect(() => {
    const field = input.current
    if (!field) return
    field.style.height = 'auto'
    field.style.height = field.scrollHeight + 'px'
  }, [question, reader.selected])
  useLayoutEffect(() => {
    const el = composer.current
    if (el && firstTop.current != null) {
      const y = firstTop.current - el.getBoundingClientRect().top
      firstTop.current = null
      if (!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) {
        el.animate?.([{ transform: 'translateY(' + y + 'px)' }, { transform: 'translateY(0)' }],
          { duration: 220, easing: 'ease-out' })
      }
    }
    const scroll = reader.scroller.current
    if (scroll && prependAt.current != null) {
      scroll.scrollTop = scroll.scrollHeight - prependAt.current
      prependAt.current = null
    } else if (followScroll.current && !reader.selected) toBottom()
  }, [run, chatting, notice, history])

  useLayoutEffect(() => {
    const panel = composer.current?.querySelector<HTMLElement>('.composer-menu:not([hidden])')
    if (!panel) return
    // 以按钮所在的实际高度为准，避免范围菜单遮住顶部的账号选择。
    const fit = () => panel.style.setProperty('--room', Math.max(160, panel.getBoundingClientRect().bottom - 68) + 'px')
    fit()
    window.addEventListener('resize', fit)
    return () => window.removeEventListener('resize', fit)
  }, [menu, chatting, summary, notice, question])

  useEffect(() => {
    function dismiss(event: PointerEvent) {
      if (event.target instanceof Element && !event.target.closest('.composer-controls, .composer-menu')) setMenu(null)
    }
    function escape(event: KeyboardEvent) {
      if (event.key !== 'Escape' || document.querySelector('dialog[open]')) return
      if (menu) setMenu(null)
      else if (compare) setCompare(false)
      else reader.select('')
    }
    document.addEventListener('pointerdown', dismiss)
    document.addEventListener('keydown', escape)
    return () => {
      document.removeEventListener('pointerdown', dismiss)
      document.removeEventListener('keydown', escape)
    }
  }, [menu, compare, reader.select])

  function compareVersions() {
    if (!selectedDoc?.active_version_id || !selectedDoc.active_build_id || missing) {
      setNotice('请在「限定资料」中选择一份已发布资料，再点击版本比较。')
      return
    }
    stop()
    setNotice('')
    setCompare(true)
  }
  const scopeName = summary ? '已限定范围' : chatting && !clearNext ? '会话范围' : '全部资料'
  const alert = notice && !recoverId && <div className="notice" role="alert">{notice}</div>
  const background = recoverId && <section className="background-answer">
    <LoaderCircle className="spin" />
    <div><strong>正在后台整理</strong><p role="status">{notice}</p></div>
    <div className="actions">
      <button type="button" className="secondary" onClick={() => void restore(conversationId, recoverId)}>恢复回答</button>
      <button type="button" className="link" onClick={() => void control(recoverId, 'cancel')}>停止整理</button>
    </div>
  </section>
  const composerBox = <form className="chat-form" ref={composer} autoComplete="off"
    onSubmit={event => { event.preventDefault(); submit() }}>
    {compare && selectedDoc && <div className="comparison">
      <button type="button" className="icon" aria-label="退出版本比较" onClick={() => setCompare(false)}><X /></button>
      <VersionChoice key={selectedDoc.document_id + ':' + selectedDoc.active_build_id}
        session={session} documentId={selectedDoc.document_id} onChoose={submit} onInvalid={fail} />
    </div>}
    {missing && <p className="notice">所选资料已失效，请重新选择或清除条件。</p>}
    {batchChanged && <p className="notice">最近上传的批次已改变，请清除条件后重新选择批次。</p>}
    {!expanded && alert}
    <div className="composer">
      {(summary || clearNext || rerank !== 'off' || selective) && <div className="scope-summary">
        {summary || (clearNext && '下次提问不沿用之前的资料范围')}
        {rerank !== 'off' && <span>{rerank === 'cloud' ? '云端精排' : '本地精排'}</span>}
        {selective && <span>选择性复核</span>}
      </div>}
      <textarea ref={input} aria-label="问题" data-testid="m4-question" rows={1} maxLength={2048}
        value={question} placeholder={chatting ? '继续追问…' : '向知识库提问，或上传文档…'} readOnly={busy || !!recoverId}
        onChange={e => edit(e.target.value)}
        onKeyDown={e => {
          if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault()
            e.currentTarget.form?.requestSubmit()
          }
        }} />
      <div className="composer-controls">
        <button type="button" className="upload-toggle icon" title="上传文件或文件夹" aria-label="上传文件或文件夹"
          aria-expanded={menu === 'upload'} onClick={() => setMenu(menu === 'upload' ? null : 'upload')}><Plus /></button>
        <button type="button" className="filter-toggle" aria-expanded={expanded} aria-label={summary ? '已限定范围' : '限定范围'}
          title="资料范围与版本比较" disabled={busy} onClick={() => { setCompare(false); setMenu(expanded ? null : 'scope') }}>
          <LibraryBig /><span>{scopeName}</span><ChevronDown />
        </button>
        <div className="grow" />
        <div className="model-switch" title={models.model?.display_name || '回答模型'} onFocus={() => setMenu(null)}>
          <span>{models.model?.display_name || (models.loading ? '正在读取配置' : '回答模型')}</span><ChevronDown />
          <ModelSelect models={models} disabled={busy} onChange={discardChoice} />
        </div>
        <ContextButton stats={run?.result?.window} disabled={busy || !!recoverId}
          open={menu === 'context'} toggle={() => setMenu(menu === 'context' ? null : 'context')} />
        <button type="button" className="settings-toggle icon" aria-label="高级设置" title="高级设置"
          aria-expanded={menu === 'advanced'} disabled={busy}
          onClick={() => setMenu(menu === 'advanced' ? null : 'advanced')}><SlidersHorizontal /></button>
        {pending ? <button key="cancel" type="button" className="send" data-testid="m4-cancel" aria-label="取消"
          onClick={event => {
            event.preventDefault()
            stop(true)
            setNotice(run?.sources.length ? '已取消本次提问，仅保留此前核验的内容。' : '已取消本次提问。')
          }}><Square />取消</button> :
          <button key="submit" type="submit" className="send" data-testid="m4-submit" aria-label="提问"
            title="发送 · Enter" disabled={!canSubmit}><ArrowUp /></button>}
      </div>
      {menu === 'context' && !busy && <ContextPanel session={session} conversationId={conversationId}
        result={run?.result} limits={models.registry?.windows?.[models.id ?? '']} />}
      {menu === 'upload' && <div className="composer-menu upload-menu" onClick={() => setMenu(null)}>{uploadActions}</div>}
      <div className="composer-menu advanced" hidden={menu !== 'advanced'}>
        <h3>高级设置</h3>
        <RerankChoice mode={rerank} disabled={busy || !question.trim()} onChange={mode => {
          discardChoice()
          setRerank(mode)
        }} />
        {!question.trim() && <small>输入问题后可设置本次精排。</small>}
        <label><input type="checkbox" checked={selective} disabled={busy}
          onChange={e => { discardChoice(); setSelective(e.target.checked) }} />选择性复核</label>
        <small>需要复核时会额外调用所选回答模型。</small>
      </div>
      {expanded && <div className="composer-menu scope-options search-page">
        <div className="actions"><h3 className="grow">资料范围</h3>
          <button type="button" className="link" onClick={() => {
            changeScope(initialScope)
            setClearNext(true)
          }}>清除条件</button>
          <button type="button" className="icon" aria-label="关闭资料范围" onClick={() => setMenu(null)}><X /></button>
        </div>
        {alert}
        <ScopeFields filters={filters} docs={docs} lastBatch={lastBatch} update={change => changeScope({ ...filters, ...change })} />
        <div className="actions">
          <button type="button" className="link" onClick={compareVersions}><GitCompare />版本比较</button>
          <div className="grow" />
          <button type="button" className="secondary" onClick={() => { setMenu(null); input.current?.focus() }}>完成</button>
        </div>
      </div>}
    </div>
  </form>

  return <section className={'query-panel' + (chatting ? ' chatting' : '')} aria-label="知识库问答">
    <ChatReader.Provider value={reader}>
      <div className="chat-column">
        {chatting && <div className="chat-scroll" ref={reader.scroller} onScroll={e => {
          const el = e.currentTarget
          const away = el.scrollHeight - el.scrollTop - el.clientHeight > 60
          followScroll.current = !away
          setBelow(away)
        }}>
          <div className="thread">
            {history && !expired && <section aria-label="之前的提问">
              {history.hasMore && <button className="link" disabled={busy} onClick={() => void earlier()}>更早的提问</button>}
              {history.prior.map(turn => turn.result ? <article key={turn.request_id} className="past-turn">
                <div className="asked-question"><h3>{turn.question}</h3></div>
                <AnswerView session={session} catalog={docs} answer={{ ...turn.result, clarification: null }} result={turn.result} onInvalid={fail} />
              </article> : <p key={turn.request_id} className="notice">该轮已失效，无法查看。</p>)}
            </section>}
            {background}
            {restoring && <p role="status">正在核对会话与资料权限…</p>}
            {run && active && !expired && !staleChoice && <div className="asked" key={run.request.request_id}>
              <div className="asked-question"><h3>{run.request.question}</h3></div>
              {pending && <div role="status" className="query-progress">
                <LoaderCircle className="spin" />
                {run.accepted && <span hidden={!!run.progress} data-testid="m4-accepted">{run.accepted}</span>}
                {run.progress && <span data-testid="m4-progress">{run.progress}</span>}
                {!run.accepted && !run.progress && <span>正在发送</span>}
                {!!run.sources.length && <span>已核验 {run.sources.length} 条原文</span>}
                {run.accepted && run.request.answer_style === 'natural' && <button type="button" className="link"
                  onClick={() => void control(run.request.request_id, 'background')}>转到后台</button>}
                <Elapsed started={run.started} />
                {run.coverage && run.coverage.matched > 1 && <div className="read-progress">
                  <span>已核对 {run.coverage.read}/{run.coverage.matched} 份</span>
                  <progress aria-label="资料阅读进度" value={run.coverage.read} max={run.coverage.matched} />
                </div>}
              </div>}
              <AnswerView session={session} catalog={docs} answer={active} result={run.result} onInvalid={fail}
                onChoice={busy || models.loading ? undefined : resume}
                choiceNotice={run.request.rerank_mode === 'cloud'
                  ? '选择后沿用原问题、资料范围和硅基流动精排设置。' : '选择后沿用原问题和资料范围。'} />
              {!busy && <button className="link follow" onClick={() => {
                setFilters(initialScope)
                input.current?.focus()
              }}>继续追问</button>}
            </div>}
          </div>
        </div>}
        <div className="chat-bottom">
          {chatting && below && <button className="icon scroll-latest" aria-label="回到最新回答" onClick={toBottom}><ArrowDown /></button>}
          {!chatting && !compare && <div className="welcome">
            <img src="/mark.svg" alt="" />
            <h1>你好，今天想了解什么？</h1>
          </div>}
          {composerBox}
          {!chatting && !compare && <div className="example-questions">{examples.map(({ icon: Icon, title, prompt }) =>
            <button key={title} type="button" title={prompt} onClick={() => { edit(prompt); input.current?.focus() }}>
              <Icon />{title}
            </button>)}</div>}
        </div>
        <p className="model-hint" data-testid="m61-model"><ShieldCheck />本机存储与向量化 · {modelNotice(models)}</p>
      </div>
      <div className={'reader-slot' + (reader.selected ? ' open' : '')} ref={reader.setTarget} />
    </ChatReader.Provider>
  </section>
}
