import { describe, expect, it, vi } from 'vitest'
import {
  asPicked, collectDrop, filterCatalog, planFiles, prepareManifest, runUploads,
  validateBatch, type Picked,
} from '../src/library/files'
import type { DocumentEntry } from '../src/shared/api'
import { locate } from '../src/library/indexing'

const picked = (path: string, content = '日志'): Picked =>
  ({ path, file: new File([content], path.split('/').at(-1)!) })

const docs: DocumentEntry[] = ['开发/A.md', '会议/A.md', '开发/子目录/b.TXT'].map((path, i) => ({
  document_id: 'doc-' + i, version_id: 'ver-' + i, active_version_id: null,
  processing_mode: 'local', index_status: 'queued', index_error: null, chunk_count: 0,
  active_build_id: null, can_rollback: false,
  title: path.split('/').at(-1)!, relative_path: path,
  size_bytes: 20 - i, uploaded_at: '2026-12-1' + i + 'T12:00:00+08:00',
  uploaded_by: 'u1', space_id: 'team_a', status: 'received', media_type: 'text/plain',
}))

describe('上传预检', () => {
  it('优先保留文件夹中的相对路径，普通文件使用文件名', () => {
    const f = picked('项目/日志.md').file
    Object.defineProperty(f, 'webkitRelativePath', { value: '项目/日志.md' })
    expect(asPicked([f, picked('B.txt').file]).map(p => p.path)).toEqual(['项目/日志.md', 'B.txt'])
  })

  it('同名不同目录互不影响，批内同路径只取第一份，替换携带已见版本', () => {
    const plan = planFiles([picked('开发/A.md'), picked('会议/A.md'), picked('开发/A.md')], docs)
    expect(plan.map(x => x.existing?.version_id)).toEqual(['ver-0','ver-1','ver-0'])
    expect(plan.map(x => x.state)).toEqual(['ready','ready','skipped'])
    const items = prepareManifest(plan, new Map([[plan[0].file, 'replace']]))
    expect(items).toEqual([
      { relative_path: '开发/A.md', size_bytes: 6, conflict_policy: 'replace', expected_version_id: 'ver-0' },
      { relative_path: '会议/A.md', size_bytes: 6, conflict_policy: 'skip' },
    ])
  })

  it('预览时分别提示空文件、类型、大小和非法路径，不影响可上传文件', () => {
    const large = picked('big.txt')
    Object.defineProperty(large.file, 'size', { value: 10 * 1024 ** 2 + 1 })
    const plan = planFiles([
      picked('empty.txt', ''), picked('fake.exe'), large, picked('../a.txt'),
      picked('dir/notes.Markdown'), picked('文档/B.TXT'),
    ], [])
    expect(plan.map(x => x.state)).toEqual(['empty','failed','failed','failed','ready','ready'])
    // 空文件列入批次清单，以便后端能将失败绑定到真实位置。
    expect(prepareManifest(plan, new Map()).map(i => i.relative_path)).toEqual(['empty.txt', 'dir/notes.Markdown','文档/B.TXT'])
  })

  it('过长的路径、目录名或无有效后缀的隐藏文件不会连累批次', () => {
    const plan = planFiles([
      picked('a/'.repeat(260) + 'test.md'), picked('路'.repeat(86) + '/a.txt'),
      picked('notes:report.md'), picked('.txt'), picked('A.md'),
    ], [])
    expect(prepareManifest(plan, new Map()).map(i => i.relative_path)).toEqual(['A.md'])
  })

  it('批量上限按实际待传文件计算', () => {
    expect(validateBatch(Array.from({ length: 101 }, (_, i) => picked(i + '.txt')))).toContain('100')
    const full = Array.from({ length: 21 }, (_, i) => {
      const item = picked(i + '.txt')
      Object.defineProperty(item.file, 'size', { value: 10 * 1024 ** 2 })
      return item
    })
    expect(validateBatch(full.slice(0, 20))).toBeNull()
    expect(validateBatch(full)).toContain('200')
  })
})

describe('桌面操作', () => {
  it('定位核对字符、原文与真实行号，拒绝相同字句指向错误行', () => {
    const chunk = { ordinal: 2, heading_path: [], start_line: 3, end_line: 3, start_char: 5, end_char: 7, text: '核对' }
    const body = '核对\r\n\r核对'
    expect(locate(body, chunk)).toEqual({ start: 5, end: 7 })
    expect(locate(body, { ...chunk, start_line: 1, end_line: 1 })).toBeNull()
  })
  it('拖入文件夹时循环读取所有分页，保留嵌套目录', async () => {
    const entry = (name: string) => ({
      isFile: true, name, file: (ok: (file: File) => void) => ok(picked(name).file),
    })
    const dir = (name: string, batches: unknown[][]) => ({
      isDirectory: true, name, createReader: () => ({
        readEntries: (ok: (items: unknown[]) => void) => ok(batches.shift() || []),
      }),
    })
    const root = dir('项目', [[entry('A.md')], [dir('历史', [[entry('B.md')]])]])
    const data = { items: [{kind: 'file', webkitGetAsEntry: () => root }], files: [] } as unknown as DataTransfer
    expect((await collectDrop(data)).map(p => p.path)).toEqual(['项目/A.md', '项目/历史/B.md'])
  })

  it('按名称、相对路径、目录和格式筛选，保持源顺序不变', () => {
    expect(filterCatalog(docs, ' A.MD ', { kind: 'folder', path: '开发' }, 'recent')).toEqual([docs[0]])
    expect(filterCatalog(docs, '子目录', { kind: 'txt' }, 'recent')).toEqual([docs[2]])
    expect(filterCatalog(docs, '', { kind: 'md' }, 'recent')).toEqual([docs[1], docs[0]])
    expect(docs[0].version_id).toBe('ver-0')
  })

  it('上传并发上限为 3，乱序返回不会重复投递', async () => {
    let active = 0, high = 0
    const done: number[] = []
    const transfer = vi.fn(async (position: number) => {
      active++
      high = Math.max(high, active)
      await new Promise(resolve => setTimeout(resolve, position === 1 ? 8 : 1))
      active--
      done.push(position)
    })
    await runUploads([1,2,3,4,5,6], transfer)
    expect(high).toBe(3)
    expect(done.sort()).toEqual([1,2,3,4,5,6])
  })
})
