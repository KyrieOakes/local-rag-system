import { useEffect, useEffectEvent, useState } from 'react'
import { MessageSquare, RefreshCw } from 'lucide-react'
import { ApiError, type Session } from '../shared/api'
import { conversationPageSize, conversations, type Conversation } from './api'

const day = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' })
function group(updated: string) {
  const time = Date.parse(updated)
  if (!Number.isFinite(time)) return '更早'
  const ago = (Date.parse(day.format(Date.now())) - Date.parse(day.format(time))) / 86400000
  return ago <= 0 ? '今天' : ago === 1 ? '昨天' : ago < 7 ? '过去 7 天' : ago < 30 ? '过去 30 天' : '更早'
}

export default function ConversationList({ session, onSelect, onInvalid, current, revision }: {
  session: Session
  onSelect: (id: string) => void
  onInvalid: () => void
  current?: string
  revision: number
}) {
  const [items, setItems] = useState<Conversation[]>()
  const [offset, setOffset] = useState(0)
  const [refresh, reload] = useState(0)
  const [failed, setFailed] = useState(false)
  const invalid = useEffectEvent(onInvalid)
  function reset() {
    setItems(undefined)
    setOffset(0)
    reload(n => n + 1)
  }
  useEffect(() => {
    window.addEventListener('focus', reset)
    return () => window.removeEventListener('focus', reset)
  }, [])
  useEffect(() => {
    const controller = new AbortController()
    setFailed(false)
    conversations(session, controller.signal, offset).then(rows => {
      if (!controller.signal.aborted) setItems(rows)
    }).catch(err => {
      if (controller.signal.aborted) return
      setItems(undefined)
      if (err instanceof ApiError && [401, 403].includes(err.status)) invalid()
      else setFailed(true)
    })
    return () => controller.abort()
  }, [session, offset, revision, refresh])
  function move(step: number) {
    setItems(undefined)
    setOffset(offset + step * conversationPageSize)
  }
  const groups = new Map<string, Conversation[]>()
  for (const item of items ?? []) {
    const name = group(item.updated_at)
    const entries = groups.get(name) ?? []
    entries.push(item)
    groups.set(name, entries)
  }
  return <section className="history">
    <div className="history-title">历史对话
      <button className="icon" title="刷新历史对话" aria-label="刷新历史对话" onClick={reset}><RefreshCw /></button>
    </div>
    <div className="history-scroll" aria-label="会话列表">
      {failed ? <button className="link" onClick={reset}>读取失败，重新加载</button> :
        !items ? <small role="status">正在读取会话…</small> :
          !items.length && <small>{offset ? '没有更早的会话' : '暂无历史对话'}</small>}
      {offset > 0 && <button className="link" onClick={() => move(-1)}>更新的会话</button>}
      {Array.from(groups, ([name, entries]) => <div key={name}>
        <h3>{name}</h3>
        {entries.map(item => <button key={item.conversation_id} className="history-entry"
          aria-current={item.conversation_id === current ? 'page' : undefined}
          title={item.title + ' · ' + item.turn_count + ' 轮'} onClick={() => onSelect(item.conversation_id)}>
          <MessageSquare /><span>{item.title || '会话 ' + item.conversation_id.slice(0, 8)}</span>
          <small>{item.turn_count} 轮</small>
        </button>)}
      </div>)}
      {items?.length === conversationPageSize && <button className="link" onClick={() => move(1)}>更早的会话</button>}
    </div>
  </section>
}
