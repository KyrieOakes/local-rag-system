import { useContext, useLayoutEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import { phaseLabel, progressText, progressDetail, pipelineElapsedMs } from "../streamPresentation";
import { clarificationPrompt } from "../presentation";
import { readingPages, statementGroups } from "../clarification";
import { visibleUploadText } from "../uploadChat";
import UploadLinks from "./UploadLinks";
import ClarificationCard from "./ClarificationCard";
import CopyButton from "./CopyButton";
import SourceReader, { SourceInvite } from "./SourceReader";
import { IconButton } from "./Dialog";
import Icon from "./Icon";
import { ReadingContext } from "./readingContext";
import { openGroup, projectForSources } from "../workspace/catalogue";
import { openBrief } from "../workspace/brief";

function elapsed(ms) {
  if (!Number.isFinite(ms)) return "";
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} 秒`;
}

function Progress({ message }) {
  const { progressSteps: steps, routing, streaming, stopped } = message;
  if (!steps.length && !routing && !stopped && !streaming) return null;
  const warning = steps.find(s => s.state === "warning" || s.state === "error");
  const current = steps.at(-1);
  const label = {
    rag: "已检索知识库", direct: "直接回答", greeting: "快捷回复", uploads: "已查阅上传记录",
    upload_summary: "已阅读上传文档", upload_question: "已查阅指定文件",
  };
  const checked = steps.some(step => step.metadata?.intent === "project_lookup");
  const summary = stopped ? "已停止" : warning ? progressText(warning)
    : message.clarification?.cue ? "已对照候选原文"
    : streaming ? (current ? phaseLabel(current.phase) + "中…" : "正在处理…")
    : checked ? "已查阅项目记录" : label[routing] || "处理过程";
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

function ProjectActions({ sources, content }) {
  const { groups } = useContext(ReadingContext);
  const project = projectForSources(groups, sources);
  if (!project) return <CopyButton text={content}/>;
  return <div className="answer-project" role="group" aria-label={project.name + "的相关操作"}>
    <button type="button" onClick={() => openGroup(project.id)} title={project.name + " · 查看时间线"}>
      <Icon name="timeline" size={15}/><span>{project.name}</span>时间线
    </button>
    <button type="button" onClick={() => openBrief(project.id, "meeting")}>
      <Icon name="write" size={15}/>准备简报
    </button>
    <CopyButton text={content}/>
  </div>;
}

function Answer({ message, active, latest, busy, onSelect, onSummary }) {
  const { content, streaming, sources, clarification } = message;
  const uploads = message.routing?.startsWith("upload");
  const [page, setPage] = useState(null);
  const statements = statementGroups(content, sources);
  const pages = readingPages(sources, statements);
  const multiple = statements?.length > 1;
  return (
    <article className="answer">
      <header><img src="/orb.svg" alt="" width="30" height="30" className={streaming ? "thinking" : ""}/>
        <strong>Local RAG</strong>
        <Progress message={message}/>
      </header>
      {statements ? statements.map((part, index) => {
        const first = pages.findIndex(ref => ref.claim_index === index);
        return (
          <section className="statement" key={index}>
            <p className="prose">{part.text}
              {multiple && !streaming && first >= 0 && (
                <button className="statement-source" type="button" aria-haspopup="dialog"
                  aria-label={`查看第 ${index + 1} 条结论的原文`} onClick={() => setPage(first)}>
                  <Icon name="book" size={13}/>原文
                </button>
              )}
            </p>
          </section>
        );
      }) : content && <div className="prose">
        {uploads || clarification || sources.some(s => s.evidence_id)
          ? <p className="verbatim">{active ? clarificationPrompt(content, clarification.options) : visibleUploadText(message)}</p> : <ReactMarkdown skipHtml components={{ img: () => null }}>{content}</ReactMarkdown>}
      </div>}
      {active && !streaming && <ClarificationCard task={clarification} onSelect={onSelect} disabled={busy}/>}
      {!streaming && uploads && !pages.length && <UploadLinks message={message} busy={busy} onSummary={onSummary}/>}
      {!streaming && (latest || !multiple) && <SourceInvite pages={pages} latest={latest} onOpen={() => setPage(0)}/>}
      {page !== null && pages[page] && <SourceReader pages={pages} index={page}
        onChange={setPage} onClose={() => setPage(null)}/>}
      {!active && !streaming && !message.failed && (latest && !uploads
        ? <ProjectActions sources={sources} content={content}/> : <CopyButton text={content}/>)}
    </article>
  );
}

export default function Thread({ messages, pending, onSelect, busy, onSummary }) {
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
            : <Answer key={msg.id} message={msg} active={msg === pending} latest={msg === messages.at(-1)} busy={busy} onSelect={onSelect} onSummary={onSummary}/>)}
        </div>
      </div>
      {away && <IconButton className="jump" label="回到最新消息" name="bottom" onClick={() => {
        pane.current.scrollTop = pane.current.scrollHeight;
      }}/>}
    </div>
  );
}
