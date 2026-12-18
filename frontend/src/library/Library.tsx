import { useEffect, useRef, useState, type DragEvent } from 'react'
import {
  ArrowDownWideNarrow, ChartColumn, ChevronRight, CloudUpload, FileCode2, FileText, FileType2, FileImage, File, Folder,
  FolderUp, LibraryBig, ClipboardList, LoaderCircle, SquarePen, History, Plus, RefreshCw, Search, X,
} from 'lucide-react'
import { ApiError, errorText, getCatalog, type DocumentEntry, type Session } from '../shared/api'
import FileIcon from '../shared/FileIcon'
import { asPicked, collectDrop, dateLabel, filterCatalog, formatOf, sizeLabel, uploadTypes, type Filter, type Picked, type Sort } from './files'
import { hasOlderIndex, isProcessing, statusLabels } from './indexing'
import EmptyArt from './EmptyArt'
import Preview from './Preview'
import Upload from './Upload'
import Usage from '../Usage'
import SearchPage from './SearchPage'
import ConversationList from '../query/ConversationList'
import QueryPanel from '../query/QueryPanel'
import ReadingPanel, { useTaskList } from '../query/ReadingPanel'
import type { Models } from '../query/Models'
import '../query/query.css'

export type Page = '问答' | '资料库' | '检索' | '总结任务'

interface Props {
  session: Session
  available: boolean
  reconnect: () => void
  page: Page
  setPage: (value: Page) => void
  models: Models
  collapsed: boolean
  expand: () => void
}

const categories = {
  all: { icon: LibraryBig, title: '全部资料' },
  docx: { icon: FileType2, title: 'Word 文档' },
  pdf: { icon: File, title: 'PDF' },
  image: { icon: FileImage, title: '图片' },
  md: { icon: FileCode2, title: 'Markdown' },
  txt: { icon: FileText, title: '纯文本' },
} as const

export default function Library({ session, available, reconnect, page, setPage, models, collapsed, expand }: Props) {
  const tasks = useTaskList(session)
  const [restoreId, setRestoreId] = useState<string>()
  const [currentId, setCurrentId] = useState<string>()
  const [historyRevision, refreshHistory] = useState(0)
  const [queryRevision, newQuery] = useState(0)
  const [docs, setDocs] = useState<DocumentEntry[]>([])
  const [revision, refresh] = useState(0)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState('')
  const [filter, setFilter] = useState<Filter>({ kind: 'all' })
  const [search, setSearch] = useState('')
  const [sort, setSort] = useState<Sort>('recent')
  const [status, setStatus] = useState('all')
  const [preview, setPreview] = useState<DocumentEntry | null>(null)
  const [usageOpen, setUsageOpen] = useState(false)
  const [lastBatch, setLastBatch] = useState('')
  const [selected, setSelected] = useState<Picked[] | null>(null)
  const [replacement, setReplacement] = useState<DocumentEntry | null>(null)
  const [dragging, setDragging] = useState(false)
  const [scanning, setScanning] = useState(false)
  const [pickError, setPickError] = useState('')
  const filesRef = useRef<HTMLInputElement>(null)
  const folderRef = useRef<HTMLInputElement>(null)
  const searchRef = useRef<HTMLInputElement>(null)
  const dragDepth = useRef(0)
  const scan = useRef(0)
  const catalogRequest = useRef<AbortController | null>(null)

  function clearScope(message?: string) {
    catalogRequest.current?.abort()
    scan.current++
    dragDepth.current = 0
    setDragging(false)
    setScanning(false)
    setPickError('')
    setLoading(false)
    setPage('资料库')
    setDocs([])
    setRestoreId(undefined)
    setCurrentId(undefined)
    setLastBatch('')
    setSelected(null)
    setReplacement(null)
    setPreview(null)
    setUsageOpen(false)
    setSearch('')
    setStatus('all')
    setFilter({ kind: 'all' })
    setLoadError(typeof message === 'string' ? message : '权限或资料范围发生变化，已清除当前条件与结果，请重新连接。')
  }

  useEffect(() => {
    if (!available) {
      setPage('资料库')
      return
    }
    const controller = new AbortController()
    catalogRequest.current = controller
    let timer: number
    controller.signal.addEventListener('abort', () => clearTimeout(timer), { once: true })
    setLoading(true)
    setLoadError('')
    async function fetchCatalog() {
      try {
        const rows = await getCatalog(session, controller.signal)
        if (controller.signal.aborted) return
        setDocs(rows)
        // 只更新同一原件的入库状态，原件被替换或撤权时关闭预览。
        setPreview(current => current && (rows.find(row =>
          row.document_id === current.document_id && row.version_id === current.version_id) ?? null))
        if (rows.some(isProcessing)) timer = window.setTimeout(fetchCatalog, 2000)
      } catch (err) {
        if (controller.signal.aborted) return
        setLoadError(errorText(err))
        setPage('资料库')
        if (err instanceof ApiError && [401,403].includes(err.status)) clearScope()
      } finally {
        if (!controller.signal.aborted) setLoading(false)
      }
    }
    void fetchCatalog()
    return () => controller.abort()
  }, [session, revision, available, setPage])

  useEffect(() => {
    const key = (event: KeyboardEvent) => {
      if (!(event.metaKey || event.ctrlKey) || document.querySelector('dialog[open]')) return
      if (event.shiftKey && event.key.toLowerCase() === 'o' && available && !loadError) {
        event.preventDefault()
        startQuery()
      }
      if (event.key.toLowerCase() === 'k') {
        event.preventDefault()
        const target = searchRef.current ?? document.querySelector<HTMLTextAreaElement>('.composer textarea')
        target?.focus()
      }
    }
    document.addEventListener('keydown', key)
    return () => document.removeEventListener('keydown', key)
  }, [available, loadError])

  const filtered = filterCatalog(docs, search, filter, sort).filter(doc =>
    status === 'all' || (status === 'processing' ? isProcessing(doc) : status === doc.index_status))
  const title = filter.kind === 'folder' ? filter.path : categories[filter.kind].title
  const folders = new Map<string, number>()
  for (const doc of docs) {
    const components = doc.relative_path.split('/')
    if (components.length > 1) folders.set(components[0], (folders.get(components[0]) ?? 0) + 1)
  }
  const canUpload = available && !loading && !loadError && !scanning
  const folderSupported = 'webkitdirectory' in HTMLInputElement.prototype

  function choose(next: Filter) {
    setPage('资料库')
    setFilter(next)
    setSearch('')
    setStatus('all')
  }

  function startQuery(id?: string) {
    setRestoreId(id)
    setCurrentId(id)
    setPage('问答')
    setFilter({ kind: 'all' })
    setSearch('')
    setStatus('all')
    newQuery(n => n + 1)
  }

  function previewSelection(picked: Picked[]) {
    setReplacement(null)
    setPickError(picked.length ? '' : '没有可读取的文件，请重新选择。')
    if (picked.length) setSelected(picked)
  }

  async function drop(event: DragEvent) {
    event.preventDefault()
    dragDepth.current = 0
    setDragging(false)
    if (!canUpload || selected || preview) return
    const id = ++scan.current
    setScanning(true)
    try {
      const files = await collectDrop(event.dataTransfer)
      if (id === scan.current) previewSelection(files)
    } catch {
      if (id === scan.current) setPickError('无法读取完整的拖放内容，请使用文件选择按钮。')
    } finally {
      if (id === scan.current) setScanning(false)
    }
  }

  const uploadActions = <div className="actions">
    <button type="button" className="primary" disabled={!canUpload} onClick={() => filesRef.current?.click()}>
      <Plus />上传文件
    </button>
    {folderSupported && <button type="button" className="secondary" disabled={!canUpload} onClick={() => folderRef.current?.click()}>
      <FolderUp />上传文件夹
    </button>}
  </div>

  return <>
    <aside className="sidebar">
      <nav aria-label="工作区">
        <button aria-label="新对话" title="新对话" disabled={!available || !!loadError}
          aria-keyshortcuts="Meta+Shift+o Control+Shift+o"
          aria-current={page === '问答' && !currentId ? 'page' : undefined} onClick={() => startQuery()}>
          <SquarePen /><span>新对话</span><kbd>{navigator.platform.startsWith('Mac') ? '⇧ ⌘ O' : 'Ctrl ⇧ O'}</kbd>
        </button>
        <button aria-label="我的文档" title="我的文档" aria-current={page === '资料库' ? 'page' : undefined}
          onClick={() => choose({ kind: 'all' })}><Folder /><span>我的文档</span></button>
        <button aria-label="检索" title="检索" disabled={!available || !!loadError} aria-current={page === '检索' ? 'page' : undefined}
          onClick={() => setPage('检索')}><Search /><span>检索</span></button>
        <button aria-label="总结任务" title="总结任务" disabled={!available || !!loadError} aria-current={page === '总结任务' ? 'page' : undefined}
          onClick={() => setPage('总结任务')}><ClipboardList /><span>总结任务</span>
          {!!tasks.ids.length && <small>{tasks.ids.length}</small>}</button>
        {collapsed && <button aria-label="历史对话" title="历史对话" onClick={expand}><History /></button>}
      </nav>
      {available && !loadError && <ConversationList session={session} onSelect={startQuery} onInvalid={clearScope}
        current={page === '问答' ? currentId : undefined} revision={historyRevision} />}
      <button className="usage-entry" aria-label="模型用量" title="模型用量" disabled={!available} onClick={() => setUsageOpen(true)}>
        <ChartColumn /><span>模型用量</span>
      </button>
    </aside>

    {page === '检索' && available && !loadError
      ? <SearchPage session={session} docs={docs} lastBatch={lastBatch} inputRef={searchRef}
          onAccessLost={clearScope} onRefresh={() => refresh(n => n + 1)} />
      : <main className={page === '问答' ? 'query-home' : undefined} onDragEnter={event => {
        if (!event.dataTransfer.types.includes('Files')) return
        event.preventDefault()
        if (canUpload && !selected && !preview) { dragDepth.current++; setDragging(true) }
      }}
      onDragOver={event => event.preventDefault()}
      onDragLeave={() => { dragDepth.current = Math.max(0, dragDepth.current - 1); if (!dragDepth.current) setDragging(false) }}
      onDrop={drop}>
      <input ref={filesRef} aria-label="选择文件" type="file" multiple hidden accept={uploadTypes}
        onChange={e => { previewSelection(asPicked(e.target.files!)); e.target.value = '' }} />
      <input ref={input => { folderRef.current = input; input?.setAttribute('webkitdirectory', '') }}
        aria-label="选择文件夹" type="file" multiple hidden
        onChange={e => { previewSelection(asPicked(e.target.files!)); e.target.value = '' }} />

      {!available && <div className="notice" role="alert">服务中断，暂停上传与预览。请检查左下角服务状态。</div>}
      {loadError && <div className="notice" role="alert">{loadError}<button className="link" onClick={reconnect}>重新连接</button></div>}
      {pickError && <div className="notice" role="alert">{pickError}<button className="link" onClick={() => setPickError('')}>关闭</button></div>}
      {page === '问答' && available && !loadError &&
        <QueryPanel key={queryRevision} session={session} models={models} docs={docs} lastBatch={lastBatch}
          restoreId={restoreId} onConversation={setCurrentId} onSaved={() => refreshHistory(n => n + 1)}
          uploadActions={uploadActions} onAccessLost={clearScope} onRefresh={() => refresh(n => n + 1)} />}
      {page === '总结任务' && available && !loadError && <ReadingPanel session={session} models={models} tasks={tasks}
        lastBatch={lastBatch} onAccessLost={clearScope} docs={docs} onOpen={setPreview} />}
      {page === '资料库' && <>
      <div className="heading catalog-heading">
        <div className="grow">
          <h1 title={title}>{title}</h1>
          <p>{docs.length > 0 ? filtered.length + ' 份资料　·　' + sizeLabel(filtered.reduce((n, d) => n + d.size_bytes, 0)) : '在本机集中保存和浏览工作文档'}</p>
        </div>
        {page === '资料库' && docs.length > 0 && uploadActions}
      </div>
      {docs.length > 0 && <div className="catalog-filters" aria-label="资料筛选">
        {(Object.keys(categories) as (keyof typeof categories)[]).map(kind => {
          const { icon: Icon, title } = categories[kind]
          const count = kind === 'all' ? docs.length : docs.filter(d => formatOf(d.title) === kind).length
          return <button key={kind} aria-pressed={filter.kind === kind} onClick={() => choose({ kind })}>
            <Icon />{title}<small>{count}</small></button>
        })}
        {folders.size > 0 && <select aria-label="按文件夹筛选" value={filter.kind === 'folder' ? filter.path : ''}
          onChange={e => choose(e.target.value ? { kind: 'folder', path: e.target.value } : { kind: 'all' })}>
          <option value="">全部文件夹</option>
          {Array.from(folders).sort(([a], [b]) => a.localeCompare(b, 'zh-CN')).map(([path, count]) =>
            <option key={path} value={path}>{path}（{count}）</option>)}
        </select>}
      </div>}
      {docs.length > 0 && <div className="tools">
        <div role="search" className="search">
          <Search />
          <input ref={searchRef} value={search} onChange={e => setSearch(e.target.value)}
            aria-keyshortcuts="Meta+k Control+k" onKeyDown={e => { if (e.key === 'Escape') setSearch('') }}
            aria-label="搜索文件名或路径" placeholder="搜索文件名或路径" />
          {search ? <button aria-label="清空搜索" className="icon" onClick={() => { setSearch(''); searchRef.current?.focus() }}><X /></button> :
            <kbd>{navigator.platform.startsWith('Mac') ? '⌘ K' : 'Ctrl K'}</kbd>}
        </div>
        <div className="grow" />
        <select className="status-picker" aria-label="按入库状态筛选" value={status} onChange={e => setStatus(e.target.value)}>
          <option value="all">全部状态</option><option value="processing">处理中</option>
          <option value="needs_review">待人工复核</option><option value="ready">已发布</option>
          <option value="failed">处理失败</option><option value="rolled_back">已回退的资料</option>
        </select>
        <div className="order">
          <ArrowDownWideNarrow />
          <select aria-label="排序" value={sort} onChange={e => setSort(e.target.value as Sort)}>
            <option value="recent">最近上传</option>
            <option value="oldest">最早上传</option>
            <option value="name">文件名称</option>
            <option value="size">文件大小</option>
          </select>
        </div>
        <button className="icon" aria-label="刷新目录" title="刷新目录" disabled={loading} onClick={() => refresh(n => n + 1)}>
          <RefreshCw className={loading ? 'spin' : ''} />
        </button>
      </div>}
      {loading && !docs.length ? <p role="status"><LoaderCircle className="spin" />正在读取目录…</p> :
        !docs.length && !loadError ? <section className="empty">
          <EmptyArt />
          <h2>拖放文件或文件夹到这里</h2>
          <p>支持 DOCX、PDF、PNG、JPG / JPEG、Markdown 和 TXT，每份最大 10 MiB</p>
          {page === '资料库' && uploadActions}
          <button className="link refresh-empty" title="刷新目录" onClick={() => refresh(n => n + 1)}><RefreshCw />刷新目录</button>
        </section> : docs.length > 0 && <div className="table-wrap">
          <table aria-label="资料目录">
            <thead><tr><th scope="col">文件名</th><th scope="col">大小</th><th scope="col">上传时间<span>（上海）</span></th><th scope="col">状态</th><th scope="col" aria-label="打开" /></tr></thead>
            <tbody>
              {filtered.map(doc => <tr key={doc.document_id}>
                <td>
                  <button className="file-link" title={doc.relative_path} disabled={!available} onClick={() => setPreview(doc)}>
                    <FileIcon name={doc.title} />
                    <span className="grow">
                      <strong>{doc.title}</strong>
                      {doc.relative_path.includes('/') && <small>{doc.relative_path.slice(0, doc.relative_path.lastIndexOf('/'))}</small>}
                    </span>
                  </button>
                </td>
                <td>{sizeLabel(doc.size_bytes)}</td>
                <td>{dateLabel(doc.uploaded_at)}</td>
                <td>
                  <span className={'index-tag ' + doc.index_status} title={doc.index_error ?? undefined}>
                    {statusLabels[doc.index_status]}
                  </span>
                  {hasOlderIndex(doc) && <small>旧版仍可查</small>}
                </td>
                <td><button className="icon" disabled={!available} aria-label={'预览 ' + doc.relative_path} onClick={() => setPreview(doc)}><ChevronRight /></button></td>
              </tr>)}
            </tbody>
          </table>
          {!filtered.length && <div className="no-results">未找到匹配的资料。<button className="link" onClick={() => choose({ kind: 'all' })}>查看全部</button></div>}
        </div>}
      {!!docs.length && <p className="hint">点击文件名查看原件、定位片段或处理待复核资料。解析与向量化均在本机完成。</p>}
      </>}
      {(dragging || scanning) && <div className="drop" role="status"><CloudUpload />{scanning ? '正在读取文件…' : '松开以预览上传清单'}</div>}
    </main>}

    {selected && <Upload selected={selected} replacement={replacement} documents={docs} session={session} available={available} onBatch={setLastBatch}
      onAccessLost={clearScope}
      models={models} onTask={task => { tasks.remember(task); setPage('总结任务') }}
      onComplete={() => refresh(n => n + 1)} onClose={() => { setSelected(null); setReplacement(null) }} />}
    {usageOpen && available && <Usage session={session} onClose={() => setUsageOpen(false)} />}
    {preview && available && <Preview doc={preview} session={session} onClose={() => setPreview(null)}
      onAccessLost={clearScope} onReplace={file => {
        setReplacement(preview)
        setSelected([{ path: preview.relative_path, file }])
        setPreview(null)
      }}
      onUpdated={() => { setPreview(null); refresh(n => n + 1) }} />}
  </>
}
