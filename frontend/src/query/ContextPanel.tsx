import { useEffect, useRef, useState } from 'react'
import { errorText, type Session } from '../shared/api'
import { conversationContext, type ContextView, type QueryResult, type WindowStats } from './api'

const tokens = (value: number) => value.toLocaleString('zh-CN')
const size = (value: number) => value % 1024 === 0 ? value / 1024 + 'K' : tokens(value)

export function ContextButton({ stats, open, toggle, disabled }: {
  stats?: WindowStats; open: boolean; toggle: () => void; disabled: boolean
}) {
  const peak = stats?.peak_tokens
  const percent = stats && peak != null && !stats.missing ? Math.round(peak * 100 / stats.target) : null
  return <button type="button" className="context-toggle" aria-label="上下文" aria-expanded={open}
    title={percent == null ? '上下文管理' : '上轮单次峰值占日常目标的 ' + percent + '%'}
    disabled={disabled} onClick={toggle}>
    <svg width="18" height="18" viewBox="0 0 20 20" aria-hidden="true" fill="none" strokeWidth="2.6">
      <circle cx="10" cy="10" r="7.5" stroke="currentColor" opacity=".24" />
      <circle cx="10" cy="10" r="7.5" stroke={percent && percent >= 95 ? '#b64839' : percent && percent >= 75 ? '#a76110' : 'currentColor'} pathLength="100" transform="rotate(-90 10 10)"
        strokeDasharray={Math.min(100, percent ?? 0) + ' 100'} />
    </svg>
    {percent == null ? '上下文' : percent + '%'}
  </button>
}

export default function ContextPanel({ session, conversationId, result, limits }: {
  session: Session; conversationId: string; result?: QueryResult | null
  limits?: { limit: number; target: number }
}) {
  const [view, setView] = useState<ContextView>()
  const [problem, setProblem] = useState('')
  const [saving, setSaving] = useState(false)
  const active = useRef<AbortController | null>(null)
  const stats = result?.window
  const requestId = result?.request_id
  useEffect(() => {
    const controller = new AbortController()
    active.current = controller
    setView(undefined)
    setProblem('')
    setSaving(false)
    if (requestId) {
      conversationContext(session, conversationId, controller.signal)
        .then(data => { if (!controller.signal.aborted) setView(data) })
        .catch(error => { if (!controller.signal.aborted) setProblem(errorText(error)) })
    }
    return () => controller.abort()
  }, [session, conversationId, requestId])

  async function compress() {
    const signal = active.current?.signal
    if (!signal || !view?.request_id || saving) return
    setSaving(true)
    try {
      const data = await conversationContext(session, conversationId, signal, view.request_id)
      if (!signal.aborted) setView(data)
    } catch (error) {
      if (!signal.aborted) {
        setView(undefined)
        setProblem(errorText(error))
      }
    } finally {
      if (!signal.aborted) setSaving(false)
    }
  }

  const count = view?.items.length ?? 0
  const done = !!count && count === view?.compressed
  return <section className="composer-menu context-menu" aria-label="上下文管理">
    <div className="context-line"><strong>上下文</strong>
      {limits && <span>日常 {size(limits.target)} · 上限 {size(limits.limit)}</span>}
    </div>
    {stats && stats.calls > 0 && <div className="context-peak">
      <div className="context-line">上轮单次峰值
        <b>{stats.peak_tokens == null || stats.missing ? '用量不完整' :
          tokens(stats.peak_tokens) + ' / ' + size(stats.target) + ' Token'}</b>
      </div>
      <p>{stats.calls} 次调用，最多预留约 {tokens(stats.peak_reserved)} Token，含输出和余量。</p>
    </div>}
    <div className="context-line"><strong>近期对话</strong>
      {!!count && view && <span>{count} / {view.turn_limit} 轮 · 约 {tokens(view.tokens)} Token</span>}
    </div>
    {problem ? <p role="alert">{problem}</p> : requestId && !view ? <p>正在核对近期对话…</p> :
      !count ? <p>暂无可继承的对话。最多保留最近 4 轮，过长时自动压缩。</p> :
        <ol>{view?.items.map((item, i) => <li key={i}>
          <div>{item.question}</div>
          {item.titles?.length && <small>{item.titles.join(' · ')}</small>}
          {item.answer && <small>{item.answer}</small>}
        </li>)}</ol>}
    <p>切换模型后，所选模型会接收近期线索。压缩后保留简短提问和资料标题，仍可查看完整记录。</p>
    {!!count && <div className="context-line"><span>已压缩 {view?.compressed} 轮</span>
      <button type="button" className="secondary" disabled={saving || done}
        onClick={() => void compress()}>{saving ? '压缩中…' : done ? '已压缩' : '立即压缩'}</button>
    </div>}
  </section>
}
