import TextPreview from './TextPreview'
import { useEffect, useEffectEvent, useMemo, useRef, useState } from 'react'
import {
  ApiError, errorText, getIndex, getOriginal, getParsed, invalidSource, updateIndex, type DocumentEntry, type DocumentIndex,
  type ParsedDocument, type Session,
} from '../shared/api'
import Dialog from '../shared/Dialog'
import FileIcon from '../shared/FileIcon'
import { dateLabel, isText, sizeLabel } from './files'
import { hasOlderIndex, locate, locationLabel, statusLabels } from './indexing'
import OfficePreview from './OfficePreview'
import DownloadOriginal from './DownloadOriginal'

interface Props {
  session: Session
  doc: DocumentEntry
  onClose: () => void
  onUpdated: () => void
  onReplace: (file: File) => void
  onAccessLost: (message: string) => void
}

export default function Preview({ session, doc, onClose, onUpdated, onReplace, onAccessLost }: Props) {
  const [body, setBody] = useState<string | null>(null)
  const [parsed, setParsed] = useState<ParsedDocument | null>(null)
  const [undecodable, setUndecodable] = useState(false)
  const [index, setIndex] = useState<DocumentIndex | null>(null)
  const [selected, setSelected] = useState('')
  const [indexError, setIndexError] = useState('')
  const [updating, setUpdating] = useState(false)
  const [error, setError] = useState('')
  const [revision, reload] = useState(0)
  const active = useRef<AbortController | null>(null)
  const replacement = useRef<HTMLInputElement>(null)
  const { document_id, version_id, index_status, active_build_id } = doc
  const text = isText(doc.relative_path)
  const extension = doc.title.slice(doc.title.lastIndexOf('.')).toLowerCase()
  const review = index?.index_status === 'needs_review'
  const chunk = index?.chunks.find(part => String(part.ordinal) === selected)
  const range = useMemo(() => body && chunk ? locate(body, chunk) : null, [body, chunk])

  useEffect(() => {
    const request = new AbortController()
    active.current = request
    setBody(null)
    setUndecodable(false)
    setError('')
    if (text) getOriginal(session, { document_id, version_id }, request.signal).then(bytes => {
      if (request.signal.aborted) return
      try {
        setBody(new TextDecoder('utf-8', { fatal: true }).decode(bytes))
      } catch {
        setUndecodable(true)
      }
    }).catch(err => {
      if (!request.signal.aborted) originalFailure(err)
    })
    return () => request.abort()
  }, [document_id, version_id, session, revision, text])

  function indexFailure(err: unknown) {
    if (err instanceof ApiError && [401,403,404].includes(err.status)) {
      onAccessLost(errorText(err))
    } else if (invalidSource(err) && (parsed || err.code !== 'preview_unavailable')) {
      setBody(null)
      setParsed(null)
      setIndex(null)
      setError(errorText(err))
    } else {
      setIndexError(errorText(err))
    }
  }
  const reportFailure = useEffectEvent(indexFailure)
  const originalFailure = useEffectEvent((err: unknown) => {
    if (invalidSource(err)) indexFailure(err)
    else setError(errorText(err))
  })

  useEffect(() => {
    const request = new AbortController()
    setSelected('')
    setIndex(null)
    setParsed(null)
    setIndexError('')
    getIndex(session, { document_id, version_id }, request.signal).then(async result => {
      if (request.signal.aborted) return
      setIndex(result)
      if (text || !['ready','needs_review','failed','rolled_back'].includes(result.index_status)) return
      const data = await getParsed(session, { document_id, version_id }, request.signal)
      if (request.signal.aborted) return
      if (result.index_status === 'ready' && result.active_build_id !== data.build_id) {
        throw new ApiError('索引与解析结果不一致，请刷新目录。', 409, false)
      }
      setParsed(data)
    }).catch(err => {
      if (!request.signal.aborted) reportFailure(err)
    })
    return () => request.abort()
  }, [document_id, version_id, index_status, active_build_id, session, revision, text])

  async function changeIndex(action: 'retry' | 'rollback') {
    if (!index || updating) return
    if (action === 'rollback' && !window.confirm('确认回退到上一个可用索引？当前原件将保留。')) return
    const { signal } = active.current!
    setUpdating(true)
    setIndexError('')
    try {
      await updateIndex(session, { document_id, version_id, active_build_id: index.active_build_id }, action, signal)
      if (!signal.aborted) onUpdated()
    } catch (err) {
      if (!signal.aborted) indexFailure(err)
    } finally {
      if (!signal.aborted) setUpdating(false)
    }
  }

  function selectReplacement(file?: File) {
    if (!file) return
    if (!file.name.toLowerCase().endsWith(extension) || !file.size) {
      setIndexError('请提供同格式、非空的 ' + extension + ' 修正版。')
      return
    }
    onReplace(file)
  }

  return <Dialog title="预览原件" onClose={onClose} closeLabel="关闭预览" className={text ? 'preview' : 'preview office'}>
    <div className="file-head">
      <FileIcon name={doc.title} />
      <div className="grow">
        <h3 title={doc.relative_path}>{doc.relative_path}</h3>
        <small>{sizeLabel(doc.size_bytes)}　{dateLabel(doc.uploaded_at)} 上传</small>
      </div>
      {review && !error && <>
        <input type="file" hidden aria-label="选择修正版" ref={replacement} accept={extension}
          onChange={e => { selectReplacement(e.target.files?.[0]); e.target.value = '' }} />
        <button className="secondary" disabled={updating} onClick={() => replacement.current?.click()}>替换修正版</button>
      </>}
      <DownloadOriginal session={session} target={doc} filename={doc.title} disabled={updating || !!error} onFailure={indexFailure} />
    </div>
    {index && !error && <div className="index-panel">
      <span className={'index-tag ' + index.index_status}>{statusLabels[index.index_status]}</span>
      {hasOlderIndex(index) && <span>旧版仍可查</span>}
      {(body !== null || parsed) && index.chunks.length > 0 &&
        <select className="grow" aria-label="定位原文片段" value={selected} onChange={event => setSelected(event.target.value)}>
          <option value="">定位原文 · 共 {index.chunk_count} 个片段</option>
          {index.chunks.map(part => <option key={part.ordinal} value={String(part.ordinal)}>
            片段 {part.ordinal} · {locationLabel(part)}
            {part.heading_path.length > 0 && ' · ' + part.heading_path.join(' / ')}
          </option>)}
        </select>}
      {['failed', 'rolled_back', 'needs_review'].includes(index.index_status) &&
        <button className="link" disabled={updating} onClick={() => changeIndex('retry')}>重试索引</button>}
      {index.can_rollback &&
        <button className="link" disabled={updating} onClick={() => changeIndex('rollback')}>回退索引</button>}
    </div>}
    {!error && (review || index?.index_error) && <p className="notice">{review && '当前版本待复核，暂不参与检索。'}{index?.index_error}</p>}
    {!error && text && chunk && !range && <p className="notice">无法核对片段与原文，请刷新目录后重试。</p>}
    {!error && indexError && <div role="alert" className="notice">
      <span>{indexError}</span><button className="link" onClick={() => reload(n => n + 1)}>重新读取</button>
    </div>}
    {error ? <div role="alert" className="notice">
      {error}<button className="link" onClick={() => reload(n => n + 1)}>重试</button>
    </div> : !text ? parsed ? <OfficePreview key={parsed.build_id}
      session={session} parsed={parsed} passage={chunk} filename={doc.title} onInvalid={indexFailure} />
    : !indexError && <p className="notice">{!index || review || index.index_status === 'ready'
      ? '正在读取解析结果…' : '当前版本暂无解析结果，可先下载原件查看。'}</p>
    : undecodable ? <p className="notice">当前原件无法以 UTF-8 展示，请下载后查看。</p>
    : body === null ? <p className="notice">正在读取原件…</p>
    : <TextPreview key={version_id} name={doc.relative_path} body={body} range={range} />}
  </Dialog>
}
