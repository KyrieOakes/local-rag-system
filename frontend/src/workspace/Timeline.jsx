import { useState } from "react";
import { Dialog, SearchField } from "../components/Dialog";
import Icon from "../components/Icon";
import { documentTitle } from "../presentation";
import { openGroup } from "./catalogue";
import { dayGroups, shortDate, stages } from "./events";

export function PickFiles({ groups, initial = [], onClose }) {
  const [selected, setSelected] = useState(() => new Set(initial.map(doc => doc.document_id)));
  const [query, setQuery] = useState("");
  const list = groups.flatMap(g => g.documents).filter(d =>
    (documentTitle(d.source) + " " + d.source).toLowerCase().includes(query.trim().toLowerCase()));
  function confirm() {
    openGroup("set-" + [...selected].join("."));
    onClose();
  }
  return <Dialog className="ws-pick" title="选择资料" onClose={onClose}>
    <p>在同一条时间线上查看，原文件不移动。最多选择 24 份。</p>
    <SearchField label="搜索文件或路径" value={query} onChange={setQuery}/>
    <div className="sheet-scroll">
      {list.map(doc => {
        const id = doc.document_id;
        return <label key={id} className="ws-file">
          <input type="checkbox" checked={selected.has(id)} disabled={!selected.has(id) && selected.size >= 24}
            onChange={() => {
              const next = new Set(selected);
              if (next.has(id)) next.delete(id);
              else next.add(id);
              setSelected(next);
            }}/>
          <span>{documentTitle(doc.source)}</span>
        </label>;
      })}
      {!list.length && <p className="empty">没有相关文件。</p>}
    </div>
    <footer><button className="secondary" onClick={() => setSelected(new Set())}>清空选择</button>
      <button className="primary" disabled={!selected.size || selected.size > 24} onClick={confirm}>查看 {selected.size} 份资料</button>
    </footer>
  </Dialog>;
}

function Revisions({ report, onOpen }) {
  return report.revisions.map(item => {
    const current = item.options.find(o => o.id === item.current);
    const prior = item.options.filter(o => o.id !== item.current).at(-1);
    function open(id) { onOpen(report.events.find(e => e.id === id)); }
    return <section key={item.id} className="ws-change">
      <div><Icon name="calendar" size={17}/>{item.field}已调整</div>
      <div className="ws-dates">
        <button onClick={() => open(prior.id)} title="查看早期记录">{prior.value}</button>
        <Icon name="right" size={16}/>
        <button onClick={() => open(current.id)} title="查看变更依据">{current.value}</button>
      </div>
    </section>;
  });
}

export function Timeline({ report, onOpen }) {
  const [all, setAll] = useState(false);
  const days = dayGroups(report.events, all);
  return <section className="ws-card ws-timeline">
    <div className="ws-line">
      <h2>决策时间线</h2>
      <div className="ws-options" role="group" aria-label="时间线内容">
        <button aria-pressed={!all} onClick={() => setAll(false)}>关键节点</button>
        <button aria-pressed={all} onClick={() => setAll(true)}>全部 {report.events.length}</button>
      </div>
    </div>
    <Revisions report={report} onOpen={onOpen}/>
    {!days.length && <p className="ws-foot">没有提取到事件，可以打开右侧资料阅读原文。</p>}
    <ol className="ws-days">
      {days.map(({ date, rows }) => <li key={date || "unknown"} className="ws-day">
        <h3>{shortDate(date)}</h3>
        {rows.map(e => <button className="ws-event" key={e.id} onClick={() => onOpen(e)}>
          <span className="ws-stage" data-kind={e.kind}>{stages[e.kind]}</span>
          <span>{e.quote}
            <small><Icon name="book" size={13}/>{documentTitle(e.source, { compact: true }).split("/").at(-1)}
              {e.location && " · " + e.location}<Icon name="right" size={12}/></small>
          </span>
        </button>)}
      </li>)}
    </ol>
    <p className="ws-foot">按原文标注日期排序。分类为自动识别，点击记录可核对原句。
      {report.omitted > 0 && "受展示上限影响，另有 " + report.omitted + " 条匹配记录未展示。"}</p>
  </section>;
}

export function Conflicts({ report, choices, onChoose, onOpen }) {
  return report.conflicts.map(item => {
    const picked = choices[item.id];
    return <section key={item.id} className="ws-card ws-panel ws-conflict" data-picked={!!picked}>
      <div className="ws-line">
        <h2><Icon name={picked ? "check" : "info"} size={18}/>{item.field} · {picked ? "个人选择" : "待核对"}</h2>
        {picked && <button className="ws-link" onClick={() => onChoose(item.id, null)}>撤销</button>}
      </div>
      <p>{picked ? "仅在本浏览器的这版资料上生效，原文已保留。" : "记录说法不一，暂时无法确认。你可以先核对原文，再选择这次采用的记录。"}</p>
      {item.options.map(o => {
        const event = report.events.find(e => e.id === o.id);
        return <div key={o.id} className="ws-fact">
          <button onClick={() => onOpen(event)} title="核对原文">
            <strong>{o.value} <Icon name="right" size={14}/></strong>
            <small>{event.date || "日期未注明"} · {documentTitle(event.source, { compact: true }).split("/").at(-1)}</small>
          </button>
          <button className="ws-link" aria-label={(picked === o.id ? "已选" : "暂用") + o.value}
            aria-pressed={picked === o.id} onClick={() => onChoose(item.id, o.id)}>
            {picked === o.id ? <><Icon name="check" size={14}/>已选</> : "暂用这条"}
          </button>
        </div>;
      })}
    </section>;
  });
}
