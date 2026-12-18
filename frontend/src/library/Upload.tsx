import { useEffect, useMemo, useRef, useState } from 'react'
import { AlertCircle, Check, CircleMinus, RefreshCw, Upload as UploadIcon, X } from 'lucide-react'
import {
  ApiError, createBatch, errorText, putFile, type Batch, type DocumentEntry,
  type Policy, type Session, type UploadItem,
} from '../shared/api'
import Dialog from '../shared/Dialog'
import FileIcon from '../shared/FileIcon'
import { inManifest, planFiles, prepareManifest, runUploads, sizeLabel, validateBatch, type Picked } from './files'
import { createReading, type ReadingTask } from '../query/api'
import ModelSelect, { modelNotice, type Models } from '../query/Models'

interface Props {
  selected: Picked[]
  replacement: DocumentEntry | null
  documents: DocumentEntry[]
  session: Session
  available: boolean
  onClose: () => void
  onComplete: () => void
  onBatch: (batchId: string) => void
  models: Models
  onTask: (task: ReadingTask) => void
  onAccessLost: () => void
}

const resultNames = {
  pending: '等待上传', received: '已接收', reused: '已复用', failed: '失败', skipped: '已跳过',
}

type Result = Pick<UploadItem, 'status' | 'message' | 'retryable'> & { relative_path?: string }

export default function Upload({ selected, replacement, documents, session, available, onClose, onComplete, onBatch, models, onTask, onAccessLost }: Props) {
  const [files, setFiles] = useState(selected)
  // 冲突判断以用户看到的版本为准。目录刷新不能悄悄改变替换目标。
  const [snapshot] = useState(replacement ? [replacement] : documents)
  const [policies, setPolicies] = useState(() => new Map<File, Policy>(replacement ? [[selected[0].file, 'replace']] : []))
  const [taskCreated, setTaskCreated] = useState(false)
  const [taskError, setTaskError] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [batchId, setBatchId] = useState('')
  const [results, setResults] = useState<Record<number, Result>>({})
  const [progress, setProgress] = useState<Record<number, number>>({})
  const request = useRef<AbortController | null>(null)
  const previous = useRef<{ manifest: string; key: string } | null>(null)
  const plan = useMemo(() => planFiles(files, snapshot), [files, snapshot])
  const manifestFiles = plan.filter(inManifest)
  const positions = new Map(manifestFiles.map((p, i) => [p, i + 1]))
  const batchError = validateBatch(manifestFiles)
  const bytes = manifestFiles.reduce((sum, p) => sum + p.file.size, 0)
  const transferred = manifestFiles.reduce((sum, p, i) => sum + p.file.size * (progress[i + 1] ?? 0), 0)
  const invalid = plan.filter(p => p.state === 'failed').length
  const empty = plan.filter(p => p.state === 'empty').length
  const readyCount = manifestFiles.length - empty
  const skipped = plan.length - manifestFiles.length - invalid
  const count = (status: Result['status']) => Object.values(results).filter(item => item.status === status).length

  useEffect(() => () => request.current?.abort(), [])
  useEffect(() => {
    if (taskCreated && !busy && !error && !invalid && !skipped && !Object.values(results).some(item => item.retryable)) onClose()
  }, [taskCreated, busy, results, error, invalid, skipped, onClose])

  function update(position: number, result: Result) {
    setResults(prev => ({ ...prev, [position]: result }))
  }

  function lostScope(error: unknown) {
    if (!(error instanceof ApiError) || ![401,403].includes(error.status)) return false
    request.current?.abort()
    onAccessLost()
    return true
  }

  async function transfer(batch: string, position: number, signal: AbortSignal) {
    if (signal.aborted) return
    const file = manifestFiles[position - 1].file
    update(position, { status: 'pending', retryable: false, message: null })
    const report = (fraction: number) => setProgress(prev => ({ ...prev, [position]: fraction }))
    report(0)
    try {
      const item = await putFile(session, batch, position, file, signal, report)
      if (!signal.aborted) update(position, item)
    } catch (err) {
      if (signal.aborted || lostScope(err)) return
      update(position, { status: 'failed', message: errorText(err), retryable: err instanceof ApiError && err.retryable })
    }
  }

  async function summarize(batch: string, signal: AbortSignal) {
    setTaskError('')
    try {
      const task = await createReading(session, {
        batch_id: batch, model_id: models.id, allow_cloud: true,
      }, signal)
      if (signal.aborted) return
      setTaskCreated(true)
      onTask(task)
    } catch (err) {
      if (!signal.aborted && !lostScope(err)) setTaskError('总结任务创建失败，上传不受影响。' + errorText(err))
    }
  }

  async function begin(retry?: number, withSummary = false) {
    if (busy || !available || !readyCount || batchError || (withSummary && models.blocked)) return
    const controller = new AbortController()
    request.current = controller
    const { signal } = controller
    setBusy(true)
    setError('')
    try {
      if (retry !== undefined) {
        await transfer(batchId, retry, signal)
      } else {
        const items = prepareManifest(plan, policies)
        const manifest = JSON.stringify(items)
        if (manifest !== previous.current?.manifest) previous.current = { manifest, key: crypto.randomUUID() }
        const batch: Batch = await createBatch(session, items, previous.current.key, signal, 'cloud')
        if (signal.aborted) return
        const byPosition = new Map(batch.items.map(item => [item.position, item]))
        if (byPosition.size !== items.length || !items.every((_, i) => byPosition.has(i + 1))) {
          throw new ApiError('无法核对批次文件位置，请关闭并刷新目录。', 0, false)
        }
        setBatchId(batch.batch_id)
        onBatch(batch.batch_id)
        setResults(Object.fromEntries(byPosition))
        const pending = batch.items.filter(item => item.status === 'pending').map(item => item.position)
        // 清单已锁定即可登记阅读任务。文件传输与任务创建互不阻塞。
        await Promise.all([
          withSummary && summarize(batch.batch_id, signal),
          runUploads(pending, position => transfer(batch.batch_id, position, signal)),
        ])
      }
      if (!signal.aborted) onComplete()
    } catch (err) {
      if (!signal.aborted && !lostScope(err)) setError(errorText(err))
    } finally {
      if (!signal.aborted) setBusy(false)
    }
  }

  function stop() {
    request.current?.abort()
    setBusy(false)
    setError('已停止传输。尚未确认的项可按原位置重试，已接收的文件会保留。')
    setResults(prev => Object.fromEntries(Object.entries(prev).map(([position, result]) =>
      [position, result.status === 'pending'
        ? { status: 'failed', message: '未确认接收', retryable: true }
        : result])))
    onComplete()
  }

  const title = busy ? '正在上传' : batchId ? '上传结果' : readyCount ? '确认上传' : '没有可上传的文件'
  return <Dialog className="upload-dialog" title={title} closeLabel="关闭上传窗口" onClose={busy ? undefined : onClose}>
    <div className="upload-context">
      <strong>{session.display_name} · {session.space_id}</strong>
      <span>原件保存在本机</span>
    </div>
    {!batchId && readyCount > 0 && <div className="upload-processing">
      <small>解析、图片文字识别（OCR）和向量化均在本机完成。</small>
      <label className="summary-model">总结模型
        <ModelSelect models={models} label="总结模型" disabled={busy} />
      </label>
      <small>{modelNotice(models, true)}</small>
    </div>}
    <div className="upload-list">
      {plan.map((candidate, index) => {
        const { path, file, existing } = candidate
        const position = positions.get(candidate)
        const result = position ? results[position] : undefined
        const finalPath = result?.relative_path || path
        const ratio = position ? progress[position] : undefined
        return <div className="upload-row" key={index}>
          <FileIcon name={path} />
          <div className="grow">
            <strong title={finalPath}>{finalPath}</strong>
            {replacement && <small title={file.name}>修正版文件 · {file.name}</small>}
            <small>{sizeLabel(file.size)}{!batchId && existing && !candidate.reason
              ? ' · 已有原件' : ''}</small>
            {result?.message && <span className="item-note">{result.message}</span>}
          </div>
          {candidate.reason && !result ? <span className={'flag ' + candidate.state}>
            {candidate.state === 'skipped' ? <CircleMinus /> : <AlertCircle />}{candidate.reason}
          </span> : result ? <>
            <span className={'flag ' + result.status}>
              {result.status === 'failed' && <AlertCircle />}
              {['received','reused'].includes(result.status) && <Check />}
              {result.status === 'pending' && ratio !== undefined
                ? ratio < 1 ? Math.floor(ratio * 100) + '%' : '等待确认'
                : resultNames[result.status]}
            </span>
            {position && result.retryable && result.status === 'failed' &&
              <button className="icon" aria-label={'重试 ' + path} title="重试此文件"
                disabled={busy || !available} onClick={() => begin(position)}><RefreshCw /></button>}
          </> : existing ? <select disabled={busy} aria-label={path + ' 的同名处理'}
              value={policies.get(file) ?? 'skip'}
              onChange={event => setPolicies(new Map(policies).set(file, event.target.value as Policy))}>
            <option value="skip">内容或设置不同时跳过</option>
            <option value="copy">保留副本</option>
            <option value="replace">替换原件</option>
          </select> : <span className="muted">待上传</span>}
          {!batchId && !busy && <button className="icon" title="移出清单" aria-label={'移除 ' + path}
            onClick={() => files.length === 1 ? onClose() : setFiles(files.filter((_, i) => i !== index))}><X /></button>}
        </div>
      })}
    </div>
    {!batchId && manifestFiles.some(p => p.existing && p.state === 'ready') &&
      <p className="hint">选择「替换原件」时，是否复用由服务端核对版本和索引配置后确定。</p>}
    {!batchId && empty > 0 && readyCount > 0 &&
      <p className="hint">空文件会在批次中标记为失败，其余文件正常上传。</p>}
    {batchId && !busy && count('received') > 0 &&
      <p className="hint">原件已接收，可在资料目录查看入库进度。</p>}
    {taskCreated && <p className="hint">已创建本批总结任务。关闭上传窗口后可查看结果，停止上传不会取消后台总结。</p>}
    {taskError && <p className="notice" role="alert">{taskError} 可在「总结任务」重新提交本批。</p>}
    {(error || batchError || !available) && <p className="notice" role="alert">
      {!available ? '服务暂不可用，请稍后重试。' : batchError || error}
    </p>}
    <div className="dialog-foot">
      <div className="grow result-summary" aria-live="polite">
        {batchId
          ? <>接收 {count('received')}　复用 {count('reused')}　跳过 {skipped + count('skipped')}　失败 {invalid + count('failed')}
            {busy && <small>已传 {sizeLabel(Math.round(transferred))} / {sizeLabel(bytes)}</small>}</>
          : <>选中 {files.length} 份 · 待传 {sizeLabel(bytes)}
            {invalid + empty > 0 && ' · 无法上传 ' + (invalid + empty)}{skipped > 0 && ' · 跳过 ' + skipped}</>}
      </div>
      {busy ? <button className="secondary" onClick={stop}>停止上传</button> : batchId || !readyCount
        ? <button className="primary" onClick={onClose}>{taskCreated ? '查看总结' : '关闭'}</button>
        : <><button className="secondary" onClick={onClose}>取消</button>
          <button className="secondary" disabled={!!batchError || !available || models.blocked}
            onClick={() => begin(undefined, true)}>上传并总结</button>
          <button className="primary" disabled={!!batchError || !available} onClick={() => begin()}>
            <UploadIcon />确认上传 {readyCount} 份
          </button></>}
    </div>
  </Dialog>
}
