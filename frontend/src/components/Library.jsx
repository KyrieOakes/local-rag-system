import { lazy, Suspense, useRef, useState } from "react";
import { deleteDocument, uploadDocuments } from "../api";
import { collectDroppedEntries, collectInputEntries, prepareUploadEntries } from "../folderUpload";
import { documentTitle, filterByText } from "../presentation";
import { ConfirmDelete, Dialog, IconButton, SearchField } from "./Dialog";
import Icon from "./Icon";

const DocumentPreview = lazy(() => import("./DocumentPreview"));

export function Library({ documents, refresh, onClose, onUpload }) {
  const [query, setQuery] = useState("");
  const [target, setTarget] = useState(null);
  const [preview, setPreview] = useState(null);
  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState("");
  const { items, pending, failed } = documents;
  const filtered = filterByText(items, query, d => documentTitle(d.source) + " " + d.source);
  const groups = new Map();
  for (const doc of filtered) {
    const type = doc.file_type || "其他";
    if (!groups.has(type)) groups.set(type, []);
    groups.get(type).push(doc);
  }

  async function remove() {
    setDeleting(true);
    setError("");
    try {
      await deleteDocument(target.document_id || target.source);
      await refresh();
    } catch (err) {
      setError(err.response?.data?.detail || "文档删除失败，请稍后重试。");
    } finally {
      setDeleting(false);
      setTarget(null);
    }
  }

  return (
    <>
      <Dialog title="我的文档" onClose={onClose} className="library">
        <div className="sheet-toolbar">
          <SearchField label="搜索文档或路径" value={query} onChange={setQuery} />
          <IconButton label="刷新文档" name="restart" disabled={pending} onClick={refresh} />
        </div>
        <div className="sheet-scroll">
          {error && <p role="alert">{error}</p>}
          {pending ? <p className="empty">正在读取文档…</p>
            : failed ? <p className="empty">无法读取文档，请检查连接后刷新。</p>
            : !filtered.length ? <p className="empty">{query ? "没有匹配的文档" : "上传文档后，就能在这里查看。"}</p>
            : Array.from(groups, ([format, docs]) => (
              <section key={format}>
                <h3>{format.replace(/^\./, "").toUpperCase()} · {docs.length}</h3>
                {docs.map(doc => (
                  <div className="file-row" key={doc.document_id || doc.source}>
                    <button type="button" className="file-open" aria-haspopup="dialog"
                      title={doc.source} aria-label={`查看原文 ${documentTitle(doc.source)}`} onClick={() => setPreview(doc)}>
                      <Icon name="file" size={21}/>
                      <span>{documentTitle(doc.source)}
                        <small>{doc.source !== documentTitle(doc.source) && doc.source + " · "}{doc.chunks ?? 0} 个片段</small>
                      </span>
                      <span className="file-read">阅读<Icon name="right" size={14}/></span>
                    </button>
                    <IconButton label={`删除 ${doc.source}`} name="trash" size={17} onClick={() => setTarget(doc)} />
                  </div>
                ))}
              </section>
            ))}
        </div>
        <footer>
          <span>{!failed && !pending && `共 ${items.length} 份文档`}</span>
          <button className="primary" onClick={onUpload}><Icon name="upload" size={17}/>上传文档</button>
        </footer>
        {target && <ConfirmDelete kind="文档" title={target.source} busy={deleting}
          onClose={() => setTarget(null)} onDelete={remove} />}
      </Dialog>
      {preview && (
        <Suspense fallback={<Dialog title="打开文档" onClose={() => setPreview(null)}><p>正在加载阅读器…</p></Dialog>}>
          <DocumentPreview document={preview} onClose={() => setPreview(null)}/>
        </Suspense>
      )}
    </>
  );
}

function uploadStatus(result) {
  if (!result) return "";
  if (result.status === "error") return result.error || "上传失败";
  if (result.cleanup_pending) return "已索引，旧版本待清理";
  return result.status === "up_to_date" ? "已是最新" : `已索引 ${result.chunks} 个片段`;
}

export function Upload({ onClose, onUpdate, onWorkspace }) {
  const [files, setFiles] = useState([]);
  const [ignored, setIgnored] = useState([]);
  const [dragging, setDragging] = useState(false);
  const [scanning, setScanning] = useState(false);
  const [progress, setProgress] = useState(null);
  const [results, setResults] = useState([]);
  const [error, setError] = useState("");
  const fileInput = useRef(null);
  const folderInput = useRef(null);
  const depth = useRef(0);
  const busy = scanning || !!progress;
  const complete = results.length > 0 && results.length === files.length && !error;

  function resetResult() {
    setResults([]);
    setError("");
  }

  function add(entries) {
    const { accepted, skipped } = prepareUploadEntries(entries, files);
    resetResult();
    if (!entries.length) setError("没有发现文件。");
    setFiles([...files, ...accepted]);
    setIgnored([...ignored, ...skipped]);
  }

  function select(event) {
    if (event.target.files.length) add(collectInputEntries(event.target.files));
    event.target.value = "";
  }

  async function drop(event) {
    event.preventDefault();
    depth.current = 0;
    setDragging(false);
    if (busy) return;
    setScanning(true);
    try {
      add(await collectDroppedEntries(event.dataTransfer));
    } catch {
      setError("无法读取拖入的文件夹，请使用下方按钮选择。");
    } finally {
      setScanning(false);
    }
  }

  async function upload() {
    if (!files.length || busy) return;
    resetResult();
    setProgress({ completed: 0 });
    try {
      const data = await uploadDocuments(files, { onProgress: setProgress });
      setResults(data.results);
      const count = data.results.filter(r => r.status === "error").length;
      if (count) setError(`${count} 个文件未能上传，详情见文件列表。`);
    } catch (err) {
      setResults(err.uploadResults || []);
      setError(err.response?.data?.detail || "上传中断，请检查连接后重试。");
    } finally {
      setProgress(null);
      onUpdate();
    }
  }

  const byName = new Map(results.map(r => [r.filename, r]));
  return (
    <Dialog title="上传文档" onClose={onClose} busy={busy}>
      <div className="sheet-scroll">
        <div className={`drop-area ${dragging ? "dragging" : ""}`}
          onDragEnter={e => { e.preventDefault(); depth.current++; if (!busy) setDragging(true); }}
          onDragOver={e => e.preventDefault()}
          onDragLeave={() => { if (--depth.current <= 0) setDragging(false); }}
          onDrop={drop}>
          <input type="file" ref={fileInput} accept=".pdf,.txt,.md,.markdown,.docx" multiple hidden onChange={select}/>
          <input type="file" ref={folderInput} multiple webkitdirectory="" hidden onChange={select} />
          <Icon name="upload" size={30}/>
          <strong>{scanning ? "正在扫描文件夹…" : dragging ? "松开以添加文件" : "拖放文件或文件夹到这里"}</strong>
          <small>支持 PDF、Word (.docx)、Markdown 和 TXT</small>
          <div>
            <button className="secondary" disabled={busy} onClick={() => fileInput.current.click()}>选择文件</button>
            <button className="secondary" disabled={busy} onClick={() => folderInput.current.click()}>选择文件夹</button>
          </div>
        </div>
        {files.map(({ file, relativePath }, index) => {
          const result = byName.get(relativePath);
          return (
            <div className="file-row" key={relativePath}>
              <Icon name="file" />
              <span>{relativePath}
                <small className={result?.status === "error" ? "failed" : ""}>
                  {uploadStatus(result) || (file.size / 1024).toFixed(1) + " KB"}
                </small>
              </span>
              {result && result.status !== "error" ? <Icon name="check" /> :
                <IconButton name="close" size={16} label={`移除 ${relativePath}`} disabled={busy}
                  onClick={() => { setFiles(files.filter((_, i) => i !== index)); resetResult(); }} />}
            </div>
          );
        })}
        {ignored.length > 0 && <details className="ignored">
          <summary>已忽略 {ignored.length} 个文件</summary>
          {ignored.map(({ relativePath, reason }, i) => <p key={i}>{relativePath} · {reason}</p>)}
        </details>}
      </div>
      {error && <p role="alert">{error}</p>}
      {progress && <progress aria-label="上传进度" value={progress.completed} max={files.length}/>}
      <footer>
        <span role="status">{progress ? `已处理 ${progress.completed}/${files.length}`
          : complete ? "已更新知识库" : files.length ? `已选择 ${files.length} 个文件` : ""}</span>
        {complete && <button className="secondary" onClick={onWorkspace}>去工作台</button>}
        <button className="primary" disabled={busy || !files.length} onClick={complete ? onClose : upload}>
          {complete ? "完成" : progress ? "正在索引…" : "上传并索引"}
        </button>
      </footer>
    </Dialog>
  );
}
