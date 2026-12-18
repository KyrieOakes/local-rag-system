import type { DocumentEntry, ManifestEntry, Policy } from '../shared/api'

export interface Picked { path: string; file: File }
export interface Candidate extends Picked {
  state: 'ready' | 'empty' | 'failed' | 'skipped'
  reason?: string
  existing?: DocumentEntry
}

const extensions = { txt: 'txt', md: 'md', markdown: 'md', pdf: 'pdf', docx: 'docx', png: 'image', jpg: 'image', jpeg: 'image' } as const
export const uploadTypes = Object.keys(extensions).map(ext => '.' + ext).join(',')
export type Format = typeof extensions[keyof typeof extensions]
export type Filter = { kind: 'all' | Format } | { kind: 'folder'; path: string }
export type Sort = 'recent' | 'oldest' | 'name' | 'size'
const MiB = 1024 ** 2

export function formatOf(name: string): Format | undefined {
  const extension = /^.+\.([a-z]+)$/i.exec(name)?.[1].toLowerCase()
  return extension && Object.hasOwn(extensions, extension) ? extensions[extension as keyof typeof extensions] : undefined
}

// 仅明确识别的纯文本格式能交给 TextDecoder。未知格式也不尝试解码原件。
export function isText(name: string) {
  const format = formatOf(name)
  return format === 'md' || format === 'txt'
}

export function asPicked(files: FileList | File[]): Picked[] {
  return Array.from(files, file => ({ file, path: file.webkitRelativePath || file.name }))
}

async function readEntry(entry: FileSystemEntry, parent: string, result: Picked[]) {
  const path = parent + entry.name
  if (entry.isFile) {
    const file = await new Promise<File>((ok, fail) => (entry as FileSystemFileEntry).file(ok, fail))
    result.push({ path, file })
  } else if (entry.isDirectory) {
    const reader = (entry as FileSystemDirectoryEntry).createReader()
    // Chromium 每次最多返回一页。读到空数组才能确认文件夹已遍历完成。
    while (true) {
      const entries = await new Promise<FileSystemEntry[]>((ok, fail) => reader.readEntries(ok, fail))
      if (entries.length === 0) return
      for (const child of entries) await readEntry(child, path + '/', result)
    }
  }
}

export async function collectDrop(data: DataTransfer): Promise<Picked[]> {
  // 拖放事件结束后浏览器会清空 DataTransfer，必须在第一次 await 前取到所有句柄。
  const entries = Array.from(data.items ?? []).filter(i => i.kind === 'file').map(i => i.webkitGetAsEntry?.())
  if (!entries.length || entries.every(entry => !entry)) return asPicked(data.files)
  const result: Picked[] = []
  for (const entry of entries) {
    if (!entry) throw new Error('无法取得文件句柄')
    await readEntry(entry, '', result)
  }
  return result
}

export function planFiles(files: Picked[], docs: DocumentEntry[]): Candidate[] {
  const existing = new Map(docs.map(doc => [doc.relative_path.normalize(), doc]))
  const seen = new Set<string>()
  const utf8 = new TextEncoder()
  return files.map(({ file, path }) => {
    const key = path.normalize()
    const info = { file, path, existing: existing.get(key) }
    const parts = key.split('/')
    if (Array.from(path).length > 512 || /[\x00-\x1f\x7f\\:]/.test(path) ||
        parts.some(p => !p || p === '..' || p === '.' || utf8.encode(p).length > 255))
      return { ...info, state: 'failed', reason: '路径无效' }
    if (/\.doc$/i.test(key)) return { ...info, state: 'failed', reason: '旧版 DOC 请另存为 .docx' }
    if (!formatOf(parts.at(-1)!)) return { ...info, state: 'failed', reason: '格式不支持' }
    if (!file.size) return { ...info, state: 'empty', reason: '文件为空' }
    if (file.size > 10 * MiB) return { ...info, state: 'failed', reason: '超过 10 MiB' }
    if (seen.has(key)) return { ...info, state: 'skipped', reason: '本批路径重复' }
    seen.add(key)
    return { ...info, state: 'ready' }
  })
}

export function validateBatch(files: Picked[]) {
  if (files.length > 100) return '每次最多上传 100 份，请移除部分文件后分批上传。'
  if (files.reduce((n, item) => n + item.file.size, 0) > 200 * MiB) return '每批总大小不能超过 200 MiB，请分批上传。'
  return null
}

// 空文件仍列入清单，由服务端按原始位置记录失败。路径无效、超限和不支持的格式不提交。
export const inManifest = (item: Candidate) => item.state === 'ready' || item.state === 'empty'

export function prepareManifest(plan: Candidate[], policies: Map<File, Policy>): ManifestEntry[] {
  return plan.filter(inManifest).map(({ file, path, existing }) => {
    const conflict_policy = existing ? policies.get(file) ?? 'skip' : 'skip'
    return {
      relative_path: path, size_bytes: file.size, conflict_policy,
      ...(conflict_policy === 'replace' ? { expected_version_id: existing?.version_id } : {}),
    }
  })
}

export async function runUploads(positions: number[], transfer: (position: number) => Promise<void>) {
  let next = 0
  const worker = async () => {
    while (next < positions.length) await transfer(positions[next++])
  }
  await Promise.all(Array.from({ length: Math.min(3, positions.length) }, worker))
}

export function filterCatalog(docs: DocumentEntry[], search: string, filter: Filter, sort: Sort) {
  const query = search.trim().normalize().toLowerCase()
  return docs.filter(doc => {
    if (!doc.relative_path.normalize().toLowerCase().includes(query)) return false
    switch (filter.kind) {
      case 'all': return true
      case 'folder': return doc.relative_path.startsWith(filter.path + '/')
      default: return formatOf(doc.title) === filter.kind
    }
  }).sort((a, b) => {
    if (sort === 'name') return a.title.localeCompare(b.title, 'zh-CN', { numeric: true })
    if (sort === 'size') return b.size_bytes - a.size_bytes
    const seconds = Date.parse(b.uploaded_at) - Date.parse(a.uploaded_at)
    return sort === 'recent' ? seconds : -seconds
  })
}

export function sizeLabel(bytes: number) {
  if (bytes < 1024) return bytes + ' B'
  if (bytes < MiB) return (bytes / 1024).toFixed(1) + ' KiB'
  return (bytes / MiB).toFixed(1) + ' MiB'
}

const localTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', hour12: false,
})

export const dateLabel = (stamp: string) => localTime.format(new Date(stamp))
