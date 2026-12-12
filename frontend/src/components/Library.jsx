import { lazy, Suspense, useState } from "react";
import { deleteDocument, deleteDocuments } from "../api";
import { basename, folderOf, groupByFolder, toggleSelection, versionKey } from "../importPlan";
import { documentTitle, filterByText } from "../presentation";
import { Dialog, IconButton, SearchField } from "./Dialog";
import Icon from "./Icon";
import "./Library.css";

const DocumentPreview = lazy(() => import("./DocumentPreview"));

function ConfirmRemoval({ docs, progress, onClose, onDelete }) {
  const busy = progress !== null;
  const single = docs.length === 1;
  const uploads = docs.filter(d => d.origin === "upload").length;
  const indexed = docs.filter(d => d.origin === "directory").length;
  return (
    <Dialog title={single ? "删除文档？" : `删除这 ${docs.length} 份文档？`}
      className="confirm remove-confirm" onClose={onClose} busy={busy}>
      <p>此操作无法撤销。{uploads > 0 && `将删除 ${uploads} 份上传文件的知识库副本和索引。`}
        {indexed > 0 && `${indexed} 份目录文档只移除索引，保留本地原件。`}
        {!uploads && !indexed && "将从知识库移除这份文档。"}</p>
      <ul className="sheet-scroll">
        {docs.map(doc => <li key={doc.document_id || doc.source}><Icon name="file" size={16}/>{doc.source}</li>)}
      </ul>
      <footer>
        <button className="secondary" onClick={onClose} disabled={busy} data-focus>取消</button>
        <button className="danger" onClick={onDelete} disabled={busy}>
          {busy ? `正在删除 ${progress}/${docs.length}` : "确认删除"}
        </button>
      </footer>
    </Dialog>
  );
}

export function Library({ documents, refresh, onClose, onUpload }) {
  const [query, setQuery] = useState("");
  const [byFolder, setByFolder] = useState(false);
  const [selecting, setSelecting] = useState(false);
  const [selected, setSelected] = useState(new Set());
  const [targets, setTargets] = useState(null);
  const [preview, setPreview] = useState(null);
  const [progress, setProgress] = useState(null);
  const [report, setReport] = useState(null);
  const { items, pending, failed } = documents;
  const filtered = filterByText(items, query, d => documentTitle(d.source) + " " + d.source);
  const available = filtered.filter(versionKey);
  const picked = available.filter(d => selected.has(versionKey(d)));
  const groups = byFolder ? groupByFolder(filtered) : [["", filtered]];
  const allSelected = available.length > 0 && picked.length === available.length;

  function resetSelection() {
    setSelecting(false);
    setSelected(new Set());
  }

  async function remove() {
    if (progress !== null) return;
    setProgress(0);
    setReport(null);
    try {
      let results;
      if (targets.length === 1 && !versionKey(targets[0])) {
        const doc = targets[0];
        await deleteDocument(doc.document_id || doc.source);
        results = [{ status: "deleted" }];
      } else {
        results = await deleteDocuments(targets, setProgress);
      }
      const errors = [];
      const retry = new Set();
      results.forEach((result, i) => {
        if (result.status === "deleted") return;
        errors.push(targets[i].source + " · " + (result.error || "未删除"));
        if (result.status === "error") retry.add(versionKey(targets[i]));
      });
      setReport({ count: targets.length - errors.length, errors });
      setSelected(retry);
      setSelecting(retry.size > 0);
    } catch {
      setReport({ count: 0, errors: ["未确认删除结果，请刷新后核对。"] });
    } finally {
      await refresh();
      setProgress(null);
      setTargets(null);
    }
  }

  return (
    <>
      <Dialog title="我的文档" onClose={onClose} className="library managed" busy={progress !== null}>
        <div className="sheet-toolbar">
          <SearchField label="搜索文档或路径" value={query}
            onChange={value => { setQuery(value); setSelected(new Set()); }} />
          <IconButton label="刷新文档" name="restart" disabled={pending}
            onClick={() => { resetSelection(); setReport(null); refresh(); }} />
        </div>
        <div className="library-controls">
          <div className="segments" role="group" aria-label="文档排列方式">
            <button type="button" aria-pressed={!byFolder} onClick={() => setByFolder(false)}>最近上传</button>
            <button type="button" aria-pressed={byFolder} onClick={() => setByFolder(true)}>按文件夹</button>
          </div>
          <button className="flat-action" disabled={!selecting && (pending || !available.length)}
            onClick={() => { setReport(null); if (selecting) resetSelection(); else setSelecting(true); }}>
            {selecting ? "取消" : "批量选择"}
          </button>
        </div>
        {selecting && <div className="selection-bar">
          <button disabled={!available.length} onClick={() => setSelected(toggleSelection(selected, available))}>
            {allSelected ? "取消全选" : query ? "全选搜索结果" : "全选"}
          </button>
          <span role="status">已选 {picked.length} / {available.length} 份</span>
        </div>}
        {report && <div className="selection-report" role="status">
          {report.errors.length ? <details>
            <summary>已删除 {report.count} 份，{report.errors.length} 份需核对</summary>
            {report.errors.map((msg, i) => <p key={i}>{msg}</p>)}
          </details> : <span>已删除 {report.count} 份文档</span>}
          <IconButton label="收起结果" name="close" size={14} onClick={() => setReport(null)}/>
        </div>}
        <div className="sheet-scroll" key={byFolder ? "folders" : "recent"}>
          {pending ? <p className="empty">正在读取文档…</p>
            : failed ? <p className="empty">无法读取文档，请检查连接后刷新。</p>
            : !filtered.length ? <p className="empty">{query ? "没有匹配的文档" : "上传文档后，就能在这里查看。"}</p>
            : groups.map(([folder, docs]) => {
              const eligible = selecting && byFolder ? docs.filter(versionKey) : [];
              const checked = eligible.every(d => selected.has(versionKey(d)));
              const heading = folder || "独立文件";
              const grouped = byFolder && (docs.length > 1 || !folder || documentTitle(docs[0].source) === docs[0].source);
              return <section key={folder}>
                {grouped && <h3 className="doc-folder">
                  <span>{heading} · {docs.length}</span>
                  {selecting && eligible.length > 1 && <button aria-label={(checked ? "取消选择 " : "选择 ") + heading}
                    onClick={() => setSelected(toggleSelection(selected, eligible))}>
                    {checked ? "取消选择" : "全选此组"}
                  </button>}
                </h3>}
                {docs.map(doc => {
                  const title = documentTitle(doc.source);
                  const key = versionKey(doc);
                  const selectedHere = selected.has(key);
                  const detail = title !== doc.source ? doc.source : grouped ? "" : folderOf(doc.source);
                  const inner = <span>{title === doc.source ? basename(doc.source) : title}
                    <small>{detail && detail + " · "}{doc.origin === "directory" && "目录索引 · "}
                      {doc.chunks ?? 0} 个片段{selecting && !key && " · 旧版文档，请单独处理"}</small>
                  </span>;
                  return <div className={"file-row" + (selectedHere ? " picked" : "")} key={doc.document_id || doc.source}>
                    {selecting ? <label className="file-open">
                      <input type="checkbox" aria-label={"选择 " + doc.source} checked={selectedHere} disabled={!key}
                        onChange={() => setSelected(toggleSelection(selected, [doc]))}/>
                      {inner}
                    </label> : <>
                      <button type="button" className="file-open" aria-haspopup="dialog"
                        title={doc.source} aria-label={"查看原文 " + title} onClick={() => setPreview(doc)}>
                        <Icon name="file" size={21}/>{inner}
                        <span className="file-read">阅读<Icon name="right" size={14}/></span>
                      </button>
                      <IconButton label={"删除 " + doc.source} name="trash" size={17} onClick={() => setTargets([doc])}/>
                    </>}
                  </div>;
                })}
              </section>;
            })}
        </div>
        <footer>
          {selecting ? <>
            <span>{query && "仅删除当前搜索结果中选中的文档"}</span>
            <button className="danger" disabled={pending || !picked.length} onClick={() => setTargets(picked)}>
              <Icon name="trash" size={16}/>删除所选{picked.length ? `（${picked.length}）` : ""}
            </button>
          </> : <>
            <span>{!failed && !pending && (query ? `找到 ${filtered.length} 份文档` : `共 ${items.length} 份文档`)}</span>
            <button className="primary" onClick={onUpload}><Icon name="upload" size={17}/>上传文档</button>
          </>}
        </footer>
        {targets && <ConfirmRemoval docs={targets} progress={progress} onClose={() => setTargets(null)} onDelete={remove} />}
      </Dialog>
      {preview && (
        <Suspense fallback={<Dialog title="打开文档" onClose={() => setPreview(null)}><p>正在加载阅读器…</p></Dialog>}>
          <DocumentPreview document={preview} onClose={() => setPreview(null)} onLeave={onClose}/>
        </Suspense>
      )}
    </>
  );
}
