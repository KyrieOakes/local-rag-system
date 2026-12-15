import { useEffect, useRef, useState } from "react";
import { getConversation, listConversations, deleteConversation, queryRagStream } from "./api";
import { markProgressError, errorText, upsertProgressStep } from "./streamPresentation";
import { recentHistory } from "./presentation";

const pendingKey = import.meta.env.VITE_WORKSPACE_DEMO === "true" ? "localrag.pendingWorkspace"
  : import.meta.env.VITE_MEMORY_PROJECTS === "true"
  ? "localrag.pendingProject" : "localrag.pendingConversation";

function historyMessages(conv) {
  return conv.messages.map((m, index) => ({
    id: `history-${index}`, role: m.role, content: m.content, sources: m.sources || [],
    clarification: m.clarification, routing: m.routing, progressSteps: [],
  }));
}

export default function useChat(provider) {
  const [messages, setMessages] = useState([]);
  const [conversationId, setConversationId] = useState(null);
  const [conversations, setConversations] = useState([]);
  const [loading, setLoading] = useState(() => Boolean(sessionStorage.getItem(pendingKey)));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const active = useRef(null);
  const listRevision = useRef(0);

  async function refresh() {
    const revision = ++listRevision.current;
    try {
      const items = await listConversations();
      if (revision === listRevision.current) setConversations(items || []);
    } catch {
      if (revision === listRevision.current) setError("无法读取历史会话，请检查连接。");
    }
  }

  useEffect(() => {
    let mounted = true;
    const pending = sessionStorage.getItem(pendingKey);
    const revision = ++listRevision.current;
    listConversations().then(items => {
      if (mounted && revision === listRevision.current) setConversations(items || []);
    }).catch(() => {
      if (mounted && revision === listRevision.current) setError("无法读取历史会话，请检查连接。");
    });
    if (pending) {
      getConversation(pending).then(conv => {
        if (!mounted) return;
        setConversationId(conv.id);
        setMessages(historyMessages(conv));
      }).catch(() => {
        if (mounted) setError("未能恢复上次提问，请从历史会话中重新打开。");
      }).finally(() => { if (mounted) setLoading(false); });
    }
    return () => { mounted = false; active.current?.abort(); };
  }, []);

  const last = messages.findLast(m => m.role === "assistant" && !m.failed);
  const pending = last?.clarification ? last : null;
  const readingUpload = last?.routing?.startsWith("upload") && last.sources?.length > 0
    && !last.progressSteps?.some(step => step.phase === "finalizing" && step.state === "warning");
  useEffect(() => {
    if (loading || busy) return;
    if (conversationId && (pending || readingUpload)) sessionStorage.setItem(pendingKey, conversationId);
    else sessionStorage.removeItem(pendingKey);
  }, [conversationId, pending, readingUpload, loading, busy]);

  function reset() {
    active.current?.abort();
    active.current = null;
    setBusy(false);
    setMessages([]);
    setConversationId(null);
    setError("");
    refresh();
  }

  async function select(id) {
    if (loading) return;
    active.current?.abort();
    setLoading(true);
    setError("");
    try {
      const conv = await getConversation(id);
      setConversationId(conv.id);
      setMessages(historyMessages(conv));
    } catch {
      setError("无法打开会话，请刷新后重试。");
    } finally {
      setLoading(false);
    }
  }

  async function remove(id) {
    try {
      await deleteConversation(id);
      if (id === conversationId) reset();
      else refresh();
    } catch {
      setError("会话删除失败，请稍后再试。");
    }
  }

  function send(raw, feedback, force, upload) {
    const text = raw.trim();
    if (!text || busy || loading || active.current) return false;
    if (!provider) {
      setError("无法确认回答模型，请打开「服务与外观」重新检查。");
      return false;
    }
    const prefix = !feedback && text.startsWith("@rag");
    const question = prefix ? text.slice(4).trim() || text : text;
    const request = new AbortController();
    active.current = request;
    const id = globalThis.crypto?.randomUUID?.() ?? String(Date.now());
    setBusy(true);
    setError("");
    setMessages(prev => [...prev,
      { role: "user", id: `user-${id}`, replyId: id, content: question },
      { role: "assistant", id, content: "", sources: [], streaming: true, progressSteps: [] },
    ]);

    function update(patch) {
      if (active.current !== request) return;
      setMessages(prev => prev.map(m => m.id !== id ? m : { ...m, ...patch(m) }));
    }

    function fail({ message, phase }) {
      const reason = errorText(message, phase);
      update(m => ({
        failed: true, streaming: false, routing: "error", content: reason,
        sources: [], clarification: null,
        progressSteps: markProgressError(m.progressSteps, phase, reason),
      }));
    }

    queryRagStream({
      question, conversationId, feedback, forceRag: prefix || force, upload, provider,
      signal: request.signal, history: recentHistory(messages),
    }, {
      onRouting({ routing, conversation_id }) {
        if (request !== active.current) return;
        if (conversation_id) setConversationId(conversation_id);
        update(() => ({ routing }));
      },
      onStatus: status => update(m => ({ progressSteps: upsertProgressStep(m.progressSteps, status) })),
      onToken: token => update(m => ({ content: m.content + token })),
      onClarification: clarification => update(() => ({ clarification })),
      onSources: sources => update(() => ({ sources: sources || [] })),
      onError: fail,
      onDone({ conversation_persisted: saved = true, elapsed_ms } = {}) {
        update(m => ({
          streaming: false, elapsed: elapsed_ms,
          progressSteps: saved ? m.progressSteps : upsertProgressStep(m.progressSteps, {
            phase: "finalizing", state: "warning", message: "回答已完成，但会话未保存",
            detail: "请复制回答后重试。",
          }),
        }));
        if (saved) refresh();
      },
    }).catch(err => {
      if (err.name === "AbortError") {
        update(m => ({ failed: true, streaming: false, stopped: true,
          content: m.content || "已停止生成。", sources: [], clarification: null }));
      } else fail({ message: err.message, phase: "network" });
    }).finally(() => {
      if (active.current === request) {
        active.current = null;
        setBusy(false);
      }
    });
    return true;
  }

  return { messages, conversations, conversationId, pending, loading, busy, error,
    reset, select, remove, send, stop: () => active.current?.abort(), clearError: () => setError("") };
}
