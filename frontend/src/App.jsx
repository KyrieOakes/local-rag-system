/**
 * 前端根组件 — Local RAG 单页聊天应用。
 *
 * 整个应用集中在一个组件中（无路由），管理以下 UI 状态：
 * - 健康检查：启动时自动检测后端连接状态（在线/离线/检测中）
 * - 侧边栏：系统状态、上传文档入口、文档管理入口
 * - 上传面板（模态框）：支持多文件选择、上传前预览、上传后结果展示
 * - 文档管理面板（模态框）：按文件类型分组列出已索引文档，支持逐个删除
 * - 聊天区：用户消息+AI 回复气泡、Markdown、真实 Pipeline 进度和来源标签
 * - 输入区：Enter 发送，Shift+Enter 换行，流式加载动画
 *
 * 交互细节：
 * - 新消息自动滚动到底部
 * - 模态框点击外部或按 Escape 关闭
 * - 欢迎页提供示例提示词，点击自动填入输入框
 * - 上传按钮有 300ms 展开动画
 * - 来源按文档聚合为轻量标签；检索分数仅保留在 API/日志中用于调试与评估
 */
import { useState, useRef, useEffect } from "react";
import ClarificationCard from "./components/ClarificationCard";
import EvidencePanel from "./components/EvidencePanel";
import ReactMarkdown from "react-markdown";
import {
  healthCheck,
  uploadDocuments,
  queryRagStream,
  listDocuments,
  deleteDocument,
  listConversations,
  getConversation,
  deleteConversation,
} from "./api";
import {
  collectDroppedEntries,
  collectInputEntries,
  prepareUploadEntries,
} from "./folderUpload";
import {
  groupSourceTags,
  progressText,
  progressDetail,
  errorText,
  markProgressError,
  phaseLabel,
  pipelineElapsedMs,
  upsertProgressStep,
} from "./streamPresentation";
import "./App.css";

function formatPipelineElapsed(milliseconds) {
  if (!Number.isFinite(milliseconds)) return "";
  if (milliseconds < 1000) return `${milliseconds} ms`;
  return `${(milliseconds / 1000).toFixed(1)} s`;
}

function PipelineProgress({ steps = [], streaming = false }) {
  if (steps.length === 0) return null;
  const elapsed = pipelineElapsedMs(steps);
  const hasError = steps.some((step) => step.state === "error");
  const hasWarning = steps.some((step) => step.state === "warning");
  const body = (
    <div className="pipeline-steps">
      {steps.map((step) => (
        <div
          className={`pipeline-step ${step.state}`}
          key={step.phase}
        >
          <span className="pipeline-step-marker" aria-hidden="true">
            {step.state === "completed"
              ? "✓"
              : step.state === "skipped"
                ? "–"
                : step.state === "error"
                  ? "!"
                  : step.state === "warning"
                    ? "!"
                  : ""}
          </span>
          <div className="pipeline-step-copy">
            <div className="pipeline-step-line">
              <span>{phaseLabel(step.phase)}</span>
              <span>{progressText(step)}</span>
              {step.elapsedMs !== null && (
                <time>{formatPipelineElapsed(step.elapsedMs)}</time>
              )}
            </div>
            {progressDetail(step) && <div className="pipeline-step-detail">{progressDetail(step)}</div>}
          </div>
        </div>
      ))}
    </div>
  );

  if (streaming || hasError || hasWarning) {
    return (
      <div
        className={`pipeline-progress live${hasError ? " failed" : ""}${hasWarning && !hasError ? " warning" : ""}`}
        aria-live="polite"
      >
        <div className="pipeline-live-title">
          <span className="pipeline-live-dot"></span>
          {hasError
            ? "本次处理已停止"
            : hasWarning
              ? "回答已完成，有提示需要查看"
              : "正在处理问题"}
        </div>
        {body}
      </div>
    );
  }

  return (
    <details className="pipeline-progress completed">
      <summary>
        查看处理过程
        {elapsed !== null && <span>{formatPipelineElapsed(elapsed)}</span>}
      </summary>
      {body}
    </details>
  );
}

const projectDemo = import.meta.env.VITE_MEMORY_PROJECTS === "true";
const pendingKey = projectDemo ? "localrag.pendingProject" : "localrag.pendingConversation";

function historyMessages(conv) {
  return conv.messages.map((m, i) => ({
    id: `history-${i}`,
    role: m.role,
    content: m.content,
    sources: m.sources || [],
    clarification: m.clarification,
    routing: m.routing || null,
    progressSteps: [],
  }));
}

function SourceTags({ sources = [] }) {
  const tags = groupSourceTags(sources);
  if (tags.length === 0) return null;
  return (
    <div className="message-source-tags">
      <span className="source-tags-label">来源</span>
      {tags.map((source) => (
        <span className="source-tag" key={source.key} title={source.title}>
          <svg
            width="12"
            height="12"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.8"
            aria-hidden="true"
          >
            <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path>
            <polyline points="14 2 14 8 20 8"></polyline>
          </svg>
          <span>{source.label}</span>
          {source.meta && <small>{source.meta}</small>}
        </span>
      ))}
    </div>
  );
}

function App() {
  const [healthStatus, setHealthStatus] = useState("idle");
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState("");
  const [loadingQuery, setLoadingQuery] = useState(false);
  const [conversationId, setConversationId] = useState(null);

  const [conversations, setConversations] = useState([]);
  const [loadingConversation, setLoadingConversation] = useState(
    () => Boolean(sessionStorage.getItem(pendingKey))
  );

  const [showSidebar, setShowSidebar] = useState(false);

  const [files, setFiles] = useState([]);
  const [skippedFiles, setSkippedFiles] = useState([]);
  const [loadingUpload, setLoadingUpload] = useState(false);
  const [scanningFiles, setScanningFiles] = useState(false);
  const [isDraggingFiles, setIsDraggingFiles] = useState(false);
  const [uploadProgress, setUploadProgress] = useState(null);
  const [uploadMsg, setUploadMsg] = useState(null);
  const [uploadResults, setUploadResults] = useState(null);
  const [showUploadPanel, setShowUploadPanel] = useState(false);
  const [uploadBtnAnim, setUploadBtnAnim] = useState(false);

  const [inputHover, setInputHover] = useState(false);

  const [showDocMgr, setShowDocMgr] = useState(false);
  const [docsList, setDocsList] = useState([]);
  const [docsLoading, setDocsLoading] = useState(false);
  const [docsError, setDocsError] = useState(null);
  const [deletingDocument, setDeletingDocument] = useState(null);
  const [deleteMsg, setDeleteMsg] = useState(null);

  const messagesEndRef = useRef(null);
  const fileInputRef = useRef(null);
  const folderInputRef = useRef(null);
  const dragDepthRef = useRef(0);
  const uploadBtnRef = useRef(null);
  const uploadPanelRef = useRef(null);
  const docMgrPanelRef = useRef(null);
  const activeQueryControllerRef = useRef(null);

  const statusConfig = {
    idle: { label: "尚未检查", color: "#8e8e93" },
    checking: { label: "检查中…", color: "#ff9f0a" },
    online: { label: "已连接", color: "#30d158" },
    offline: { label: "未连接", color: "#ff453a" },
  };

  useEffect(() => {
    if (messages.length === 0) return;

    messagesEndRef.current?.scrollIntoView({
      behavior: "smooth",
      block: "end",
    });
  }, [messages]);

  useEffect(() => {
    async function initCheck() {
      setHealthStatus("checking");
      try {
        await healthCheck();
        setHealthStatus("online");
      } catch (err) {
        console.error("Health check failed:", err.message, err.response?.status, err.response?.data);
        setHealthStatus("offline");
      }
    }

    initCheck();
  }, []);

  useEffect(
    () => () => {
      activeQueryControllerRef.current?.abort();
    },
    []
  );

  // Remember only the ID within this tab. Restore choices from the server.
  useEffect(() => {
    const id = sessionStorage.getItem(pendingKey);
    if (!id) return;
    let active = true;
    getConversation(id).then((conv) => {
      if (active) {
        setConversationId(conv.id);
        setMessages(historyMessages(conv));
      }
    }).catch((error) => {
      if (active && error.response?.status === 404) sessionStorage.removeItem(pendingKey);
    }).finally(() => {
      if (active) setLoadingConversation(false);
    });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    if (loadingConversation || loadingQuery) return;
    const last = messages.findLast((m) => m.role === "assistant" && !m.failed);
    if (conversationId && last?.clarification) sessionStorage.setItem(pendingKey, conversationId);
    else sessionStorage.removeItem(pendingKey);
  }, [conversationId, messages, loadingConversation, loadingQuery]);

  // Load conversation list on mount
  useEffect(() => {
    loadConversationList();
  }, []);

  async function loadConversationList() {
    try {
      const list = await listConversations();
      setConversations(list || []);
    } catch (err) {
      console.error("Failed to load conversation list:", err);
    }
  }

  async function switchConversation(id) {
    if (loadingConversation) return;
    activeQueryControllerRef.current?.abort();
    setLoadingConversation(true);
    try {
      const conv = await getConversation(id);
      setShowSidebar(false);
      setConversationId(conv.id);
      setMessages(historyMessages(conv));
    } catch (err) {
      console.error("Failed to load conversation:", err);
    } finally {
      setLoadingConversation(false);
    }
  }

  async function handleDeleteConversation(id, e) {
    e.stopPropagation();
    if (loadingConversation) return;
    try {
      await deleteConversation(id);
      // If the deleted conversation was active, reset to new chat
      if (conversationId === id) {
        newChat();
      }
      await loadConversationList();
    } catch (err) {
      console.error("Failed to delete conversation:", err);
    }
  }

  useEffect(() => {
    function handleClickOutside(e) {
      if (
        showUploadPanel &&
        uploadPanelRef.current &&
        !uploadPanelRef.current.contains(e.target) &&
        !uploadBtnRef.current?.contains(e.target)
      ) {
        closeUploadPanel();
      }
    }

    function handleEsc(e) {
      if (e.key === "Escape" && showUploadPanel) {
        closeUploadPanel();
      }
    }

    document.addEventListener("mousedown", handleClickOutside);
    document.addEventListener("keydown", handleEsc);

    return () => {
      document.removeEventListener("mousedown", handleClickOutside);
      document.removeEventListener("keydown", handleEsc);
    };
  }, [showUploadPanel]);

  useEffect(() => {
    function handleClickOutside(e) {
      if (
        showDocMgr &&
        docMgrPanelRef.current &&
        !docMgrPanelRef.current.contains(e.target)
      ) {
        setShowDocMgr(false);
      }
    }

    function handleEsc(e) {
      if (e.key === "Escape" && showDocMgr) {
        setShowDocMgr(false);
      }
    }

    document.addEventListener("mousedown", handleClickOutside);
    document.addEventListener("keydown", handleEsc);

    return () => {
      document.removeEventListener("mousedown", handleClickOutside);
      document.removeEventListener("keydown", handleEsc);
    };
  }, [showDocMgr]);

  async function openUploadPanel() {
    setUploadBtnAnim(true);
    await new Promise((resolve) => setTimeout(resolve, 300));
    setUploadBtnAnim(false);
    setShowUploadPanel(true);
  }

  function closeUploadPanel() {
    setShowUploadPanel(false);
    setUploadMsg(null);
    setFiles([]);
    setSkippedFiles([]);
    setScanningFiles(false);
    setIsDraggingFiles(false);
    setUploadProgress(null);
    dragDepthRef.current = 0;
    setUploadResults(null);
  }

  async function openDocManager() {
    setShowDocMgr(true);
    setDocsLoading(true);
    setDocsError(null);
    setDeleteMsg(null);

    try {
      const docs = await listDocuments();
      setDocsList(Array.isArray(docs) ? docs : []);
    } catch (err) {
      setDocsError(
        err.response?.data?.detail || "文档列表加载失败。"
      );
      setDocsList([]);
    } finally {
      setDocsLoading(false);
    }
  }

  async function handleDeleteDoc(identifier, displayName) {
    if (!identifier || deletingDocument) return;

    setDeletingDocument(identifier);
    setDeleteMsg(null);

    try {
      await deleteDocument(identifier);

      setDeleteMsg({
        type: "success",
        text: `已删除“${displayName}”。`,
      });

      const docs = await listDocuments();
      setDocsList(Array.isArray(docs) ? docs : []);
    } catch (err) {
      setDeleteMsg({
        type: "error",
        text: `未能删除“${displayName}”。 ${
          err.response?.data?.detail || "未知错误"
        }`,
      });
    } finally {
      setDeletingDocument(null);
    }
  }

  function groupByType(docs) {
    const groups = {};

    for (const doc of docs) {
      const fileType = doc.file_type || "unknown";

      if (!groups[fileType]) {
        groups[fileType] = [];
      }

      groups[fileType].push(doc);
    }

    return groups;
  }

  async function handleSend(text = input, feedback) {
    const rawText = text.trim();

    if (!rawText || loadingQuery || loadingConversation || activeQueryControllerRef.current) return;

    setInput("");

    // Handle @rag prefix — force RAG mode
    let forceRag = false;
    let displayText = rawText;
    if (!feedback && rawText.startsWith("@rag")) {
      forceRag = true;
      displayText = rawText.slice(4).trim() || rawText;
    }

    const placeholderId = Date.now();
    const userMsg = {
      replyId: placeholderId,
      role: "user",
      content: displayText,
    };

    setMessages((prev) => [...prev, userMsg]);

    setLoadingQuery(true);

    setMessages((prev) => [
      ...prev,
      {
        id: placeholderId,
        role: "assistant",
        content: "",
        sources: [],
        routing: null,
        loading: true,
        streaming: true,
        progressSteps: [],
      },
    ]);

    // Send a recent tail only to reconcile the brief async-persistence race.
    // The backend restores authoritative history by conversation_id and applies
    // tokenizer-based context budgeting.
    const failed = new Set(messages.filter((m) => m.failed).map((m) => m.id));
    const recentHistory = messages
      .filter((m) => !m.failed && !failed.has(m.replyId))
      .filter((m) => m.role === "user" || m.role === "assistant")
      .slice(-20)
      .map(({ role, content }) => ({ role, content }));
    const queryController = new AbortController();
    activeQueryControllerRef.current = queryController;

    try {
      await queryRagStream(
        {
          question: displayText,
          conversationId,
          history: recentHistory,
          forceRag,
          feedback,
          signal: queryController.signal,
        },
        {
          onRouting({ routing, conversation_id }) {
            if (conversation_id) setConversationId(conversation_id);
            setMessages((prev) =>
              prev.map((msg) =>
                msg.id === placeholderId ? { ...msg, routing } : msg
              )
            );
          },
          onStatus(status) {
            setMessages((prev) =>
              prev.map((msg) =>
                msg.id === placeholderId
                  ? {
                      ...msg,
                      progressSteps: upsertProgressStep(
                        msg.progressSteps,
                        status,
                      ),
                    }
                  : msg
              )
            );
          },
          onToken(token) {
            setMessages((prev) => {
              const msg = prev.find((m) => m.id === placeholderId);
              const firstToken = msg?.loading && msg.content === "";
              return prev.map((m) =>
                m.id === placeholderId
                  ? {
                      ...m,
                      content: m.content + token,
                      loading: !firstToken ? m.loading : false,
                    }
                  : m
              );
            });
          },
          onClarification(clarification) {
            setMessages((prev) => prev.map((msg) =>
              msg.id === placeholderId ? { ...msg, clarification } : msg
            ));
          },
          onSources(sources) {
            setMessages((prev) =>
              prev.map((msg) =>
                msg.id === placeholderId
                  ? { ...msg, sources: sources || [] }
                  : msg
              )
            );
          },
          onDone({ conversation_persisted: conversationPersisted = true } = {}) {
            setMessages((prev) =>
              prev.map((msg) =>
                msg.id === placeholderId
                  ? {
                      ...msg,
                      loading: false,
                      streaming: false,
                      conversationPersisted,
                      progressSteps: conversationPersisted
                        ? msg.progressSteps
                        : upsertProgressStep(msg.progressSteps, {
                            phase: "finalizing",
                            state: "warning",
                            message: "回答已完成，但会话未保存",
                            detail: "请复制回答后重试。",
                          }),
                    }
                  : msg
              )
            );
            setLoadingQuery(false);
            if (conversationPersisted) loadConversationList();
          },
          onError({ message: rawMessage, phase }) {
            const message = errorText(rawMessage, phase);
            setMessages((prev) =>
              prev.map((msg) =>
                msg.id === placeholderId
                  ? {
                      ...msg,
                      content: message,
                      clarification: null,
                      failed: true,
                      loading: false,
                      streaming: false,
                      routing: "error",
                      progressSteps: markProgressError(
                        msg.progressSteps,
                        phase,
                        message,
                      ),
                    }
                  : msg
              )
            );
            console.error("Stream error:", message);
          },
        }
      );
    } catch (err) {
      const wasCancelled = err.name === "AbortError";
      setMessages((prev) =>
        prev.map((msg) =>
          msg.id === placeholderId
            ? {
                ...msg,
                failed: true,
                clarification: null,
                content: wasCancelled
                  ? msg.content || "已停止生成。"
                  : errorText(err.message, "network"),
                sources: wasCancelled ? msg.sources : [],
                routing: wasCancelled ? msg.routing : "error",
                loading: false,
                streaming: false,
                progressSteps: wasCancelled
                  ? msg.progressSteps
                  : markProgressError(
                      msg.progressSteps,
                      "network",
                      err.message || "连接中断",
                    ),
              }
            : msg
        )
      );
      setLoadingQuery(false);
    } finally {
      if (activeQueryControllerRef.current === queryController) {
        activeQueryControllerRef.current = null;
        setLoadingQuery(false);
      }
    }
  }

  function handleCancelQuery() {
    activeQueryControllerRef.current?.abort();
  }

  function handleKeyDown(e) {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      handleSend();
    }
  }

  async function handleHealthCheck() {
    setHealthStatus("checking");

    try {
      await healthCheck();
      setHealthStatus("online");
    } catch (err) {
      console.error("Health check failed:", err.message, err.response?.status, err.response?.data);
      setHealthStatus("offline");
    }
  }

  function addUploadEntries(entries) {
    const { accepted, skipped } = prepareUploadEntries(entries, files);
    if (accepted.length > 0) {
      setFiles((previous) => [...previous, ...accepted]);
    }
    if (skipped.length > 0) {
      setSkippedFiles((previous) => [...previous, ...skipped]);
    }

    setUploadResults(null);
    setUploadProgress(null);
    if (skipped.length > 0) {
      setUploadMsg({
        type: accepted.length > 0 || files.length > 0 ? "partial" : "error",
        text: `已选择 ${accepted.length} 个文件，已忽略 ${skipped.length} 个。`,
      });
    } else if (accepted.length > 0) {
      setUploadMsg(null);
    }
  }

  function handleSelectedFiles(event) {
    const entries = collectInputEntries(event.target.files);
    if (entries.length > 0) addUploadEntries(entries);
    event.target.value = "";
  }

  function handleUploadDragEnter(event) {
    event.preventDefault();
    event.stopPropagation();
    dragDepthRef.current += 1;
    setIsDraggingFiles(true);
  }

  function handleUploadDragOver(event) {
    event.preventDefault();
    event.stopPropagation();
    event.dataTransfer.dropEffect = "copy";
  }

  function handleUploadDragLeave(event) {
    event.preventDefault();
    event.stopPropagation();
    dragDepthRef.current = Math.max(0, dragDepthRef.current - 1);
    if (dragDepthRef.current === 0) setIsDraggingFiles(false);
  }

  async function handleUploadDrop(event) {
    event.preventDefault();
    event.stopPropagation();
    dragDepthRef.current = 0;
    setIsDraggingFiles(false);
    if (scanningFiles || loadingUpload) return;

    setScanningFiles(true);
    setUploadMsg({ type: "partial", text: "正在扫描拖入的文件夹…" });
    try {
      const entries = await collectDroppedEntries(event.dataTransfer);
      addUploadEntries(entries);
      if (entries.length === 0) {
        setUploadMsg({
          type: "error",
          text: "未找到文件。",
        });
      }
    } catch (error) {
      console.error("Failed to scan dropped folder:", error);
      setUploadMsg({
        type: "error",
        text: "当前浏览器无法读取该文件夹。",
      });
    } finally {
      setScanningFiles(false);
    }
  }

  async function handleUpload() {
    if (files.length === 0 || loadingUpload) return;

    setLoadingUpload(true);
    setUploadMsg(null);
    setUploadResults(null);
    setUploadProgress({ completed: 0, total: files.length });

    try {
      const data = await uploadDocuments(files, {
        batchSize: 20,
        onProgress: setUploadProgress,
      });
      const results = data.results;

      setUploadResults(results);

      const indexed = results.filter((r) => r.status === "indexed").length;
      const upToDate = results.filter(
        (r) => r.status === "up_to_date"
      ).length;
      const failed = results.filter((r) => r.status === "error").length;
      const cleanupPending = results.filter(
        (r) => r.cleanup_pending
      ).length;
      const ignored = skippedFiles.length;

      if (failed === 0) {
        const summary = [
          indexed > 0 ? `已索引 ${indexed} 个` : null,
          upToDate > 0 ? `${upToDate} 个已是最新` : null,
          cleanupPending > 0
            ? `${cleanupPending} 个旧版本待清理`
            : null,
          ignored > 0 ? `上传前已忽略 ${ignored} 个` : null,
        ]
          .filter(Boolean)
          .join(", ");
        setUploadMsg({
          type: cleanupPending > 0 ? "partial" : "success",
          text: `${summary}。`,
        });
      } else if (indexed === 0 && upToDate === 0) {
        setUploadMsg({
          type: "error",
          text: `${failed} 个文件全部上传失败。`,
        });
      } else {
        setUploadMsg({
          type: "partial",
          text: `已索引 ${indexed} 个，已是最新 ${upToDate} 个，失败 ${failed} 个，忽略 ${ignored} 个，待清理 ${cleanupPending} 个。`,
        });
      }
    } catch (err) {
      const partialResults = err.uploadResults || [];
      if (partialResults.length > 0) setUploadResults(partialResults);
      setUploadMsg({
        type: "error",
        text: `上传中断，已处理 ${partialResults.length}/${files.length}。 ${
          err.response?.data?.detail || "未知错误"
        }`,
      });
    } finally {
      setLoadingUpload(false);
    }
  }

  function newChat() {
    if (loadingConversation) return;
    activeQueryControllerRef.current?.abort();
    setShowSidebar(false);
    setMessages([]);
    setInput("");
    setConversationId(null);
    loadConversationList();
  }

  function fileTypeIcon(fileType) {
    if (fileType === ".pdf") return (
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5">
        <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path>
        <polyline points="14 2 14 8 20 8"></polyline>
        <line x1="16" y1="13" x2="8" y2="13"></line>
        <line x1="16" y1="17" x2="8" y2="17"></line>
        <polyline points="10 9 9 9 8 9"></polyline>
      </svg>
    );
    if (fileType === ".txt") return (
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5">
        <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path>
        <polyline points="14 2 14 8 20 8"></polyline>
        <line x1="16" y1="13" x2="8" y2="13"></line>
        <line x1="16" y1="17" x2="8" y2="17"></line>
      </svg>
    );
    if (fileType === ".md") return (
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5">
        <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path>
        <polyline points="14 2 14 8 20 8"></polyline>
        <path d="M8 13h2l1 3 1-5 1 5 1-3h2"></path>
      </svg>
    );
    return (
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5">
        <path d="M13 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"></path>
        <polyline points="13 2 13 9 20 9"></polyline>
      </svg>
    );
  }

  function formatConvTime(timestamp) {
    if (!timestamp) return "";
    const now = Date.now() / 1000;
    const diff = now - timestamp;
    if (diff < 60) return "刚刚";
    if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
    if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`;
    if (diff < 604800) return `${Math.floor(diff / 86400)} 天前`;
    return new Date(timestamp * 1000).toLocaleDateString();
  }

  function getFileResult(filename) {
    if (!Array.isArray(uploadResults)) return null;
    return uploadResults.find((r) => r.filename === filename) || null;
  }

  return (
    <div className="chat-container">
      <div className="noise-overlay"></div>

      <aside className={`sidebar ${showSidebar ? "open" : ""}`}>
        <div className="sidebar-header">
          <div className="sidebar-logo">
            <span className="logo-icon" aria-hidden="true">
              <svg viewBox="0 0 32 32" fill="none">
                <rect width="32" height="32" rx="9" fill="currentColor" />
                <path d="M9.5 11.5h13M9.5 16h9M9.5 20.5h6" stroke="white" strokeWidth="2" strokeLinecap="round" />
                <circle cx="22.2" cy="20.8" r="3.3" fill="white" fillOpacity=".92" />
              </svg>
            </span>
            <span className="logo-copy">
              <span className="logo-text">Local RAG</span>
              <span className="logo-subtitle">个人知识库</span>
            </span>
          </div>
        </div>

        <button className="new-chat-btn" onClick={newChat}>
          <svg
            width="16"
            height="16"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
          >
            <line x1="12" y1="5" x2="12" y2="19"></line>
            <line x1="5" y1="12" x2="19" y2="12"></line>
          </svg>
          <span>新建会话</span>
        </button>

        <div className="sidebar-section history-section">
          <div className="section-title">历史会话</div>
          <div className="conversation-list">
            {conversations.length === 0 ? (
              <div className="conv-empty">
                {conversations === null ? "加载中…" : "暂无历史会话"}
              </div>
            ) : (
              conversations.map((conv) => (
                <div
                  key={conv.id}
                  className={`conv-item ${
                    conv.id === conversationId ? "active" : ""
                  }`}
                  onClick={() => switchConversation(conv.id)}
                >
                  <div className="conv-info">
                    <div className="conv-title">
                      {conv.title || "未命名"}
                    </div>
                    <div className="conv-meta">
                      {conv.message_count || 0} 条消息
                      {conv.updated_at && (
                        <>
                          {" · "}
                          {formatConvTime(conv.updated_at)}
                        </>
                      )}
                    </div>
                  </div>
                  <button
                    className="conv-delete-btn"
                    onClick={(e) => handleDeleteConversation(conv.id, e)}
                    title="删除会话"
                  >
                    <svg
                      width="12"
                      height="12"
                      viewBox="0 0 24 24"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="2"
                    >
                      <polyline points="3 6 5 6 21 6"></polyline>
                      <path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"></path>
                      <path d="M10 11v6"></path>
                      <path d="M14 11v6"></path>
                    </svg>
                  </button>
                </div>
              ))
            )}
          </div>
        </div>

        <div className="sidebar-section">
          <div className="section-title">系统</div>

          <button
            className={`sidebar-item health-item ${healthStatus}`}
            onClick={handleHealthCheck}
            disabled={healthStatus === "checking"}
          >
            <span className="item-label">后端状态</span>
            <span
              className="status-badge"
              style={{ color: statusConfig[healthStatus].color }}
            >
              <span
                className="status-dot"
                style={{ background: statusConfig[healthStatus].color }}
              ></span>
              {statusConfig[healthStatus].label}
            </span>
          </button>

        </div>

        <div className="sidebar-section">
          <div className="section-title">上传文档</div>

          <button
            ref={uploadBtnRef}
            className={`upload-trigger-btn ${
              uploadBtnAnim ? "expanding" : ""
            }`}
            onClick={openUploadPanel}
          >
            <svg
              width="18"
              height="18"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.5"
            >
              <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>
              <polyline points="17 8 12 3 7 8"></polyline>
              <line x1="12" y1="3" x2="12" y2="15"></line>
            </svg>
            上传文档
          </button>
        </div>

        <div className="sidebar-section">
          <div className="section-title">管理文档</div>

          <button className="docmgr-trigger-btn" onClick={openDocManager}>
            <svg
              width="18"
              height="18"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.5"
            >
              <path d="M13 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"></path>
              <polyline points="13 2 13 9 20 9"></polyline>
            </svg>
            浏览与删除
          </button>
        </div>

        <div className="sidebar-footnote">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true">
            <rect x="5" y="10" width="14" height="10" rx="2" />
            <path d="M8 10V7a4 4 0 0 1 8 0v3" />
          </svg>
          <span>使用本机服务</span>
        </div>
      </aside>

      {showSidebar && (
        <button
          className="sidebar-scrim"
          onClick={() => setShowSidebar(false)}
          aria-label="关闭导航"
        />
      )}

      {showUploadPanel && (
        <div className="upload-modal-overlay" role="presentation">
          <div className="upload-modal" ref={uploadPanelRef} role="dialog" aria-modal="true" aria-labelledby="upload-title">
            <div className="upload-modal-header">
              <div>
                <span className="modal-eyebrow">知识库</span>
                <h2 id="upload-title">添加文档</h2>
              </div>

              <button className="modal-close-btn" onClick={closeUploadPanel} aria-label="关闭上传面板">
                <svg
                  width="20"
                  height="20"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                >
                  <line x1="18" y1="6" x2="6" y2="18"></line>
                  <line x1="6" y1="6" x2="18" y2="18"></line>
                </svg>
              </button>
            </div>

            <div
              className={`modal-upload-area ${files.length > 0 ? "has-files" : ""} ${
                isDraggingFiles ? "is-dragging" : ""
              }`}
              onDragEnter={handleUploadDragEnter}
              onDragOver={handleUploadDragOver}
              onDragLeave={handleUploadDragLeave}
              onDrop={handleUploadDrop}
            >
              <input
                ref={fileInputRef}
                type="file"
                accept=".pdf,.txt,.md,.markdown,.docx"
                multiple
                style={{ display: "none" }}
                disabled={scanningFiles || loadingUpload}
                onChange={handleSelectedFiles}
              />
              <input
                ref={folderInputRef}
                type="file"
                multiple
                webkitdirectory=""
                directory=""
                style={{ display: "none" }}
                disabled={scanningFiles || loadingUpload}
                onChange={handleSelectedFiles}
              />

              <svg
                width="32"
                height="32"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.5"
              >
                <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>
                <polyline points="17 8 12 3 7 8"></polyline>
                <line x1="12" y1="3" x2="12" y2="15"></line>
              </svg>
              <p className="modal-upload-text">
                {scanningFiles
                  ? "正在扫描文件夹…"
                  : isDraggingFiles
                    ? "松开后扫描所有子文件夹"
                    : "将文件或文件夹拖到这里"}
              </p>
              <div className="modal-upload-pickers">
                <button
                  type="button"
                  onClick={() => fileInputRef.current?.click()}
                  disabled={scanningFiles || loadingUpload}
                >
                  选择文件
                </button>
                <button
                  type="button"
                  onClick={() => folderInputRef.current?.click()}
                  disabled={scanningFiles || loadingUpload}
                >
                  选择文件夹
                </button>
              </div>
              <p className="modal-upload-hint">
                自动扫描子文件夹，忽略不支持的文件。
              </p>
            </div>

            {files.length > 0 && (
              <div className="modal-file-list">
                {files.map((entry, idx) => {
                  const result = getFileResult(entry.relativePath);
                  const resultSucceeded =
                    result && result.status !== "error";
                  return (
                    <div
                      key={entry.relativePath}
                      className={`modal-file-row${
                        result ? resultSucceeded ? " success" : " error" : ""
                      }`}
                    >
                      <span className="modal-file-row-icon">
                        {fileTypeIcon(
                          entry.file.name.slice(entry.file.name.lastIndexOf("."))
                        )}
                      </span>
                      <div className="modal-file-row-info">
                        <p
                          className="modal-file-row-name"
                          title={entry.relativePath}
                        >
                          {entry.relativePath}
                        </p>
                        <p className="modal-file-row-size">
                          {(entry.file.size / 1024).toFixed(1)} KB
                        </p>
                      </div>
                      {result ? (
                        <span
                          className={`modal-file-row-status ${
                            resultSucceeded ? "success" : "error"
                          }`}
                          title={
                            result.status === "error"
                              ? result.error
                              : result.cleanup_pending
                                ? "已索引，稍后重试清理旧版本"
                              : result.status === "up_to_date"
                                ? "已是最新版本"
                                : `已索引 ${result.chunks} 个片段`
                          }
                        >
                          {resultSucceeded ? "✓" : "✗"}
                        </span>
                      ) : (
                        <button
                          className="modal-file-row-remove" aria-label={`移除 ${entry.relativePath}`}
                          onClick={(e) => {
                            e.stopPropagation();
                            setFiles((prev) =>
                              prev.filter((_, i) => i !== idx)
                            );
                            setUploadMsg(null);
                            setUploadResults(null);
                          }}
                        >
                          ✕
                        </button>
                      )}
                    </div>
                  );
                })}
              </div>
            )}

            {skippedFiles.length > 0 && (
              <div className="modal-skipped-files">
                <div className="modal-skipped-header">
                  <span>{skippedFiles.length} 个文件已忽略</span>
                  <span>不支持的格式、系统文件、不安全路径或重复路径</span>
                </div>
                <div className="modal-skipped-list">
                  {skippedFiles.slice(0, 8).map((item, index) => (
                    <div key={`${item.relativePath}-${index}`}>
                      <span title={item.relativePath}>{item.relativePath}</span>
                      <span>{item.reason}</span>
                    </div>
                  ))}
                  {skippedFiles.length > 8 && (
                    <p>+ {skippedFiles.length - 8} 个其他已忽略的文件</p>
                  )}
                </div>
              </div>
            )}

            <button
              className="modal-upload-btn"
              onClick={handleUpload}
              disabled={files.length === 0 || loadingUpload}
            >
              {loadingUpload ? (
                <span className="modal-btn-loading">
                  <span className="modal-loader"></span>
                  正在上传 {uploadProgress?.completed || 0}/
                  {uploadProgress?.total || files.length}
                </span>
              ) : files.length > 0 ? (
                `上传并索引 ${files.length} 个文件`
              ) : (
                "上传并建立索引"
              )}
            </button>

            {uploadMsg && (
              <div className={`modal-upload-msg ${uploadMsg.type}`}>
                {uploadMsg.text}
              </div>
            )}
          </div>
        </div>
      )}

      {showDocMgr && (
        <div className="upload-modal-overlay" role="presentation">
          <div className="upload-modal docmgr-modal" ref={docMgrPanelRef} role="dialog" aria-modal="true" aria-labelledby="documents-title">
            <div className="upload-modal-header">
              <div>
                <span className="modal-eyebrow">知识库</span>
                <h2 id="documents-title">我的文档</h2>
              </div>

              <button
                className="modal-close-btn"
                onClick={() => setShowDocMgr(false)}
                aria-label="关闭文档管理"
              >
                <svg
                  width="20"
                  height="20"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                >
                  <line x1="18" y1="6" x2="6" y2="18"></line>
                  <line x1="6" y1="6" x2="18" y2="18"></line>
                </svg>
              </button>
            </div>

            {docsLoading ? (
              <div className="docmgr-loading">
                <div className="typing-indicator">
                  <span></span>
                  <span></span>
                  <span></span>
                </div>
                <p>正在加载文档…</p>
              </div>
            ) : docsError ? (
              <div className="docmgr-error">
                <p>{docsError}</p>

                <button className="docmgr-retry-btn" onClick={openDocManager}>
                  Retry
                </button>
              </div>
            ) : docsList.length === 0 ? (
              <div className="docmgr-empty">
                <div className="docmgr-empty-icon">
                  <svg width="40" height="40" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1" opacity="0.5">
                    <path d="M13 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z" />
                    <polyline points="13 2 13 9 20 9" />
                  </svg>
                </div>
                <p>暂无已索引的文档</p>
                <p className="docmgr-hint">
                  请通过上传面板添加文档。
                </p>
              </div>
            ) : (
              <div className="docmgr-list">
                {Object.entries(groupByType(docsList)).map(([fileType, docs]) => (
                  <div key={fileType} className="docmgr-group">
                    <div className="docmgr-group-header">
                      <span className="docmgr-group-icon">
                        {fileTypeIcon(fileType)}
                      </span>
                      <span className="docmgr-group-type">{fileType}</span>
                      <span className="docmgr-group-count">
                        {docs.length} 个文件
                      </span>
                    </div>

                    <div className="docmgr-group-files">
                      {docs.map((doc) => {
                        const documentIdentifier = doc.document_id || doc.source;
                        return (
                        <div key={documentIdentifier} className="docmgr-file-row">
                          <span
                            className="docmgr-file-name"
                            title={doc.source}
                          >
                            {doc.source}
                          </span>

                          <span className="docmgr-file-chunks">
                            {doc.chunks ?? 0} 个片段
                          </span>

                          <button
                            className="docmgr-delete-btn"
                            onClick={() =>
                              handleDeleteDoc(documentIdentifier, doc.source)
                            }
                            disabled={deletingDocument === documentIdentifier}
                            title={`删除 ${doc.source}`}
                          >
                            {deletingDocument === documentIdentifier ? (
                              <span className="docmgr-delete-loader"></span>
                            ) : (
                              <svg
                                width="16"
                                height="16"
                                viewBox="0 0 24 24"
                                fill="none"
                                stroke="currentColor"
                                strokeWidth="2"
                              >
                                <polyline points="3 6 5 6 21 6"></polyline>
                                <path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path>
                              </svg>
                            )}
                          </button>
                        </div>
                        );
                      })}
                    </div>
                  </div>
                ))}

                {deleteMsg && (
                  <div className={`modal-upload-msg ${deleteMsg.type}`}>
                    {deleteMsg.text}
                  </div>
                )}
              </div>
            )}

            <button className="docmgr-refresh-btn" onClick={openDocManager}>
              <svg
                width="16"
                height="16"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
              >
                <polyline points="23 4 23 10 17 10"></polyline>
                <polyline points="1 20 1 14 7 14"></polyline>
                <path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"></path>
              </svg>
              刷新
            </button>
          </div>
        </div>
      )}

      <main className="main-area">
        <header className="topbar">
          <button
            className="sidebar-toggle"
            onClick={() => setShowSidebar((prev) => !prev)}
            aria-label={showSidebar ? "关闭导航" : "打开导航"}
            aria-expanded={showSidebar}
          >
            <svg
              width="20"
              height="20"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
            >
              <line x1="3" y1="12" x2="21" y2="12"></line>
              <line x1="3" y1="6" x2="21" y2="6"></line>
              <line x1="3" y1="18" x2="21" y2="18"></line>
            </svg>
          </button>

          <div className="topbar-title">
            <span className="topbar-title-copy">
              <strong>{conversationId ? "当前会话" : "新建会话"}</strong>
              <small>从资料中查找原文</small>
            </span>
            <span className={`topbar-status ${healthStatus}`}>
              <span
                className="title-dot"
                style={{ background: statusConfig[healthStatus].color }}
              ></span>
              {statusConfig[healthStatus].label}
            </span>
          </div>

          <button
            className="new-chat-btn-icon"
            onClick={newChat}
            aria-label="新建会话"
          >
            <svg
              width="18"
              height="18"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
            >
              <line x1="12" y1="5" x2="12" y2="19"></line>
              <line x1="5" y1="12" x2="19" y2="12"></line>
            </svg>
          </button>
        </header>

        <section className="messages-area">
          {messages.length === 0 && !loadingQuery && (
            <div className="welcome">
              <div className="welcome-icon">
                <svg width="52" height="52" viewBox="0 0 52 52" fill="none" aria-hidden="true">
                  <circle cx="26" cy="26" r="25" stroke="white" strokeOpacity=".12" />
                  <path d="M16 18.5h20M16 25.5h14M16 32.5h9" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" />
                  <circle cx="36" cy="33" r="6" fill="currentColor" />
                  <path d="m33.8 33 1.5 1.5 3.2-3.4" stroke="white" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
                </svg>
              </div>

              <div className="welcome-eyebrow">{projectDemo ? "中文会议与模拟项目 · 示例问题" : "中文会议 · 示例问题"}</div>

              <h1 className="welcome-title">只记得几个线索？<br /><span>从那次讨论说起。</span></h1>

              <p className="welcome-desc">
                说说当时聊了什么，再从原文里核对细节。点击示例填入问题。
              </p>

              <div className="welcome-hints">
                <button
                  type="button"
                  className="hint-item"
                  onClick={() => setInput("我记得有次聊到流浪地球，选的什么档期来着？")}
                >
                  <span className="hint-icon">
                    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5">
                      <path d="M13 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"></path>
                      <polyline points="13 2 13 9 20 9"></polyline>
                    </svg>
                  </span>
                  <span className="hint-copy"><strong>电影档期</strong><small>《流浪地球》选了哪一档？</small></span>
                  <span className="hint-arrow" aria-hidden="true">↗</span>
                </button>

                <button
                  type="button"
                  className="hint-item"
                  onClick={() =>
                    setInput(projectDemo
                      ? "我记得有个银行接口项目，最后采用了什么方案来着？"
                      : "我记得有场讨论人工智能的会议，具体讨论的是哪个行业的应用来着？")
                  }
                >
                  <span className="hint-icon">
                    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5">
                      <line x1="8" y1="6" x2="21" y2="6"></line>
                      <line x1="8" y1="12" x2="21" y2="12"></line>
                      <line x1="8" y1="18" x2="21" y2="18"></line>
                      <line x1="3" y1="6" x2="3.01" y2="6"></line>
                      <line x1="3" y1="12" x2="3.01" y2="12"></line>
                      <line x1="3" y1="18" x2="3.01" y2="18"></line>
                    </svg>
                  </span>
                  <span className="hint-copy"><strong>{projectDemo ? "银行接口" : "人工智能"}</strong>
                    <small>{projectDemo ? "最后采用了什么方案？" : "当时谈到哪个行业？"}</small></span>
                  <span className="hint-arrow" aria-hidden="true">↗</span>
                </button>

                <button
                  type="button"
                  className="hint-item"
                  onClick={() =>
                    setInput("我记得有人给投资组合取名字，叫什么来着？")
                  }
                >
                  <span className="hint-icon">
                    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5">
                      <circle cx="12" cy="12" r="10"></circle>
                      <line x1="12" y1="16" x2="12" y2="12"></line>
                      <line x1="12" y1="8" x2="12.01" y2="8"></line>
                    </svg>
                  </span>
                  <span className="hint-copy"><strong>投资论坛</strong><small>那个投资组合叫什么？</small></span>
                  <span className="hint-arrow" aria-hidden="true">↗</span>
                </button>
              </div>
            </div>
          )}

          {messages.map((msg, index) => (
            <div
              key={msg.id || index}
              className={`message ${msg.role}`}
            >
              <div className="message-avatar">
                {msg.role === "user" ? (
                  <svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><circle cx="12" cy="8" r="3.2" /><path d="M5.5 19c.7-4 3-6 6.5-6s5.8 2 6.5 6" /></svg>
                ) : (
                  <svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M6.5 7.5h11M6.5 12h8M6.5 16.5h5" /><circle cx="18" cy="17" r="2.5" fill="currentColor" stroke="none" /></svg>
                )}
              </div>

              <div className="message-content">
                {msg.role === "assistant" && (
                  <PipelineProgress
                    steps={msg.progressSteps}
                    streaming={msg.streaming}
                  />
                )}

                {msg.loading && !msg.content ? (
                  <div className="message-waiting">
                    <div className="typing-indicator">
                      <span></span>
                      <span></span>
                      <span></span>
                    </div>
                  </div>
                ) : (
                  <>
                    {msg.role === "assistant" ? (
                      <div className="message-text">
                        {msg.clarification || msg.sources?.some((s) => s.evidence_id)
                          ? msg.content : <ReactMarkdown>{msg.content}</ReactMarkdown>}
                      </div>
                    ) : (
                      <div className="message-text">{msg.content}</div>
                    )}

                    {msg.routing && !msg.loading && (
                      <div className="message-routing">
                        <span className={`routing-badge ${msg.routing}`}>
                          {msg.routing === "rag"
                            ? "已检索文档"
                            : msg.routing === "direct"
                              ? "直接回答"
                              : msg.routing === "greeting"
                                ? "快捷回复"
                                : ""}
                        </span>
                      </div>
                    )}

                    {msg.clarification && !msg.streaming && !messages.slice(index + 1).some(
                      (m) => m.role === "assistant" && !m.failed && !m.streaming
                    ) && (
                      <ClarificationCard task={msg.clarification} onSelect={handleSend}
                        disabled={loadingQuery || loadingConversation} />
                    )}
                    {msg.sources?.some((s) => s.evidence_id) ?
                      msg.sources.map((ref) => <EvidencePanel key={ref.evidence_id} evidence={ref} />)
                      : <SourceTags sources={msg.sources} />}
                  </>
                )}
              </div>
            </div>
          ))}

          <div ref={messagesEndRef}></div>
        </section>

        <footer className="input-area">
          <div
            className={`input-wrapper ${
              inputHover || input.trim() ? "glow" : ""
            }`}
            onMouseEnter={() => setInputHover(true)}
            onMouseLeave={() => setInputHover(false)}
          >
            <textarea
              className="chat-input"
              value={input}
              placeholder="试着说说当时在讨论什么…"
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={handleKeyDown}
              disabled={loadingQuery}
              rows={1}
            />

            <button
              className="send-btn"
              onClick={loadingQuery ? handleCancelQuery : () => handleSend()}
              disabled={!loadingQuery && !input.trim()}
              title={loadingQuery ? "停止生成" : "发送"}
            >
              {loadingQuery ? (
                <svg
                  width="15"
                  height="15"
                  viewBox="0 0 24 24"
                  fill="currentColor"
                  aria-hidden="true"
                >
                  <rect x="5" y="5" width="14" height="14" rx="2"></rect>
                </svg>
              ) : (
                <svg
                  width="18"
                  height="18"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                >
                  <line x1="22" y1="2" x2="11" y2="13"></line>
                  <polygon points="22 2 15 22 11 13 2 9 22 2"></polygon>
                </svg>
              )}
            </button>
          </div>

          <div className="input-footer">
            <span>回答依据可展开核对，请以原文为准。</span>
            <span><kbd>Enter</kbd> 发送 &nbsp;·&nbsp; <kbd>Shift ↵</kbd> 换行</span>
          </div>
        </footer>
      </main>
    </div>
  );
}

export default App;
