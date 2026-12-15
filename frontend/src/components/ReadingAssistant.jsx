import { useContext, useEffect, useRef, useState } from "react";
import { workspaceRequest } from "../api";
import { buildReadingRequest, promptForChat } from "./reader";
import { ReadingContext } from "./readingContext";
import Icon from "./Icon";
import { IconButton } from "./Dialog";
import CopyButton from "./CopyButton";

function Reply({ turn, onJump, retry }) {
  const { input, result, error } = turn;
  const scope = result?.scope === "excerpts" ? "长文节选" : input.selection ? "所选段落" : "仅本文档";
  return <section className="ra-turn">
    <div className="ra-query">{input.question || (input.intent === "explain" ? "解释这段" : "提炼要点")}</div>
    <small>{scope}</small>
    {error ? <p role="alert">{error} <button onClick={() => retry(input)}>重试</button></p>
      : !result ? <p role="status" className="ra-thinking">正在阅读并核对原句…</p>
      : !result.items.length ? <p>这次阅读的内容里没有足够依据。可以换个问法，或者去知识库找找。</p>
      : <>
        {result.items.map((item, index) => <div key={index} className="ra-point">
          <p>{item.answer}</p>
          <button onClick={() => onJump(item)} title={item.quote} aria-label={"定位依据 " + (index + 1)}>
            <Icon name="book" size={15}/><span>{item.quote}</span><Icon name="right" size={13}/>
          </button>
        </div>)}
        <CopyButton text={result.items.map(i => i.answer).join("\n")}/>
      </>}
  </section>;
}

export default function ReadingAssistant({ doc, title, version, passage, clear, onJump, onChat,
  shown, onHide, onShow, ready }) {
  const { remote, label, provider } = useContext(ReadingContext);
  const [input, setInput] = useState("");
  const [turns, setTurns] = useState([]);
  const [consent, setConsent] = useState(false);
  const [needsConsent, setNeedsConsent] = useState(false);
  const editor = useRef(null);
  const history = useRef(null);
  const task = useRef(null);
  const pending = !!turns.at(-1)?.pending;
  const confirm = remote || needsConsent;
  const disabled = pending || !version || !ready || !!passage?.error || (confirm && !consent);
  useEffect(() => () => task.current?.abort(), []);
  useEffect(() => {
    if (shown && history.current) history.current.scrollTop = history.current.scrollHeight;
  }, [shown, turns]);

  async function send(data) {
    if (pending || task.current || !ready) return;
    onShow();
    if (!provider) {
      setTurns(old => [...old.slice(-11), { input: data, error: "无法确认回答模型，请先检查服务。" }]);
      return;
    }
    if (confirm && !consent) return;
    const controller = new AbortController();
    task.current = controller;
    const request = { ...data, provider, allow_remote: !!(confirm && consent) };
    setTurns(old => [...old.slice(-11), { input: request, pending: true }]);
    if (data.intent === "question" && data.question === input.trim()) setInput("");
    let update;
    try {
      const result = await workspaceRequest("read", request, controller.signal);
      update = { result };
    } catch (e) {
      if (e.cause?.response?.status === 403) setNeedsConsent(true);
      update = { error: e.message };
    } finally {
      if (!controller.signal.aborted) {
        task.current = null;
        setTurns(old => [...old.slice(0, -1), { input: request, ...update }]);
      }
    }
  }

  function run(intent) {
    send(buildReadingRequest(doc, version, intent, input, passage, turns, confirm && consent));
  }
  function stop() {
    task.current?.abort();
    task.current = null;
    setTurns(old => old.slice(0, -1));
    if (!input) setInput(turns.at(-1)?.input.question || "");
  }
  function ask() {
    onShow();
    requestAnimationFrame(() => editor.current?.focus());
  }
  const lastQuestion = turns.at(-1)?.input.question;
  return <>
    {!shown && ready && <div className={"ra-strip" + (passage ? " selected" : "")}>
      {passage?.error ? <span role="alert">{passage.error}</span> : passage
        ? <>
          <span>已选 {Array.from(passage.text).length} 字</span>
          <button disabled={pending} onClick={() => run("explain")}><Icon name="spark" size={16}/>解释这段</button>
          <button disabled={pending} onClick={() => run("summary")}>提炼要点</button>
          <button onClick={ask}>追问</button>
        </>
        : <><span>选中文字，解释或提问</span>
          <button disabled={pending} onClick={() => run("summary")}><Icon name="spark" size={16}/>提炼要点</button>
          <button onClick={ask}>{turns.length ? "回到问答" : "问这份文档"}<Icon name="right" size={14}/></button></>}
      {passage && <IconButton label="清除选区" name="close" onClick={clear} size={15}/>}
    </div>}
    <div className="ra-panel" hidden={!shown} role="region" aria-label="文档问答">
      <div className="ra-heading">
        <strong><Icon name="spark" size={18}/>文档问答</strong><span>{label}</span>
        <IconButton name="close" label="收起问答" onClick={onHide} size={15}/>
      </div>
      <div className="ra-history" ref={history} aria-live="polite">
        {!turns.length && <div className="ra-empty">
          {confirm && !consent ? <>
            <h3>要用云端解读吗？</h3>
            <p>{passage?.text ? "已选好文字，确认后再点下方的解读方式。会发送选区和必要的上下文。" :
              "勾选后再提问或提炼要点。只想看原文，可以直接收起问答。"}</p>
          </> : <>
            <h3>想了解哪部分？</h3>
            <p>只读当前文档。选中一段可以缩小范围，点击回答下方的引文可以回到原句。</p>
          </>}
        </div>}
        {turns.map((turn, i) => <Reply key={i} turn={turn} onJump={onJump} retry={send}/>)}
      </div>
      {confirm && <label className="ra-permission">
        <input type="checkbox" checked={consent} onChange={e => setConsent(e.target.checked)}/>
        同意将本次阅读的问题和相关原文发给云端模型
      </label>}
      <div className="ra-shortcuts">
        {passage?.text && <button disabled={disabled} onClick={() => run("explain")}>解释这段</button>}
        <button disabled={disabled} onClick={() => run("summary")}>{passage?.text ? "概括选区" : "提炼要点"}</button>
        {onChat && <button disabled={pending} onClick={() => onChat(promptForChat(title, input || lastQuestion, passage))}
          title="填入聊天输入框，确认后再发送">去知识库问<Icon name="diagonal" size={13}/></button>}
      </div>
      <form className="ra-form" onSubmit={e => {
        e.preventDefault();
        if (!disabled && input.trim()) run("question");
      }}>
        {passage && <div className="ra-selection"><span>{passage.error || passage.text}</span>
          <IconButton name="close" size={14} label="清除选区" onClick={clear}/></div>}
        <div><textarea placeholder={passage ? "围绕选区提问…" : "只问这份文档…"} aria-label="文档问题"
          rows={2} maxLength={420} ref={editor} value={input} onChange={e => setInput(e.target.value)}
          onKeyDown={e => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              e.currentTarget.form.requestSubmit();
            }
          }}/>
          {pending ? <IconButton name="close" label="停止解读" onClick={stop}/> :
            <IconButton type="submit" label="提交文档问题" name="send" disabled={disabled || !input.trim()}/>}
        </div>
      </form>
      <small className="ra-note">{ready ? "AI 解读仅供参考，请核对原文" : "请先打开可读的文字版"}</small>
    </div>
  </>;
}
