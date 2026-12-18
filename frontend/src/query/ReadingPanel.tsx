import { useEffect, useEffectEvent, useLayoutEffect, useRef, useState } from 'react'
import { RefreshCw } from 'lucide-react'
import { ApiError, errorText, type DocumentEntry, type Session } from '../shared/api'
import { isProcessing, publicationChanged, statusLabels } from '../library/indexing'
import { TraceUsage } from '../Usage'
import AnswerView from './AnswerView'
import ModelSelect, { modelNotice, type Models } from './Models'
import {
  createReading, reading, readingList, readingPageSize, retryReading, watchReading, type ReadingList, type ReadingTask,
} from './api'

const taskStatus = {
  queued: '排队中', running: '正在总结', completed: '已完成', partial: '部分完成',
  cancelled: '已取消总结', scope_changed: '资料范围已变化', failed: '总结失败',
}
const itemStatus = { pending: '待处理', read: '已读', failed: '失败', skipped: '跳过', cancelled: '已停止' }
const running = (task: ReadingTask) => task.status === 'queued' || task.status === 'running'

// 仅保存本机的任务编号索引，按身份和空间隔离。每次查看都重新向后端取回当前授权快照。
export function useTaskList(session: Session) {
  const key = 'myrag.reading.' + session.user_id + '.' + session.space_id
  const [ids, setIds] = useState<string[]>(() => {
    try {
      const values: unknown = JSON.parse(window.localStorage.getItem(key) || '[]')
      if (Array.isArray(values)) return values.filter(id => typeof id === 'string' && /^[\w-]{1,100}$/.test(id))
    } catch { /* 禁止本地存储时仍可在当前页面浏览。 */ }
    return []
  })
  const [selected, select] = useState(ids[0] ?? '')
  const [revision, refresh] = useState(0)
  function remember(task: Pick<ReadingTask, 'task_id'>) {
    const next = [task.task_id, ...ids.filter(id => task.task_id !== id)]
    try { window.localStorage.setItem(key, JSON.stringify(next)) } catch { /* 仅当前会话可恢复 */ }
    setIds(next)
    select(task.task_id)
    refresh(n => n + 1)
  }
  return { ids, selected, select, remember, revision }
}

interface Props {
  session: Session
  models: Models
  lastBatch: string
  tasks: ReturnType<typeof useTaskList>
  onAccessLost: () => void
  docs: DocumentEntry[]
  onOpen: (doc: DocumentEntry) => void
}

function SavedTasks({ session, tasks, onAccessLost }: Pick<Props, 'session' | 'tasks' | 'onAccessLost'>) {
  const [page, setPage] = useState<ReadingList>()
  const [offset, setOffset] = useState(0)
  const [notice, setNotice] = useState('')
  const request = useRef<AbortController | null>(null)
  useEffect(() => () => request.current?.abort(), [])
  async function load(start: number) {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    setPage(undefined)
    setNotice('正在读取任务…')
    try {
      const next = await readingList(session, start, controller.signal)
      if (controller.signal.aborted) return
      setPage(next)
      setOffset(start)
      setNotice(next.items.length ? '' : '当前空间暂无总结任务。')
    } catch (err) {
      if (controller.signal.aborted) return
      if (err instanceof ApiError && [401, 403].includes(err.status)) onAccessLost()
      else setNotice(errorText(err))
    }
  }
  return <div className="answer-files">
    <button className="link" onClick={() => void load(0)}>从服务器恢复任务</button>
    {notice && <small role="status">{notice}</small>}
    {page && <>
      {page.items.map(item => <div key={item.task_id}>
        <button className="link" onClick={() => { tasks.remember(item); setPage(undefined) }}>
          {item.task_id.slice(0, 12)} · {taskStatus[item.status]}
        </button>
        <small>{item.updated_at?.slice(0, 16).replace('T', ' ')} · 已读 {item.coverage.read} · 失败 {item.coverage.failed}</small>
      </div>)}
      {offset > 0 && <button className="link" onClick={() => void load(offset - readingPageSize)}>上一页</button>}
      {offset + readingPageSize < page.total && <button className="link" onClick={() => void load(offset + readingPageSize)}>下一页</button>}
    </>}
  </div>
}

function CurrentTask({ session, id, onAccessLost, docs, onOpen }:
  Pick<Props, 'session' | 'onAccessLost' | 'docs' | 'onOpen'> & { id: string }) {
  const [snapshot, setSnapshot] = useState<{ task: ReadingTask; catalog: DocumentEntry[] } | null>(null)
  const task = snapshot?.task
  const currentCatalog = useEffectEvent(() => docs)
  const expired = !!snapshot && publicationChanged(
    snapshot.catalog, docs, snapshot.task.result.sources, snapshot.task.result.documents,
  )
  const [notice, setNotice] = useState('')
  const [revision, refresh] = useState(0)
  const [busy, setBusy] = useState(false)
  const resumed = useRef<ReadingTask | null>(null)
  const request = useRef<AbortController | null>(null)
  const onLost = useEffectEvent(onAccessLost)
  const reviewed = task?.items.filter(i => i.needs_review && i.status === 'failed').length ?? 0
  const byId = new Map(docs.map(doc => [doc.document_id, doc]))
  const linked = new Map<number, DocumentEntry>()
  for (const item of task?.items ?? []) {
    if (item.status !== 'failed' || !item.document_id || !item.version_id) continue
    const doc = byId.get(item.document_id)
    if (doc && doc.version_id === item.version_id) linked.set(item.position, doc)
  }
  // 仅在同一批的失败项状态变化后请求原任务。换版或重名均不能合并成同一份。
  const signature = [...linked].map(([position, doc]) => position + ':' + doc.index_status).join(',')
  const previous = useRef('')
  useEffect(() => {
    if (busy) return
    if (!expired && task?.status === 'partial' && previous.current && previous.current !== signature) refresh(n => n + 1)
    previous.current = signature
  }, [signature, task?.status, expired, busy])

  function invalidate(err: unknown) {
    request.current?.abort()
    setBusy(false)
    setSnapshot(null)
    setNotice(errorText(err))
  }

  useLayoutEffect(() => {
    if (expired) invalidate(new ApiError('资料版本已变化，请刷新总结后核对。', 409, false))
  }, [expired])

  useEffect(() => {
    function recheck() {
      if (busy) return
      request.current?.abort()
      setSnapshot(null)
      refresh(n => n + 1)
    }
    window.addEventListener('focus', recheck)
    return () => window.removeEventListener('focus', recheck)
  }, [busy])

  useEffect(() => {
    const controller = new AbortController()
    request.current = controller
    const { signal } = controller
    let timer: number
    signal.addEventListener('abort', () => clearTimeout(timer), { once: true })
    let reconnect = true
    async function poll() {
      try {
        const catalog = currentCatalog()
        const next = resumed.current ?? await reading(session, id, signal)
        if (signal.aborted) return
        resumed.current = null
        setSnapshot({ task: next, catalog })
        if (!running(next)) return
        if (next.revision === undefined) {
          timer = window.setTimeout(poll, 1200)
          return
        }
        await watchReading(session, id, next.revision, signal, value => {
          if (!signal.aborted) setSnapshot({ task: value, catalog })
        })
      } catch (err) {
        if (signal.aborted) return
        if (reconnect && (err instanceof TypeError || (err instanceof ApiError &&
          (err.code === 'stream_interrupted' || err.code === 'reading_cursor')))) {
          reconnect = false
          setSnapshot(null)
          timer = window.setTimeout(poll, 1200)
          return
        }
        if (err instanceof ApiError && [401, 403].includes(err.status)) onLost()
        else invalidate(err)
      }
    }
    void poll()
    return () => {
      controller.abort()
      request.current?.abort()
    }
  }, [session, id, revision])

  async function change(operation: (signal: AbortSignal) => Promise<ReadingTask>) {
    if (busy || !task) return
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    setBusy(true)
    setNotice('')
    try {
      const next = await operation(controller.signal)
      if (!controller.signal.aborted) {
        setSnapshot({ task: next, catalog: docs })
        if (running(next)) {
          resumed.current = next
          refresh(n => n + 1)
        }
      }
    } catch (err) {
      if (!controller.signal.aborted) {
        if (err instanceof ApiError && [401, 403].includes(err.status)) onAccessLost()
        else if (err instanceof ApiError && err.status === 409) {
          setSnapshot(null)
          setNotice(errorText(err) + ' 已重新核对任务，未重复提交。')
          refresh(n => n + 1)
        } else invalidate(err)
      }
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }

  const valid = task && !expired && task.status !== 'scope_changed' && task.result.status !== 'scope_changed'
  const retryRevision = task?.retryable_count ? task.revision : undefined
  return <div className="reading-task">
    <div className="task-title">
      <strong role="status" className="grow">{task ? taskStatus[task.status] : notice ? '读取失败' : '正在核对任务…'}</strong>
      {valid && running(task) && <button className="secondary" disabled={busy}
        onClick={() => void change(signal => reading(session, id, signal, true))}>取消总结</button>}
      {valid && !running(task) && retryRevision !== undefined && <button className="secondary" disabled={busy}
        onClick={() => void change(signal => retryReading(session, id, retryRevision, signal))}>重试失败项</button>}
      <button className="icon" disabled={busy} aria-label="刷新总结" onClick={() => {
        setNotice('')
        setSnapshot(null)
        refresh(n => n + 1)
      }}><RefreshCw /></button>
    </div>
    {notice && <div className="notice" role="alert">{notice}</div>}
    {task && !valid && <div className="notice">资料范围发生变化，已停止显示旧结果。请重新选择资料。</div>}
    {valid && <>
      <details className="answer-files" open>
        <summary>本批 {task.items.length} 份 · 已读 {task.items.filter(i => i.status === 'read').length} 份 · 失败 {
          task.items.filter(i => i.status === 'failed').length} 份{reviewed > 0 && '（其中待复核 ' + reviewed + ' 份）'}</summary>
        {task.items.map(item => {
          const doc = linked.get(item.position)
          const working = doc && isProcessing(doc)
          return <div key={item.position}>
          <span>{item.position}</span><span className="grow">{item.filename}</span>
          {item.added && <small>本轮新增</small>}
          {item.retryable && <small>可重试</small>}
          {working ? <small>同版本正在重新入库</small> : item.message && <small>{item.message}</small>}
          <strong>{working ? statusLabels[doc.index_status] : item.needs_review ? '待复核' : itemStatus[item.status]}</strong>
          {doc && <button className="link" onClick={() => onOpen(doc)}>查看并处理</button>}
          {item.trace_id && <TraceUsage session={session} traceId={item.trace_id} onInvalid={onAccessLost} />}
        </div>})}
        {!!linked.size && <p className="hint">同一版本重试入库成功后，本批可继续读取。替换修正版会另建批次，请为新版本单独发起总结。</p>}
      </details>
      <AnswerView session={session} answer={task.result} result={running(task) || task.status === 'cancelled' ? undefined : task.result}
        onInvalid={err => { if ([401, 403].includes(err.status)) onAccessLost(); else invalidate(err) }} />
    </>}
  </div>
}

function RecentBatch({ session, models, lastBatch, tasks, onAccessLost }:
  Pick<Props, 'session' | 'models' | 'lastBatch' | 'tasks' | 'onAccessLost'>) {
  const [readyOnly, setReadyOnly] = useState(false)
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const request = useRef<AbortController | null>(null)
  useEffect(() => () => request.current?.abort(), [])
  async function start() {
    if (busy) return
    const controller = new AbortController()
    request.current = controller
    setBusy(true)
    setNotice('')
    try {
      const task = await createReading(session, {
        batch_id: lastBatch, model_id: models.id, allow_cloud: true, ready_only: readyOnly,
      }, controller.signal)
      if (!controller.signal.aborted) tasks.remember(task)
    } catch (err) {
      if (controller.signal.aborted) return
      if (err instanceof ApiError && [401,403].includes(err.status)) onAccessLost()
      else setNotice(errorText(err))
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }
  return <details className="batch-actions">
    <summary>总结最近一批上传</summary>
    <div className="search-checks">
      <label><input type="checkbox" checked={readyOnly} disabled={busy}
        onChange={e => setReadyOnly(e.target.checked)} />仅总结已就绪资料，跳过其余文件</label>
    </div>
    <div className="actions">
      <ModelSelect models={models} label="总结模型" disabled={busy} />
      <button className="secondary" disabled={busy || models.blocked} onClick={start}>创建总结</button>
    </div>
    <p className="model-hint">{modelNotice(models, true)}</p>
    {notice && <div className="notice" role="alert">{notice}</div>}
  </details>
}

export default function ReadingPanel({ session, models, tasks, lastBatch, onAccessLost, docs, onOpen }: Props) {
  return <section className="reading-panel">
    <div className="heading">
      <div className="grow"><h1>总结任务</h1><p>关闭页面后，后台仍会继续处理。可从当前空间找回任务。</p></div>
      {!!tasks.ids.length && <select aria-label="切换总结任务" value={tasks.selected} onChange={e => tasks.select(e.target.value)}>
        {tasks.ids.map((id, index) => <option key={id} value={id}>
          {index === 0 ? '最近任务' : '任务 ' + (tasks.ids.length - index)} · {id.slice(0, 12)}
        </option>)}
      </select>}
    </div>
    <SavedTasks session={session} tasks={tasks} onAccessLost={onAccessLost} />
    {lastBatch && <RecentBatch key={lastBatch} session={session} models={models} lastBatch={lastBatch}
      tasks={tasks} onAccessLost={onAccessLost} />}
    {tasks.selected ? <CurrentTask key={tasks.selected + ':' + tasks.revision} session={session}
      id={tasks.selected} onAccessLost={onAccessLost} docs={docs} onOpen={onOpen} /> : <p>暂无任务。上传 DOCX、PDF、图片或文本时，可选择「上传并总结」。</p>}
  </section>
}
