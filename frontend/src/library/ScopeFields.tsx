import type { DocumentEntry, SearchScope } from '../shared/api'

export function selectedScope(filters: SearchScope): SearchScope {
  const selected = filters.document_ids ?? []
  return {
    date_field: filters.date_field,
    date_from: filters.date_from || undefined,
    date_to: filters.date_to || undefined,
    project: filters.project?.trim() || undefined,
    kind: filters.kind?.trim() || undefined,
    uploaded_by_me: filters.uploaded_by_me || undefined,
    batch_id: filters.batch_id || undefined,
    document_ids: selected.length ? selected : undefined,
  }
}

interface Props {
  filters: SearchScope
  docs: DocumentEntry[]
  lastBatch: string
  update: (change: Partial<SearchScope>) => void
}

export default function ScopeFields({ filters, docs, lastBatch, update }: Props) {
  const published = docs.filter(doc => doc.active_version_id && doc.active_build_id)
  const selected = filters.document_ids ?? []
  return <>
    <div className="search-filters">
      <label>日期依据<select value={filters.date_field} onChange={e => update({ date_field: e.target.value as SearchScope['date_field'] })}>
        <option value="business_date">工作日期</option><option value="uploaded_at">上传时间</option>
      </select></label>
      <label>开始日期<input type="date" value={filters.date_from ?? ''} max={filters.date_to || undefined}
        onChange={e => update({ date_from: e.target.value })} /></label>
      <label>结束日期<input type="date" value={filters.date_to ?? ''} min={filters.date_from || undefined}
        onChange={e => update({ date_to: e.target.value })} /></label>
      <label>项目<input placeholder="不限" value={filters.project ?? ''} onChange={e => update({ project: e.target.value })} /></label>
      <label>资料类型<input list="search-kinds" placeholder="不限" value={filters.kind ?? ''} onChange={e => update({ kind: e.target.value })} /></label>
      <datalist id="search-kinds"><option value="开发日志" /><option value="会议纪要" /></datalist>
    </div>
    <div className="search-checks">
      <label><input type="checkbox" checked={!!filters.uploaded_by_me} onChange={e => update({ uploaded_by_me: e.target.checked })} />仅我上传</label>
      {lastBatch && <label><input type="checkbox" checked={!!filters.batch_id}
        onChange={e => update({ batch_id: e.target.checked ? lastBatch : undefined })} />仅本次会话最近一批</label>}
    </div>
    <details>
      <summary>限定资料（{selected.length ? '已选 ' + selected.length + ' 份' : '不限'}）</summary>
      <div className="source-list">
        {!published.length && <small>暂无已发布资料。</small>}
        {published.map(doc => <label key={doc.document_id}><input type="checkbox" checked={selected.includes(doc.document_id)}
          onChange={e => update({ document_ids: e.target.checked
            ? [...selected, doc.document_id] : selected.filter(id => id !== doc.document_id) })} />
          {doc.relative_path}
        </label>)}
      </div>
    </details>
  </>
}
