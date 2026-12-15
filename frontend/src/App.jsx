import { lazy, Suspense, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { chatModels, listDocuments } from "./api";
import { modelLabel } from "./presentation";
import { validChatModels } from "./serviceHealth";
import { detectMode } from "./workspace/brief";
import { ReadingContext } from "./components/readingContext";
import useChat from "./useChat";
import { IconButton } from "./components/Dialog";
import Sidebar, { HistorySearch } from "./components/Sidebar";
import { Library } from "./components/Library";
import Upload from "./components/Upload";
import { collectDroppedEntries } from "./folderUpload";
import { choiceContext, previousUpload, uploadContext } from "./uploadChat";
import Settings from "./components/Settings";
import { Composer } from "./components/Composer";
import Thread from "./components/Thread";
import Icon from "./components/Icon";
import Discovery from "./workspace/Discovery";
import useCatalogue from "./workspace/useCatalogue";
import "./App.css";

const EvaluationPage = lazy(() => import("./evaluation/EvaluationPage"));
const WorkspacePage = lazy(() => import("./workspace/WorkspacePage"));
const route = () => window.location.hash;

function subscribePage(listener) {
  window.addEventListener("hashchange", listener);
  return () => window.removeEventListener("hashchange", listener);
}



function useMedia(query) {
  const media = useMemo(() => {
    const list = window.matchMedia(query);
    return {
      subscribe(listener) {
        list.addEventListener("change", listener);
        return () => list.removeEventListener("change", listener);
      },
      matches: () => list.matches,
    };
  }, [query]);
  return useSyncExternalStore(media.subscribe, media.matches);
}

function Drawer({ children, onClose }) {
  const ref = useRef(null);
  useEffect(() => {
    const dialog = ref.current;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  return (
    <dialog className="drawer" aria-label="导航" ref={ref}
      onCancel={onClose} onClick={event => { if (event.target === ref.current) onClose(); }}>
      {children}
    </dialog>
  );
}

export default function App() {
  const [options, setOptions] = useState([]);
  const [provider, setProvider] = useState(null);
  const [modelError, setModelError] = useState("");
  const [retry, setRetry] = useState(0);
  const [health, setHealth] = useState(null);
  const model = options.find(item => item.provider === provider);
  const chat = useChat(model?.issue ? null : model?.provider);
  const hash = useSyncExternalStore(subscribePage, route);
  const evaluation = hash === "#/evaluation";
  const workbench = hash === "#/workspace" || hash.startsWith("#/workspace/");
  const inChat = !evaluation && !workbench;
  useEffect(() => {
    document.title = evaluation ? "评估 · Local RAG" : workbench ? "工作台 · Local RAG" : "个人知识库 · Local RAG";
  }, [evaluation, workbench]);
  const inputRef = useRef(null);
  const [input, setInput] = useState("");
  const [force, setForce] = useState(false);
  const [panel, setPanel] = useState("");
  const [fileHover, setFileHover] = useState(false);
  const [initialDrop, setInitialDrop] = useState(null);
  const [freshBatch, setFreshBatch] = useState(null);
  const [documents, setDocuments] = useState({ items: [], pending: true });
  const [theme, setTheme] = useState(() => localStorage.getItem("rag.theme") || "light");
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem("rag.collapsed") === "yes");
  const mobile = useMedia("(max-width: 820px)");
  const darkSystem = useMedia("(prefers-color-scheme: dark)");
  const dark = theme === "dark" || (theme === "auto" && darkSystem);
  const home = chat.messages.length === 0 && !chat.loading;
  const docRequest = useRef(0);
  const requestedBrief = inChat && !chat.pending && !chat.busy ? detectMode(input) : null;
  const catalogue = useCatalogue(documents, inChat || workbench);


  async function refreshDocuments() {
    const revision = ++docRequest.current;
    setDocuments(prev => ({ ...prev, pending: true }));
    try {
      const data = await listDocuments();
      if (docRequest.current === revision) {
        setDocuments({ items: Array.isArray(data) ? data : [], pending: false });
      }
    } catch {
      if (docRequest.current === revision) setDocuments({ items: [], pending: false, failed: true });
    }
  }

  useEffect(() => {
    let controller;
    function check() {
      controller?.abort();
      controller = new AbortController();
      const { signal } = controller;
      chatModels(signal).then(data => {
        if (signal.aborted) return;
        if (!validChatModels(data)) throw new Error("Invalid chat model options");
        setOptions(data.options);
        setProvider(previous => previous || data.default);
        setModelError("");
      }).catch(error => {
        if (signal.aborted) return;
        setOptions([]);
        setHealth(null);
        setModelError(error.response?.status === 401 ? "访问被拒绝，请核对后端访问密钥。"
          : error.response?.status === 404 ? "后端尚未支持模型切换，请重启后端。"
          : "无法读取模型配置，请检查后端是否启动。");
      });
    }
    check();
    window.addEventListener("focus", check);
    return () => { controller.abort(); window.removeEventListener("focus", check); };
  }, [retry]);

  useEffect(() => {
    let active = true;
    listDocuments().then(items => {
      if (active && !docRequest.current) setDocuments({ items, pending: false });
    }).catch(() => {
      if (active && !docRequest.current) setDocuments({ items: [], pending: false, failed: true });
    });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    document.documentElement.dataset.theme = dark ? "dark" : "light";
    localStorage.setItem("rag.theme", theme);
  }, [theme, dark]);

  useEffect(() => {
    let depth = 0;
    const isFiles = e => Array.from(e.dataTransfer?.types || []).includes("Files");
    const blocked = () => document.querySelector("dialog[open]:not(.managed)");
    function enter(e) {
      if (!isFiles(e) || blocked()) return;
      if (++depth === 1) setFileHover(true);
    }
    function leave() {
      if (--depth <= 0) { depth = 0; setFileHover(false); }
    }
    function over(e) {
      if (isFiles(e)) e.preventDefault();
    }
    function drop(e) {
      depth = 0;
      setFileHover(false);
      if (!isFiles(e)) return;
      e.preventDefault();
      if (blocked()) return;
      setInitialDrop(collectDroppedEntries(e.dataTransfer).catch(() => []));
      refreshDocuments();
      setPanel("upload");
    }
    window.addEventListener("dragenter", enter);
    window.addEventListener("dragleave", leave);
    window.addEventListener("dragover", over);
    window.addEventListener("drop", drop);
    return () => {
      window.removeEventListener("dragenter", enter);
      window.removeEventListener("dragleave", leave);
      window.removeEventListener("dragover", over);
      window.removeEventListener("drop", drop);
    };
  }, []);

  function close() { setPanel(""); }
  function open(name) {
    if (name === "evaluation" || name === "workspace") {
      close();
      window.location.hash = "/" + name;
      return;
    }
    if (name === "upload") setInitialDrop(null);
    if (name === "library" || name === "upload") refreshDocuments();
    setPanel(name);
  }

  function returnToChat() {
    close();
    if (!inChat) window.location.hash = "/";
  }

  function prefill(text) {
    returnToChat();
    setInput(prev => prev.trim() && prev !== text ? prev.trimEnd() + "\n" + text : text);
    requestAnimationFrame(() => {
      const el = inputRef.current;
      el?.focus();
      el?.setSelectionRange(el.value.length, el.value.length);
    });
  }

  function newChat() {
    if (chat.loading) return;
    setFreshBatch(null);
    returnToChat();
    setInput("");
    chat.reset();
    requestAnimationFrame(() => inputRef.current?.focus());
  }

  function navigate(id) {
    returnToChat();
    setFreshBatch(null);
    if (!inChat && chat.conversationId === id) return;
    setInput("");
    chat.select(id);
  }

  const remote = model?.remote === true;
  const upload = uploadContext(input, freshBatch, previousUpload(chat.messages), remote);

  function summarize(batchId, position) {
    const selection = Array.isArray(position) ? position.map(i => `第 ${i} 份`).join("、") : `第 ${position} 份`;
    const question = position ? `请总结这批上传的${selection}文件。` : "我刚才上传了什么？帮我总结一下。";
    if (chat.send(question, undefined, false, { batchId, allowRemote: remote })) {
      setInitialDrop(null);
      setFreshBatch(null);
      returnToChat();
    }
  }

  function send(text = input, feedback, allowFields = false) {
    const context = feedback ? choiceContext(chat.pending?.clarification, feedback, remote) : text === input ? upload : undefined;
    const consent = !!(context?.privateRead && remote && allowFields);
    if (!chat.send(text, feedback, force, { ...context, allowFields: consent })) return;
    setFreshBatch(null);
    if (!feedback) setInput("");
    if (!mobile) requestAnimationFrame(() => inputRef.current?.focus());
  }

  useEffect(() => {
    function shortcut(e) {
      if (e.isComposing || !(e.metaKey || e.ctrlKey) || panel || e.target.closest?.("dialog")) return;
      if (e.key.toLowerCase() === "k") {
        e.preventDefault();
        open("search");
      } else if (e.shiftKey && e.key.toLowerCase() === "o") {
        e.preventDefault();
        newChat();
      }
    }
    window.addEventListener("keydown", shortcut);
    return () => window.removeEventListener("keydown", shortcut);
  });

  const label = modelLabel(model) || (modelError || model?.issue ? "未连接" : "连接中…");
  const status = modelError || model?.issue ? "offline" : !model ? "checking"
    : health?.provider === provider && health.model === model.model ? health.status : "unknown";
  const sidebar = <Sidebar chat={chat} evaluation={evaluation} workbench={workbench} mobile={mobile} open={open} onClose={close}
    count={documents.pending || documents.failed ? null : documents.items.length}
    model={label} status={status} onNew={newChat} onSelect={navigate} />;
  const composer = <Composer inputRef={inputRef} value={input} setValue={setInput} busy={chat.busy}
    model={model} options={options} label={label} onModelChange={next => {
      if (next !== provider) { setProvider(next); setHealth(null); }
    }}
    onSend={send} onStop={chat.stop} onUpload={() => open("upload")}
    brief={requestedBrief} groups={catalogue.groups} uploadDisclosure={upload.allowRemote}
    formDisclosure={remote && upload.privateRead}
    waiting={!!chat.pending} force={force} setForce={setForce}/>;
  // Discard the drawer when the persistent desktop navigation takes over.
  if (!mobile && panel === "drawer") setPanel("");
  const hidden = mobile || collapsed;
  const sideButton = <IconButton name="sidebar" label={hidden ? "显示侧栏" : "隐藏侧栏"}
    onClick={() => {
      if (mobile) open("drawer");
      else {
        setCollapsed(!collapsed);
        localStorage.setItem("rag.collapsed", collapsed ? "no" : "yes");
      }
    }}/>;
  const themeButton = <IconButton name={dark ? "sun" : "moon"} label={dark ? "切换浅色" : "切换深色"}
    onClick={() => setTheme(dark ? "light" : "dark")} />;
  const title = chat.conversations.find(c => c.id === chat.conversationId)?.title || chat.messages[0]?.content;

  return (
    <ReadingContext.Provider value={{ prefill, groups: catalogue.groups, documents: documents.items, label, remote, provider: model?.provider }}>
    <div className={`workspace ${hidden ? "collapsed" : ""}`}>
      {!mobile && <aside inert={collapsed}>{sidebar}</aside>}
      {mobile && panel === "drawer" && <Drawer onClose={close}>{sidebar}</Drawer>}
      {evaluation && <main className="evaluation">
        <Suspense fallback={<div className="loading" role="status">正在打开评估…</div>}>
          <EvaluationPage sideButton={sideButton} themeButton={themeButton} onBack={returnToChat} />
        </Suspense>
      </main>}
      {workbench && <main className="workbench">
        <Suspense fallback={<div className="loading" role="status">正在打开工作台…</div>}>
          <WorkspacePage catalogue={catalogue} groupId={hash.split("/")[2]} brief={hash.split("/")[3]} onRefresh={refreshDocuments}
            onUpload={() => open("upload")} onAsk={prefill} onBack={returnToChat}
            sideButton={sideButton} themeButton={themeButton}/>
        </Suspense>
      </main>}
      <main hidden={!inChat} className={home ? "home" : "chat"}>
        <header className="topbar">
          {sideButton}
          {hidden && <IconButton label="新建对话" name="compose" onClick={newChat}/>}
          {hidden ? <button className="mini-model" title={label} onClick={() => open("settings")}>
            <span className={`led ${status}`} /><span>{label}</span>
          </button> : <div className="top-title">{home ? "知识库问答" : title}</div>}
          {themeButton}
          <button className="upload-link" aria-label="上传文档" onClick={() => open("upload")}>
            <Icon name="upload" size={17}/><span>上传文档</span>
          </button>
        </header>
        {chat.error && <div className="notice" role="alert">
          {chat.error}<IconButton name="close" label="关闭提示" size={16} onClick={chat.clearError}/>
        </div>}
        {home ? (
          <div className="start-scroll">
            <section className="start">
              <div className="orb"><img alt="" draggable="false" src="/orb.svg"/></div>
              <h1>想找回哪段记忆？</h1>
              <p>说说你还记得的细节，我来帮你查找原文。</p>
              {composer}
              {inChat && <Discovery catalogue={catalogue} onSelect={prefill}
                onWorkspace={() => open("workspace")} onUpload={() => open("upload")}
                onRefresh={refreshDocuments} editing={Boolean(input.trim())}/>}
            </section>
          </div>
        ) : chat.loading ? <div className="loading" role="status">正在打开对话…</div> : (
          <>
            <Thread messages={chat.messages} pending={chat.pending} busy={chat.busy}
              onSelect={send} onSummary={summarize} key={chat.messages[0]?.id}/>
            {composer}
          </>
        )}
        <footer className="disclaimer">AI 辅助回答，请以原文为准</footer>
      </main>
      {panel === "library" && <Library documents={documents} refresh={refreshDocuments}
        onClose={close} onUpload={() => open("upload")}/>}
      {fileHover && !panel && <div className="file-drop-shade" role="status">
        <Icon name="upload" size={30}/>松开以添加文件或文件夹
      </div>}
      {panel === "upload" && <Upload documents={documents} initialDrop={initialDrop}
        remote={remote} onRecorded={setFreshBatch} onSummary={chat.loading || chat.busy ? null : summarize}
        onClose={() => { setInitialDrop(null); close(); }} onUpdate={refreshDocuments} onWorkspace={() => open("workspace")}/>}
      {panel === "search" && <HistorySearch items={chat.conversations} onClose={close} onSelect={navigate}/>}
      {panel === "settings" && <Settings theme={theme} onTheme={setTheme} model={model} modelError={modelError}
        setHealth={setHealth} onRetry={() => setRetry(n => n + 1)} onClose={close}/>}
    </div>
    </ReadingContext.Provider>
  );
}
