import { lazy, Suspense, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { currentModel, listDocuments } from "./api";
import { modelLabel } from "./presentation";
import useChat from "./useChat";
import { IconButton } from "./components/Dialog";
import Sidebar, { HistorySearch } from "./components/Sidebar";
import { Library, Upload } from "./components/Library";
import Settings from "./components/Settings";
import { Composer, Suggestions } from "./components/Composer";
import Thread from "./components/Thread";
import Icon from "./components/Icon";
import "./App.css";

const EvaluationPage = lazy(() => import("./evaluation/EvaluationPage"));
const onEvaluation = () => window.location.hash === "#/evaluation";
function subscribePage(listener) {
  window.addEventListener("hashchange", listener);
  return () => window.removeEventListener("hashchange", listener);
}

const projects = import.meta.env.VITE_MEMORY_PROJECTS === "true";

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
  const chat = useChat();
  const evaluation = useSyncExternalStore(subscribePage, onEvaluation);
  useEffect(() => {
    document.title = evaluation ? "评估 · Local RAG" : "个人知识库 · Local RAG";
  }, [evaluation]);
  const inputRef = useRef(null);
  const [input, setInput] = useState("");
  const [force, setForce] = useState(false);
  const [panel, setPanel] = useState("");
  const [model, setModel] = useState(null);
  const [status, setStatus] = useState("checking");
  const [documents, setDocuments] = useState({ items: [], pending: true });
  const [theme, setTheme] = useState(() => localStorage.getItem("rag.theme") || "light");
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem("rag.collapsed") === "yes");
  const mobile = useMedia("(max-width: 820px)");
  const darkSystem = useMedia("(prefers-color-scheme: dark)");
  const dark = theme === "dark" || (theme === "auto" && darkSystem);
  const home = chat.messages.length === 0 && !chat.loading;
  const docRequest = useRef(0);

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
    let active = true;
    function check() {
      currentModel().then(data => {
        if (active) { setModel(data); setStatus("online"); }
      }).catch(() => {
        if (active) { setModel(null); setStatus("offline"); }
      });
    }
    check();
    window.addEventListener("focus", check);
    return () => { active = false; window.removeEventListener("focus", check); };
  }, []);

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

  function close() { setPanel(""); }
  function open(name) {
    if (name === "evaluation") {
      close();
      window.location.hash = "/evaluation";
      return;
    }
    if (name === "library") refreshDocuments();
    setPanel(name);
  }

  function returnToChat() {
    close();
    if (evaluation) window.location.hash = "/";
  }

  function newChat() {
    if (chat.loading) return;
    returnToChat();
    setInput("");
    chat.reset();
    requestAnimationFrame(() => inputRef.current?.focus());
  }

  function navigate(id) {
    returnToChat();
    if (evaluation && chat.conversationId === id) return;
    setInput("");
    chat.select(id);
  }

  function send(text = input, feedback) {
    if (!chat.send(text, feedback, force)) return;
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

  const label = modelLabel(model) || (status === "checking" ? "连接中…" : "未连接");
  const sidebar = <Sidebar chat={chat} evaluation={evaluation} mobile={mobile} open={open} onClose={close}
    count={documents.pending || documents.failed ? null : documents.items.length}
    model={label} status={status} onNew={newChat} onSelect={navigate} />;
  const composer = <Composer inputRef={inputRef} value={input} setValue={setInput} busy={chat.busy}
    onSend={send} onStop={chat.stop} onUpload={() => open("upload")}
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
    <div className={`workspace ${hidden ? "collapsed" : ""}`}>
      {!mobile && <aside inert={collapsed}>{sidebar}</aside>}
      {mobile && panel === "drawer" && <Drawer onClose={close}>{sidebar}</Drawer>}
      {evaluation && <main className="evaluation">
        <Suspense fallback={<div className="loading" role="status">正在打开评估…</div>}>
          <EvaluationPage sideButton={sideButton} themeButton={themeButton} onBack={returnToChat} />
        </Suspense>
      </main>}
      <main hidden={evaluation} className={home ? "home" : "chat"}>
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
              <Suggestions projects={projects} onSelect={text => {
                setInput(text);
                inputRef.current.focus();
                inputRef.current.setSelectionRange(text.length, text.length);
              }}/>
            </section>
          </div>
        ) : chat.loading ? <div className="loading" role="status">正在打开对话…</div> : (
          <>
            <Thread messages={chat.messages} pending={chat.pending} busy={chat.busy}
              onSelect={send} key={chat.messages[0]?.id}/>
            {composer}
          </>
        )}
        <footer className="disclaimer">回答由 AI 生成，请以原文为准</footer>
      </main>
      {panel === "library" && <Library documents={documents} refresh={refreshDocuments}
        onClose={close} onUpload={() => open("upload")}/>}
      {panel === "upload" && <Upload onClose={close} onUpdate={refreshDocuments}/>}
      {panel === "search" && <HistorySearch items={chat.conversations} onClose={close} onSelect={navigate}/>}
      {panel === "settings" && <Settings theme={theme} onTheme={setTheme} setStatus={setStatus} setModel={setModel} onClose={close}/>}
    </div>
  );
}
