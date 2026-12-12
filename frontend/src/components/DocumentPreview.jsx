import { useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { documentContent } from "../api";
import { documentTitle } from "../presentation";
import { Dialog } from "./Dialog";
import Icon from "./Icon";
import "./DocumentPreview.css";
import { locate } from "./locate";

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

function ReadingPane({ id, format, mode, title, focus }) {
  const [page, setPage] = useState(null);
  const [attempt, setAttempt] = useState(0);
  const pdf = mode === "pdf";
  const extract = !pdf && (format === "pdf" || format === "docx");

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    let url;
    async function load() {
      try {
        const blob = await documentContent(id, { asText: extract, signal });
        if (signal.aborted) return;
        if (pdf) {
          if (blob.type !== "application/pdf") throw new Error("无法显示 PDF，请切换到文字版。");
          url = URL.createObjectURL(blob);
          setPage({ url });
        } else {
          const text = await blob.text();
          if (!signal.aborted) setPage({ text });
        }
      } catch (error) {
        if (!signal.aborted) setPage({ error: error.message });
      }
    }
    load();
    return () => {
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [id, extract, pdf, attempt]);

  useEffect(() => {
    if (!page?.text || !focus?.quote) return;
    return locate(document.querySelector("dialog.document-preview[open] .document-page"), focus, page.text);
  }, [page, focus, mode]);

  if (!page) return <p className="empty" role="status">正在读取原文…</p>;
  if (page.error) return <div className="reading-error">
    <p role="alert">{page.error}</p>
    <button className="secondary" onClick={() => { setPage(null); setAttempt(n => n + 1); }}>重试</button>
  </div>;
  if (pdf) return <iframe className="pdf-page" src={page.url} title={title}/>;
  if (mode === "markdown" && page.text.length <= 500000) return <Markdown text={page.text}/>;
  return <>
    {mode === "markdown" && <small>文档较长，已切换为源码阅读。</small>}
    <pre className={`document-page ${mode === "raw" ? "source-code" : ""}`} tabIndex={0}>{page.text}</pre>
  </>;
}

export default function DocumentPreview({ document: doc, onClose, focus }) {
  const title = documentTitle(doc.source);
  const format = doc.source.split(".").pop().toLowerCase();
  const modes = format === "pdf" ? [["pdf", "原版"], ["text", "文字版"]]
    : ["md", "markdown"].includes(format) ? [["markdown", "排版"], ["raw", "源码"]]
    : [["text", format === "docx" ? "Word 文字版" : "纯文本"]];
  const [mode, setMode] = useState(format === "pdf" && (focus || navigator.pdfViewerEnabled === false) ? "text" : modes[0][0]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  async function download() {
    setSaving(true);
    setError("");
    try {
      const blob = await documentContent(doc.document_id);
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
    <Dialog title={title} className="document-preview" onClose={onClose}>
      <style>{"::highlight(rag-focus) { color: var(--ink); background: var(--highlight); }"}</style>
      <div className="reader-tools">
        {modes.length > 1 ? <div className="reader-modes" role="group" aria-label="阅读方式">
          {modes.map(([value, label]) => <button key={value} aria-pressed={mode === value}
            onClick={() => setMode(value)}>{label}</button>)}
        </div> : <span>{modes[0][1]}</span>}
        <button onClick={download} disabled={saving}><Icon name="download" size={16}/>{saving ? "下载中…" : "下载原件"}</button>
      </div>
      {error && <p role="alert">{error}</p>}
      <ReadingPane key={mode === "raw" ? "markdown" : mode} mode={mode} format={format} id={doc.document_id} title={title} focus={focus}/>
    </Dialog>
  );
}
