import { useEffect, useLayoutEffect, useRef, useState } from "react";
import BriefSuggestion from "../workspace/BriefSuggestion";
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

export function Composer({ inputRef, value, setValue, brief, groups, onSend, onStop, busy, waiting, force, setForce, onUpload, uploadDisclosure, formDisclosure }) {
  const consent = useRef(null);
  function submit() {
    if (!busy) onSend(undefined, undefined, consent.current?.checked === true);
  }
  useLayoutEffect(() => {
    const el = inputRef.current;
    el.style.height = "auto";
    el.style.height = el.scrollHeight + "px";
  }, [inputRef, value]);

  return (
    <form className="composer" onSubmit={e => { e.preventDefault(); submit(); }}>
      <textarea ref={inputRef} rows={1} maxLength={20000} value={value}
        onChange={e => setValue(e.target.value)}
        onKeyDown={e => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing && e.keyCode !== 229) {
            e.preventDefault();
            submit();
          }
        }}
        aria-label="输入问题" placeholder={waiting ? "描述更多线索，或直接选择上方的选项…" : "输入问题，或描述你记得的线索…"} />
      {formDisclosure && <label className="field-disclosure">
        <input ref={consent} key={value} type="checkbox" disabled={busy}/>
        <span>允许本轮将相关原文交给云端模型。填表默认在本机整理。</span>
      </label>}
      {uploadDisclosure && <small className="upload-disclosure" role="status">
        如需结合上传资料，发送后会将相关文件名和原文片段交给云端模型。
      </small>}
      {brief && !!groups?.length && <BriefSuggestion key={brief} mode={brief} groups={groups} text={value}/>}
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
