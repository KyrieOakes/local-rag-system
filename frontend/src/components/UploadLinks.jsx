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
  const docs = uploadFiles(message.sources);
  if (!docs.length) return null;
  const list = message.routing === "uploads";
  const canRead = list && onSummary;
  const multi = docs.length > 1;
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
  return (
    <div className={"upload-links" + (multi ? " upload-multiple" : "")}>
      {multi ? <div className="upload-file-list" role="group" aria-label="本批文件">{buttons}</div> : buttons}
      {canRead && remote && <small>点「总结」会将所选文档的原文片段交给云端模型。</small>}
      {preview && <Suspense fallback={<Dialog title="打开文档" onClose={() => setPreview(null)}><p>正在加载阅读器…</p></Dialog>}>
        <DocumentPreview document={preview} onClose={() => setPreview(null)}/>
      </Suspense>}
    </div>
  );
}
