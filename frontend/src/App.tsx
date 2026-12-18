import { useEffect, useEffectEvent, useState } from 'react'
import { ChevronDown, ChevronRight, ChevronUp, PanelLeft, Cpu, Bot, Database, HardDrive, LoaderCircle, LockKeyhole, RefreshCw } from 'lucide-react'
import { ApiError, checkHealth, errorText, login, type Session, type Health } from './shared/api'
import Dialog from './shared/Dialog'
import Library, { type Page } from './library/Library'
import { dateLabel } from './library/files'
import { useModels } from './query/Models'

type User = Session['user_id']

function useHealth(session: Session | null, onExpired: () => void) {
  const expire = useEffectEvent(onExpired)
  const [health, setHealth] = useState<Health | null>(null)
  const [checking, setChecking] = useState(true)
  const [checkedAt, setCheckedAt] = useState('')
  const [refresh, setRefresh] = useState(0)
  const check = () => setRefresh(n => n + 1)

  useEffect(() => {
    const controller = new AbortController()
    let timer: number
    const ping = async () => {
      setChecking(true)
      try {
        const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(8000)])
        const response = await checkHealth(signal, session, session ? 'authenticated' : 'public-fallback')
        if (!controller.signal.aborted) setHealth(response)
      } catch (error) {
        if (controller.signal.aborted) return
        if (session && error instanceof ApiError && [401,403].includes(error.status)) {
          // 先卸载工作区。清除会话后下一次检查只读取公开服务状态。
          setHealth(null)
          expire()
        } else setHealth({ status: 'unavailable', database: false, storage: false })
      } finally {
        if (!controller.signal.aborted) {
          setChecking(false)
          setCheckedAt(new Date().toISOString())
          timer = window.setTimeout(ping, 30_000)
        }
      }
    }
    void ping()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [refresh, session])

  return { health, checking, check, checkedAt, refresh }
}

function Workspace({ user, switchUser }: { user: User; switchUser: (user: User) => void }) {
  const [session, setSession] = useState<Session | null>(null)
  const [page, setPage] = useState<Page>('问答')
  const [expired, setExpired] = useState(false)
  const [collapsed, setCollapsed] = useState(false)
  const [details, setDetails] = useState(false)
  const { health, checking, check, checkedAt, refresh } = useHealth(session, () => {
    setExpired(true)
    setDetails(false)
    setSession(null)
    setPage('问答')
  })
  const models = useModels(session, refresh)
  const [error, setError] = useState('')
  const [attempt, retry] = useState(0)
  const ready = health?.status === 'ok'
  const paused = ready && health.worker?.online === false
  const limited = ready && session && !models.loading && !models.registry?.default_configured
  useEffect(() => { document.title = (page === '资料库' ? '我的文档' : page) + ' · myRAG' }, [page])

  useEffect(() => {
    if (expired || session || !ready) return
    const controller = new AbortController()
    setError('')
    login(user, controller.signal).then(result => {
      if (!controller.signal.aborted) setSession(result)
    }).catch(err => {
      if (!controller.signal.aborted) setError(errorText(err))
    })
    return () => controller.abort()
  }, [attempt, user, session, ready, expired])

  function reconnect() {
    setExpired(false)
    setPage('问答')
    setSession(null)
    retry(n => n + 1)
    check()
  }

  const toggleLabel = collapsed ? '展开侧栏' : '收起侧栏'
  return <div className={'workspace' + (collapsed ? ' collapsed' : '')}>
    <header>
      <div className="brand">
        <img src="/mark.svg" alt="" /><span>myRAG</span>
        <button className="icon" aria-label={toggleLabel} title={toggleLabel} aria-expanded={!collapsed}
          onClick={() => setCollapsed(!collapsed)}><PanelLeft /></button>
      </div>
      <div className={'topbar' + (page === '问答' ? ' chat-account' : '')}>
        {page !== '问答' && <div className="crumb"><LockKeyhole />个人空间<ChevronRight />
          <strong>{page === '资料库' ? '我的文档' : page}</strong></div>}
        <div className="account" title={(session?.display_name ?? '演示账号') + ' · ' + (session?.space_id ?? '本地演示')}>
          <span className="avatar">{user.toUpperCase()}</span>
          <span className="sr-only">{session?.space_id ?? '本地演示'}</span>
          <ChevronDown />
          <select aria-label="切换演示账号" value={user} onChange={e => switchUser(e.target.value as User)}>
            <option value="u1">演示账号 u1 · team_a</option>
            <option value="u2">演示账号 u2 · team_x</option>
          </select>
        </div>
      </div>
    </header>

    {session ? <Library session={session} available={ready} reconnect={reconnect}
      page={page} setPage={setPage} models={models} collapsed={collapsed} expand={() => setCollapsed(false)} /> :
      <main className="gate">
        {expired ? <div className="problem">
          <LockKeyhole />
          <h2>会话已失效</h2>
          <p>已清除旧资料和查询结果。请确认当前账号后重新进入。</p>
          <button className="secondary" disabled={checking} onClick={ready ? reconnect : check}>
            <RefreshCw />{ready ? '重新进入资料库' : '重新检查'}
          </button>
        </div> : !health || (ready && !error) ? <p role="status"><LoaderCircle className="spin" />正在打开资料库…</p> :
          <div className="problem">
            <Database />
            <h2>{ready ? '暂时无法进入资料库' : '本地服务暂不可用'}</h2>
            <p>{ready ? error : '请检查 API 服务、数据库和原件存储。恢复后将自动连接。'}</p>
            <button className="secondary" disabled={checking} onClick={reconnect}><RefreshCw />重新检查</button>
          </div>}
      </main>}

    <footer className="service">
      <button onClick={() => setDetails(true)} aria-expanded={details} title="查看服务状态" aria-label="查看服务状态" aria-describedby="service-status">
        <i className={'light ' + (paused || limited ? 'unavailable' : health?.status ?? '')} />
        <span id="service-status" role="status">{!health ? '正在检查服务' : paused ? '入库暂停' : limited
          ? '部分可用' : ready ? '本地服务正常' : '服务暂不可用'}</span>
        <ChevronUp />
      </button>
    </footer>
    {details && <Dialog title="本地服务状态" className="details health-popover" onClose={() => setDetails(false)}>
      <div className="status-body">
        <div><Database />数据库<span>{health?.database ? '可用' : '未连接'}</span></div>
        <div><HardDrive />原件存储<span>{health?.storage ? '可用' : '未连接'}</span></div>
        {health?.worker && <>
          <div><Cpu />Worker<span>{health.worker.online ? '在线' : '离线'}
            {session && health.worker.pending != null && ' · 待处理 ' + health.worker.pending + ' 项'}
          </span></div>
          {session && health.worker.last_success &&
            <small>最近成功（上海）　{dateLabel(health.worker.last_success)}</small>}
        </>}
        {!health?.worker && <div><Cpu />Worker<span>状态未知</span></div>}
        {session && <>
          <div><Bot />回答模型<span>{models.loading ? '读取中' : !models.registry ? '配置读取失败'
            : models.registry.default_configured ? '默认模型已配置' : '默认模型未配置'}</span></div>
          {models.model?.display_name && <small>当前选择 · {models.model.display_name}</small>}
          <small>向量模型 · 本机 Qwen3 Embedding 4B</small>
          <small>仅检查后端配置，不向模型发送测试请求。</small>
        </>}
        {!ready && <p>请检查本地数据库与原件存储。</p>}
        {paused && <p>原件仍可上传和预览。请启动 Worker，恢复后继续入库和总结。</p>}
        {checkedAt && <small>最近检查（上海）　{dateLabel(checkedAt)}</small>}
      </div>
      <div className="dialog-foot">
        <button className="secondary" disabled={checking} onClick={check}><RefreshCw className={checking ? 'spin' : ''} />重新检查</button>
      </div>
    </Dialog>}
  </div>
}

const accountKey = 'myrag.demo.user'

function initialUser(): User {
  try {
    return sessionStorage.getItem(accountKey) === 'u2' ? 'u2' : 'u1'
  } catch {
    return 'u1'
  }
}

export default function App() {
  const [user, setUser] = useState<User>(initialUser)
  function switchUser(next: User) {
    setUser(next)
    try {
      sessionStorage.setItem(accountKey, next)
    } catch {
      // 浏览器禁止存储时仍允许切换，仅在刷新后恢复默认演示账号。
    }
  }
  // 切换账号时销毁整个界面及其请求，旧目录、预览和传输状态均不跨空间复用。
  return <Workspace key={user} user={user} switchUser={switchUser} />
}
