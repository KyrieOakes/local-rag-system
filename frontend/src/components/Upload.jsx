import { useEffect, useMemo, useRef, useState } from "react";
import { uploadDocuments } from "../api";
import { collectDroppedEntries, collectInputEntries, prepareUploadEntries } from "../folderUpload";
import { basename, planUploads, uploadError } from "../importPlan";
import { Dialog, IconButton } from "./Dialog";
import Icon from "./Icon";

function validate(entries) {
  return prepareUploadEntries(entries, [], { keepCollisions: true });
}

function sizeText(bytes) {
  return bytes < 1024 ? bytes + " B" : bytes < 1048576 ? (bytes / 1024).toFixed(1) + " KB"
    : (bytes / 1048576).toFixed(1) + " MB";
}

function statusText(result) {
  if (result.status === "error") return uploadError(result);
  if (result.cleanup_pending) return "已索引，旧版本待清理";
  if (result.status === "up_to_date") return "内容相同，沿用已有文档";
  return result.change_type === "changed" ? "已更新" : "已加入知识库";
}

function Policy({ value, onChange, replace, label, bulk = false }) {
  return (
    <select className="upload-policy" aria-label={label} value={value} onChange={e => onChange(e.target.value)}>
      {bulk && <option value="">统一处理</option>}
      <option value="copy">保留两份</option>
      {replace && <option value="replace">{bulk ? "替换可更新的文档" : "替换旧版"}</option>}
      <option value="skip">跳过</option>
    </select>
  );
}

export default function Upload({ documents, initialDrop, onClose, onUpdate, onWorkspace, onSummary, onRecorded, remote }) {
  const [files, setFiles] = useState([]);
  const [ignored, setIgnored] = useState([]);
  const [dragging, setDragging] = useState(false);
  const [scanning, setScanning] = useState(Boolean(initialDrop));
  const [progress, setProgress] = useState(null);
  const [review, setReview] = useState(null);
  const [error, setError] = useState("");
  const [filter, setFilter] = useState(false);
  const fileInput = useRef(null);
  const folderInput = useRef(null);
  const depth = useRef(0);
  const busy = scanning || progress !== null;
  const plan = useMemo(() => planUploads(files, documents.items), [files, documents.items]);
  const rows = review?.rows || plan;
  const conflicts = rows.filter(r => r.conflict);
  const changes = rows.filter(r => r.action === "replace").length;
  const scheduled = rows.filter(r => r.action !== "skip");
  const errors = rows.filter(r => r.result?.status === "error");
  const ready = review ? scheduled.length - errors.length : 0;
  const onlyConflicts = !review && filter && conflicts.length > 0;

  useEffect(() => {
    if (!initialDrop) return;
    let active = true;
    initialDrop.then(entries => {
      if (!active) return;
      const { accepted, skipped } = validate(entries);
      setFiles(accepted);
      setIgnored(skipped);
      if (!entries.length) setError("没有发现可读取的文件。");
    }).catch(() => {
      if (active) setError("无法读取拖入的内容，请用下方按钮选择。");
    }).finally(() => { if (active) setScanning(false); });
    return () => { active = false; };
  }, [initialDrop]);

  function add(entries) {
    const { accepted, skipped } = validate(entries);
    setError(entries.length ? "" : "没有发现可读取的文件。");
    setFiles(prev => prev.concat(accepted));
    setIgnored(prev => prev.concat(skipped));
    setFilter(false);
  }

  function select(event) {
    if (event.target.files.length) add(collectInputEntries(event.target.files));
    event.target.value = "";
  }

  async function drop(event) {
    event.preventDefault();
    event.stopPropagation();
    depth.current = 0;
    setDragging(false);
    if (busy || review) return;
    setScanning(true);
    try {
      add(await collectDroppedEntries(event.dataTransfer));
    } catch {
      setError("无法读取拖入的文件夹，请用下方按钮选择。");
    } finally {
      setScanning(false);
    }
  }

  function choose(choice, index) {
    if (!choice) return;
    setFiles(files.map((entry, i) => {
      if (!plan[i].conflict || (index !== undefined && i !== index)) return entry;
      return { ...entry, choice: choice === "replace" && !plan[i].canReplace ? "copy" : choice };
    }));
  }

  async function upload() {
    if (!scheduled.length || busy || review || documents.pending) return;
    setError("");
    setProgress({ completed: 0 });
    let results = [];
    let batchId;
    try {
      const data = await uploadDocuments(scheduled, { onProgress: setProgress });
      results = data.results;
      batchId = data.batchId;
      if (!batchId) setError("上传结果已返回，但未能记录本次批次。请在“我的文档”中查看。");
    } catch (err) {
      results = err.uploadResults || [];
      setError("连接中断，未确认的文件已标出。请先核对，再重试。");
    } finally {
      let offset = 0;
      const snapshot = rows.map(row => row.action === "skip" ? row : {
        ...row, result: results[offset++] || { status: "error", error: "未确认上传结果" },
      });
      setReview({ rows: snapshot, batchId });
      onRecorded(batchId);
      setFilter(false);
      setProgress(null);
      await onUpdate();
    }
  }

  function retry() {
    // Always replan using the refreshed registry. Never repeat a replace
    // instruction against a version the user hasn't reviewed.
    setFiles(errors.map(row => ({ file: row.file, relativePath: row.originalPath })));
    setIgnored([]);
    setError("");
    setReview(null);
  }

  return (
    <Dialog title={review ? "上传结果" : "上传文档"} className="import-sheet" onClose={onClose} busy={busy}>
      <div className="sheet-scroll">
        {!review ? <div className={`drop-area ${dragging ? "dragging" : ""} ${files.length ? "compact" : ""}`}
          onDragEnter={e => { e.preventDefault(); depth.current++; if (!busy) setDragging(true); }}
          onDragOver={e => e.preventDefault()}
          onDragLeave={() => { if (--depth.current <= 0) setDragging(false); }}
          onDrop={drop}>
          <input type="file" ref={fileInput} accept=".pdf,.txt,.md,.markdown,.docx" multiple hidden onChange={select}/>
          <input type="file" ref={folderInput} multiple webkitdirectory="" hidden onChange={select} />
          {!files.length && <Icon name="upload" size={30}/>}
          <strong>{scanning ? "正在读取文件…" : dragging ? "松开以添加" : files.length ? "继续添加" : "一次拖入多个文件或文件夹"}</strong>
          {!files.length && <small>支持 PDF、Word (.docx)、Markdown 和 TXT，保留文件夹层级</small>}
          <div>
            <button className="secondary" disabled={busy} onClick={() => fileInput.current.click()}>选择文件（可多选）</button>
            <button className="secondary" disabled={busy} onClick={() => folderInput.current.click()}>选择文件夹</button>
          </div>
        </div> : <div className="import-notice">
          <strong>{ready ? `已处理 ${ready} 份文档` : "没有文档加入知识库"}</strong>
          <p>新加入 {rows.filter(r => r.result?.change_type === "new").length} 份
            {" · "}更新 {rows.filter(r => r.result?.change_type === "changed").length} 份
            {" · "}复用 {rows.filter(r => r.result?.status === "up_to_date").length} 份
            {rows.length !== scheduled.length && ` · 跳过 ${rows.length - scheduled.length} 份`}
            {errors.length > 0 && ` · 未完成 ${errors.length} 份`}</p>
        </div>}
        {documents.failed && !review && <p role="alert">暂时读不到现有文档，只能新增，不会覆盖已有文件。
          <button className="flat-action" onClick={onUpdate} disabled={busy}>刷新</button></p>}
        {!review && conflicts.length > 0 && <div className="import-notice">
          <div className="import-notice-row">
            <strong>{conflicts.length} 份文件路径重复</strong>
            {conflicts.length > 1 && !busy && <Policy value="" label="统一处理重名文件" onChange={choose}
              bulk replace={conflicts.some(row => row.canReplace)}/>}
          </div>
          <p>同名文件自动编号。路径不同会分开保留，与已有原件相同则复用。</p>
          {conflicts.some(row => !row.canReplace) && <p>同批重名或从目录建索引的文件不能覆盖。</p>}
          {conflicts.length < rows.length && !busy &&
            <button className="flat-action" aria-pressed={onlyConflicts} onClick={() => setFilter(!onlyConflicts)}>
              {onlyConflicts ? "查看全部" : "只看重名文件"}
            </button>}
        </div>}
        {rows.map((row, i) => {
          if (onlyConflicts && !row.conflict) return null;
          const { originalPath, relativePath, file, action, result } = row;
          return <div className="file-row import-row" key={i}>
            <Icon name={result && result.status !== "error" ? "check" : "file"} size={19}/>
            <span>{result?.source || originalPath}
              <small className={result?.status === "error" || action === "replace" && !result ? "failed" : ""}>
                {result ? statusText(result) : action === "skip" ? row.issue || (review ? "已跳过" : "将跳过")
                  : action === "copy" ? "另存为 " + basename(relativePath)
                  : action === "replace" ? "将替换知识库中的旧版" : sizeText(file.size)}
              </small>
            </span>
            {!busy && !review && <>
              {row.conflict && <Policy value={action} label={"处理 " + originalPath + " 第" + (i + 1) + "项"}
                onChange={value => choose(value, i)} replace={row.canReplace}/>}
              <IconButton name="close" size={15} label={"移除 " + originalPath}
                onClick={() => setFiles(files.filter((_, index) => i !== index))}/>
            </>}
          </div>;
        })}
        {ignored.length > 0 && <details className="ignored">
          <summary>已忽略 {ignored.length} 项，查看原因</summary>
          {ignored.map(({ relativePath, reason }, i) => <p key={i}>{relativePath} · {reason}</p>)}
        </details>}
      </div>
      {error && <p role="alert">{error}</p>}
      {progress && <progress aria-label="上传进度" value={progress.completed} max={scheduled.length}/>}
      {review?.batchId && ready > 0 && onSummary && <p className="summary-note">
        {remote ? "点「总结本次上传」会将这批文件的原文片段发给云端模型。" : "可在对话中继续询问这批文件。"}
      </p>}
      <footer>
        {!review ? <>
          <span role="status">{progress ? `已处理 ${progress.completed}/${scheduled.length}`
            : documents.pending ? "正在核对已有文档…" : files.length ? `待上传 ${scheduled.length} 份` : ""}</span>
          <button className="primary" disabled={busy || !scheduled.length || documents.pending} onClick={upload}>
            {progress ? "正在索引…" : changes ? `确认上传并替换 ${changes} 份` : "上传并索引"}
          </button>
        </> : <>
          {errors.length > 0 ? <button className="secondary" onClick={retry} disabled={documents.pending}>重试未完成项</button>
            : <button className="secondary" onClick={onWorkspace}>去工作台</button>}
          {review.batchId && ready > 0 && onSummary && <button className="primary"
            onClick={() => onSummary(review.batchId)}>总结本次上传</button>}
          <button className={review.batchId && ready > 0 && onSummary ? "flat-action" : "primary"} onClick={onClose}>完成</button>
        </>}
      </footer>
    </Dialog>
  );
}
