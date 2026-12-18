import type { Chunk, DocumentEntry, IndexState, IndexStatus, Origin, SearchDocument } from '../shared/api'

export const statusLabels: Record<IndexStatus, string> = {
  queued: '等待处理', parsing: '解析中', indexing: '建立索引中', validating: '校验中',
  ready: '已就绪', failed: '入库失败', needs_review: '待复核', rolled_back: '已回退',
}

export function isProcessing(doc: IndexState) {
  return ['queued', 'parsing', 'indexing', 'validating'].includes(doc.index_status)
}

export function hasOlderIndex(doc: IndexState) {
  return !!doc.active_version_id && doc.active_version_id !== doc.version_id
}

type Binding = Pick<SearchDocument, 'document_id' | 'version_id' | 'build_id'> & { historical?: boolean }

// 请求期间也可能收到新目录。只核对结果实际引用的发布版本，最新上传的原件可能仍在复核。
export function publicationChanged(
  atRequest: DocumentEntry[], current: DocumentEntry[], ...groups: Binding[][]
) {
  if (atRequest === current || !groups.some(rows => rows.length)) return false
  const byId = new Map(current.map(doc => [doc.document_id, doc]))
  return groups.some(rows => rows.some(ref => {
    const doc = byId.get(ref.document_id)
    // 显式查阅的历史版本本就不同于当前发布版。目录刷新后仍须确认文档可见且当前发布未变。
    if (ref.historical === true) {
      const before = atRequest.find(item => item.document_id === ref.document_id)
      return !doc || !before || !doc.active_version_id || !doc.active_build_id ||
        before.active_version_id !== doc.active_version_id || before.active_build_id !== doc.active_build_id
    }
    return !doc || doc.active_version_id !== ref.version_id || doc.active_build_id !== ref.build_id
  }))
}

export type Passage = Pick<Chunk, 'start_char' | 'end_char' | 'start_line' | 'end_line' | 'text'> & Origin

export const positive = (value?: number): value is number => Number.isSafeInteger(value) && value! > 0

export function locationLabel(item: Origin & Pick<Chunk, 'start_line' | 'end_line'>) {
  const { page, paragraph, table, row, column, figure } = item.locator ?? {}
  const parts: string[] = []
  if (positive(page)) parts.push('第 ' + page + ' 页')
  if (positive(paragraph)) parts.push('第 ' + paragraph + ' 段')
  if (positive(table)) parts.push('表 ' + table)
  if (positive(row)) parts.push('第 ' + row + ' 行')
  if (positive(column)) parts.push('第 ' + column + ' 列')
  if (positive(figure)) parts.push('内嵌图 ' + figure)
  if (!parts.length && positive(item.start_line)) {
    const lines = item.start_line === item.end_line ? item.start_line : item.start_line + '–' + item.end_line
    parts.push('第 ' + lines + ' 行')
  }
  if (item.source === 'ocr') {
    const confidence = item.confidence
    const valid = typeof confidence === 'number' && confidence >= 0 && confidence <= 1
    parts.push(valid ? 'OCR · 置信度 ' + Math.round(confidence * 100) + '%' : 'OCR')
  }
  return parts.join(' · ')
}

// 后端位置按去 BOM 的原文码点计算，浏览器的 slice 使用 UTF-16 单元。
// 只遍历到选中范围，并保留原始 CR/LF，避免展开整个大文件。
export function locate(body: string, chunk: Passage) {
  const { start_char, end_char, text } = chunk
  if (!Number.isSafeInteger(start_char) || !Number.isSafeInteger(end_char) ||
      start_char < 0 || end_char <= start_char || end_char > body.length) return null
  let start = 0, end = 0, position = 0, line = 1
  for (const char of body) {
    if (position === start_char) {
      if (line !== chunk.start_line) return null
      start = end
    }
    end += char.length
    if (++position === end_char) break
    if (char === '\n' || (char === '\r' && body[end] !== '\n')) line++
  }
  return position === end_char && line === chunk.end_line && body.slice(start, end) === text ? { start, end } : null
}
