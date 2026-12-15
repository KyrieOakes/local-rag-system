import { useEffect, useLayoutEffect, useRef, useState } from "react";
import BriefSuggestion from "../workspace/BriefSuggestion";
import { modelOption } from "../presentation";
import Icon from "./Icon";
import { IconButton } from "./Dialog";

const modes = [
  { value: false, title: "智能检索", detail: "根据问题判断是否需要查阅文档", icon: "spark" },
  { value: true, title: "始终检索", detail: "每次提问都先搜索知识库", icon: "books" },
];

function Picker({ name, className, options, value, onChange, disabled, placeholder }) {
  const [open, setOpen] = useState(false);
  const trigger = useRef(null);
  const root = useRef(null);
  const selected = options.find(item => item.value === value);
  const label = selected?.title || placeholder;

  useEffect(() => {
    if (!open) return;
    function outside(event) {
      if (!root.current.contains(event.target)) setOpen(false);
    }
    document.addEventListener("pointerdown", outside);
    return () => document.removeEventListener("pointerdown", outside);
  }, [open]);

  return (
    <div ref={root} className={`mode ${className}`} onKeyDown={e => {
      if (e.key === "Escape") { setOpen(false); trigger.current.focus(); }
      if (["ArrowDown", "ArrowUp"].includes(e.key)) {
        e.preventDefault();
        setOpen(true);
        const direction = e.key === "ArrowDown" ? 1 : -1;
        requestAnimationFrame(() => {
          const buttons = [...(root.current?.querySelectorAll(".mode-options button:enabled") || [])];
          if (!buttons.length) return;
          const index = buttons.indexOf(document.activeElement);
          const start = index < 0 && direction < 0 ? 0 : index;
          buttons[(start + direction + buttons.length) % buttons.length].focus();
        });
      }
    }} onBlur={e => { if (e.relatedTarget && !e.currentTarget.contains(e.relatedTarget)) setOpen(false); }}>
      <button ref={trigger} type="button" className="mode-trigger" aria-expanded={open} title={label}
        aria-label={`${name}，${label}`}
        disabled={disabled} onClick={() => setOpen(!open)}>
        <Icon name={selected?.icon || "chip"} size={17}/><span>{label}</span>
        <Icon name="down" size={13} />
      </button>
      {open && !disabled && (
        <div className="mode-options popover" role="group" aria-label={name}>
          {options.map(({ title, detail, icon, value: key, disabled: unavailable }) => (
            <button key={String(key)} type="button" aria-pressed={value === key} disabled={unavailable}
              onClick={() => { onChange(key); setOpen(false); trigger.current.focus(); }}>
              <Icon name={icon} size={19}/>
              <span>{title}<small>{detail}</small></span>
              {value === key && <Icon name="check" size={17} />}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

export function Composer({ inputRef, value, setValue, brief, groups, onSend, onStop, busy, waiting, force, setForce,
  onUpload, uploadDisclosure, formDisclosure, model, label, options, onModelChange }) {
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
        <input ref={consent} key={model?.provider + value} type="checkbox" disabled={busy}/>
        <span>允许本轮将相关原文交给云端模型。填表默认在本机整理。</span>
      </label>}
      {uploadDisclosure && <small className="upload-disclosure" role="status">
        如需结合上传资料，发送后会将相关文件名和原文片段交给云端模型。
      </small>}
      {brief && !!groups?.length && <BriefSuggestion key={brief} mode={brief} groups={groups} text={value}/>}
      <div className="composer-tools">
        <IconButton label="添加文档到知识库" name="plus" onClick={onUpload} />
        <span className="separator" />
        <Picker className="search-mode" name="检索模式" options={modes} value={force}
          onChange={setForce} disabled={busy || waiting} />
        <Picker className="model-picker" name="回答模型" options={options.map(modelOption)} value={model?.provider}
          onChange={onModelChange} disabled={busy || !options.length} placeholder={label}/>
        <span className="keys"><kbd>⇧</kbd> <kbd>↵</kbd> 换行</span>
        {busy ? (
          <button className="send stop" type="button" onClick={onStop} aria-label="停止生成" title="停止生成"><span /></button>
        ) : (
          <button className="send" type="submit" aria-label="发送" title="发送 (Enter)" disabled={!value.trim() || !model || !!model.issue}>
            <Icon name="send" size={22} strokeWidth="2.25"/>
          </button>
        )}
      </div>
    </form>
  );
}
