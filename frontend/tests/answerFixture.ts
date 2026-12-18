import type { QueryResult, ReadingTask } from '../src/query/api'

export const models = {
  default_id: '1', default_configured: true, models: [
    { id: '1', display_name: '千问 A', configured: true },
    { id: '3', display_name: '未配置模型', configured: false },
    { id: '6', display_name: '千问 B', configured: true },
  ],
}
export const source = {
  id: 's1', document_id: 'log', version_id: 'published', build_id: 'index1', filename: '开发.md', title: '开发记录',
  quote: '建议周五上线。', locator: { start_line: 2, end_line: 2, start_char: 3, end_char: 10 },
}
export const claim = { id: 'c1', text: '计划周五上线，仍待确认。', source_ids: ['s1'] }
export const coverage = { matched: 2, read: 1, supported: 1, failed: 1, pending: 0, skipped: 0 }

export function result(request_id: string): QueryResult {
  return {
    request_id, operation: 'overview', status: 'partial', route: 'knowledge', model_id: '1',
    scope: { date_field: 'business_date', date_from: '2026-12-12', date_to: '2026-12-12' },
    coverage, matched_ids: ['log', 'log2'], read_ids: ['log'], documents: [source], message: '仅部分资料可用。',
    claims: [claim], sources: [source], warnings: ['第二份暂时无法读取。'], clarification: null,
  }
}

export function task(): ReadingTask {
  return {
    task_id: 'task-a', batch_id: 'only-batch', status: 'running',
    result: { ...result('reading-report'), operation: 'summary' },
    items: [
      { position: 1, filename: '开发.md', status: 'read', message: '' },
      { position: 2, filename: '空.txt', status: 'failed', message: '空文件无法读取' },
    ],
  }
}

export const frame = (request_id: string, seq: number, type: string, data: object) =>
  'event: ' + type + '\r\ndata: ' + JSON.stringify({ request_id, seq, timestamp: '2026-12-16', ...data }) + '\r\n\r\n'
export const eventStream = (data: ReadableStream<Uint8Array> | string) =>
  new Response(data, { headers: { 'Content-Type': 'text/event-stream; charset=utf-8' } })
