import { lazy, Suspense, useContext, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { evidenceLocation, readingInvite, splitQuote } from "../clarification";
import { Dialog, IconButton } from "./Dialog";
import CopyButton from "./CopyButton";
import Icon from "./Icon";
import "./SourceReader.css";
import { readingTarget } from "./reader";
import { ReadingContext } from "./readingContext";

const DocumentPreview = lazy(() => import("./DocumentPreview"));

export function SourceInvite({ pages, latest, onOpen }) {
  const invite = readingInvite(pages);
  if (!invite) return null;
  return (
    <button type="button" aria-haspopup="dialog" className={latest ? "source-invite" : "source-link"}
      aria-label={`查看原文，${invite.location}`} title={invite.location} onClick={onOpen}>
      <span className="book-icon"><Icon name="book" size={latest ? 21 : 16}/></span>
      {latest ? (
        <span className="invite-copy"><strong>{invite.question}</strong><small>{invite.location}</small></span>
      ) : <span className="source-name">{invite.location}</span>}
      <span className="read-action">查看原文<Icon name="right" size={14}/></span>
    </button>
  );
}

function Excerpt({ parts }) {
  const scroll = useRef(null);
  const highlight = useRef(null);
  const [before, quote, after] = parts;
  useLayoutEffect(() => {
    const pane = scroll.current;
    // Only scroll inside the reader. Preserve the conversation's reading position.
    const frame = requestAnimationFrame(() => {
      const mark = highlight.current;
      if (!mark) return;
      const target = mark.getBoundingClientRect();
      const offset = Math.max(12, (pane.clientHeight - target.height) / 2);
      pane.scrollTop += target.top - pane.getBoundingClientRect().top - offset;
    });
    return () => cancelAnimationFrame(frame);
  }, []);

  return (
    <div className="excerpt-body" ref={scroll} tabIndex={0} role="region" aria-label="原文内容">
      <blockquote>{before}{quote && <mark ref={highlight}>{quote}</mark>}{after}</blockquote>
    </div>
  );
}

export default function SourceReader({ pages, index, onChange, onClose }) {
  const page = pages[index];
  const location = evidenceLocation(page);
  const parts = splitQuote(page.content, page.quote);
  const quote = parts[1];
  const multiple = pages.length > 1;
  const [full, setFull] = useState(false);
  const { documents } = useContext(ReadingContext);
  const doc = readingTarget(page, documents);
  if (full && doc) return createPortal(
    <Suspense fallback={<Dialog title="打开文档" onClose={() => setFull(false)}><p>正在加载阅读器…</p></Dialog>}>
      <DocumentPreview document={doc} focus={{ quote: quote || page.content }}
        onClose={() => setFull(false)} onLeave={onClose}/>
    </Suspense>, document.body);


  function turn(event) {
    if (!multiple || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
    if (event.key === "ArrowLeft" && index > 0) onChange(index - 1);
    if (event.key === "ArrowRight" && index < pages.length - 1) onChange(index + 1);
  }

  return createPortal(
    <Dialog className="source-reader" title={page.utterance != null ? "会议原文" : "原文片段"}
      onClose={onClose} onKeyDown={turn}>
      <div className="source-position" aria-live="polite" aria-atomic="true">
        <Icon name="book" size={17}/>
        <span title={page.source || page.file_name || page.file_path}>{location}</span>
      </div>
      <Excerpt key={index} parts={parts}/>
      <footer>
        <CopyButton key={index} text={quote || page.content} label={quote ? "复制原句" : "复制片段"} showLabel/>
        {multiple && (
          <nav aria-label="浏览原文">
            <IconButton name="left" label="上一处" disabled={!index} onClick={() => onChange(index - 1)}/>
            <span aria-live="polite">{index + 1} / {pages.length}</span>
            <IconButton name="right" label="下一处" disabled={index === pages.length - 1}
              onClick={() => onChange(index + 1)}/>
          </nav>
        )}
        {doc ? <button className="primary" onClick={() => setFull(true)}>
          {page.version_id ? "打开全文" : "查看当前版"}
        </button> : <button className="primary" onClick={onClose}>完成</button>}
      </footer>
    </Dialog>,
    document.body,
  );
}
