import { lazy, Suspense, useContext, useState } from "react";
import { uploadFiles } from "../uploadChat";
import { ReadingContext } from "./readingContext";
import { Dialog } from "./Dialog";
import Icon from "./Icon";
import "./UploadLinks.css";

const DocumentPreview = lazy(() => import("./DocumentPreview"));

export default function UploadLinks({ message, busy, onSummary }) {
  const [preview, setPreview] = useState(null);
  const { remote } = useContext(ReadingContext);
  const form = message.routing?.startsWith("upload_form");
  const docs = form ? message.sources.filter(ref => ref.document_id && ref.version_id && !ref.quote).slice(0, 1)
    : uploadFiles(message.sources);
  if (!docs.length) return null;
  const list = message.routing === "uploads";
  const canRead = !form && onSummary && (list || docs.length > 1);
  const multi = docs.length > 1;
  const subset = message.sources.find(source => source.upload_scope)?.upload_scope;
  const selection = subset ? docs.map(doc => doc.upload_position) : undefined;
  const buttons = docs.map(doc => <div className="upload-ref" key={doc.document_id}>
    <button aria-label={"打开原件 " + doc.source} onClick={() => setPreview(doc)} aria-haspopup="dialog">
      <Icon name="file" size={17}/><span>{multi ? doc.upload_position + ". " + doc.source + (doc.upload_unchanged ? "（已复用）" : "") : "打开原件"}</span>
      <Icon name="right" size={13}/>
    </button>
    {canRead && <button className="read-chosen" disabled={busy} aria-label={"总结 " + doc.source}
      onClick={() => onSummary(doc.upload_batch_id, doc.upload_position)}>
      <Icon name="spark" size={15}/>{multi ? "总结" : "总结这份文件"}
    </button>}
  </div>);
  const rows = <div className="upload-file-list" role="group" aria-label="本批文件">{buttons}</div>;
  const notice = canRead && remote && <small>点「总结」会将所选文档的原文片段交给云端模型。</small>;
  return (
    <div className={"upload-links" + (multi ? " upload-multiple" : "")}>
      {multi && !list ? <details className="upload-manifest">
        <summary><Icon name="file" size={15}/>查看这 {docs.length} 份文件<Icon name="down" size={14}/></summary>
        {rows}
        {notice}
      </details> : <>
        {multi ? rows : buttons}
        {canRead && multi && <button className="read-batch" disabled={busy} onClick={() => onSummary(docs[0].upload_batch_id, selection)}>
          <Icon name="spark" size={15}/>{selection ? `总结这 ${selection.length} 份` : "总结整批文件"}
        </button>}
        {notice}
      </>}
      {preview && <Suspense fallback={<Dialog title="打开文档" onClose={() => setPreview(null)}><p>正在加载阅读器…</p></Dialog>}>
        <DocumentPreview document={preview} onClose={() => setPreview(null)}/>
      </Suspense>}
    </div>
  );
}
