import { useContext, useLayoutEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import { phaseLabel, progressText, progressDetail, pipelineElapsedMs } from "../streamPresentation";
import { clarificationPrompt } from "../presentation";
import { readingPages, statementGroups } from "../clarification";
import { fieldSections, uploadParagraphs, uploadSubject, visibleUploadText } from "../uploadChat";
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

function Progress({ message, active }) {
  const { progressSteps: steps, routing, streaming, stopped } = message;
  if (!steps.length && !routing && !stopped && !streaming) return null;
  const warning = steps.find(s => s.state === "warning" || s.state === "error");
  const current = steps.at(-1);
  const label = {
    rag: "已检索知识库", direct: "直接回答", greeting: "快捷回复", uploads: "已查阅上传记录",
    upload_count: "已核对上传数量", upload_clarify: "已询问范围", upload_end: "已停止查找", upload_summary: "已阅读上传文档", upload_question: "已查阅上传文档",
    upload_form_fields: "已逐项核对原文", upload_form_partial: "已整理可核对的部分",
    upload_form_answer: "已查阅选定原件", upload_form_clarify: "已询问文件范围",
    upload_form_locate: "已找到原件", upload_form_empty: "需要核对原件", upload_form_end: "已结束查找",
  };
  const checked = steps.some(step => step.metadata?.intent === "project_lookup");
  const { completed_files: done, total_files: total } = current?.metadata || {};
  const progress = total ? done === total ? "正在整理要点…" : `正在阅读 · ${done} / ${total} 份` : "";
  const summary = stopped ? "已停止" : warning ? progressText(warning)
    : message.clarification?.cue ? "已对照候选原文"
    : streaming ? progress || (current ? phaseLabel(current.phase) + "中…" : "正在处理…")
    : active ? "等待确认范围"
    : current?.phase === "reading" && current.metadata?.action === "INSUFFICIENT" ? current.message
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

function FieldAnswer({ data, onRead }) {
  return <div className="field-answer">
    <p className="prose">{data.intro}</p>
    {data.sections.map(({ heading, rows, page, text }) =>
      <section key={page} aria-label={heading}>
        <div className="field-title">
          <h3>{heading}</h3>
          <button type="button" className="statement-source" aria-haspopup="dialog"
            aria-label={"核对" + heading + "原文"} onClick={() => onRead(page)}>
            <Icon name="book" size={13}/>原文
          </button>
          <CopyButton text={text} label={"复制" + heading}/>
        </div>
        {rows.map(({ field, value }, index) => field
          ? <div key={index} className="field-row">
              <span>{field}</span><span>{value}</span>
              <CopyButton text={value} label={"只复制" + field}/>
            </div>
          : <p key={index}>{value}</p>)}
      </section>)}
  </div>;
}

function Answer({ message, active, latest, busy, onSelect, onSummary }) {
  const { content, streaming, sources, clarification } = message;
  const uploads = message.routing?.startsWith("upload");
  const [page, setPage] = useState(null);
  const statements = uploads ? null : statementGroups(content, sources);
  const pages = readingPages(sources, statements);
  const fields = uploads && fieldSections(message, pages);
  const digest = uploads && !fields && uploadParagraphs(message, pages);
  const multiple = statements?.length > 1;
  return (
    <article className="answer">
      <header><img src="/orb.svg" alt="" width="30" height="30" className={streaming ? "thinking" : ""}/>
        <strong>Local RAG</strong>
        <Progress message={message} active={active}/>
      </header>
      {fields ? <FieldAnswer data={fields} onRead={setPage}/> : digest ? <div className="prose upload-digest">
        {digest.map(({ text, page, position, source }, index) =>
          <p key={index} className={position ? "upload-finding" : text === "验证与取舍" ? "digest-section" : "verbatim"}>
            {position && message.routing === "upload_summary"
              ? <span><strong className="digest-title">{uploadSubject(source)}</strong>{text}</span> : text}
            {position && <button className="statement-source" type="button" aria-haspopup="dialog"
              title={source} aria-label={`查看第 ${position} 份的原文 ${source}`} onClick={() => setPage(page)}>
              <Icon name="book" size={13}/>原文 {position}
            </button>}
          </p>)}
      </div> : statements ? statements.map((part, index) => {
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
      {!streaming && uploads && message.routing !== "upload_count" && (!pages.length || digest) && <UploadLinks message={message} busy={busy} onSummary={onSummary}/>}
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
    if (!follow.current) return;
    // The field view replaces a short stream with a tall set of rows. Keep
    // the answer heading visible unless the reader already scrolled away.
    const answer = el.querySelector(".answer:last-child .field-answer")?.closest(".answer");
    if (answer && answer.offsetHeight > el.clientHeight - 30) {
      el.scrollTop += answer.getBoundingClientRect().top - el.getBoundingClientRect().top - 12;
      follow.current = false;
    } else {
      el.scrollTop = el.scrollHeight;
    }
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
