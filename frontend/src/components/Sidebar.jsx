import { useState } from "react";
import { historyContext, historyGroups, historyTitle, searchChats } from "../presentation";
import { ConfirmDelete, Dialog, IconButton, SearchField } from "./Dialog";
import Icon from "./Icon";

const modifier = /Mac|iPhone|iPad/.test(navigator.platform) ? "⌘" : "Ctrl ";

function ChatTitle({ chat }) {
  const context = historyContext(chat);
  return <span className="chat-title">
    <span>{chat.title || "未命名"}</span>
    {context && <span className={chat.awaiting_choice ? "pending" : ""}>{context}</span>}
  </span>;
}

export function HistorySearch({ items, onSelect, onClose }) {
  const [term, setTerm] = useState("");
  const results = searchChats(items, term);
  function move(event) {
    if (event.nativeEvent.isComposing || event.keyCode === 229 || event.altKey || event.metaKey ||
        event.ctrlKey || event.shiftKey || !["ArrowDown", "ArrowUp"].includes(event.key)) return;
    const controls = [...event.currentTarget.querySelectorAll('input[type="search"], .sheet-scroll button')];
    const index = controls.indexOf(event.target);
    if (index < 0) return;
    const next = controls[index + (event.key === "ArrowDown" ? 1 : -1)];
    if (next) {
      event.preventDefault();
      next.focus();
    }
  }
  return (
    <Dialog title="搜索对话" onClose={onClose} className="history-search" onKeyDown={move}>
      <SearchField value={term} onChange={setTerm} label="搜索标题、项目或会议"
        onSubmit={() => { if (results.length) onSelect(results[0].id); }} />
      <div className="sheet-scroll">
        {!results.length && <p className="empty">{term ? "没有匹配的对话" : "暂无历史对话"}</p>}
        {results.map(c => <button key={c.id} title={historyTitle(c)} onClick={() => onSelect(c.id)}>
          <Icon name="chat" size={18}/><ChatTitle chat={c}/>
          <small>{c.message_count} 条</small>
        </button>)}
      </div>
    </Dialog>
  );
}

export default function Sidebar({ chat, evaluation, workbench, onNew, onSelect, open, count, model, status, mobile, onClose }) {
  const [deleting, setDeleting] = useState(false);
  const [target, setTarget] = useState(null);
  return (
    <nav className="sidebar" aria-label="主导航">
      <div className="brand">
        <img src="/mark.svg" width="34" height="34" alt=""/>Local RAG
        {mobile && <IconButton name="close" label="关闭导航" onClick={onClose}/>}
      </div>
      <div className="nav-actions">
        <button className={evaluation || workbench ? undefined : "new-chat"} onClick={onNew} disabled={chat.loading}>
          <Icon name="compose" />新建对话<kbd>{modifier}⇧O</kbd>
        </button>
        <button onClick={() => open("search")}><Icon name="search"/>搜索对话<kbd>{modifier}K</kbd></button>
        <button onClick={() => open("library")}><Icon name="books"/>我的文档
          {count != null && <span className="count">{count}</span>}
        </button>
        <button onClick={() => open("workspace")} aria-current={workbench ? "page" : undefined}>
          <Icon name="desk"/>工作台
        </button>
        <button onClick={() => open("evaluation")} aria-current={evaluation ? "page" : undefined}>
          <Icon name="chart"/>评估
        </button>
      </div>
      <div className="history">
        {historyGroups(chat.conversations).map(([title, items]) => (
          <section key={title}>
            <h3>{title}</h3>
            {items.map(c => (
              <div key={c.id} className={`history-item ${!evaluation && !workbench && chat.conversationId === c.id ? "selected" : ""}`}>
                <button className="history-link" onClick={() => onSelect(c.id)}
                  aria-current={!evaluation && !workbench && chat.conversationId === c.id ? "page" : undefined}
                  disabled={chat.loading} title={historyTitle(c)}>
                  <Icon name="chat" size={17}/><ChatTitle chat={c}/>
                </button>
                <IconButton name="trash" size={15} label={"删除对话 " + historyTitle(c)}
                  disabled={chat.loading} onClick={() => setTarget(c)} />
              </div>
            ))}
          </section>
        ))}
        {!chat.conversations.length && <><h3>最近对话</h3><p>暂时没有对话记录</p></>}
      </div>
      <button className="service" onClick={() => open("settings")} title="服务与外观" aria-label={model + "，服务与外观"}>
        <span className={`led ${status}`}/>
        <span title={model}>{model}</span>
        <Icon name="settings" size={19} />
      </button>
      {target && <ConfirmDelete title={historyTitle(target)} kind="对话" busy={deleting}
        onClose={() => setTarget(null)} onDelete={async () => {
          setDeleting(true);
          await chat.remove(target.id);
          setDeleting(false);
          setTarget(null);
        }}/>}
    </nav>
  );
}
