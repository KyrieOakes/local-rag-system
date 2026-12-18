import { useEffect, useEffectEvent, useMemo, useRef, useState } from 'react'
import { ChevronLeft, ChevronRight, ZoomIn, ZoomOut } from 'lucide-react'
import { type ApiError, errorText, getPage, invalidSource, type ParsedBlock, type ParsedDocument, type Session } from '../shared/api'
import { formatOf } from './files'
import { locate, locationLabel, positive, type Passage } from './indexing'
import './office.css'

interface Props {
  session: Session
  parsed: ParsedDocument
  filename: string
  passage?: Passage
  cited?: boolean | 'historical'
  onInvalid: (error: ApiError) => void
}

type Span = { start: number; end: number }

function validBox(box?: number[]): box is number[] {
  return Array.isArray(box) && box.length === 4 && box.every(n => Number.isFinite(n) && n >= 0 && n <= 1)
    && box[0] < box[2] && box[1] < box[3]
}

// 先核对整段引用，再把 Unicode 码点区间裁到每一块。相同文字出现在别处时不能借用那一处位置。
function positions(parsed: ParsedDocument, hit?: Passage) {
  if (!hit || !locate(parsed.text, hit)) return null
  const requestedBox = hit.locator?.bbox
  if (requestedBox !== undefined && !validBox(requestedBox)) return null
  const quote = Array.from(hit.text)
  const spans = new Map<ParsedBlock, Span>()
  for (const block of parsed.blocks) {
    const start = Math.max(hit.start_char, block.start_char)
    const end = Math.min(hit.end_char, block.end_char)
    if (end <= start) continue
    const text = Array.from(block.text)
    const segment = text.slice(start - block.start_char, end - block.start_char).join('')
    if (segment !== quote.slice(start - hit.start_char, end - hit.start_char).join('')) return null
    const offset = text.slice(0, start - block.start_char).join('').length
    spans.set(block, { start: offset, end: offset + segment.length })
  }
  // 多块引用的定位通常落在第一块，禁止将不相交的页号或段落号与已验证的原句拼接。
  const origin = [...spans.keys()].find(block =>
    (['page','paragraph','figure','table','row','column'] as const).every(key =>
      !positive(hit.locator?.[key]) || block.locator[key] === hit.locator?.[key]))
  const actual = origin?.locator.bbox
  if (actual && (!validBox(actual) || requestedBox?.some((x, i) => Math.abs(x - actual[i]) > 0.00001))) return null
  return origin ? { origin, spans } : null
}

function marked(value: string, span?: Span, offset = 0) {
  if (!span || offset < 0 || offset >= span.end || offset + value.length <= span.start) return value
  const first = Math.max(0, span.start - offset)
  const last = Math.min(value.length, span.end - offset)
  return <>{value.slice(0, first)}<mark>{value.slice(first, last)}</mark>{value.slice(last)}</>
}

// 重复单元格按整行中出现的次序匹配，不能只找第一次出现的位置。
function cellsOf(block: ParsedBlock) {
  let next = 0
  return block.cells.map((cell, i) => {
    const offset = block.text.indexOf(cell, next)
    if (offset >= 0) next = offset + cell.length
    return { cell, offset, box: block.locator.cell_boxes?.[i] }
  })
}

function highlightBoxes(block: ParsedBlock, span: Span, fallback?: number[]) {
  const row = block.locator.bbox ?? fallback
  if (block.cells?.length && block.cells.length === block.locator.cell_boxes?.length &&
      (span.start > 0 || span.end < block.text.length)) {
    const boxes = cellsOf(block)
      .filter(({ offset, cell }) => offset >= 0 && offset < span.end && offset + cell.length > span.start)
      .map(({ box }) => box)
    if (boxes.length && boxes.every(validBox)) return boxes
  }
  return validBox(row) ? [row] : []
}

function TextBlock({ block, span, review }: { block: ParsedBlock; span?: Span; review: boolean }) {
  const title = review && block.source === 'ocr'
    ? locationLabel({ ...block, source: 'native' }) + ' · 识别候选，待复核'
    : locationLabel(block)
  return <article className={'parsed-block' + (span ? ' selected-block' : '')}>
    <small className={block.source === 'ocr' ? 'ocr-label' : undefined}>{title}</small>
    {block.cells?.length ? <div className="parsed-table">
      <table aria-label={title}><tbody><tr>
        {cellsOf(block).map(({ cell, offset }, i) => <td key={i}>{marked(cell, span, offset)}</td>)}
      </tr></tbody></table>
    </div> : block.kind === 'heading' ? <strong>{marked(block.text, span)}</strong> : marked(block.text, span)}
  </article>
}

interface PageProps extends Pick<Props, 'session' | 'parsed' | 'onInvalid' | 'cited'> {
  page: number
  figure: boolean
  boxes: number[][]
}

function OriginalPage({ session, parsed, page, figure, boxes, cited, onInvalid }: PageProps) {
  const { document_id, version_id, build_id } = parsed
  const [url, setUrl] = useState('')
  const [error, setError] = useState('')
  const [attempt, retry] = useState(0)
  const [zoom, setZoom] = useState(false)
  const frame = useRef<HTMLDivElement>(null)
  const invalidate = useEffectEvent(onInvalid)
  const center = () => frame.current?.querySelector('.page-box')?.scrollIntoView?.({ block: 'center', inline: 'center' })

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    let resource = ''
    setUrl('')
    setError('')
    getPage(session, { document_id, version_id, build_id: cited ? build_id : undefined,
      ...(cited === 'historical' ? { historical: true } : {}) }, page, build_id, signal)
      .then(blob => {
        if (signal.aborted) return
        resource = URL.createObjectURL(blob)
        setUrl(resource)
      }).catch(err => {
        if (signal.aborted) return
        if (invalidSource(err)) invalidate(err)
        else setError(errorText(err))
      })
    return () => {
      controller.abort()
      if (resource) URL.revokeObjectURL(resource)
    }
  }, [session, document_id, version_id, build_id, cited, page, attempt])
  useEffect(center, [zoom, boxes])

  return <section className="original-pane" aria-label={figure ? 'Word 原图' : '原件页面'}>
    {error ? <div role="alert" className="notice">{error}
      <button className="link" onClick={() => retry(n => n + 1)}>重试原页</button></div>
    : !url ? <p role="status">正在读取原图…</p> : <>
      <div className="page-scroll">
        <div ref={frame} className={'page-frame' + (zoom ? ' zoom' : '')}>
          <img src={url} alt={figure ? '原件内嵌图 ' + page : '原件第 ' + page + ' 页'}
            onLoad={center} onError={() => setError('原页图片无法展示。')} />
          {boxes.map(([x1,y1,x2,y2], i) => <span key={i} aria-hidden="true" data-testid="m5-bbox" className="page-box"
            style={{ left: x1 * 100 + '%', top: y1 * 100 + '%', width: (x2 - x1) * 100 + '%', height: (y2 - y1) * 100 + '%' }} />)}
        </div>
      </div>
      <button className="icon page-zoom" aria-label={zoom ? '还原原图' : '放大原图'} onClick={() => setZoom(!zoom)}>
        {zoom ? <ZoomOut /> : <ZoomIn />}
      </button>
    </>}
  </section>
}

const routes: Record<string, string> = {
  native: '原生文字', region_ocr: '局部 OCR', page_ocr: '整页 OCR', blank: '无可用文字', skip: '未识别此图',
}
const sectionLimit = 100

function pageOf(block: ParsedBlock, word: boolean) {
  return word ? block.locator.figure : block.locator.page ?? 1
}

export default function OfficePreview({ session, parsed, passage, filename, cited, onInvalid }: Props) {
  const format = formatOf(filename)
  const docx = format === 'docx'
  const focus = useMemo(() => positions(parsed, passage), [parsed, passage])
  const pages = useMemo(() => {
    const indices = docx ? [...parsed.blocks.map(b => b.locator.figure), ...(parsed.metrics.figures ?? []).map(f => f.figure)] :
      format === 'image' ? [1] : [...parsed.pages.map(p => p.page), ...parsed.blocks.map(b => b.locator.page)]
    return [...new Set(indices.filter(positive))].sort((a,b) => a - b)
  }, [docx, format, parsed])
  const target = focus && pageOf(focus.origin, docx)
  const [choice, choose] = useState<number>()
  const [section, setSection] = useState<number>()
  useEffect(() => {
    choose(undefined)
    setSection(undefined)
  }, [passage])
  const current = choice ?? target ?? pages[0]
  const sections = docx ? Math.ceil(parsed.blocks.length / sectionLimit) : 1
  const selectedSection = docx && focus ? Math.floor(parsed.blocks.indexOf(focus.origin) / sectionLimit) : 0
  const group = section ?? selectedSection
  const blocks = docx ? parsed.blocks.slice(group * sectionLimit, (group + 1) * sectionLimit)
    : parsed.blocks.filter(b => pageOf(b, docx) === current)
  const path = docx ? parsed.metrics.figures?.find(f => f.figure === current) : parsed.pages.find(p => p.page === current)
  const route = path && routes[path.route] || (blocks.some(b => b.source === 'ocr') ? '含 OCR' : '')
  const pageIndex = pages.indexOf(current)
  const pageLabel = (page: number) => docx ? '内嵌图 ' + page : '第 ' + page + ' 页'
  const boxes = useMemo(() => {
    const found: number[][] = []
    if (focus) {
      for (const [block, span] of focus.spans) {
        if (pageOf(block, docx) !== current) continue
        found.push(...highlightBoxes(block, span, block === focus.origin ? passage?.locator?.bbox : undefined))
      }
    }
    return found
  }, [focus, docx, current, passage])
  const pane = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (pane.current) pane.current.scrollTop = 0
    if (focus) pane.current?.querySelector('.selected-block')?.scrollIntoView?.({ block: 'center' })
  }, [focus, current, group])

  function showPage(page: number) {
    choose(page)
    if (!docx) return
    const i = parsed.blocks.findIndex(b => b.locator.figure === page)
    if (i >= 0) setSection(Math.floor(i / sectionLimit))
  }

  return <div className="office-preview">
    {passage && !focus && <p className="notice" role="alert">片段位置与此版本原文不一致，无法核对。请重新检索。</p>}
    {!!parsed.review.length && <div className="review-reasons">{parsed.review.map((reason, i) => <p key={i}>{reason}</p>)}</div>}
    <div className="office-toolbar">
      {pages.length > 0 && <div className="page-controls">
        <button className="icon" aria-label="上一页" disabled={pageIndex <= 0} onClick={() => showPage(pages[pageIndex - 1])}>
          <ChevronLeft /></button>
        <select aria-label={docx ? '选择内嵌图' : '原件页码'} value={current} onChange={e => showPage(Number(e.target.value))}>
          {pages.map(p => <option key={p} value={p}>{pageLabel(p)}</option>)}
        </select>
        <button className="icon" aria-label="下一页" disabled={pageIndex >= pages.length - 1}
          onClick={() => showPage(pages[pageIndex + 1])}><ChevronRight /></button>
        <small>共 {pages.length} {docx ? '张' : '页'}</small>
      </div>}
      {sections > 1 && <select aria-label="文字区段" value={group} onChange={e => setSection(Number(e.target.value))}>
        {Array.from({ length: sections }, (_, i) => <option key={i} value={i}>
          第 {i * sectionLimit + 1}–{Math.min((i + 1) * sectionLimit, parsed.blocks.length)} 块
        </option>)}
      </select>}
      <span className="grow">{docx ? '文档内容' : '本页文字'} · {docx ? parsed.blocks.length : blocks.length} 块
        {route && <span className="ocr-badge" title={path?.reason}>{route}</span>}</span>
      {focus && ((target && current !== target) || group !== selectedSection) &&
        <button className="link" onClick={() => { choose(undefined); setSection(undefined) }}>回到定位</button>}
    </div>
    <div className="office-panes">
      {positive(current) && <OriginalPage key={current} parsed={parsed} session={session}
        cited={cited} page={current} figure={docx} boxes={boxes} onInvalid={onInvalid} />}
      <div className="block-list" tabIndex={0} ref={pane}>
        {blocks.map(block => <TextBlock key={block.ordinal} block={block} span={focus?.spans.get(block)} review={!!parsed.review.length} />)}
        {!blocks.length && <p>暂无可展示的文字，请核对原件。</p>}
      </div>
    </div>
  </div>
}
