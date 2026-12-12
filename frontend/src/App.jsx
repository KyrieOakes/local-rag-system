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
              <span>{step.message}</span>
              {step.elapsedMs !== null && (
                <time>{formatPipelineElapsed(step.elapsedMs)}</time>
              )}
            </div>
            {step.detail && <div className="pipeline-step-detail">{step.detail}</div>}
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
            ? "The RAG pipeline stopped"
            : hasWarning
              ? "Answer ready with a warning"
              : "Working through the RAG pipeline"}
        </div>
        {body}
      </div>
    );
  }

  return (
    <details className="pipeline-progress completed">
      <summary>
        Pipeline details
        {elapsed !== null && <span>{formatPipelineElapsed(elapsed)}</span>}
      </summary>
      {body}
    </details>
  );
}

function SourceTags({ sources = [] }) {
  const tags = groupSourceTags(sources);
  if (tags.length === 0) return null;
  return (
    <div className="message-source-tags">
      <span className="source-tags-label">Sources</span>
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
  const [loadingConversation, setLoadingConversation] = useState(false);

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
    idle: { label: "Not checked", color: "#8e8e93" },
    checking: { label: "Checking…", color: "#ff9f0a" },
    online: { label: "Connected", color: "#30d158" },
    offline: { label: "Disconnected", color: "#ff453a" },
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
      setConversationId(conv.id);
      setMessages(
        conv.messages.map((m, i) => ({
          id: Date.now() + i,
          role: m.role,
          content: m.content,
          sources: m.sources || [],
          routing: m.routing || null,
          loading: false,
          streaming: false,
          progressSteps: [],
        }))
      );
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
        err.response?.data?.detail || "Failed to load documents."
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
        text: `Deleted "${displayName}" successfully.`,
      });

      const docs = await listDocuments();
      setDocsList(Array.isArray(docs) ? docs : []);
    } catch (err) {
      setDeleteMsg({
        type: "error",
        text: `Failed to delete "${displayName}": ${
          err.response?.data?.detail || "Unknown error"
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

  async function handleSend() {
    const rawText = input.trim();

    if (!rawText || loadingQuery) return;

    setInput("");

    // Handle @rag prefix — force RAG mode
    let forceRag = false;
    let displayText = rawText;
    if (rawText.startsWith("@rag")) {
      forceRag = true;
      displayText = rawText.slice(4).trim() || rawText;
    }

    const userMsg = {
      role: "user",
      content: displayText,
    };

    setMessages((prev) => [...prev, userMsg]);

    setLoadingQuery(true);

    const placeholderId = Date.now();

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
    const recentHistory = messages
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
                            message: "Answer ready, but conversation history was not saved",
                            detail: "Copy the answer and retry the question.",
                          }),
                    }
                  : msg
              )
            );
            setLoadingQuery(false);
            if (conversationPersisted) loadConversationList();
          },
          onError({ message, phase }) {
            setMessages((prev) =>
              prev.map((msg) =>
                msg.id === placeholderId
                  ? {
                      ...msg,
                      content: msg.content || message,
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
                content: wasCancelled
                  ? msg.content || "Generation stopped."
                  : err.message ||
                    "Query failed. Please check whether the backend service is running.",
                sources: wasCancelled ? msg.sources : [],
                routing: wasCancelled ? msg.routing : "error",
                loading: false,
                streaming: false,
                progressSteps: wasCancelled
                  ? msg.progressSteps
                  : markProgressError(
                      msg.progressSteps,
                      "network",
                      err.message || "Streaming connection failed",
                    ),
              }
            : msg
        )
      );
      setLoadingQuery(false);
    } finally {
      if (activeQueryControllerRef.current === queryController) {
        activeQueryControllerRef.current = null;
      }
    }
  }

  function handleCancelQuery() {
    activeQueryControllerRef.current?.abort();
  }

  function handleKeyDown(e) {
    if (e.key === "Enter" && !e.shiftKey) {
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
        text: `${accepted.length} accepted, ${skipped.length} ignored.`,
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
    setUploadMsg({ type: "partial", text: "Scanning dropped folder…" });
    try {
      const entries = await collectDroppedEntries(event.dataTransfer);
      addUploadEntries(entries);
      if (entries.length === 0) {
        setUploadMsg({
          type: "error",
          text: "No files were found in the dropped items.",
        });
      }
    } catch (error) {
      console.error("Failed to scan dropped folder:", error);
      setUploadMsg({
        type: "error",
        text: "The dropped folder could not be read by this browser.",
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
          indexed > 0 ? `${indexed} indexed` : null,
          upToDate > 0 ? `${upToDate} already up to date` : null,
          cleanupPending > 0
            ? `${cleanupPending} old-version cleanup pending`
            : null,
          ignored > 0 ? `${ignored} ignored before upload` : null,
        ]
          .filter(Boolean)
          .join(", ");
        setUploadMsg({
          type: cleanupPending > 0 ? "partial" : "success",
          text: `${summary}.`,
        });
      } else if (indexed === 0 && upToDate === 0) {
        setUploadMsg({
          type: "error",
          text: `All ${failed} file${failed !== 1 ? "s" : ""} failed.`,
        });
      } else {
        setUploadMsg({
          type: "partial",
          text: `${indexed} indexed, ${upToDate} already up to date, ${failed} failed, ${ignored} ignored, ${cleanupPending} cleanup pending.`,
        });
      }
    } catch (err) {
      const partialResults = err.uploadResults || [];
      if (partialResults.length > 0) setUploadResults(partialResults);
      setUploadMsg({
        type: "error",
        text: `Upload stopped after ${partialResults.length}/${files.length}: ${
          err.response?.data?.detail || "Unknown error"
        }`,
      });
    } finally {
      setLoadingUpload(false);
    }
  }

  function newChat() {
    activeQueryControllerRef.current?.abort();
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
    if (diff < 60) return "just now";
    if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
    if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
    if (diff < 604800) return `${Math.floor(diff / 86400)}d ago`;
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
              <span className="logo-subtitle">Private knowledge</span>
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
          <span>New conversation</span>
        </button>

        <div className="sidebar-section">
          <div className="section-title">Conversations</div>
          <div className="conversation-list">
            {conversations.length === 0 ? (
              <div className="conv-empty">
                {conversations === null ? "Loading..." : "No conversations yet"}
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
                      {conv.title || "Untitled"}
                    </div>
                    <div className="conv-meta">
                      {conv.message_count || 0} msgs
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
                    title="Delete conversation"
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
          <div className="section-title">System</div>

          <button
            className={`sidebar-item health-item ${healthStatus}`}
            onClick={handleHealthCheck}
            disabled={healthStatus === "checking"}
          >
            <span className="item-label">Backend Status</span>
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
          <div className="section-title">Upload Document</div>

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
            Upload Document
          </button>
        </div>

        <div className="sidebar-section">
          <div className="section-title">Manage Documents</div>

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
            Browse & Delete
          </button>
        </div>

        <div className="sidebar-footnote">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true">
            <rect x="5" y="10" width="14" height="10" rx="2" />
            <path d="M8 10V7a4 4 0 0 1 8 0v3" />
          </svg>
          <span>Runs with your local services</span>
        </div>
      </aside>

      {showSidebar && (
        <button
          className="sidebar-scrim"
          onClick={() => setShowSidebar(false)}
          aria-label="Close navigation"
        />
      )}

      {showUploadPanel && (
        <div className="upload-modal-overlay" role="presentation">
          <div className="upload-modal" ref={uploadPanelRef} role="dialog" aria-modal="true" aria-labelledby="upload-title">
            <div className="upload-modal-header">
              <div>
                <span className="modal-eyebrow">KNOWLEDGE LIBRARY</span>
                <h2 id="upload-title">Add documents</h2>
              </div>

              <button className="modal-close-btn" onClick={closeUploadPanel} aria-label="Close upload panel">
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
                  ? "Scanning folder…"
                  : isDraggingFiles
                    ? "Release to scan recursively"
                    : "Drop files or a folder here"}
              </p>
              <div className="modal-upload-pickers">
                <button
                  type="button"
                  onClick={() => fileInputRef.current?.click()}
                  disabled={scanningFiles || loadingUpload}
                >
                  Choose files
                </button>
                <button
                  type="button"
                  onClick={() => folderInputRef.current?.click()}
                  disabled={scanningFiles || loadingUpload}
                >
                  Choose folder
                </button>
              </div>
              <p className="modal-upload-hint">
                Supported files are added recursively; unsupported files are ignored.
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
                                ? "Indexed; old-version cleanup will be retried"
                              : result.status === "up_to_date"
                                ? "Already up to date"
                                : `${result.chunks} chunks indexed`
                          }
                        >
                          {resultSucceeded ? "✓" : "✗"}
                        </span>
                      ) : (
                        <button
                          className="modal-file-row-remove"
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
                  <span>{skippedFiles.length} ignored</span>
                  <span>Unsupported, system, unsafe, or duplicate paths</span>
                </div>
                <div className="modal-skipped-list">
                  {skippedFiles.slice(0, 8).map((item, index) => (
                    <div key={`${item.relativePath}-${index}`}>
                      <span title={item.relativePath}>{item.relativePath}</span>
                      <span>{item.reason}</span>
                    </div>
                  ))}
                  {skippedFiles.length > 8 && (
                    <p>+ {skippedFiles.length - 8} more ignored files</p>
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
                  Uploading {uploadProgress?.completed || 0}/
                  {uploadProgress?.total || files.length}
                </span>
              ) : files.length > 0 ? (
                `Upload & Index ${files.length} File${
                  files.length !== 1 ? "s" : ""
                }`
              ) : (
                "Upload & Index"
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
                <span className="modal-eyebrow">KNOWLEDGE LIBRARY</span>
                <h2 id="documents-title">Your documents</h2>
              </div>

              <button
                className="modal-close-btn"
                onClick={() => setShowDocMgr(false)}
                aria-label="Close document manager"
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
                <p>Loading documents...</p>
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
                <p>No documents indexed yet</p>
                <p className="docmgr-hint">
                  Use the Upload panel to add documents.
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
                        {docs.length} file{docs.length > 1 ? "s" : ""}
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
                            {doc.chunks ?? 0} chunks
                          </span>

                          <button
                            className="docmgr-delete-btn"
                            onClick={() =>
                              handleDeleteDoc(documentIdentifier, doc.source)
                            }
                            disabled={deletingDocument === documentIdentifier}
                            title={`Delete ${doc.source}`}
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
              Refresh
            </button>
          </div>
        </div>
      )}

      <main className="main-area">
        <header className="topbar">
          <button
            className="sidebar-toggle"
            onClick={() => setShowSidebar((prev) => !prev)}
            aria-label={showSidebar ? "Close navigation" : "Open navigation"}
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
              <strong>{conversationId ? "Conversation" : "New conversation"}</strong>
              <small>Grounded in your knowledge library</small>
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
            aria-label="New conversation"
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

              <div className="welcome-eyebrow">YOUR PRIVATE KNOWLEDGE, READY</div>

              <h1 className="welcome-title">Ask your documents.<br /><span>Get grounded answers.</span></h1>

              <p className="welcome-desc">
                Search, connect, and understand what you already know—with sources you can inspect and a pipeline you can see.
              </p>

              <div className="welcome-hints">
                <button
                  type="button"
                  className="hint-item"
                  onClick={() => setInput("What documents are available?")}
                >
                  <span className="hint-icon">
                    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5">
                      <path d="M13 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"></path>
                      <polyline points="13 2 13 9 20 9"></polyline>
                    </svg>
                  </span>
                  <span className="hint-copy"><strong>Browse the library</strong><small>See what is ready to search</small></span>
                  <span className="hint-arrow" aria-hidden="true">↗</span>
                </button>

                <button
                  type="button"
                  className="hint-item"
                  onClick={() =>
                    setInput("Summarize the key points from my documents.")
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
                  <span className="hint-copy"><strong>Summarize key points</strong><small>Turn long documents into signal</small></span>
                  <span className="hint-arrow" aria-hidden="true">↗</span>
                </button>

                <button
                  type="button"
                  className="hint-item"
                  onClick={() =>
                    setInput("What are the main themes and topics covered?")
                  }
                >
                  <span className="hint-icon">
                    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5">
                      <circle cx="12" cy="12" r="10"></circle>
                      <line x1="12" y1="16" x2="12" y2="12"></line>
                      <line x1="12" y1="8" x2="12.01" y2="8"></line>
                    </svg>
                  </span>
                  <span className="hint-copy"><strong>Connect the themes</strong><small>Find ideas across your sources</small></span>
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
                        <ReactMarkdown>{msg.content}</ReactMarkdown>
                      </div>
                    ) : (
                      <div className="message-text">{msg.content}</div>
                    )}

                    {msg.routing && !msg.loading && (
                      <div className="message-routing">
                        <span className={`routing-badge ${msg.routing}`}>
                          {msg.routing === "rag"
                            ? "Searched documents"
                            : msg.routing === "direct"
                              ? "Direct response"
                              : msg.routing === "greeting"
                                ? "Quick reply"
                                : ""}
                        </span>
                      </div>
                    )}

                    <SourceTags sources={msg.sources} />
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
              placeholder="Ask your local knowledge base..."
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={handleKeyDown}
              disabled={loadingQuery}
              rows={1}
            />

            <button
              className="send-btn"
              onClick={loadingQuery ? handleCancelQuery : handleSend}
              disabled={!loadingQuery && !input.trim()}
              title={loadingQuery ? "Stop generation" : "Send"}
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
            <span>Your documents stay with your configured local services.</span>
            <span><kbd>Enter</kbd> send &nbsp;·&nbsp; <kbd>Shift ↵</kbd> new line</span>
          </div>
        </footer>
      </main>
    </div>
  );
}

export default App;
