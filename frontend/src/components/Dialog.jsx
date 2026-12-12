import { useLayoutEffect, useRef } from "react";
import Icon from "./Icon";

export function IconButton({ name, label, size, className = "", ...props }) {
  return (
    <button type="button" title={label} aria-label={label} className={`icon-btn ${className}`} {...props}>
      <Icon name={name} size={size} />
    </button>
  );
}

export function Dialog({ title, children, onClose, busy = false, className = "", onKeyDown }) {
  const ref = useRef(null);
  useLayoutEffect(() => {
    const dialog = ref.current;
    dialog.showModal();
    dialog.querySelector("[data-focus]")?.focus();
    return () => dialog.close();
  }, []);
  return (
    <dialog className={`sheet ${className}`} ref={ref} aria-label={title} onKeyDown={onKeyDown}
      onCancel={event => { event.preventDefault(); event.stopPropagation(); if (!busy) onClose(); }}
      onClick={event => { if (event.target === ref.current && !busy) onClose(); }}>
      <section>
        <header className="sheet-title">
          <h2>{title}</h2>
          <IconButton label="关闭" name="close" size={17} disabled={busy} onClick={onClose} />
        </header>
        {children}
      </section>
    </dialog>
  );
}

export function ConfirmDelete({ kind, title, onClose, onDelete, busy }) {
  return (
    <Dialog title={`删除${kind}？`} className="confirm" onClose={onClose} busy={busy}>
      <p>“{title}”将从{kind === "文档" ? "知识库" : "历史记录"}中删除，此操作无法撤销。</p>
      <footer>
        <button className="secondary" onClick={onClose} disabled={busy} data-focus>取消</button>
        <button className="danger" onClick={onDelete} disabled={busy}>{busy ? "删除中…" : "确认删除"}</button>
      </footer>
    </Dialog>
  );
}

export function SearchField({ label, value, onChange, onSubmit }) {
  return (
    <label className="search">
      <Icon name="search" size={18}/>
      <input data-focus type="search" value={value} autoComplete="off"
        onKeyDown={e => {
          if (onSubmit && e.key === "Enter" && !e.nativeEvent.isComposing && e.keyCode !== 229) {
            // Closing the dialog restores focus to its trigger before the
            // browser dispatches Enter's default click. Do not reopen it.
            e.preventDefault();
            onSubmit();
          }
        }}
        placeholder={label} aria-label={label} onChange={e => onChange(e.target.value)} />
    </label>
  );
}
