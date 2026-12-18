import { useEffect, useEffectEvent, useRef, useState } from 'react'
import { ChartColumn, Download, RefreshCw } from 'lucide-react'
import {
  ApiError, errorText, exportUsage, getUsage, splashModel, type Session, type UsageEvent, type UsageQuery,
  type UsageReport, type UsageStats,
} from './shared/api'
import Dialog from './shared/Dialog'

const groups = { model: '模型', day: '日期', operation: '操作', profile: '配置', run: '实验批次' }
const scopes = { app: '应用', evaluation: '评测', all: '应用与评测' }
const statuses = { success: '成功', failed: '失败', pending: '处理中', unknown: '未确认' }
const operations: Record<string, string> = {
  judge_write: '归纳回答', judge_verify: '转述核验', judge_followup: '追问判断', judge_review: '证据复核',
  judge_intent: '意图判断', judge_evidence: '证据判读',
  embedding: '入库向量化', query_embedding: '问题向量化', rerank: '精排',
  'query.plan': '问题规划', 'query.answer': '生成回答', 'reading.summary': '逐份总结',
}
const operationLabel = (value: string) => Object.hasOwn(operations, value) ? operations[value] : value
const number = new Intl.NumberFormat('zh-CN', { maximumSignificantDigits: 12 })
const duration = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 })
const time = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', dateStyle: 'short', timeStyle: 'medium', hour12: false,
})

function value(n: number | null) {
  return n == null ? '未知' : number.format(n)
}

function Totals({ row }: { row: UsageStats | UsageEvent }) {
  const stats = 'calls' in row ? row : null
  function coverage(missing?: number) {
    if (!stats || !missing) return null
    return <small>已知 {stats.calls - missing}/{stats.calls}</small>
  }
  return <>
    <td>{value(row.input_tokens)} / {value(row.output_tokens)}
      {row.cached_tokens != null && row.cached_tokens > 0 && <small>含缓存命中 {value(row.cached_tokens)}</small>}</td>
    <td>{value(row.total_tokens)}{coverage(stats?.missing_tokens)}</td>
    <td>{value(row.estimated_cny)}{coverage(stats?.unpriced)}</td>
    <td>{value(row.actual_cny)}{coverage(stats?.unbilled)}</td>
  </>
}

function TotalHeadings() {
  return <>
    <th>输入 / 输出 Token</th><th>合计 Token</th><th>标价估算（元）</th><th>实扣（元）</th>
  </>
}

function StatRow({ label, row }: { label: string; row: UsageStats }) {
  return <tr>
    <th scope="row" title={label}>{label}</th>
    <td>{value(row.calls)}</td>
    <td>{value(row.succeeded)} / {value(row.failed)} / {value(row.unknown)}</td>
    <td>{value(row.retries)}</td>
    <td>{row.avg_latency_ms == null ? '未知' : duration.format(row.avg_latency_ms)}</td>
    <Totals row={row} />
  </tr>
}

function DetailRow({ event }: { event: UsageEvent }) {
  return <tr>
    <th scope="row" title={event.event_id}>{time.format(new Date(event.started_at))}
      {event.trace_id && <small title={event.trace_id}>追踪 {event.trace_id.slice(0, 8)}</small>}
    </th>
    <td>{event.model}<small>{event.provider === 'splash' ? '本机 Qwen4 · Splash' : event.provider}</small></td>
    <td title={event.operation}>{operationLabel(event.operation)}<small>{scopes[event.scope]}</small></td>
    <td>{statuses[event.status]}<small>第 {event.attempt} 次</small></td>
    <td>{event.profile || '—'}<small>{event.run_id || '—'}</small></td>
    <td>{value(event.latency_ms)}</td>
    <Totals row={event} />
  </tr>
}

function UsageTables({ report, group }: { report: UsageReport; group: string }) {
  if (!report.summary.calls) return <p className="no-results">暂无调用记录</p>
  return <>
    <div className="usage-table">
      <table aria-label="用量对比">
        <thead><tr>
          <th>{group}</th><th>请求</th><th>成功 / 失败 / 未确认</th><th>重试</th><th>平均耗时 ms</th>
          <TotalHeadings />
        </tr></thead>
        <tbody>
          <StatRow label="合计" row={report.summary} />
          {report.groups.map(row => <StatRow key={row.label} label={group === groups.operation
            ? operationLabel(row.label) : group === groups.model && row.label === splashModel
              ? '本机 Qwen4 · ' + row.label : row.label} row={row} />)}
        </tbody>
      </table>
    </div>
    {!!report.recent.length && <details>
      <summary>最近请求明细（{report.recent.length} 条）</summary>
      <div className="usage-table">
        <table aria-label="请求明细">
          <thead><tr>
            <th>时间（上海）</th><th>模型 / 提供商</th><th>操作 / 范围</th><th>状态</th><th>配置 / 批次</th><th>耗时 ms</th>
            <TotalHeadings />
          </tr></thead>
          <tbody>{report.recent.map(event => <DetailRow key={event.event_id} event={event} />)}</tbody>
        </table>
      </div>
    </details>}
  </>
}

interface Props {
  session: Session
  onClose: () => void
  traceId?: string
  onInvalid?: (error: ApiError) => void
}

export function TraceUsage({ session, traceId, onInvalid }: Required<Omit<Props, 'onClose'>>) {
  const [opened, setOpened] = useState(false)
  return <>
    <button className="link" title={'追踪编号 ' + traceId} onClick={() => setOpened(true)}><ChartColumn />本次用量</button>
    {opened && <Usage key={traceId} session={session} traceId={traceId} onClose={() => setOpened(false)} onInvalid={onInvalid} />}
  </>
}

export default function Usage({ session, onClose, traceId, onInvalid }: Props) {
  const [query, setQuery] = useState<UsageQuery>(traceId
    ? { days: 0, group_by: 'operation', scope: 'all', trace_id: traceId }
    : { days: 30, group_by: 'model', scope: 'app' })
  const invalidate = useEffectEvent((error: ApiError) => onInvalid?.(error))
  const [report, setReport] = useState<UsageReport | null>(null)
  const [error, setError] = useState('')
  const [downloading, setDownloading] = useState(false)
  const active = useRef<AbortController | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    active.current = controller
    setReport(null)
    setError('')
    setDownloading(false)
    getUsage(session, query, signal).then(result => {
      if (!signal.aborted) setReport(result)
    }).catch(err => {
      if (!signal.aborted && err instanceof ApiError && [401,403].includes(err.status)) invalidate(err)
      if (!signal.aborted) setError(errorText(err))
    })
    return () => controller.abort()
  }, [session, query])

  async function download() {
    const signal = active.current?.signal
    if (!signal || signal.aborted || downloading) return
    setDownloading(true)
    setError('')
    try {
      const csv = await exportUsage(session, query, signal)
      if (signal.aborted) return
      const anchor = document.createElement('a')
      const url = URL.createObjectURL(csv)
      anchor.href = url
      anchor.download = 'myrag-usage-' + session.space_id + '-' + (traceId ?? (query.scope + '-' + (query.days || 'all'))) + '.csv'
      anchor.click()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (err) {
      if (signal.aborted) return
      if (err instanceof ApiError && [401,403].includes(err.status)) {
        setReport(null)
        onInvalid?.(err)
      }
      setError(errorText(err))
    } finally {
      if (!signal.aborted) setDownloading(false)
    }
  }

  return <Dialog className="usage" title={traceId ? '本次用量' : '模型用量'} onClose={onClose}>
    <div className="usage-content">
      <div className="tools">
        <strong>{session.space_id}</strong>
        {traceId ? <span>追踪编号　{traceId}</span> : <>
        <select aria-label="统计时间" value={query.days}
          onChange={e => setQuery({ ...query, days: Number(e.target.value) as UsageQuery['days'] })}>
          {[7,30,90].map(days => <option key={days} value={days}>最近 {days} 天</option>)}
          <option value={0}>全部时间</option>
        </select>
        <select aria-label="数据范围" value={query.scope}
          onChange={e => setQuery({ ...query, scope: e.target.value as UsageQuery['scope'] })}>
          {Object.entries(scopes).map(([key, text]) => <option key={key} value={key}>{text}</option>)}
        </select>
        </>}
        <select aria-label="分组对比" value={query.group_by}
          onChange={e => setQuery({ ...query, group_by: e.target.value as UsageQuery['group_by'] })}>
          {Object.entries(groups).map(([key, text]) => <option key={key} value={key}>按{text}对比</option>)}
        </select>
        <div className="grow" />
        <button className="icon" aria-label="刷新模型用量" title="刷新模型用量"
          onClick={() => setQuery({ ...query })}><RefreshCw /></button>
        <button className="secondary" disabled={downloading || !report?.summary.calls} onClick={download}>
          <Download />{downloading ? '下载中' : '下载 CSV'}
        </button>
      </div>
      <p>{traceId ? '仅统计当前账号在此空间与该追踪编号关联的模型请求。' : '按上海自然日统计当前账号在此空间的实际 HTTP 请求。'}
        重试计入总数并单列，未确认包含处理中的请求。</p>
      <p>服务商未返回的用量标记为未知，合计仅含已知部分。标价估算与账单实扣分开显示。CSV 包含筛选范围内的全部明细。</p>
      {error && <div className="notice" role="alert">{error}</div>}
      {report ? <UsageTables report={report} group={groups[query.group_by]} />
        : !error && <p role="status">正在读取模型用量…</p>}
    </div>
  </Dialog>
}
