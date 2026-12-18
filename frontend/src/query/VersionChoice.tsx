import { useEffect, useEffectEvent, useState } from 'react'
import type { Session } from '../shared/api'
import { versions, type DocumentVersion, type VersionRef } from './api'

interface Props {
  session: Session
  documentId: string
  onChoose: (refs: VersionRef[]) => void
  onInvalid: (err: unknown) => void
}

export default function VersionChoice({ session, documentId, onChoose, onInvalid }: Props) {
  const [items, setItems] = useState<DocumentVersion[]>()
  const [first, setFirst] = useState('')
  const [second, setSecond] = useState('')
  const fail = useEffectEvent(onInvalid)
  useEffect(() => {
    const controller = new AbortController()
    versions(session, documentId, controller.signal).then(rows => {
      if (controller.signal.aborted) return
      setItems(rows)
      setFirst(rows[0]?.version_id ?? '')
      setSecond(rows[1]?.version_id ?? '')
    }).catch(err => { if (!controller.signal.aborted) fail(err) })
    return () => controller.abort()
  }, [session, documentId])

  if (!items) return <p role="status">正在核对已发布版本…</p>
  if (!items.length) return <p className="notice">当前没有可查阅的已发布版本。</p>
  const options = items.map(item => <option key={item.version_id} value={item.version_id}>
    {item.current ? '当前' : '历史'} · {item.uploaded_at.slice(0, 10)} · {item.version_id.slice(0, 12)}
  </option>)

  function choose() {
    const selected = (second ? [first, second] : [first]).map(id => items?.find(entry => entry.version_id === id))
    if (first === second || !selected.every(item => !!item)) return
    onChoose(selected.map(({ document_id, version_id, build_id }) => ({ document_id, version_id, build_id })))
  }

  return <div className="batch-actions">
    <p>{items[0].filename} · 使用输入框中的问题，仅查阅下列版本，清除其他筛选条件。</p>
    <div className="actions">
      <select aria-label="查阅版本" value={first} onChange={e => setFirst(e.target.value)}>{options}</select>
      <select aria-label="对照版本" value={second} onChange={e => setSecond(e.target.value)}>
        <option value="">只查阅第一个版本</option>{options}
      </select>
      <button type="button" className="secondary" disabled={first === second} onClick={choose}>
        {second ? '比较所选版本' : '查阅所选版本'}
      </button>
    </div>
    {first === second && <small>请选择两个不同的版本。</small>}
  </div>
}
