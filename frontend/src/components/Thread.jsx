import { useLayoutEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import { groupSourceTags, phaseLabel, progressText, progressDetail, pipelineElapsedMs } from "../streamPresentation";
import { clarificationPrompt, documentTitle } from "../presentation";
import { statementGroups } from "../clarification";
import ClarificationCard from "./ClarificationCard";
import EvidencePanel from "./EvidencePanel";
import { IconButton } from "./Dialog";
import Icon from "./Icon";

function elapsed(ms) {
  if (!Number.isFinite(ms)) return "";
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} 秒`;
}

function Progress({ message }) {
  const { progressSteps: steps, routing, streaming, stopped } = message;
  if (!steps.length && !routing && !stopped && !streaming) return null;
  const warning = steps.find(s => s.state === "warning" || s.state === "error");
  const current = steps.at(-1);
  const label = { rag: "已检索知识库", direct: "直接回答", greeting: "快捷回复" };
  const summary = stopped ? "已停止" : warning ? progressText(warning)
    : streaming ? (current ? phaseLabel(current.phase) + "中…" : "正在处理…")
    : label[routing] || "处理过程";
  const duration = elapsed(pipelineElapsedMs(steps) ?? message.elapsed);
  if (!steps.length) return <small role="status">{summary}</small>;
  return (
    <details className={`progress ${warning ? "warning" : ""}`}>
      <summary>
        <span role="status">{summary}</span>
        {duration && <span> · {duration}</span>}<Icon name="right" size={13}/>
      </summary>
      <ol>
        {steps.map(step => (
          <li key={step.phase} className={step.state}>
            <span>{phaseLabel(step.phase)}</span>
            <span>{progressText(step)}<small>{progressDetail(step)}</small></span>
            <time>{elapsed(step.elapsedMs)}</time>
          </li>
        ))}
      </ol>
    </details>
  );
}

function CopyButton({ text }) {
  const [result, setResult] = useState("");
  const timer = useRef(null);
  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setResult("已复制");
    } catch {
      setResult("请手动复制");
    }
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setResult(""), 1800);
  }
  return <button className="copy" title="复制回答" aria-label="复制回答" onClick={copy}>
    <Icon name={result === "已复制" ? "check" : "copy"} size={16}/>
    <span role="status">{result}</span>
  </button>;
}

function Sources({ sources }) {
  if (!sources.length) return null;
  if (sources.some(s => s.evidence_id)) {
    return sources.map((source, index) => <EvidencePanel key={source.evidence_id + "-" + index} evidence={source} />);
  }
  return groupSourceTags(sources).map(tag => (
    <details key={tag.key} className="evidence-panel">
      <summary title={tag.fullSource}>
        <Icon name="file" size={16}/><span>{documentTitle(tag.label)} {tag.meta}</span><Icon name="down" size={14}/>
      </summary>
      {sources.filter(s => (s.source || s.file_name || s.file_path || "未知来源") === tag.key)
        .map((s, i) => <blockquote key={i}>{s.content}</blockquote>)}
    </details>
  ));
}

function Answer({ message, active, busy, onSelect }) {
  const { content, streaming, sources, clarification } = message;
  const statements = statementGroups(content, sources);
  return (
    <article className="answer">
      <header><img src="/orb.svg" alt="" width="30" height="30" className={streaming ? "thinking" : ""}/>
        <strong>Local RAG</strong>
        <Progress message={message}/>
      </header>
      {statements ? statements.map((part, index) => (
        <section className="statement" key={index}>
          <p className="prose">{part.text}</p>
          <Sources sources={part.sources}/>
        </section>
      )) : content && <div className="prose">
        {clarification || sources.some(s => s.evidence_id)
          ? <p className="verbatim">{active ? clarificationPrompt(content, clarification.options) : content}</p> : <ReactMarkdown skipHtml components={{ img: () => null }}>{content}</ReactMarkdown>}
      </div>}
      {active && !streaming && <ClarificationCard task={clarification} onSelect={onSelect} disabled={busy}/>}
      {!statements && <Sources sources={sources} />}
      {!active && !streaming && !message.failed && <CopyButton text={content}/>}
    </article>
  );
}

export default function Thread({ messages, pending, onSelect, busy }) {
  const pane = useRef(null);
  const follow = useRef(true);
  const [away, setAway] = useState(false);
  const count = useRef(0);
  useLayoutEffect(() => {
    const el = pane.current;
    if (messages.length > count.current) follow.current = true;
    count.current = messages.length;
    if (follow.current) el.scrollTop = el.scrollHeight;
  }, [messages]);
  useLayoutEffect(() => {
    const el = pane.current;
    const resize = new ResizeObserver(() => {
      if (follow.current) el.scrollTop = el.scrollHeight;
      checkPosition();
    });
    resize.observe(el);
    return () => resize.disconnect();
  }, []);
  function checkPosition() {
    const el = pane.current;
    const distance = el.scrollHeight - el.scrollTop - el.clientHeight;
    follow.current = distance < 60;
    setAway(distance > 120);
  }
  return (
    <div className="thread">
      <div className="scroll-pane" ref={pane} onScroll={checkPosition} role="region" aria-label="对话内容">
        <div className="transcript" onToggle={event => {
          const section = event.target;
          if (section.open && section.matches(".evidence-panel")) {
            section.scrollIntoView({ block: section.offsetHeight > pane.current.clientHeight ? "start" : "nearest" });
          }
        }}>
          {messages.map(msg => msg.role === "user"
            ? <div className="question" key={msg.id}>{msg.content}</div>
            : <Answer key={msg.id} message={msg} active={msg === pending} busy={busy} onSelect={onSelect}/>)}
        </div>
      </div>
      {away && <IconButton className="jump" label="回到最新消息" name="bottom" onClick={() => {
        pane.current.scrollTop = pane.current.scrollHeight;
      }}/>}
    </div>
  );
}
