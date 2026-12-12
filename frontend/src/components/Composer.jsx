import { useEffect, useLayoutEffect, useRef, useState } from "react";
import Icon from "./Icon";
import { IconButton } from "./Dialog";

const modes = [
  { title: "智能检索", detail: "根据问题判断是否需要查阅文档", icon: "spark" },
  { title: "始终检索", detail: "每次提问都先搜索知识库", icon: "books" },
];

function ModePicker({ force, onChange, disabled }) {
  const [open, setOpen] = useState(false);
  const trigger = useRef(null);
  const root = useRef(null);
  const selected = modes[Number(force)];

  useEffect(() => {
    if (!open) return;
    function outside(event) {
      if (!root.current.contains(event.target)) setOpen(false);
    }
    document.addEventListener("pointerdown", outside);
    return () => document.removeEventListener("pointerdown", outside);
  }, [open]);

  return (
    <div ref={root} className="mode" onKeyDown={e => {
      if (e.key === "Escape") { setOpen(false); trigger.current.focus(); }
    }} onBlur={e => { if (e.relatedTarget && !e.currentTarget.contains(e.relatedTarget)) setOpen(false); }}>
      <button ref={trigger} type="button" className="mode-trigger" aria-expanded={open}
        disabled={disabled} onClick={() => setOpen(!open)}>
        <Icon name={selected.icon} size={17}/>{selected.title}
        <Icon name="down" size={13} />
      </button>
      {open && (
        <div className="mode-options popover" role="group" aria-label="检索模式">
          {modes.map(({ title, detail, icon }, index) => (
            <button key={title} type="button" aria-pressed={force === Boolean(index)}
              onClick={() => { onChange(Boolean(index)); setOpen(false); trigger.current.focus(); }}>
              <Icon name={icon} size={19}/>
              <span>{title}<small>{detail}</small></span>
              {force === Boolean(index) && <Icon name="check" size={17} />}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

export function Composer({ inputRef, value, setValue, onSend, onStop, busy, waiting, force, setForce, onUpload }) {
  useLayoutEffect(() => {
    const el = inputRef.current;
    el.style.height = "auto";
    el.style.height = el.scrollHeight + "px";
  }, [inputRef, value]);

  return (
    <form className="composer" onSubmit={e => { e.preventDefault(); if (!busy) onSend(); }}>
      <textarea ref={inputRef} rows={1} maxLength={20000} value={value}
        onChange={e => setValue(e.target.value)}
        onKeyDown={e => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing && e.keyCode !== 229) {
            e.preventDefault();
            if (!busy) onSend();
          }
        }}
        aria-label="输入问题" placeholder={waiting ? "描述更多线索，或直接选择上方的选项…" : "输入问题，或描述你记得的线索…"} />
      <div className="composer-tools">
        <IconButton label="添加文档到知识库" name="plus" onClick={onUpload} />
        <span className="separator" />
        <ModePicker force={force} onChange={setForce} disabled={busy || waiting} />
        <span className="keys"><kbd>⇧</kbd> <kbd>↵</kbd> 换行</span>
        {busy ? (
          <button className="send stop" type="button" onClick={onStop} aria-label="停止生成" title="停止生成"><span /></button>
        ) : (
          <button className="send" type="submit" aria-label="发送" title="发送 (Enter)" disabled={!value.trim()}>
            <Icon name="send" size={22} strokeWidth="2.25"/>
          </button>
        )}
      </div>
    </form>
  );
}

export function Suggestions({ projects, onSelect }) {
  const prompts = [
    ["film", "电影档期", "《流浪地球》选了哪个档期？", "我记得有次聊到流浪地球，选的什么档期来着？"],
    projects
      ? ["bank", "银行接口", "银行接口最后用了什么方案？", "我记得有个银行接口项目，最后采用了什么方案来着？"]
      : ["chip", "人工智能", "会上聊了哪个行业的 AI 应用？", "我记得有场讨论人工智能的会议，具体讨论的是哪个行业的应用来着？"],
    ["graph", "投资论坛", "论坛上提到的投资组合叫什么？", "我记得有人给投资组合取名字，叫什么来着？"],
  ];
  return (
    <section className="suggestions" aria-label="示例问题">
      {prompts.map(([icon, label, text, query]) => (
        <button type="button" key={icon} onClick={() => onSelect(query)}>
          <span className="topic"><Icon name={icon} size={19} />{label}<Icon name="diagonal" size={16}/></span>
          <span>{text}</span>
        </button>
      ))}
    </section>
  );
}
