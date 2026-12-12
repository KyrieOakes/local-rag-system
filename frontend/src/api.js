/**
 * 后端 API 通信层。
 *
 * 封装所有与 FastAPI 后端的 HTTP 请求：
 * - currentModel() — GET /rag/model，获取回答模型
 * - evaluationReplay(key, signal) — GET /evaluation/replays/{key}，只读取已导出的逐题记录
 * - uploadDocument(file) — POST /documents/upload，上传单个文件
 * - uploadDocuments(entries) — 分批调用 POST /documents/upload-batch，上传文件及相对路径
 * - queryRag({question, conversationId, history, forceRag}) — POST /rag/query，发送 RAG 查询
 * - listDocuments() — GET /documents，列出已索引文档
 * - documentContent(id) — GET /documents/{id}/content，读取已索引原件或文字
 * - deleteDocuments(entries) — POST /documents/delete-batch，按编号和预期版本批量删除
 * - deleteDocument(identifier) — DELETE /documents/{document_id_or_source}，删除文档
 *
 * 所有请求通过 axios 实例发送，baseURL 统一配置。
 */
import axios from 'axios';
import { uploadForm } from './importPlan.js';

export const API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:8000'
).replace(/\/+$/, '');
const API_KEY = import.meta.env.VITE_API_KEY || '';
const authHeaders = API_KEY ? { 'X-API-Key': API_KEY } : {};

const api = axios.create({
  baseURL: API_BASE_URL,
  headers: authHeaders,
});

export async function loadWorkspace(signal) {
  return (await api.get("/workspace", { signal, timeout: 30000 })).data;
}

export async function workspaceRequest(action, data, signal) {
  try {
    return (await api.post("/workspace/" + action, data, { signal, timeout: 80000 })).data;
  } catch (error) {
    const detail = error.response?.data?.detail;
    if (error.response?.status === 401) throw new Error("请检查服务的访问密钥。", { cause: error });
    throw new Error(typeof detail === "string" && /[一-龥]/.test(detail)
      ? detail : "处理未完成，请检查本机服务后重试。", { cause: error });
  }
}

export async function currentModel() {
  const res = await api.get('/rag/model', { timeout: 6000 });
  return res.data;
}

export async function evaluationReplay(key, signal) {
  const res = await api.get('/evaluation/replays/' + encodeURIComponent(key), { signal, timeout: 8000 });
  return res.data;
}

export async function uploadDocument(file) {
  const formData = new FormData();
  formData.append('file', file);

  const res = await api.post('/documents/upload', formData, {
    headers: {
      'Content-Type': 'multipart/form-data',
    },
  });

  return res.data;
}

export async function uploadDocuments(entries, { batchSize = 20, onProgress } = {}) {
  const candidates = entries.map((entry) => (
    entry.file
      ? entry
      : { file: entry, relativePath: entry.webkitRelativePath || entry.name }
  ));
  const batchId = crypto.randomUUID();
  const results = [];
  let recorded = true;
  for (let offset = 0; offset < candidates.length; offset += batchSize) {
    const batch = candidates.slice(offset, offset + batchSize);
    const form = uploadForm(batch, batchId, offset, candidates.length);
    try {
      const { data } = await api.post('/documents/upload-batch', form);
      if (data.results?.length !== batch.length) throw new Error("上传结果不完整");
      if (data.batch_id !== batchId) recorded = false;
      results.push(...data.results);
    } catch (error) {
      error.uploadResults = results;
      throw error;
    }
    onProgress?.({ completed: results.length, total: candidates.length });
  }
  return { results, batchId: recorded ? batchId : null };
}

export async function deleteDocuments(docs, onProgress) {
  const results = [];
  for (let offset = 0; offset < docs.length; offset += 100) {
    const documents = docs.slice(offset, offset + 100).map(({ document_id, version_id }) => (
      { document_id, version_id }
    ));
    try {
      const { data } = await api.post('/documents/delete-batch', { documents });
      if (data.results?.length !== documents.length ||
          data.results.some((r, i) => r.document_id !== documents[i].document_id)) {
        throw new Error("删除结果不完整");
      }
      results.push(...data.results);
    } catch {
      // A lost response may have committed on the server. Never replay a
      // destructive request automatically or silently continue the next one.
      return results.concat(docs.slice(offset).map(doc => ({
        document_id: doc.document_id, status: "error", error: "未确认删除结果，请刷新后核对。",
      })));
    }
    onProgress?.(results.length);
  }
  return results;
}

function uploadOptions(upload) {
  return {
    upload_batch_id: upload?.batchId,
    allow_remote_upload: Boolean(upload?.allowRemote),
    allow_remote_fields: upload?.allowFields === true,
  };
}

export async function queryRag({ question, conversationId, history, forceRag, feedback, upload }) {
  const res = await api.post('/rag/query', {
    question, feedback, ...uploadOptions(upload),
    conversation_id: conversationId || null,
    history: history || [],
    force_rag: forceRag || false,
  });
  return res.data;
}

export async function listDocuments() {
  const res = await api.get('/documents');
  return res.data;
}

export async function documentContent(id, { asText = false, version, signal } = {}) {
  if (!id) throw new Error('缺少文档编号，请重新导入。');
  try {
    const result = await api.get(`/documents/${encodeURIComponent(id)}/content`, {
      responseType: 'blob', params: { as_text: asText || undefined, version_id: version || undefined }, signal,
    });
    return { blob: result.data, version: result.headers['x-document-version'] };
  } catch (error) {
    const data = error.response?.data;
    if (data instanceof Blob) {
      const detail = await data.text().then(s => JSON.parse(s).detail).catch(() => null);
      if (typeof detail === 'string' && /[一-龥]/.test(detail)) throw new Error(detail, { cause: error });
    }
    throw new Error('无法打开文档，请检查连接后重试。', { cause: error });
  }
}

export async function deleteDocument(identifier) {
  const res = await api.delete(`/documents/${encodeURIComponent(identifier)}`);
  return res.data;
}

export async function listConversations() {
  const res = await api.get('/conversations');
  return res.data;
}

export async function getConversation(conversationId) {
  const res = await api.get(`/conversations/${conversationId}`);
  return res.data;
}

export async function deleteConversation(conversationId) {
  const res = await api.delete(`/conversations/${conversationId}`);
  return res.data;
}

/**
 * Stream a RAG query via SSE (Server-Sent Events).
 *
 * @param {Object} params
 * @param {string} params.question
 * @param {string|null} params.conversationId
 * @param {Array} params.history
 * @param {boolean} params.forceRag
 * @param {Object} callbacks
 * @param {function} callbacks.onRouting - ({routing, conversation_id}) => void
 * @param {function} callbacks.onRecovery - optional grounded recall candidates
 * @param {function} callbacks.onStatus - ({phase, state, message, elapsed_ms, detail, metadata}) => void
 * @param {function} callbacks.onToken - (token: string) => void
 * @param {function} callbacks.onSources - (sources: Array) => void
 * @param {function} callbacks.onDone - ({elapsed_ms, conversation_persisted}) => void
 * @param {function} callbacks.onError - ({message, phase}) => void
 */
export async function queryRagStream(
  { question, conversationId, history, forceRag, feedback, signal, upload },
  callbacks
) {
  const response = await fetch(`${API_BASE_URL}/rag/query/stream`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      ...authHeaders,
    },
    body: JSON.stringify({
      question, feedback, ...uploadOptions(upload),
      conversation_id: conversationId || null,
      history: history || [],
      force_rag: forceRag || false,
    }),
    signal,
  });

  if (!response.ok) {
    const text = await response.text();
    throw new Error(text || `HTTP ${response.status}`);
  }

  if (!response.body) {
    throw new Error('Streaming response body is unavailable');
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let finished = false;
  let buffer = '';
  let currentEvent = null; // persists across reader.read() calls to handle split event/data lines

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) {
        if (!finished) throw new Error('连接中断，请重新打开会话核对进度。');
        break;
      }

      buffer += decoder.decode(value, { stream: true });

      // Parse SSE events from buffer
      const lines = buffer.split('\n');
      buffer = lines.pop() || ''; // keep incomplete line in buffer

      for (const line of lines) {
        if (line.startsWith('event: ')) {
          currentEvent = line.slice(7).trim();
        } else if (line.startsWith('data: ') && currentEvent) {
          const data = line.slice(6);
          try {
            const parsed = JSON.parse(data);
            switch (currentEvent) {
              case 'routing':
                callbacks.onRouting?.(parsed);
                break;
              case 'recovery':
                callbacks.onRecovery?.(parsed);
                break;
              case 'clarification':
                callbacks.onClarification?.(parsed);
                break;
              case 'status':
                callbacks.onStatus?.(parsed);
                break;
              case 'token':
                callbacks.onToken?.(parsed);
                break;
              case 'sources':
                callbacks.onSources?.(parsed);
                break;
              case 'done':
                finished = true;
                callbacks.onDone?.(parsed);
                break;
              case 'error':
                finished = true;
                callbacks.onError?.(parsed);
                break;
            }
          } catch {
            // Safety net: if JSON parse fails unexpectedly, log and ignore
            console.warn('SSE: failed to parse data for event', currentEvent, data);
          }
          currentEvent = null;
        }
      }
    }
  } finally {
    reader.releaseLock();
  }
}

// A 503 contains a useful per-service breakdown.
export async function checkReadiness() {
  const response = await api.get('/health/ready', {
    timeout: 10000,
    validateStatus: status => status === 200 || status === 503,
  });
  return response.data;
}
