import { memo, useCallback, useContext, useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { documentContent } from "../api";
import { documentTitle } from "../presentation";
import { Dialog } from "./Dialog";
import Icon from "./Icon";
import "./DocumentPreview.css";
import { locate } from "./locate";
import ReadingAssistant from "./ReadingAssistant";
import { ReadingContext } from "./readingContext";
import { selectedPassage } from "./reader";
import "./ReadingAssistant.css";

// Uploaded Markdown is untrusted. Do not load remote images or navigate local paths.
const markdownComponents = {
  img: ({ alt }) => <span>{alt ? `［图片 · ${alt}］` : "［图片］"}</span>,
  a: ({ href, children }) => /^https?:\/\//i.test(href || "")
    ? <a href={href} target="_blank" rel="noopener noreferrer">{children}</a>
    : <span>{children}</span>,
};

function Markdown({ text }) {
  const body = useRef(null);
  const turns = [...text.matchAll(/^## (发言 \d+ · 说话人 .+)$/gm)].map(match => match[1].trim());
  return <>
    {turns.length > 1 && <label className="turn-picker">
      跳到发言
      <select aria-label="跳到发言" defaultValue="" onChange={event => {
        const heading = body.current.querySelectorAll("h2")[Number(event.target.value)];
        heading?.scrollIntoView({ block: "start" });
        event.target.value = "";
      }}>
        <option value="" disabled>共 {turns.length} 段发言</option>
        {turns.map((label, index) => <option key={index} value={index}>{label}</option>)}
      </select>
    </label>}
    <article className="document-page prose" ref={body} tabIndex={0} aria-label="排版原文">
      <ReactMarkdown skipHtml remarkPlugins={[remarkGfm]} components={markdownComponents}>{text}</ReactMarkdown>
    </article>
  </>;
}

function useContent(doc, format, pdf, attempt) {
  const [value, setValue] = useState(null);
  const { document_id: id, version_id: version } = doc;
  const pin = useRef(version);
  const extract = !pdf && (format === "pdf" || format === "docx");
  const key = [id, version, pdf, attempt].join(":");
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    let url;
    async function load() {
      try {
        const { blob, version } = await documentContent(id, { asText: extract, version: pin.current, signal });
        if (signal.aborted) return;
        pin.current ||= version;
        if (pdf) {
          if (blob.type !== "application/pdf") throw new Error("无法显示 PDF，请切换到文字版。");
          url = URL.createObjectURL(blob);
          setValue({ key, url, version });
        } else {
          const text = (await blob.text()).replace(/\r\n/g, "\n");
          if (!signal.aborted) setValue({ key, text, version });
        }
      } catch (error) {
        if (!signal.aborted) setValue({ key, error: error.message });
      }
    }
    load();
    return () => {
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [id, key, extract, pdf]);
  return value?.key === key ? value : null;
}

const Content = memo(function Content({ page, mode, title, retry }) {
  if (!page) return <p className="empty" role="status">正在读取原文…</p>;
  if (page.error) return <div className="reading-error">
    <p role="alert">{page.error}</p>
    <button className="secondary" onClick={retry}>重试</button>
  </div>;
  if (mode === "pdf") return <iframe className="pdf-page" src={page.url} title={title}/>;
  if (mode === "markdown" && page.text.length <= 500000) return <Markdown text={page.text}/>;
  return <>
    {mode === "markdown" && <small>文档较长，已切换为源码阅读。</small>}
    <pre className={mode === "raw" ? "document-page source-code" : "document-page"} tabIndex={0}>{page.text}</pre>
  </>;
});

export default function DocumentPreview({ document: doc, onClose, focus, onLeave }) {
  const title = documentTitle(doc.source);
  const format = doc.source.split(".").pop().toLowerCase();
  const modes = format === "pdf" ? [["pdf", "原版"], ["text", "文字版"]]
    : ["md", "markdown"].includes(format) ? [["markdown", "排版"], ["raw", "源码"]]
    : [["text", format === "docx" ? "Word 文字版" : "纯文本"]];
  const [mode, setMode] = useState(format === "pdf" && (focus || navigator.pdfViewerEnabled === false) ? "text" : modes[0][0]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [size, setSize] = useState(16);
  const [pinpoint, setPinpoint] = useState(focus);
  const [passage, setPassage] = useState(null);
  const [shown, setShown] = useState(false);
  const { prefill } = useContext(ReadingContext);
  const pdf = mode === "pdf";
  const page = useContent(doc, format, pdf, attempt);
  const reading = useRef(null);
  const retry = useCallback(() => setAttempt(n => n + 1), []);
  useEffect(() => {
    if (!page?.text || !pinpoint?.quote) return;
    return locate(reading.current.querySelector(".document-page"), pinpoint, page.text);
  }, [page, pinpoint, mode]);
  useEffect(() => {
    function update() {
      const next = selectedPassage(reading.current?.querySelector(".document-page"));
      if (next) setPassage(next);
    }
    document.addEventListener("selectionchange", update);
    return () => document.removeEventListener("selectionchange", update);
  }, []);

  function clear() {
    setPassage(null);
    window.getSelection()?.removeAllRanges();
  }
  function jump(item) {
    setPinpoint({ ...item });
    if (window.matchMedia("(max-width: 800px)").matches) setShown(false);
  }
  function toggle() {
    if (pdf) setMode("text");
    setShown(!shown);
  }
  function change(value) {
    if (value === mode) return;
    clear();
    if (value === "pdf") setShown(false);
    setMode(value);
  }
  async function download() {
    setSaving(true);
    setError("");
    try {
      const { blob } = await documentContent(doc.document_id, { version: page?.version || doc.version_id });
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      link.download = doc.source.split("/").pop();
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 30000);
    } catch (err) {
      setError(err.message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog title={title} className={"document-preview" + (shown ? " with-assistant" : "")} onClose={onClose}>
      <style>{"::highlight(rag-focus) { color: var(--ink); background: var(--highlight); }"}</style>
      <div className="reader-tools">
        {modes.length > 1 ? <div className="reader-modes" role="group" aria-label="阅读方式">
          {modes.map(([value, label]) => <button key={value} aria-pressed={mode === value}
            onClick={() => change(value)}>{label}</button>)}
        </div> : <span>{modes[0][1]}</span>}
        <div className="ra-actions">
          {!pdf && <button aria-label="切换字号" title="切换字号" onClick={() => setSize(n => n === 20 ? 14 : n + 2)}>字号</button>}
          <button onClick={download} aria-label="下载原件" title="下载原件" disabled={saving}><Icon name="download" size={16}/><span>{saving ? "下载中…" : "下载原件"}</span></button>
          <button aria-pressed={shown} aria-label="文档问答" onClick={toggle} disabled={!shown && !pdf && !page?.text}>
            <Icon name={shown ? "book" : "spark"} size={16}/>{shown ? "回原文" : "问文档"}
          </button>
        </div>
      </div>
      {error && <p role="alert">{error}</p>}
      <div className="ra-body">
        <div ref={reading} className="ra-reading" style={{ "--reader-font": size + "px" }}
          onPointerDown={e => { if (passage && e.target.closest(".document-page")) setPassage(null); }}>
          <Content page={page} mode={mode} title={title} retry={retry}/>
          {pdf && <button className="ra-show-text" onClick={() => change("text")}>
            <Icon name="book" size={16}/>切换到文字版，划选段落提问<Icon name="right" size={14}/>
          </button>}
        </div>
        <ReadingAssistant doc={doc} title={title} version={page?.version} ready={!!page?.text}
          shown={shown} onShow={() => setShown(true)} onHide={() => setShown(false)}
          passage={passage} clear={clear} onJump={jump}
          onChat={prefill && (text => { (onLeave || onClose)(); prefill(text); })}/>
      </div>
    </Dialog>
  );
}
