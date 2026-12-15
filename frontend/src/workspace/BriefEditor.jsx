import { useContext, useEffect, useRef, useState } from "react";
import { workspaceRequest } from "../api";
import { ReadingContext } from "../components/readingContext";
import { Dialog, IconButton } from "../components/Dialog";
import CopyButton from "../components/CopyButton";
import Icon from "../components/Icon";
import { openGroup } from "./catalogue";
import { refsFor, stages } from "./events";
import { asMarkdown, changed, downloadBrief, editable, lineKey, listItems, modes, openBrief, weekLabel } from "./brief";
import "./brief.css";

// Tab memory only. A new document version or choice creates a separate draft.
// No source text, edits, or notes are persisted in URLs or browser storage.
const drafts = new Map();
const originLabel = { ai: "AI 整理", quote: "原句", prompt: "建议提问", review: "需核对" };

function DraftLine({ row, report, onInspect, draft, onUpdate, editing }) {
  const key = lineKey(row);
  const checked = draft.done.includes(key);
  const changed = Object.hasOwn(draft.edits, key);
  const text = changed ? draft.edits[key] : row.text;
  function toggle() {
    onUpdate({ done: checked ? draft.done.filter(k => k !== key) : [...draft.done, key] });
  }
  function edit(value) {
    const edits = { ...draft.edits };
    if (value === row.text) delete edits[key];
    else edits[key] = value;
    onUpdate({ edits });
  }
  const refs = row.refs.map(id => report.events.find(e => e.id === id));
  return <div className="bf-line" data-checked={checked}>
    {row.kind === "task" ? <input type="checkbox" checked={checked} onChange={toggle}
      aria-label={"标记已跟进 " + row.text}/> : <i aria-hidden="true"/>}
    <div>
      {editing && editable(row) ?
        <textarea aria-label={"编辑 " + row.text} value={text} onChange={e => edit(e.target.value)}
          onBlur={() => { if (!text.trim()) edit(row.text); }} maxLength={700} rows={2}/> : <p>{text}</p>}
      <div className="bf-refs">
        <span>{changed ? "个人编辑" : originLabel[row.origin]}{row.kind === "rejected" && " · " + stages.rejected}</span>
        {refs.map(e => <button key={e.id} onClick={() => onInspect(e)} title={"查看原句 · " + e.quote}>
          <Icon name="book" size={13}/><span>{e.source.split("/").at(-1)} · {e.date || "日期未注明"}</span>
        </button>)}
        {changed && editing && <button onClick={() => edit(row.text)}>恢复原稿</button>}
      </div>
    </div>
  </div>;
}

function Draft({ group, report, draft, editing, setEditing, onInspect, onUpdate }) {
  const { result } = draft;
  if (!result.sections.length) return <div className="bf-welcome">
    <Icon name="calendar" size={32}/><h2>没有能放进这份稿子的记录</h2>
    <p>{result.mode === "weekly" ? "所选七天里没有注明日期的记录。试试其他截止日，或切换到项目交接。" :
      "请回到时间线查看资料，或另外选一组文件。"}</p></div>;
  const items = listItems(result);
  const taskCount = items.filter(row => row.kind === "task").length;
  const markdown = asMarkdown(group.name, report, draft);
  const title = group.name + " · " + result.title;
  return <>
    <div className="bf-title">
      <h2>{title}</h2>
      <div className="bf-tools">
        <button className="ws-link" onClick={() => setEditing(!editing)}>
          <Icon name={editing ? "check" : "write"} size={15}/>{editing ? "完成编辑" : "编辑"}</button>
        <CopyButton label="复制简报" text={markdown}/>
        <IconButton label="下载 Markdown" name="download" size={17} onClick={() => downloadBrief(title, markdown)}/>
      </div>
    </div>
    <div className="bf-meta">
      {result.period && <span>{weekLabel(result.period.end)}</span>}
      <span>{items.length} 条内容</span>
      {taskCount > 0 && <span>已跟进 {draft.done.length} / {taskCount}</span>}
      {result.ai_count > 0 && <span>含 AI 整理</span>}
    </div>
    {result.fallback && <p className="bf-callout" role="status">这次没有可核对的 AI 改写，已按原文整理。</p>}
    {result.sections.map(section => <section key={section.name} data-section={section.name}>
      <h3>{section.title}</h3>
      {section.items.map(row => <DraftLine key={lineKey(row)} row={row} report={report} draft={draft}
        onInspect={onInspect} onUpdate={onUpdate} editing={editing}/>)}
    </section>)}
    <textarea className="bf-note" rows={2} aria-label="个人备注" value={draft.note} maxLength={1800}
      onChange={e => onUpdate({ note: e.target.value })} placeholder="添加个人备注，会随简报一起导出…"/>
    <div className="bf-bottom">
      <span>草稿只在本页保留，刷新前请导出。勾选只记录个人跟进情况。</span>
      <button className="ws-light" onClick={() => downloadBrief(title, markdown)}><Icon name="download" size={16}/>导出 Markdown</button>
    </div>
  </>;
}

function remembered(key) {
  return drafts.get(key) || null;
}

export default function BriefEditor({ cacheKey, group, report, choices, mode, onInspect }) {
  const { remote, label, provider } = useContext(ReadingContext);
  const [draft, setDraft] = useState(() => remembered(cacheKey));
  const [focus, setFocus] = useState(draft?.params.focus || "");
  const latest = report.events.findLast(e => e.date)?.date;
  const [end, setEnd] = useState(draft?.params.week_ending || latest || "");
  const [ai, setAi] = useState(draft?.params.use_ai ?? true);
  const [consent, setConsent] = useState(false);
  const [needsConsent, setNeedsConsent] = useState(false);
  const [editing, setEditing] = useState(false);
  const [replace, setReplace] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const task = useRef(null);
  const sheet = useRef(null);
  const weekly = mode === "weekly";
  const confirm = ai && (remote || needsConsent);
  const mismatch = draft && (draft.params.focus !== focus.trim() || draft.params.use_ai !== ai
    || (weekly && draft.params.week_ending !== end));
  const available = weekly ? weekLabel(end) : "";
  const { conflicts, events } = report;
  useEffect(() => () => task.current?.abort(), []);
  useEffect(() => {
    if (!draft) return;
    if (drafts.size >= 12 && !drafts.has(cacheKey)) drafts.delete(drafts.keys().next().value);
    drafts.set(cacheKey, draft);
  }, [cacheKey, draft]);

  async function generate() {
    setReplace(false);
    if (task.current) return;
    if (ai && !provider) {
      setError("无法确认回答模型，请先检查服务，或关闭 AI 整理。");
      return;
    }
    const controller = new AbortController();
    task.current = controller;
    setLoading(true);
    setError("");
    const params = { documents: refsFor(group.documents), mode, revision: report.revision, choices,
      use_ai: ai, focus: focus.trim(), ...(weekly ? { week_ending: end } : {}) };
    try {
      const result = await workspaceRequest("brief", { ...params, provider, allow_remote: confirm && consent }, controller.signal);
      if (controller.signal.aborted) return;
      if (result.revision !== report.revision || listItems(result).some(row =>
        !row.refs.length || row.refs.some(id => !events.some(e => e.id === id)))) {
        throw new Error("原文位置发生变化，请刷新工作台。");
      }
      setDraft({ result, params, edits: {}, done: [], note: "" });
      setEditing(false);
      requestAnimationFrame(() => {
        const scroller = sheet.current?.closest(".ws-scroll");
        if (!scroller) return;
        if (scroller.clientWidth > 840) scroller.scrollTop = 0;
        else sheet.current.scrollIntoView({ block: "start" });
      });
    } catch (e) {
      if (!controller.signal.aborted) {
        if (e.cause?.response?.status === 403) setNeedsConsent(true);
        setError(e.message);
      }
    } finally {
      if (!controller.signal.aborted) {
        task.current = null;
        setLoading(false);
      }
    }
  }

  function stop() {
    task.current?.abort();
    task.current = null;
    setLoading(false);
  }

  return <div className="bf-layout">
    <div className="bf-setup ws-card">
      <h2>整理成什么？</h2>
      <div role="group" className="bf-modes" aria-label="简报类型">
        {Object.entries(modes).map(([id, details]) => <button key={id} disabled={loading}
          aria-pressed={id === mode} onClick={() => openBrief(group.id, id)}>
          <Icon name={details.icon} size={17}/>{details.title}
          {id === mode && <Icon name="check" size={16}/>}
        </button>)}
      </div>
      <label>重点关注 <span>可选</span>
        <textarea value={focus} onChange={e => setFocus(e.target.value)} rows={2} maxLength={180}
          disabled={loading} placeholder="例如，上线风险和验收安排"/>
      </label>
      {weekly && <label>周报截止日
        <input type="date" min="0001-01-07" max="9999-12-31" value={end} disabled={loading}
          onChange={e => setEnd(e.target.value)}/>
        <small>{available || "请选择一个截止日"}{latest && end === latest && " · 最新记录"}</small>
      </label>}
      <label className="bf-toggle">
        <input type="checkbox" role="switch" aria-label="用 AI 整理" checked={ai} disabled={loading} onChange={e => setAi(e.target.checked)}/>
        <span>用 AI 整理</span><span>{ai ? label : "按原文"}</span>
      </label>
      {confirm && <label className="bf-consent"><input type="checkbox" checked={consent}
        onChange={e => setConsent(e.target.checked)}/>同意将关注点和相关原文发给云端模型</label>}
      {loading ? <button className="ws-light" onClick={stop}>停止生成</button> :
        <button className="ws-primary" disabled={(weekly && !available) || (confirm && !consent) || !events.length}
          onClick={() => changed(draft) ? setReplace(true) : generate()}>
          <Icon name={ai ? "spark" : "write"} size={17}/>{draft ? "重新生成" : "生成草稿"}</button>}
      <p>{group.documents.length} 份资料 · {events.length} 条时间线记录
        {weekly && <span>不含 {events.filter(e => !e.date).length} 条未标日期的记录</span>}
        {!!conflicts.length && <button className="ws-link" onClick={() => openGroup(group.id)}>
          {conflicts.length} 处说法有分歧，回时间线核对<Icon name="right" size={12}/></button>}</p>
      {report.omitted > 0 && <p>受展示上限影响，另有 {report.omitted} 条匹配记录未纳入。</p>}
      {error && <p role="alert">{error}</p>}
    </div>
    <div className="bf-sheet ws-card" ref={sheet}>
      {loading && <p role="status" className="bf-callout">正在整理资料，逐条核对出处…</p>}
      {mismatch && !loading && <p className="bf-callout">仍显示上次草稿。重新生成后应用新设置。</p>}
      {draft ? <div inert={loading}><Draft draft={draft} group={group} report={report} onInspect={onInspect}
        editing={editing} setEditing={setEditing} onUpdate={fields => setDraft(d => ({ ...d, ...fields }))}/></div> :
        <div className="bf-welcome">
          <span><Icon name={modes[mode].icon} size={32}/></span>
          <h2>{modes[mode].title}</h2><p>{modes[mode].description}</p>
          <small>每条内容都能回到原文。可编辑、复制或下载。</small>
        </div>}
    </div>
    {replace && <Dialog title="替换当前草稿？" onClose={() => setReplace(false)}>
      <p>重新生成会替换本稿的编辑、备注和勾选。其他类型的草稿会保留。</p>
      <footer><button data-focus className="secondary" onClick={() => setReplace(false)}>保留草稿</button>
        <button className="primary" onClick={generate}>替换草稿</button></footer>
    </Dialog>}
  </div>;
}
